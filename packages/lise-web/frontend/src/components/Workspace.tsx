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

const phaseLabels: Record<Phase, string> = {
  idle: 'нет запуска',
  connecting: 'подключение',
  live: 'выполняется',
  reconnecting: 'переподключение',
  offline: 'не в сети · устаревшие данные',
  failed: 'ошибка',
  completed: 'завершён',
};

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
    <main className="workspace" id="workspace" role="region" aria-label="Рабочая область доказательств">
      <div className="workspace-head">
        <div className="workspace-title">
          <p className="workspace-eyebrow">рабочая область</p>
          <h1>{data?.summary.question ?? 'Один вопрос — одно рабочее место доказательств'}</h1>
        </div>
        <div className="workspace-status">
          <span className={'phase-tag ' + phase}>{phaseLabels[phase] ?? phase}</span>
          {data?.summary.manifest_sha256 && <code title={data.summary.manifest_sha256}>манифест {data.summary.manifest_sha256.slice(0, 8)}…</code>}
        </div>
      </div>

      <div className="tabs" role="tablist" aria-label="Представления доказательств">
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
            {tab.label}
          </button>
        ))}
      </div>

      {active === 'matrix' && data && (
        <div className="filter-bar" role="group" aria-label="Фильтр уровня доказательств">
          <span className="filter-label">Уровень доказательств</span>
          <button type="button" data-testid="filter-all" aria-pressed={evidence === 'all'} className={evidence === 'all' ? 'filter on' : 'filter'} onClick={() => onEvidence('all')}>Все уровни</button>
          <button type="button" data-testid="filter-full" aria-pressed={evidence === 'full_text'} className={evidence === 'full_text' ? 'filter on' : 'filter'} onClick={() => onEvidence('full_text')}>Только полный текст</button>
          <span className="filter-hint">фильтрация на сервере</span>
        </div>
      )}

      <div className="tab-panel" id={'panel-' + active} role="tabpanel" aria-labelledby={'tab-' + active} tabIndex={0}>
        {!data && phase !== 'failed' && (phase === 'idle' ? (
          <EmptyState testId="empty-workspace" title="Запуск ещё не выбран">
            Задайте вопрос в левой панели. Рой покажет свои волны, затем заполнятся вкладки доказательств.
          </EmptyState>
        ) : (
          <div role="status" aria-label="Загрузка рабочей области"><Skeleton rows={6} label="доказательства запуска" /></div>
        ))}
        {!data && phase === 'failed' && (
          <ErrorState
            message={error ?? 'Запуск прервался до волны абстрактов. Начните новый запуск.'}
            action={<p className="next-action">Используйте форму вопроса слева, чтобы начать снова.</p>}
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
