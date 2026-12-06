import type { Health } from '../types';
import type { Phase } from '../hooks/useRun';

const phaseText: Record<Phase, string> = {
  idle: 'no active run',
  connecting: 'connecting',
  live: 'running · live',
  reconnecting: 'reconnecting…',
  offline: 'offline · stale data',
  failed: 'run failed',
  completed: 'completed',
};

export function TopBar({ theme, onToggleTheme, phase, status, health }: {
  theme: 'paper' | 'void';
  onToggleTheme: () => void;
  phase: Phase;
  status: string;
  health: Health | null;
}) {
  const label = phase === 'completed' ? 'completed' : phaseText[phase];
  return (
    <header className="topbar" role="banner">
      <a className="wordmark" href="/" aria-label="lise workbench home">lise</a>
      <span className="topbar-rule" aria-hidden="true" />
      <span className="topbar-context">research workbench</span>
      <div className="topbar-spacer" />
      <span className="run-state" role="status" aria-label="run state" data-phase={phase}>
        <span className="state-dot" aria-hidden="true" />
        {label}
        <span className="state-detail">{status !== 'idle' && phase !== 'completed' ? `· ${status}` : ''}</span>
      </span>
      <span className="topbar-version" aria-label={`API version ${health?.version ?? 'unknown'}`}>
        {health ? `v${health.version}` : 'connecting'}
      </span>
      <button
        className="theme-toggle"
        type="button"
        aria-label={theme === 'paper' ? 'Switch to void theme' : 'Switch to paper theme'}
        onClick={onToggleTheme}
      >
        {theme === 'paper' ? 'Void' : 'Paper'}
      </button>
    </header>
  );
}
