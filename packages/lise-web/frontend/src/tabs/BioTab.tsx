import type { BioResponse, ContextsResponse } from '../types';
import { flagTitle, ShortSha } from '../components/Common';

const severityOrder = ['high', 'medium', 'info'] as const;
const severityLabels: Record<string, string> = { high: 'высокая', medium: 'средняя', info: 'сведения' };

export function BioTab({ bio, contexts }: { bio: BioResponse; contexts: ContextsResponse }) {
  if (!bio.enabled) {
    return (
      <div className="tab-content">
        <div className="empty-state">
          <p className="empty-title">BioDB не подключена к этому запуску.</p>
          <p>Записи баз данных не прикреплены, поэтому предупреждения перед лабораторией не выставляются.</p>
        </div>
      </div>
    );
  }
  return (
    <div className="tab-content bio-tab">
      <div className="bio-intro">
        <h3>Контексты исследований</h3>
        <p className="source-note">Условия методов так, как их сообщили авторы. Оговорки — их слова, а не вердикт.</p>
      </div>
      <div className="context-grid">
        {contexts.contexts.length === 0 && <p className="rail-quiet">К этому запуску не прикреплены контексты исследований.</p>}
        {contexts.contexts.map(ctx => (
          <article className="context-card" key={ctx.context_id}>
            <header><h4>{ctx.name}</h4><code>{ctx.context_id}</code></header>
            <dl>
              <div><dt>Модель</dt><dd>{ctx.system}</dd></div>
              <div><dt>Дизайн</dt><dd>{ctx.study_type}</dd></div>
              <div><dt>Доза</dt><dd>{ctx.dosage_regime}</dd></div>
              <div><dt>Метод</dt><dd>{ctx.assay_method}</dd></div>
              <div><dt>Образец</dt><dd>{ctx.sample_size}</dd></div>
              <div><dt>Вмешательство</dt><dd>{ctx.intervention} / {ctx.comparator}</dd></div>
            </dl>
            <p className="context-quote">«{ctx.quote}» <span>{ctx.locator} · {ctx.quote_offsets[0]}–{ctx.quote_offsets[1]}</span></p>
            {ctx.pitfalls.length > 0 && <p className="pitfalls"><b>Оговорки авторов:</b> {ctx.pitfalls.join('; ')}</p>}
          </article>
        ))}
      </div>

      <h3 className="block-heading">Риски перед лабораторией</h3>
      <div className="flag-groups">
        {severityOrder.map(severity => {
          const flags = bio.flags.filter(flag => flag.severity === severity);
          if (!flags.length) return null;
          return (
            <section className={'flag-group ' + severity} key={severity} aria-label={severityLabels[severity] + ' риски'}>
              <h4>{severityLabels[severity]}</h4>
              {flags.map((flag, index) => (
                <article className="flag-card" data-testid="risk-flag" key={flag.kind + '-' + index}>
                  <header><b>{flagTitle(flag.kind)}</b><span className="severity-tag">{severityLabels[flag.severity] ?? flag.severity}</span></header>
                  <code className="flag-kind">{flag.kind}</code>
                  <p>{flag.summary}</p>
                  <p className="flag-support" title={flag.supporting_claims.join(', ')}>
                    утверждения: {flag.supporting_claims.length ? flag.supporting_claims.map(id => id.slice(0, 8) + '…').join(', ') : 'нет'} ·
                    записи: {flag.supporting_db_facts.length ? <ShortSha value={flag.supporting_db_facts[0]} /> : 'нет'}
                  </p>
                </article>
              ))}
            </section>
          );
        })}
      </div>

      <h3 className="block-heading">Записи баз данных</h3>
      <p className="source-note">Записи не являются утверждениями. В каждой строке — релиз, лицензия и дайджест.</p>
      <div className="table-wrap" tabIndex={0} role="region" aria-label="Таблица записей баз данных">
        <table className="fact-table">
          <thead><tr><th scope="col">Субъект</th><th scope="col">Релиз</th><th scope="col">Лицензия</th><th scope="col">SHA записи</th><th scope="col">Данные записи</th><th scope="col">Целостность</th></tr></thead>
          <tbody>
            {bio.facts.map((fact, index) => (
              <tr key={fact.record_sha256 + fact.facet_kind + '-' + index} data-testid="db-fact">
                <td><code>{fact.subject_curie}</code><span className="fact-kind">{fact.facet_kind}</span></td>
                <td>{fact.source_release}</td>
                <td>{fact.license}</td>
                <td><ShortSha value={fact.record_sha256} /></td>
                <td>{fact.summary}</td>
                <td><span className="verified-badge" data-testid="verified-badge">проверенная запись</span></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
