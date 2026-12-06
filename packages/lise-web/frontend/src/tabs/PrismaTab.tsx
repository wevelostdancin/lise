import type { PrismaResponse } from '../types';
import { num } from '../components/Common';

export function PrismaTab({ data, topicId }: { data: PrismaResponse; topicId: string | null }) {
  const stages = ['identified', 'screened', 'eligible', 'included', 'excluded'];
  const max = Math.max(1, ...stages.map(s => Number(data.summary[s]) || 0));
  return (
    <div className="tab-content prisma-tab">
      <div className="prisma-funnel" aria-label="Inclusion funnel">
        {stages.map(stage => (
          <div className="funnel-row" key={stage}>
            <span className="funnel-label">{stage}</span>
            <span className="funnel-track"><span style={{ width: String(((Number(data.summary[stage]) || 0) / max) * 100) + '%' }} /></span>
            <b>{num(data.summary[stage])}</b>
          </div>
        ))}
      </div>
      <div className="export-bar">
        <span className="source-note">Reproducibility bundle</span>
        {topicId ? (
          <>
            <a className="export-link" href={'/api/topics/' + encodeURIComponent(topicId) + '/bibtex'} download>BibTeX</a>
            <a className="export-link" href={'/api/topics/' + encodeURIComponent(topicId) + '/pack'} download>lise pack</a>
          </>
        ) : <span className="rail-quiet">Exports appear once a run has a topic.</span>}
      </div>
      <h3 className="block-heading">Inclusion and exclusion log</h3>
      <div className="table-wrap">
        <table className="prisma-table">
          <thead><tr><th scope="col">Paper</th><th scope="col">Year</th><th scope="col">Stage</th><th scope="col">Reason</th><th scope="col">Score</th></tr></thead>
          <tbody>
            {data.rows.map(row => (
              <tr key={row.paper_id + row.stage}>
                <td><span className="paper-title">{row.title}</span><code>{row.paper_id}</code></td>
                <td>{row.year ?? '—'}</td>
                <td><span className={'stage-tag ' + row.stage}>{row.stage}</span></td>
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
