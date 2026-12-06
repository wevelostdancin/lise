import type { BioResponse, ContextsResponse } from '../types';
import { ShortSha } from '../components/Common';

const severityOrder = ['high', 'medium', 'info'] as const;

export function BioTab({ bio, contexts }: { bio: BioResponse; contexts: ContextsResponse }) {
  if (!bio.enabled) {
    return (
      <div className="tab-content">
        <div className="empty-state">
          <p className="empty-title">BioDB is not enabled for this run.</p>
          <p>No database records were attached, so no wet-lab risk flags can be raised.</p>
        </div>
      </div>
    );
  }
  return (
    <div className="tab-content bio-tab">
      <div className="bio-intro">
        <h3>Study contexts</h3>
        <p className="source-note">Methods conditions as reported by the authors. Pitfalls are their words, not a verdict.</p>
      </div>
      <div className="context-grid">
        {contexts.contexts.length === 0 && <p className="rail-quiet">No study contexts were attached to this run.</p>}
        {contexts.contexts.map(ctx => (
          <article className="context-card" key={ctx.context_id}>
            <header><h4>{ctx.name}</h4><code>{ctx.context_id}</code></header>
            <dl>
              <div><dt>Model</dt><dd>{ctx.system}</dd></div>
              <div><dt>Design</dt><dd>{ctx.study_type}</dd></div>
              <div><dt>Dose</dt><dd>{ctx.dosage_regime}</dd></div>
              <div><dt>Assay</dt><dd>{ctx.assay_method}</dd></div>
              <div><dt>Sample</dt><dd>{ctx.sample_size}</dd></div>
              <div><dt>Intervention</dt><dd>{ctx.intervention} / {ctx.comparator}</dd></div>
            </dl>
            <p className="context-quote">“{ctx.quote}” <span>{ctx.locator} · {ctx.quote_offsets[0]}–{ctx.quote_offsets[1]}</span></p>
            {ctx.pitfalls.length > 0 && (
              <p className="pitfalls"><b>Author pitfalls:</b> {ctx.pitfalls.join('; ')}</p>
            )}
          </article>
        ))}
      </div>

      <h3 className="block-heading">Pre-wet-lab risk flags</h3>
      <div className="flag-groups">
        {severityOrder.map(severity => {
          const flags = bio.flags.filter(flag => flag.severity === severity);
          if (!flags.length) return null;
          return (
            <section className={'flag-group ' + severity} key={severity} aria-label={severity + ' severity flags'}>
              <h4>{severity}</h4>
              {flags.map(flag => (
                <article className="flag-card" data-testid="risk-flag" key={flag.kind}>
                  <header><b>{flag.kind}</b><span className="severity-tag">{flag.severity}</span></header>
                  <p>{flag.summary}</p>
                  <p className="flag-support">
                    claims: {flag.supporting_claims.length ? flag.supporting_claims.join(', ') : 'none'} ·
                    records: {flag.supporting_db_facts.length ? <ShortSha value={flag.supporting_db_facts[0]} /> : 'none'}
                  </p>
                </article>
              ))}
            </section>
          );
        })}
      </div>

      <h3 className="block-heading">Database records</h3>
      <p className="source-note">Records are not claims. Each row carries its release, licence and digest.</p>
      <div className="table-wrap">
        <table className="fact-table">
          <thead><tr><th scope="col">Subject</th><th scope="col">Release</th><th scope="col">Licence</th><th scope="col">Record sha</th><th scope="col">Evidence from record</th><th scope="col">Integrity</th></tr></thead>
          <tbody>
            {bio.facts.map(fact => (
              <tr key={fact.record_sha256 + fact.facet_kind} data-testid="db-fact">
                <td><code>{fact.subject_curie}</code><span className="fact-kind">{fact.facet_kind}</span></td>
                <td>{fact.source_release}</td>
                <td>{fact.license}</td>
                <td><ShortSha value={fact.record_sha256} /></td>
                <td>{fact.summary}</td>
                <td><span className="verified-badge" data-testid="verified-badge">verified record</span></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
