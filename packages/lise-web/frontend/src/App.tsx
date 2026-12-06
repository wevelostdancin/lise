import { useEffect, useState } from 'react';
import { api, type RunForm } from './api';
import type { Health, DemoInfo, RunListItem, ClaimRef, ProofRef } from './types';
import { useRun } from './hooks/useRun';
import { TopBar } from './components/TopBar';
import { RunRail, type FormState } from './components/RunRail';
import { Workspace } from './components/Workspace';
import { ProvenanceDrawer } from './components/ProvenanceDrawer';

const defaultForm: FormState = {
  question: '', domain: 'biomed', year_from: '2018', year_to: '2026',
  max_abstracts: '300', max_fulltexts: '40', token_budget: '500000',
};

export default function App() {
  const [theme, setTheme] = useState<'paper' | 'void'>(
    document.documentElement.dataset.theme === 'void' ? 'void' : 'paper',
  );
  const [form, setForm] = useState<FormState>(defaultForm);
  const [history, setHistory] = useState<RunListItem[]>([]);
  const [demo, setDemo] = useState<DemoInfo | null>(null);
  const [health, setHealth] = useState<Health | null>(null);
  const [bootError, setBootError] = useState<string | null>(null);
  const [drawer, setDrawer] = useState<{ claim: ClaimRef; proof: ProofRef | null } | null>(null);
  const { state, startRun, openRun, setEvidence, zoom, retry, stop } = useRun();

  useEffect(() => {
    let active = true;
    Promise.all([api.health().catch(() => null), api.runs().catch(() => ({ runs: [] })), api.demo().catch(() => null)])
      .then(([h, r, d]) => {
        if (!active) return;
        setHealth(h);
        setHistory(r.runs);
        setDemo(d);
        if (d && document.activeElement?.id !== 'question') setForm(prev => ({ ...prev, question: d.question }));
        if (!h) setBootError('API недоступен. Проверьте демо-стенд или запустите dev-сервер с VITE_USE_MOCKS=1.');
      });
    return () => { active = false; };
  }, []);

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

  return (
    <>
      <a className="skip-link" href="#workspace">Перейти к доказательствам</a>
      <TopBar theme={theme} onToggleTheme={toggleTheme} phase={state.phase} status={state.status} health={health} onClear={stop} />
      {bootError && <div className="boot-warning" role="status">{bootError}</div>}
      {state.phase === 'reconnecting' && <div className="stream-warning" role="status">Переподключение к потоку запуска — показана последняя известная телеметрия.</div>}
      {state.phase === 'offline' && <div className="stream-warning" role="alert">Поток недоступен. Нажмите «Повторить подключение» в левой панели.</div>}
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
          demo={demo}
        />
        <Workspace
          data={state.data}
          phase={state.phase}
          error={state.error}
          evidence={state.evidence}
          partial={state.partial}
          zoomBusy={state.zoom === 'running'}
          onEvidence={setEvidence}
          onZoom={focusQuery => { void zoom(focusQuery); }}
          onOpenClaim={(claim, proof) => setDrawer({ claim, proof })}
        />
      </div>
      {drawer && (
        <ProvenanceDrawer
          claim={drawer.claim}
          proof={drawer.proof}
          contexts={state.data?.contexts ?? { contexts: [] }}
          onClose={() => setDrawer(null)}
        />
      )}
    </>
  );
}
