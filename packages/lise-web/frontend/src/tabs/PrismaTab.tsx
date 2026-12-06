import { useState } from 'react';
import type { PrismaResponse } from '../types';
import { num } from '../components/Common';

type DecisionFilter = 'all' | 'excluded' | 'included';

export function PrismaTab({ data, topicId }: { data: PrismaResponse; topicId: string | null }) {
  const [decision, setDecision] = useState<DecisionFilter>('all');
  const stages: Array<[string, string]> = [
    ['identified', 'найдено'],
    ['excluded', 'отсеяно'],
    ['screened', 'отобрано'],
    ['eligible', 'подходящих'],
    ['included', 'включено'],
  ];
  const max = Math.max(1, ...stages.map(([key]) => Number(data.summary[key]) || 0));
  const stageTitles: Record<string, string> = {
    pool: 'пул',
    included: 'включено',
    excluded: 'исключено',
    screened: 'отобрано',
    excluded_retracted: 'отозвана',
    excluded_year: 'вне временного окна',
    excluded_covered: 'уже в памяти',
    excluded_cap: 'лимит запуска',
    excluded_no_artifact: 'нет артефакта',
    excluded_no_identifier: 'нет идентификатора',
    excluded_no_year: 'нет года публикации',
    excluded_license: 'лицензия не разрешает',
    abstract_triage: 'отбор по абстракту',
    deep_read: 'полное чтение',
    section_zoom: 'zoom по секции',
  };
  const decisionLabel = (row: PrismaResponse['rows'][number]): string => {
    const decision = decisionOf(row);
    if (decision === 'included') return 'включено';
    if (decision === 'excluded') return 'исключено';
    return 'отобрано';
  };
  const stageDetail = (row: PrismaResponse['rows'][number]): string =>
    stageTitles[row.stage] ?? row.stage;
  const reasonLabels: Record<string, string> = {
    'abstract map': 'отбор по абстракту',
    'canonical full text': 'полный текст статьи',
    'run cap': 'лимит запуска',
    'abstract cap or token budget': 'лимит абстрактов или бюджет токенов',
    'full-text cap or token budget': 'лимит полных текстов или бюджет токенов',
    'no artifact': 'нет артефакта',
    'no publication year': 'нет года публикации',
    'no identifier': 'нет идентификатора',
    retracted: 'статья отозвана',
  };
  const reasonText = (row: PrismaResponse['rows'][number]): string => {
    if (reasonLabels[row.reason]) return reasonLabels[row.reason];
    if (row.reason.startsWith('block ')) return 'секция ' + row.reason.slice(6);
    return row.reason;
  };
  const decisionOf = (row: PrismaResponse['rows'][number]): 'included' | 'excluded' | 'screened' => {
    if (row.decision === 'included' || row.decision === 'excluded' || row.decision === 'screened') {
      return row.decision;
    }
    if (row.stage === 'included' || row.stage === 'abstract_triage' || row.stage === 'deep_read' || row.stage === 'section_zoom') return 'included';
    if (row.stage.startsWith('excluded')) return 'excluded';
    return 'screened';
  };
  const visible = data.rows.filter(row => decision === 'all' || decisionOf(row) === decision);
  const hasScore = data.rows.some(row => typeof row.score === 'number' && Number.isFinite(row.score));
  return (
    <div className="tab-content prisma-tab">
      <div className="prisma-top">
        <div className="prisma-funnel" aria-label="Воронка включения">
          <h3 className="block-heading">Воронка включения</h3>
          {stages.map(([key, label]) => (
            <div className="funnel-row" key={key} title={key === 'excluded' ? 'исключено до отбора: ретракции и выход за год' : undefined}>
              <span className="funnel-label">{label}</span>
              <span className="funnel-track"><span style={{ width: String(((Number(data.summary[key]) || 0) / max) * 100) + '%' }} /></span>
              <b>{num(data.summary[key])}</b>
            </div>
          ))}
          <p className="source-note">
            Отсеяно {num(data.summary.excluded)} (ретракции и год) · включены{' '}
            {num(data.summary.included)} из {num(data.summary.eligible)} подходящих.
          </p>
        </div>
        <div className="export-block">
          <h3 className="block-heading">Экспорт корпуса</h3>
          <p className="source-note">Сохраните библиографию и полный пакет доказательств.</p>
          <div className="export-bar">
            {topicId ? (
              <>
                <a className="export-link" data-testid="export-bibtex" href={'/api/topics/' + encodeURIComponent(topicId) + '/bibtex'} download>BibTeX</a>
                <a className="export-link" data-testid="export-pack" href={'/api/topics/' + encodeURIComponent(topicId) + '/pack'} download>пакет lise (.tar.gz)</a>
              </>
            ) : <span className="rail-quiet">Экспорт появится после назначения темы.</span>}
          </div>
        </div>
      </div>
      <div className="prisma-head">
        <h3 className="block-heading">Журнал включения и исключения</h3>
        <div className="decision-filter" role="group" aria-label="Фильтр решений PRISMA">
          {([['all', 'Все'], ['excluded', 'Отсеянные'], ['included', 'Включённые']] as const).map(([key, label]) => (
            <button
              key={key}
              type="button"
              className={decision === key ? 'filter on' : 'filter'}
              aria-pressed={decision === key}
              data-testid={'prisma-filter-' + key}
              onClick={() => setDecision(key)}
            >
              {label}
            </button>
          ))}
          <span className="filter-hint">{visible.length} из {data.rows.length}</span>
        </div>
      </div>
      <p className="scroll-hint">Прокрутите таблицу вниз, чтобы увидеть все записи →</p>
      <div className="table-wrap" tabIndex={0} role="region" aria-label="Журнал включения и исключения">
        <table className="prisma-table">
          <thead>
            <tr>
              <th scope="col">Статья</th><th scope="col">Год</th><th scope="col">Этап</th><th scope="col">Причина</th>
              {hasScore && <th scope="col">Оценка поиска</th>}
            </tr>
          </thead>
          <tbody>
            {visible.map(row => (
              <tr key={row.paper_id + row.stage}>
                <td><span className="paper-title">{row.title}</span><code>{row.paper_id}</code></td>
                <td>{row.year ?? '—'}</td>
                <td>
                  <span className={'stage-tag ' + decisionOf(row)}>{decisionLabel(row)}</span>
                  <code className="stage-raw" title={row.stage}>{stageDetail(row)}</code>
                </td>
                <td>{reasonText(row)}</td>
                {hasScore && (
                  <td className="num">{typeof row.score === 'number' ? row.score.toFixed(2) : '—'}</td>
                )}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
