import { useRef, useState, type KeyboardEvent } from 'react';
import type { Phase, ZoomState } from '../hooks/useRun';
import type { AnswerResponse, ClaimRef, ProofRef, RunData, RunWarning } from '../types';
import { EmptyState, ErrorState, Skeleton } from './Common';
import { AnswerTab } from '../tabs/AnswerTab';
import { MatrixTab } from '../tabs/MatrixTab';
import { BioTab } from '../tabs/BioTab';
import { FalsifierTab } from '../tabs/FalsifierTab';
import { PrismaTab } from '../tabs/PrismaTab';
import { useI18n, type Key } from '../i18n';

const tabs = [
  { key: 'answer', labelKey: 'workspace.tab.answer' },
  { key: 'matrix', labelKey: 'workspace.tab.matrix' },
  { key: 'bio', labelKey: 'workspace.tab.bio' },
  { key: 'falsifier', labelKey: 'workspace.tab.falsifier' },
  { key: 'prisma', labelKey: 'workspace.tab.prisma' },
] as const;

type TabKey = typeof tabs[number]['key'];

const phaseKeys: Record<Phase, Key> = {
  idle: 'phase.idle',
  connecting: 'phase.connecting',
  live: 'phase.live',
  reconnecting: 'phase.reconnecting',
  offline: 'phase.offline.stale',
  failed: 'phase.failed',
  completed: 'phase.completed',
  cancelled: 'phase.cancelled',
};

const warningKeys: Record<string, Key> = {
  no_fulltext: 'workspace.warning.no_fulltext',
};

export function Workspace({ data, phase, error, evidence, partial, runId, zoomState, zoomError, warnings, answer, answerError, onEvidence, onZoom, onOpenClaim, onCitation }: {
  data: RunData | null;
  phase: Phase;
  error: string | null;
  evidence: 'all' | 'full_text';
  partial: boolean;
  runId: string | null;
  zoomState: ZoomState;
  zoomError: string | null;
  warnings: RunWarning[];
  answer: AnswerResponse | null;
  answerError: string | null;
  onEvidence: (value: 'all' | 'full_text') => void;
  onZoom: (focusQuery: string) => void;
  onOpenClaim: (claim: ClaimRef, proof: ProofRef | null) => void;
  onCitation: (claimId: string) => void;
}) {
  const { t } = useI18n();
  const zoomBusy = zoomState === 'running';
  // The answer is the first thing a finished run offers; the matrix stays one
  // click away and keeps its keyboard tabs in the same order as the UI.
  const [active, setActive] = useState<TabKey>('answer');
  const [focus, setFocus] = useState('');
  const tabRefs = useRef<Array<HTMLButtonElement | null>>([]);

  function submitZoom() {
    const query = focus.trim();
    if (!query || zoomBusy) return;
    onZoom(query);
  }

  function onTabKey(event: KeyboardEvent<HTMLButtonElement>, index: number) {
    const keys = ['ArrowRight', 'ArrowLeft', 'Home', 'End'];
    if (!keys.includes(event.key)) return;
    event.preventDefault();
    const next = event.key === 'Home' ? 0
      : event.key === 'End' ? tabs.length - 1
        : (index + (event.key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length;
    setActive(tabs[next].key);
    tabRefs.current[next]?.focus();
  }

  return (
    <main className="workspace" id="workspace" role="region" aria-label={t('workspace.aria')}>
      <div className="workspace-head">
        <div className="workspace-title">
          <p className="workspace-eyebrow">{t('workspace.eyebrow')}</p>
          <h1>{data?.summary.question ?? t('workspace.title.empty')}</h1>
        </div>
        <div className="workspace-status">
          <span className={'phase-tag ' + phase}>{t(phaseKeys[phase] ?? 'phase.idle')}</span>
          {data?.summary.manifest_sha256 && <code title={data.summary.manifest_sha256}>{t('workspace.manifest', { sha: data.summary.manifest_sha256.slice(0, 8) })}</code>}
        </div>
      </div>

      {partial && phase === 'live' && data && (
        <div className="partial-banner" role="status" data-testid="wave1-partial">
          <b>{t('workspace.partial.title')}</b>
          <span>{t('workspace.partial.body')}</span>
        </div>
      )}

      {warnings.map(warning => (
        <div className="partial-banner" role="status" data-testid="run-warning" key={warning.code}>
          {warningKeys[warning.code] ? t(warningKeys[warning.code]) : warning.message}
        </div>
      ))}

      <div className="tabs" role="tablist" aria-label={t('workspace.tabs.aria')}>
        {tabs.map((tab, index) => (
          <button
            key={tab.key}
            id={'tab-' + tab.key}
            type="button"
            role="tab"
            data-testid={'tab-' + tab.key}
            aria-selected={active === tab.key}
            aria-controls={'panel-' + tab.key}
            tabIndex={active === tab.key ? 0 : -1}
            ref={el => { tabRefs.current[index] = el; }}
            onClick={() => setActive(tab.key)}
            onKeyDown={event => onTabKey(event, index)}
          >
            {t(tab.labelKey)}
          </button>
        ))}
      </div>

      {active === 'matrix' && data && (
        <div className="filter-bar" role="group" aria-label={t('workspace.filter.aria')}>
          <span className="filter-label">{t('workspace.filter.label')}</span>
          <button type="button" data-testid="filter-all" aria-pressed={evidence === 'all'} className={evidence === 'all' ? 'filter on' : 'filter'} onClick={() => onEvidence('all')}>{t('workspace.filter.all')}</button>
          <button type="button" data-testid="filter-full" aria-pressed={evidence === 'full_text'} className={evidence === 'full_text' ? 'filter on' : 'filter'} onClick={() => onEvidence('full_text')}>{t('workspace.filter.deep')}</button>
          <span className="filter-hint">{t('workspace.filter.hint')}</span>
        </div>
      )}

      {active === 'matrix' && data && phase === 'completed' && (
        <div className="zoom-bar" role="group" aria-label={t('workspace.zoom.aria')}>
          <label className="filter-label" htmlFor="zoom-focus">{t('workspace.zoom.label')}</label>
          <input
            id="zoom-focus"
            data-testid="zoom-input"
            value={focus}
            maxLength={500}
            placeholder={t('workspace.zoom.placeholder')}
            onChange={event => setFocus(event.target.value)}
            onKeyDown={event => { if (event.key === 'Enter') { event.preventDefault(); submitZoom(); } }}
          />
          <button
            type="button"
            className="filter"
            data-testid="zoom-submit"
            disabled={zoomBusy || !focus.trim()}
            onClick={submitZoom}
          >
            {zoomBusy ? t('workspace.zoom.busy') : t('workspace.zoom.submit')}
          </button>
          <span className="filter-hint">{t('workspace.zoom.hint')}</span>
        </div>
      )}

      {active === 'matrix' && zoomError && (
        <p className="field-error" role="alert" data-testid="zoom-error">{zoomError}</p>
      )}

      <div className="tab-panel" id={'panel-' + active} role="tabpanel" aria-labelledby={'tab-' + active} tabIndex={0}>
        {!data && phase !== 'failed' && (phase === 'idle' ? (
          <EmptyState testId="empty-workspace" title={t('workspace.empty.title')}>
            {t('workspace.empty.body')}
          </EmptyState>
        ) : (
          <div role="status" aria-label={t('workspace.loading')}><Skeleton rows={6} label={t('workspace.skeleton.label')} /></div>
        ))}
        {!data && phase === 'failed' && (
          <ErrorState
            message={error ?? t('workspace.failed')}
            action={<p className="next-action">{t('workspace.next')}</p>}
          />
        )}
        {data && active === 'answer' && (
          <AnswerTab
            answer={answer}
            error={answerError ?? (phase === 'failed' ? error : null)}
            phase={phase}
            runId={runId}
            onCitation={onCitation}
          />
        )}
        {data && active === 'matrix' && <MatrixTab data={data.matrix} onOpen={onOpenClaim} />}
        {data && active === 'bio' && <BioTab bio={data.bio} contexts={data.contexts} />}
        {data && active === 'falsifier' && <FalsifierTab data={data.falsification} />}
        {data && active === 'prisma' && <PrismaTab data={data.prisma} runId={runId} />}
      </div>
    </main>
  );
}
