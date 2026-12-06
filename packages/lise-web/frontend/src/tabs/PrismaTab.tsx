import type { PrismaResponse } from '../types';
import { num } from '../components/Common';

export function PrismaTab({ data, topicId }: { data: PrismaResponse; topicId: string | null }) {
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
    abstract_triage: 'отбор по абстракту',
    deep_read: 'полное чтение',
    section_zoom: 'zoom по секции',
  };
  const decisionLabel = (row: PrismaResponse['rows'][number]): string => {
    if (row.decision === 'included' || row.stage === 'included') return 'включено';
    if (row.decision === 'excluded' || row.stage.startsWith('excluded')) return 'исключено';
    if (row.decision === 'screened') return 'отобрано';
    return row.stage;
  };
  const stageDetail = (row: PrismaResponse['rows'][number]): string =>
    stageTitles[row.stage] ?? row.stage;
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
            Отсеяно {num(data.summary.excluded)}: ретракции и выход за год. После отбора включены{' '}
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
      <h3 className="block-heading">Журнал включения и исключения</h3>
      <p className="scroll-hint">Прокрутите таблицу вниз, чтобы увидеть все записи →</p>
      <div className="table-wrap" tabIndex={0} role="region" aria-label="Журнал включения и исключения">
        <table className="prisma-table">
          <thead><tr><th scope="col">Статья</th><th scope="col">Год</th><th scope="col">Этап</th><th scope="col">Причина</th><th scope="col">Оценка</th></tr></thead>
          <tbody>
            {data.rows.map(row => (
              <tr key={row.paper_id + row.stage}>
                <td><span className="paper-title">{row.title}</span><code>{row.paper_id}</code></td>
                <td>{row.year ?? '—'}</td>
                <td>
                  <span className={'stage-tag ' + (row.decision ?? 'screened')}>{decisionLabel(row)}</span>
                  {stageDetail(row) !== decisionLabel(row) && <code className="stage-raw">{stageDetail(row)}</code>}
                </td>
                <td>{row.reason}</td>
                <td className="num">{row.score ? row.score.toFixed(2) : '—'}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
