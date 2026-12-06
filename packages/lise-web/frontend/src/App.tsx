import { useCallback, useEffect, useRef, useState } from 'react';
import { api, errorText, type RunForm } from './api';
import type { AnswerResponse, Health, DemoInfo, RunListItem, ClaimAnchor, ClaimRef, ProofRef, Settings, SetupStatus } from './types';
import { useRun } from './hooks/useRun';
import { TopBar } from './components/TopBar';
import { RunRail, type FormState } from './components/RunRail';
import { Workspace } from './components/Workspace';
import { ProvenanceDrawer } from './components/ProvenanceDrawer';
import { SettingsPage } from './pages/Settings';
import { SetupWizard } from './components/SetupWizard';
import { I18nProvider, useI18n, type Lang } from './i18n';

const defaultForm: FormState = {
  question: '', domain: 'biomed', year_from: '2018', year_to: '2026',
  max_abstracts: '300', max_fulltexts: '40', token_budget: '500000',
};

type FinishNotice = { runId: string; question: string; status: string };

function AppContent({ onLangChange }: { onLangChange: (lang: Lang) => void }) {
  const { t } = useI18n();
  const [theme, setTheme] = useState<'paper' | 'void'>(
    document.documentElement.dataset.theme === 'void' ? 'void' : 'paper',
  );
  const [form, setForm] = useState<FormState>(defaultForm);
  const [history, setHistory] = useState<RunListItem[]>([]);
  const [demo, setDemo] = useState<DemoInfo | null>(null);
  const [health, setHealth] = useState<Health | null>(null);
  const [deepHealth, setDeepHealth] = useState<Health | null>(null);
  const [bootError, setBootError] = useState<string | null>(null);
  const [drawer, setDrawer] = useState<{ claim: ClaimRef | ClaimAnchor; proof: ProofRef | null } | null>(null);
  const [answer, setAnswer] = useState<AnswerResponse | null>(null);
  const [answerError, setAnswerError] = useState<string | null>(null);
  const [citationNotice, setCitationNotice] = useState<string | null>(null);
  const [finishQueue, setFinishQueue] = useState<FinishNotice[]>([]);
  // Only the focus/visibility read may mark a status as seen: a background
  // history fetch must not steal the toast of a run that finished off-screen.
  const seenStatusRef = useRef<Map<string, string>>(new Map());
  const refreshTimerRef = useRef<number | null>(null);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [setup, setSetup] = useState<SetupStatus | null>(null);
  const [settings, setSettings] = useState<Settings | null>(null);
  const { state, startRun, openRun, setEvidence, zoom, cancel, retry, stop } = useRun();

  useEffect(() => {
    let active = true;
    Promise.all([
      api.health().catch(() => null),
      api.runs().catch(() => ({ runs: [] })),
      api.demo().catch(() => null),
      api.healthDeep().catch(() => null),
    ]).then(([h, r, d, deep]) => {
      if (!active) return;
      setHealth(h);
      setHistory(r.runs);
      seenStatusRef.current = new Map(r.runs.map(item => [item.run_id, item.status]));
      setDemo(d);
      setDeepHealth(deep);
      if (d && document.activeElement?.id !== 'question') setForm(prev => ({ ...prev, question: d.question }));
      if (!h) setBootError(t('app.boot.error'));
    });
    return () => { active = false; };
  }, []);

  // A demo stand has no setup/settings endpoints; an old backend returns 404.
  // Both cases keep the previous UI untouched.
  useEffect(() => {
    if (!health || health.demo) return;
    let active = true;
    void Promise.all([
      api.setupStatus().catch(() => null),
      api.settings().catch(() => null),
    ]).then(([setupValue, settingsValue]) => {
      if (!active) return;
      setSetup(setupValue?.needs_setup ? setupValue : null);
      setSettings(settingsValue);
      if (settingsValue) onLangChange(settingsValue.lang);
    });
    return () => { active = false; };
  }, [health, onLangChange]);

  // A finished, cancelled or failed run is history: keep the rail in step
  // without asking the user to reload the page.
  useEffect(() => {
    if (state.phase !== 'completed' && state.phase !== 'cancelled' && state.phase !== 'failed') return;
    void api.runs().then(r => setHistory(r.runs)).catch(() => undefined);
  }, [state.phase]);

  // The answer is a separate read: a slow or failing answer endpoint never
  // blocks the proofs that are already on screen.
  useEffect(() => {
    const runId = state.runId;
    if (!runId || (state.phase !== 'completed' && state.phase !== 'cancelled')) {
      setAnswer(null);
      setAnswerError(null);
      return;
    }
    let active = true;
    setAnswer(null);
    setAnswerError(null);
    void api.answer(runId).then(value => {
      if (active) setAnswer(value);
    }).catch(error => {
      if (active) setAnswerError(errorText(error));
    });
    return () => { active = false; };
  }, [state.runId, state.phase]);

  // A tab that was away gets one history read on focus/visibility — no
  // polling, no websocket. Both events fire together, so the read is coalesced
  // into one call; each run that became final while away gets its own toast.
  useEffect(() => {
    function refresh() {
      void api.runs().then(reply => {
        const seen = seenStatusRef.current;
        const finished: FinishNotice[] = reply.runs
          .filter(item => {
            const was = seen.get(item.run_id);
            return (was === 'running' || was === 'queued')
              && (item.status === 'completed' || item.status === 'cancelled')
              && item.run_id !== state.runId;
          })
          .map(item => ({ runId: item.run_id, question: item.question, status: item.status }));
        seenStatusRef.current = new Map(reply.runs.map(item => [item.run_id, item.status]));
        setHistory(reply.runs);
        if (finished.length) setFinishQueue(prev => [...prev, ...finished]);
      }).catch(() => undefined);
    }
    function schedule() {
      if (refreshTimerRef.current !== null) return;
      refreshTimerRef.current = window.setTimeout(() => {
        refreshTimerRef.current = null;
        refresh();
      }, 1000);
    }
    function onVisibility() { if (document.visibilityState === 'visible') schedule(); }
    window.addEventListener('focus', schedule);
    document.addEventListener('visibilitychange', onVisibility);
    return () => {
      window.removeEventListener('focus', schedule);
      document.removeEventListener('visibilitychange', onVisibility);
      if (refreshTimerRef.current !== null) {
        window.clearTimeout(refreshTimerRef.current);
        refreshTimerRef.current = null;
      }
    };
  }, [state.runId]);

  // Each notice owns its ten seconds; a second finish is never swallowed by
  // the toast already on screen.
  useEffect(() => {
    if (!finishQueue.length) return;
    const timers = finishQueue.map(notice => window.setTimeout(
      () => setFinishQueue(prev => prev.filter(item => item.runId !== notice.runId)), 10000));
    return () => timers.forEach(timer => window.clearTimeout(timer));
  }, [finishQueue]);

  const keyMissing = deepHealth !== null && !deepHealth.demo && deepHealth.checks?.model_key === 'missing';

  function dismissNotice(runId: string) { setFinishQueue(prev => prev.filter(item => item.runId !== runId)); }

  function toggleTheme() {
    const next = theme === 'paper' ? 'void' : 'paper';
    document.documentElement.dataset.theme = next;
    try { localStorage.setItem('lise-app-theme', next); } catch { /* storage may be disabled */ }
    setTheme(next);
  }

  function submit(formValue: RunForm) {
    setDrawer(null);
    void startRun(formValue);
    void api.runs().then(r => setHistory(r.runs)).catch(() => undefined);
  }

  function selectRun(runId: string) {
    setDrawer(null);
    void openRun(runId);
  }

  /** One entry point for answer chips and search results: both open the same drawer. */
  function openClaimById(claimId: string) {
    for (const pair of state.data?.matrix.pairs ?? []) {
      if (pair.a.claim_id === claimId) { setDrawer({ claim: pair.a, proof: pair.proof }); return; }
      if (pair.b.claim_id === claimId) { setDrawer({ claim: pair.b, proof: pair.proof }); return; }
    }
    const citation = answer?.citations.find(item => item.claim_id === claimId);
    if (citation) {
      // Outside the matrix only the citation itself is verified. The drawer
      // gets exactly those fields — no invented token, tier or claim text.
      setDrawer({
        claim: {
          claim_id: citation.claim_id,
          locator: citation.locator,
          quote: citation.quote,
          quote_offsets: citation.quote_offsets,
          paper: { paper_id: citation.paper_id },
        },
        proof: null,
      });
      return;
    }
    setCitationNotice(t('app.citation.notice'));
  }

  function reloadData() {
    void api.runs().then(r => setHistory(r.runs)).catch(() => undefined);
    void api.healthDeep().then(setDeepHealth).catch(() => undefined);
    void api.settings().then(setSettings).catch(() => undefined);
  }

  return (
    <>
      <a className="skip-link" href="#workspace">{t('skip.link')}</a>
      <TopBar theme={theme} onToggleTheme={toggleTheme} phase={state.phase} health={health} onClear={stop}
        onOpenSettings={() => setSettingsOpen(true)} settingsOpen={settingsOpen}
        showSettings={!!health && !health.demo} onOpenClaim={openClaimById} />
      {bootError && <div className="boot-warning" role="status">{bootError}</div>}
      {keyMissing && (
        <div className="boot-warning" role="alert" data-testid="key-warning">
          {t('app.key.warning')}
        </div>
      )}
      {state.phase === 'reconnecting' && <div className="stream-warning" role="status">{t('app.reconnect')}</div>}
      {state.phase === 'offline' && <div className="stream-warning" role="alert">{t('app.offline', { action: t('rail.retry') })}</div>}
      {citationNotice && (
        <div className="stream-warning" role="status" data-testid="citation-notice">
          {citationNotice}
          <button type="button" className="notice-close" onClick={() => setCitationNotice(null)} aria-label={t('app.notice.hide.hint')}>×</button>
        </div>
      )}
      {finishQueue.length > 0 && (
        <div className="finish-toasts">
          {finishQueue.map(notice => (
            <div className="finish-toast" role="status" data-testid="background-finish-toast" key={notice.runId}>
              <span className="finish-mark" aria-hidden="true">✓</span>
              <span className="finish-copy">
                <b>{t('app.finish.title', { status: t(notice.status === 'cancelled' ? 'app.finish.cancelled' : 'app.finish.completed') })}</b>
                <span>{notice.question}</span>
              </span>
              <button type="button" className="filter" onClick={() => {
                dismissNotice(notice.runId);
                selectRun(notice.runId);
              }}>{t('app.finish.open')}</button>
              <button type="button" className="notice-close" aria-label={t('app.notice.hide.toast')} onClick={() => dismissNotice(notice.runId)}>×</button>
            </div>
          ))}
        </div>
      )}
      {settingsOpen ? (
        <SettingsPage initial={settings} onClose={() => setSettingsOpen(false)} onLangChange={onLangChange} />
      ) : (
      <div className="shell">
        <RunRail
          phase={state.phase}
          runId={state.runId}
          events={state.events}
          summary={state.summary}
          error={state.error}
          form={form}
          onFormChange={setForm}
          onSubmit={submit}
          history={history}
          onOpenRun={selectRun}
          onRetry={retry}
          onCancel={() => { void cancel(); }}
          usage={state.usage}
          demo={demo}
        />
        <Workspace
          data={state.data}
          phase={state.phase}
          error={state.error}
          evidence={state.evidence}
          partial={state.partial}
          runId={state.runId}
          zoomState={state.zoom}
          zoomError={state.zoomError}
          warnings={state.data?.summary.warnings ?? []}
          answer={answer}
          answerError={answerError}
          onEvidence={setEvidence}
          onZoom={focusQuery => { void zoom(focusQuery); }}
          onOpenClaim={(claim, proof) => setDrawer({ claim, proof })}
          onCitation={openClaimById}
        />
      </div>
      )}
      {setup && (
        <SetupWizard
          status={setup}
          settings={settings}
          onClose={() => setSetup(null)}
          onFinished={() => { setSetup(null); setSettingsOpen(false); reloadData(); }}
        />
      )}
      {drawer && (
        <ProvenanceDrawer
          claim={drawer.claim}
          proof={drawer.proof}
          contexts={state.data?.contexts ?? { contexts: [] }}
          runId={state.runId}
          onClose={() => setDrawer(null)}
        />
      )}
    </>
  );
}

export default function App() {
  const [lang, setLang] = useState<Lang>('ru');
  const onLangChange = useCallback((next: Lang) => setLang(next), []);
  return <I18nProvider lang={lang}><AppContent onLangChange={onLangChange} /></I18nProvider>;
}
