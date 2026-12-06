import { useRef, useState, type KeyboardEvent } from 'react';
import type { Phase, ZoomState } from '../hooks/useRun';
import type { AnswerResponse, ClaimRef, ProofRef, RunData, RunWarning } from '../types';
import { EmptyState, ErrorState, Skeleton } from './Common';
import { AnswerTab } from '../tabs/AnswerTab';
import { MatrixTab } from '../tabs/MatrixTab';
import { BioTab } from '../tabs/BioTab';
import { FalsifierTab } from '../tabs/FalsifierTab';
import { PrismaTab } from '../tabs/PrismaTab';

const tabs = [
  { key: 'answer', label: 'Ответ' },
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
  cancelled: 'остановлен',
};

const warningText: Record<string, string> = {
  no_fulltext: 'Полные тексты не читались: матрица построена только по абстрактам.',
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

      {partial && phase === 'live' && data && (
        <div className="partial-banner" role="status" data-testid="wave1-partial">
          <b>Карта по абстрактам уже готова.</b>
          <span> Волна 2 читает полные тексты — матрица обновится сама, как только чтение закончится.</span>
        </div>
      )}

      {warnings.map(warning => (
        <div className="partial-banner" role="status" data-testid="run-warning" key={warning.code}>
          {warningText[warning.code] ?? warning.message}
        </div>
      ))}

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
          <button type="button" data-testid="filter-full" aria-pressed={evidence === 'full_text'} className={evidence === 'full_text' ? 'filter on' : 'filter'} onClick={() => onEvidence('full_text')}>Только глубокие</button>
          <span className="filter-hint">полный текст · таблица · сапплемент; фильтрация на сервере</span>
        </div>
      )}

      {active === 'matrix' && data && phase === 'completed' && (
        <div className="zoom-bar" role="group" aria-label="Быстрое уточнение по пулу рана">
          <label className="filter-label" htmlFor="zoom-focus">Уточнить по таблицам и секциям</label>
          <input
            id="zoom-focus"
            data-testid="zoom-input"
            value={focus}
            maxLength={500}
            placeholder="например: доза 0.42 мг/кг"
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
            {zoomBusy ? 'Читаю блоки…' : 'Добрать факты'}
          </button>
          <span className="filter-hint">только непрочитанные блоки этого рана</span>
        </div>
      )}

      {active === 'matrix' && zoomError && (
        <p className="field-error" role="alert" data-testid="zoom-error">{zoomError}</p>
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
