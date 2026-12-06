import type { BioResponse, ContextsResponse } from '../types';
import { flagTitle, ShortSha } from '../components/Common';
import { Breakable, Curie } from '../components/Curie';
import { curieUrl } from '../links';
import { useI18n, type Key } from '../i18n';

const severityOrder = ['high', 'medium', 'info'] as const;
const severityKeys: Record<string, Key> = {
  high: 'bio.severity.high', medium: 'bio.severity.medium', info: 'bio.severity.info',
};

export function BioTab({ bio, contexts }: { bio: BioResponse; contexts: ContextsResponse }) {
  const { t } = useI18n();
  if (!bio.enabled) {
    return (
      <div className="tab-content">
        <div className="empty-state">
          <p className="empty-title">{t('bio.disabled.title')}</p>
          <p>{t('bio.disabled.body')}</p>
        </div>
      </div>
    );
  }
  return (
    <div className="tab-content bio-tab">
      <div className="bio-intro">
        <h3>{t('bio.contexts')}</h3>
        <p className="source-note">{t('bio.contexts.note')}</p>
      </div>
      <div className="context-grid">
        {contexts.contexts.length === 0 && <p className="rail-quiet">{t('bio.contexts.empty')}</p>}
        {contexts.contexts.map(ctx => (
          <article className="context-card" key={ctx.context_id}>
            <header><h4>{ctx.name}</h4><code>{ctx.context_id}</code></header>
            <dl>
              <div><dt>{t('bio.model')}</dt><dd>{ctx.system}</dd></div>
              <div><dt>{t('bio.design')}</dt><dd>{ctx.study_type}</dd></div>
              <div><dt>{t('bio.dose')}</dt><dd>{ctx.dosage_regime}</dd></div>
              <div><dt>{t('bio.method')}</dt><dd>{ctx.assay_method}</dd></div>
              <div><dt>{t('bio.sample')}</dt><dd>{ctx.sample_size}</dd></div>
              <div><dt>{t('bio.intervention')}</dt><dd>{ctx.intervention} / {ctx.comparator}</dd></div>
            </dl>
            <p className="context-quote">«{ctx.quote}» <span>{ctx.locator} · {ctx.quote_offsets[0]}–{ctx.quote_offsets[1]}</span></p>
            {ctx.pitfalls.length > 0 && <p className="pitfalls"><b>{t('bio.caveats')}</b> {ctx.pitfalls.join('; ')}</p>}
          </article>
        ))}
      </div>

      <h3 className="block-heading">{t('bio.risks')}</h3>
      <div className="flag-groups">
        {severityOrder.map(severity => {
          const flags = bio.flags.filter(flag => flag.severity === severity);
          if (!flags.length) return null;
          return (
            <section className={'flag-group ' + severity} key={severity} aria-label={t('common.severity.aria', { severity: t(severityKeys[severity]) })}>
              <h4>{t(severityKeys[severity])}</h4>
              {flags.map((flag, index) => (
                <article className="flag-card" data-testid="risk-flag" key={flag.kind + '-' + index} title={flag.kind}>
                  <header><b>{flagTitle(flag.kind)}</b></header>
                  <p>{flag.summary}</p>
                  <p className="flag-support" title={flag.supporting_claims.join(', ')}>
                    {t('bio.claims', { list: flag.supporting_claims.length ? flag.supporting_claims.map(id => id.slice(0, 8) + '…').join(', ') : t('common.none') })} ·
                    {t('bio.facts', { list: flag.supporting_db_facts.length ? flag.supporting_db_facts[0].slice(0, 8) + '…' : t('common.none') })}
                  </p>
                </article>
              ))}
            </section>
          );
        })}
      </div>

      {bio.skipped && bio.skipped.length > 0 && (
        <div className="bio-skipped" role="status" data-testid="bio-skipped">
          <b>{t('bio.unavailable')}</b>
          <span>
            {' '}
            {bio.skipped.map(item => item.curie + ' (' + item.reason + ')').join(' · ')}
          </span>
        </div>
      )}

      <h3 className="block-heading">{t('bio.records')}</h3>
      <p className="source-note">{t('bio.records.note')}</p>
      <div className="table-wrap" tabIndex={0} role="region" aria-label={t('bio.table.aria')}>
        <table className="fact-table">
          <thead><tr><th scope="col">{t('bio.col.subject')}</th><th scope="col">{t('bio.col.release')}</th><th scope="col">{t('bio.col.license')}</th><th scope="col">{t('bio.col.sha')}</th><th scope="col">{t('bio.col.data')}</th><th scope="col">{t('bio.col.integrity')}</th></tr></thead>
          <tbody>
            {bio.facts.map((fact, index) => (
              <tr key={fact.record_sha256 + fact.facet_kind + '-' + index} data-testid="db-fact">
                <td>
                  <Curie value={fact.subject_curie} />
                  <Breakable value={fact.facet_kind} />
                  {curieUrl(fact.subject_curie) && (
                    <a
                      className="external-link"
                      data-testid="fact-link"
                      href={curieUrl(fact.subject_curie) ?? undefined}
                      target="_blank"
                      rel="noopener noreferrer"
                    >
                      {t('bio.record.link')}
                    </a>
                  )}
                </td>
                <td>{fact.source_release}</td>
                <td>{fact.license}</td>
                <td><ShortSha value={fact.record_sha256} /></td>
                <td>{fact.summary}</td>
                <td><span className="verified-badge" data-testid="verified-badge">{t('bio.verified')}</span></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
