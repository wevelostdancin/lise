import type { FalsificationResponse } from '../types';

export function FalsifierTab({ data }: { data: FalsificationResponse }) {
  if (!data.available) {
    return (
      <div className="tab-content">
        <div className="empty-state">
          <p className="empty-title">Falsification is unavailable for this run.</p>
          <p>{data.reason ?? 'The falsifier did not produce a report. No counterexample or decisive test can be shown.'}</p>
        </div>
      </div>
    );
  }
  return (
    <div className="tab-content falsifier-tab">
      <div className="falsifier-head">
        <span className="tag">{data.hypothesis_id} · {data.model} · {data.prompt_version}</span>
        <h3>{data.hypothesis}</h3>
        <p className="source-note">{data.claims_seen} claims seen</p>
      </div>
      <h4 className="block-heading">Strongest counterexamples</h4>
      {data.counterexamples.length === 0 ? (
        <p className="rail-quiet">No counterexamples were found in the reviewed claims.</p>
      ) : (
        <ol className="counterexamples">
          {data.counterexamples.map(item => (
            <li key={item.claim_id}>
              <p className="counter-text">{item.text}</p>
              <p className="counter-why">{item.justification}</p>
              <p className="counter-meta"><code>{item.citation_token}</code> {item.relation ? '· ' + item.relation : '· relation unavailable'}</p>
            </li>
          ))}
        </ol>
      )}
      {data.limitation && (
        <section className="limitation"><h4>Limitation</h4><p>{data.limitation}</p></section>
      )}
      <section className="decisive-test">
        <h4>Decisive test</h4>
        <p>{data.test}</p>
      </section>
    </div>
  );
}
