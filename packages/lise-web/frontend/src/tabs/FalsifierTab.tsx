import type { FalsificationResponse } from '../types';
import { useI18n } from '../i18n';

export function FalsifierTab({ data }: { data: FalsificationResponse }) {
  const { t } = useI18n();
  if (!data.available) {
    return (
      <div className="tab-content">
        <div className="empty-state">
          <p className="empty-title">{t('falsifier.unavailable.title')}</p>
          <p>{data.reason ?? t('falsifier.unavailable.body')}</p>
        </div>
      </div>
    );
  }
  return (
    <div className="tab-content falsifier-tab">
      <div className="falsifier-head">
        <span className="tag">{data.hypothesis_id} · {data.model} · {data.prompt_version}</span>
        <h3>{data.hypothesis}</h3>
        <p className="source-note">{t('falsifier.claims', { count: data.claims_seen })}</p>
      </div>
      <h4 className="block-heading">{t('falsifier.counterexamples')}</h4>
      {data.counterexamples.length === 0 ? (
        <p className="rail-quiet">{t('falsifier.counterexamples.empty')}</p>
      ) : (
        <ol className="counterexamples">
          {data.counterexamples.map(item => (
            <li key={item.claim_id}>
              <p className="counter-text">{item.text}</p>
              <p className="counter-why">{item.justification}</p>
              <p className="counter-meta"><code>{item.citation_token}</code> {item.relation ? '· ' + item.relation : '· ' + t('falsifier.relation.none')}</p>
            </li>
          ))}
        </ol>
      )}
      {data.limitation && <section className="limitation"><h4>{t('falsifier.limitation')}</h4><p>{data.limitation}</p></section>}
      <section className="decisive-test">
        <h4>{t('falsifier.test')}</h4>
        <p>{data.test}</p>
      </section>
    </div>
  );
}
