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
  const { state, startRun, openRun, setEvidence, retry, stop } = useRun();

  useEffect(() => {
    let active = true;
    Promise.all([api.health().catch(() => null), api.runs().catch(() => ({ runs: [] })), api.demo().catch(() => null)])
      .then(([h, r, d]) => {
        if (!active) return;
        setHealth(h);
        setHistory(r.runs);
        setDemo(d);
        if (d && document.activeElement?.id !== 'question') setForm(prev => ({ ...prev, question: d.question }));
        if (!h) setBootError('The API is not reachable. Check the demo stand or start the dev server with VITE_USE_MOCKS=1.');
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
      <a className="skip-link" href="#workspace">Skip to evidence workspace</a>
      <TopBar theme={theme} onToggleTheme={toggleTheme} phase={state.phase} status={state.status} health={health} />
      {bootError && <div className="boot-warning" role="status">{bootError}</div>}
      {state.phase === 'reconnecting' && <div className="stream-warning" role="status">Reconnecting to the run stream — showing last known telemetry.</div>}
      {state.phase === 'offline' && <div className="stream-warning" role="alert">Stream offline. Press “Retry stream” in the left rail.</div>}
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
          onEvidence={setEvidence}
          onOpenClaim={(claim, proof) => setDrawer({ claim, proof })}
        />
      </div>
      {state.runId && state.phase === 'completed' && (
        <button className="clear-run" type="button" onClick={stop}>Clear this run</button>
      )}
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
