import { useRef, useState, type KeyboardEvent } from 'react';
import type { Phase } from '../hooks/useRun';
import type { ClaimRef, ProofRef, RunData } from '../types';
import { EmptyState, ErrorState, Skeleton } from './Common';
import { MatrixTab } from '../tabs/MatrixTab';
import { BioTab } from '../tabs/BioTab';
import { FalsifierTab } from '../tabs/FalsifierTab';
import { PrismaTab } from '../tabs/PrismaTab';

const tabs = [
  { key: 'matrix', label: 'Дельта-матрица' },
  { key: 'bio', label: 'Pre-Wet-Lab & BioDB' },
  { key: 'falsifier', label: 'Фальсификатор' },
  { key: 'prisma', label: 'PRISMA & Экспорт' },
] as const;

type TabKey = typeof tabs[number]['key'];

export function Workspace({ data, phase, error, evidence, onEvidence, onOpenClaim }: {
  data: RunData | null;
  phase: Phase;
  error: string | null;
  evidence: 'all' | 'full_text';
  onEvidence: (value: 'all' | 'full_text') => void;
  onOpenClaim: (claim: ClaimRef, proof: ProofRef | null) => void;
}) {
  const [active, setActive] = useState<TabKey>('matrix');
  const tabRefs = useRef<Array<HTMLButtonElement | null>>([]);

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
    <main className="workspace" id="workspace" role="region" aria-label="Evidence workspace">
      <div className="workspace-head">
        <div className="workspace-title">
          <p className="workspace-eyebrow">workspace</p>
          <h1>{data?.summary.question ?? 'One question, one evidence workspace'}</h1>
        </div>
        <div className="workspace-status">
          <span className={'phase-tag ' + phase}>{phase === 'offline' ? 'offline · stale data' : phase}</span>
          {data?.summary.manifest_sha256 && <code title={data.summary.manifest_sha256}>manifest {data.summary.manifest_sha256.slice(0, 8)}…</code>}
        </div>
      </div>

      <div className="tabs" role="tablist" aria-label="Evidence views">
        {tabs.map((tab, index) => (
          <button
            key={tab.key}
            id={'tab-' + tab.key}
            type="button"
            role="tab"
            aria-selected={active === tab.key}
            aria-controls={'panel-' + tab.key}
            tabIndex={active === tab.key ? 0 : -1}
            data-testid={'tab-' + tab.key}
            ref={el => { tabRefs.current[index] = el; }}
            onClick={() => setActive(tab.key)}
            onKeyDown={event => onTabKey(event, index)}
          >
            {tab.label}
          </button>
        ))}
      </div>

      {active === 'matrix' && data && (
        <div className="filter-bar" role="group" aria-label="Evidence level filter">
          <span className="filter-label">Evidence level</span>
          <button type="button" aria-pressed={evidence === 'all'} className={evidence === 'all' ? 'filter on' : 'filter'} onClick={() => onEvidence('all')}>All evidence</button>
          <button type="button" aria-pressed={evidence === 'full_text'} className={evidence === 'full_text' ? 'filter on' : 'filter'} onClick={() => onEvidence('full_text')}>Full text only</button>
          <span className="filter-hint">filtered on the server</span>
        </div>
      )}

      <div
        className="tab-panel"
        id={'panel-' + active}
        role="tabpanel"
        aria-labelledby={'tab-' + active}
        tabIndex={0}
      >
        {!data && phase !== 'failed' && (phase === 'idle' ? (
          <EmptyState title="No run loaded yet">
            Ask a question in the left rail. The swarm will stream its waves here, then the evidence tabs fill in.
          </EmptyState>
        ) : (
          <div role="status" aria-label="Loading workspace"><Skeleton rows={6} label="run evidence" /></div>
        ))}
        {!data && phase === 'failed' && (
          <ErrorState
            message={error ?? 'The run failed before the abstract wave. Start a new run.'}
            action={<p className="next-action">Use the question form on the left to start again.</p>}
          />
        )}
        {data && active === 'matrix' && <MatrixTab data={data.matrix} onOpen={onOpenClaim} />}
        {data && active === 'bio' && <BioTab bio={data.bio} contexts={data.contexts} />}
        {data && active === 'falsifier' && <FalsifierTab data={data.falsification} />}
        {data && active === 'prisma' && <PrismaTab data={data.prisma} topicId={data.summary.topic_id} />}
      </div>
    </main>
  );
}
