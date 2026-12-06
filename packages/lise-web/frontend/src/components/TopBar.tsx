import type { Health } from '../types';
import type { Phase } from '../hooks/useRun';
import { CorpusSearch } from './CorpusSearch';

const phaseText: Record<Phase, string> = {
  idle: 'запуска нет',
  connecting: 'подключение',
  live: 'выполняется',
  reconnecting: 'переподключение',
  offline: 'не в сети',
  failed: 'ошибка',
  completed: 'завершён',
  cancelled: 'остановлен',
};

export function TopBar({ theme, onToggleTheme, phase, health, onClear, onOpenSettings, settingsOpen, showSettings, onOpenClaim }: {
  theme: 'paper' | 'void';
  onToggleTheme: () => void;
  phase: Phase;
  health: Health | null;
  onClear: () => void;
  onOpenSettings: () => void;
  settingsOpen: boolean;
  showSettings: boolean;
  onOpenClaim: (claimId: string) => void;
}) {
  return (
    <header className="topbar" role="banner">
      <a className="wordmark" href="/" aria-label="lise — главная">lise</a>
      <span className="topbar-rule" aria-hidden="true" />
      <span className="topbar-context">исследовательское рабочее место</span>
      {health?.demo && <span className="demo-badge" data-testid="demo-badge">демонстрационный корпус</span>}
      <CorpusSearch onOpenClaim={onOpenClaim} />
      <div className="topbar-spacer" />
      <span className="run-state" role="status" aria-label="состояние запуска" data-testid="run-state" data-phase={phase}>
        <span className="state-dot" aria-hidden="true" />
        {phaseText[phase]}
      </span>
      {(phase === 'completed' || phase === 'cancelled') && (
        <button className="clear-inline" type="button" onClick={onClear}>Очистить результаты</button>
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
      {showSettings && (
        <button
          className="gear-toggle"
          type="button"
          data-testid="settings-toggle"
          aria-label="Настройки"
          aria-pressed={settingsOpen}
          onClick={onOpenSettings}
        >
          <span className="gear-icon" aria-hidden="true">⚙</span>
          <span className="sr-only">Настройки</span>
        </button>
      )}
    </header>
  );
}
