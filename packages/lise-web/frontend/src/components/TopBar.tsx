import type { Health } from '../types';
import type { Phase } from '../hooks/useRun';
import { CorpusSearch } from './CorpusSearch';
import { useI18n, type Key } from '../i18n';

const phaseKeys: Record<Phase, Key> = {
  idle: 'phase.idle',
  connecting: 'phase.connecting',
  live: 'phase.live',
  reconnecting: 'phase.reconnecting',
  offline: 'phase.offline',
  failed: 'phase.failed',
  completed: 'phase.completed',
  cancelled: 'phase.cancelled',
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
  const { t } = useI18n();
  return (
    <header className="topbar" role="banner">
      <a className="wordmark" href="/" aria-label={t('topbar.home')}>lise</a>
      <span className="topbar-rule" aria-hidden="true" />
      <span className="topbar-context">{t('topbar.context')}</span>
      {health?.demo && <span className="demo-badge" data-testid="demo-badge">{t('topbar.demo')}</span>}
      <CorpusSearch onOpenClaim={onOpenClaim} />
      <div className="topbar-spacer" />
      <span className="run-state" role="status" aria-label={t('topbar.run.state')} data-testid="run-state" data-phase={phase}>
        <span className="state-dot" aria-hidden="true" />
        {t(phaseKeys[phase])}
      </span>
      {(phase === 'completed' || phase === 'cancelled') && (
        <button className="clear-inline" type="button" onClick={onClear}>{t('topbar.clear')}</button>
      )}
      <span className="topbar-version" aria-label={t('topbar.version', { version: health?.version ?? t('topbar.version.unknown') })}>
        {health ? 'v' + health.version : t('phase.connecting')}
      </span>
      <button
        className="theme-toggle"
        type="button"
        data-testid="theme-toggle"
        aria-pressed={theme === 'void'}
        aria-label={t('topbar.theme', { theme: t(theme === 'paper' ? 'topbar.theme.paper' : 'topbar.theme.void') })}
        onClick={onToggleTheme}
      >
        <span className="theme-icon" aria-hidden="true">{theme === 'paper' ? '◐' : '◑'}</span>
        {t('topbar.theme', { theme: t(theme === 'paper' ? 'topbar.theme.paper' : 'topbar.theme.void') })}
      </button>
      {showSettings && (
        <button
          className="gear-toggle"
          type="button"
          data-testid="settings-toggle"
          aria-label={t('topbar.settings')}
          aria-pressed={settingsOpen}
          onClick={onOpenSettings}
        >
          <span className="gear-icon" aria-hidden="true">⚙</span>
          <span className="sr-only">{t('topbar.settings')}</span>
        </button>
      )}
    </header>
  );
}
