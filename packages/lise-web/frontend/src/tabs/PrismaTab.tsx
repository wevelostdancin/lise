import type { PrismaResponse } from '../types';
import { num } from '../components/Common';

export function PrismaTab({ data, topicId }: { data: PrismaResponse; topicId: string | null }) {
  const stages = ['identified', 'screened', 'eligible', 'included', 'excluded'];
  const max = Math.max(1, ...stages.map(s => Number(data.summary[s]) || 0));
  return (
    <div className="tab-content prisma-tab">
      <div className="prisma-top">
        <div className="prisma-funnel" aria-label="Воронка включения">
          <h3 className="block-heading">Воронка включения</h3>
          {stages.map(stage => (
            <div className="funnel-row" key={stage}>
              <span className="funnel-label">{stage}</span>
              <span className="funnel-track"><span style={{ width: String(((Number(data.summary[stage]) || 0) / max) * 100) + '%' }} /></span>
              <b>{num(data.summary[stage])}</b>
            </div>
          ))}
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
                <td><span className={'stage-tag ' + row.stage}>{row.stage === 'included' ? 'включено' : row.stage === 'excluded' ? 'исключено' : row.stage}</span></td>
                <td>{row.reason}</td>
                <td className="num">{row.score === null ? '—' : row.score.toFixed(2)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
