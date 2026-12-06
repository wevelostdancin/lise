import type { Health } from '../types';
import type { Phase } from '../hooks/useRun';

const phaseText: Record<Phase, string> = {
  idle: 'запуска нет',
  connecting: 'подключение',
  live: 'в эфире',
  reconnecting: 'переподключение…',
  offline: 'не в сети · устаревшие данные',
  failed: 'запуск прерван',
  completed: 'завершён',
};

export function TopBar({ theme, onToggleTheme, phase, status, health, onClear }: {
  theme: 'paper' | 'void';
  onToggleTheme: () => void;
  phase: Phase;
  status: string;
  health: Health | null;
  onClear: () => void;
}) {
  const label = phaseText[phase];
  return (
    <header className="topbar" role="banner">
      <a className="wordmark" href="/" aria-label="lise — главная">lise</a>
      <span className="topbar-rule" aria-hidden="true" />
      <span className="topbar-context">исследовательское рабочее место</span>
      <div className="topbar-spacer" />
      <span className="run-state" role="status" aria-label="состояние запуска" data-testid="run-state" data-phase={phase}>
        <span className="state-dot" aria-hidden="true" />
        {label}
        <span className="state-detail">{status !== 'idle' && phase !== 'completed' ? '· ' + status : ''}</span>
      </span>
      {phase === 'completed' && (
        <button className="clear-inline" type="button" onClick={onClear}>Очистить запуск</button>
      )}
      <span className="topbar-version" aria-label={'Версия API ' + (health?.version ?? 'неизвестна')}>
        {health ? 'v' + health.version : 'подключение'}
      </span>
      <button
        className="theme-toggle"
        type="button"
        data-testid="theme-toggle"
        aria-pressed={theme === 'void'}
        aria-label={'Тема: ' + (theme === 'paper' ? 'Бумага' : 'Void')}
        onClick={onToggleTheme}
      >
        <span className="theme-icon" aria-hidden="true">{theme === 'paper' ? '◐' : '◑'}</span>
        {'Тема: ' + (theme === 'paper' ? 'Бумага' : 'Void')}
      </button>
    </header>
  );
}
