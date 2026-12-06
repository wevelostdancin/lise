import { useState } from 'react';
import type { PrismaResponse } from '../types';
import { num } from '../components/Common';
import { useI18n, type Key } from '../i18n';

type DecisionFilter = 'all' | 'excluded' | 'included';

export function PrismaTab({ data, runId }: { data: PrismaResponse; runId: string | null }) {
  const { t } = useI18n();
  const [decision, setDecision] = useState<DecisionFilter>('all');
  const stages: Array<[string, Key]> = [
    ['identified', 'prisma.funnel.identified'],
    ['excluded', 'prisma.funnel.excluded'],
    ['screened', 'prisma.funnel.screened'],
    ['eligible', 'prisma.funnel.eligible'],
    ['included', 'prisma.funnel.included'],
  ];
  const max = Math.max(1, ...stages.map(([key]) => Number(data.summary[key]) || 0));
  const stageKeys: Record<string, Key> = {
    pool: 'prisma.stage.pool',
    included: 'prisma.stage.included',
    excluded: 'prisma.stage.excluded',
    screened: 'prisma.stage.screened',
    excluded_retracted: 'prisma.stage.excluded_retracted',
    excluded_year: 'prisma.stage.excluded_year',
    excluded_covered: 'prisma.stage.excluded_covered',
    excluded_cap: 'prisma.stage.excluded_cap',
    excluded_no_artifact: 'prisma.stage.excluded_no_artifact',
    excluded_no_identifier: 'prisma.stage.excluded_no_identifier',
    excluded_no_year: 'prisma.stage.excluded_no_year',
    excluded_license: 'prisma.stage.excluded_license',
    abstract_triage: 'prisma.stage.abstract_triage',
    deep_read: 'prisma.stage.deep_read',
    section_zoom: 'prisma.stage.section_zoom',
  };
  const decisionLabel = (row: PrismaResponse['rows'][number]): string => {
    const decision = decisionOf(row);
    if (decision === 'included') return t('prisma.decision.included');
    if (decision === 'excluded') return t('prisma.decision.excluded');
    return t('prisma.decision.screened');
  };
  const stageDetail = (row: PrismaResponse['rows'][number]): string =>
    stageKeys[row.stage] ? t(stageKeys[row.stage]) : row.stage;
  const reasonKeys: Record<string, Key> = {
    'abstract map': 'prisma.reason.abstract map',
    'canonical full text': 'prisma.reason.canonical full text',
    'run cap': 'prisma.reason.run cap',
    'abstract cap or token budget': 'prisma.reason.abstract cap or token budget',
    'full-text cap or token budget': 'prisma.reason.full-text cap or token budget',
    'no artifact': 'prisma.reason.no artifact',
    'no publication year': 'prisma.reason.no publication year',
    'no identifier': 'prisma.reason.no identifier',
    retracted: 'prisma.reason.retracted',
  };
  const reasonText = (row: PrismaResponse['rows'][number]): string => {
    if (reasonKeys[row.reason]) return t(reasonKeys[row.reason]);
    if (row.reason.startsWith('block ')) return t('prisma.reason.block', { name: row.reason.slice(6) });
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
        <div className="prisma-funnel" aria-label={t('prisma.funnel.aria')}>
          <h3 className="block-heading">{t('prisma.funnel.title')}</h3>
          {stages.map(([key, label]) => (
            <div className="funnel-row" key={key} title={key === 'excluded' ? t('prisma.excluded.title') : undefined}>
              <span className="funnel-label">{t(label)}</span>
              <span className="funnel-track"><span style={{ width: String(((Number(data.summary[key]) || 0) / max) * 100) + '%' }} /></span>
              <b>{num(data.summary[key])}</b>
            </div>
          ))}
          <p className="source-note">
            {t('prisma.funnel.note', { excluded: num(data.summary.excluded), included: num(data.summary.included), eligible: num(data.summary.eligible) })}
          </p>
        </div>
        <div className="export-block">
          <h3 className="block-heading">{t('prisma.export')}</h3>
          <p className="source-note">{t('prisma.export.note')}</p>
          <div className="export-bar">
            {runId ? (
              <>
                <a className="export-link" data-testid="export-bibtex" href={'/api/runs/' + encodeURIComponent(runId) + '/bibtex'} download>BibTeX</a>
                <a className="export-link" data-testid="export-pack" href={'/api/runs/' + encodeURIComponent(runId) + '/pack'} download>{t('prisma.export.pack')}</a>
              </>
            ) : <span className="rail-quiet">{t('prisma.export.empty')}</span>}
          </div>
        </div>
      </div>
      <div className="prisma-head">
        <h3 className="block-heading">{t('prisma.journal')}</h3>
        <div className="decision-filter" role="group" aria-label={t('prisma.filter.aria')}>
          {([['all', 'prisma.filter.all'], ['excluded', 'prisma.filter.excluded'], ['included', 'prisma.filter.included']] as const).map(([key, labelKey]) => (
            <button
              key={key}
              type="button"
              className={decision === key ? 'filter on' : 'filter'}
              aria-pressed={decision === key}
              data-testid={'prisma-filter-' + key}
              onClick={() => setDecision(key)}
            >
              {t(labelKey)}
            </button>
          ))}
          <span className="filter-hint">{t('prisma.filter.hint', { visible: visible.length, total: data.rows.length })}</span>
        </div>
      </div>
      <p className="scroll-hint">{t('prisma.scroll')}</p>
      <div className="table-wrap" tabIndex={0} role="region" aria-label={t('prisma.journal')}>
        <table className="prisma-table">
          <thead>
            <tr>
              <th scope="col">{t('prisma.col.paper')}</th><th scope="col">{t('prisma.col.year')}</th><th scope="col">{t('prisma.col.stage')}</th><th scope="col">{t('prisma.col.reason')}</th>
              {hasScore && <th scope="col">{t('prisma.col.score')}</th>}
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
