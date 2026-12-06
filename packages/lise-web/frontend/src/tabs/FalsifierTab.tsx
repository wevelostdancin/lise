import type { FalsificationResponse } from '../types';

export function FalsifierTab({ data }: { data: FalsificationResponse }) {
  if (!data.available) {
    return (
      <div className="tab-content">
        <div className="empty-state">
          <p className="empty-title">Для этого запуска опровержение недоступно.</p>
          <p>{data.reason ?? 'Фальсификатор не сформировал отчёт. Контрпример и решающий тест показать нельзя.'}</p>
        </div>
      </div>
    );
  }
  return (
    <div className="tab-content falsifier-tab">
      <div className="falsifier-head">
        <span className="tag">{data.hypothesis_id} · {data.model} · {data.prompt_version}</span>
        <h3>{data.hypothesis}</h3>
        <p className="source-note">Рассмотрено утверждений: {data.claims_seen}</p>
      </div>
      <h4 className="block-heading">Сильнейшие контрпримеры</h4>
      {data.counterexamples.length === 0 ? (
        <p className="rail-quiet">В рассмотренных утверждениях контрпримеров не найдено.</p>
      ) : (
        <ol className="counterexamples">
          {data.counterexamples.map(item => (
            <li key={item.claim_id}>
              <p className="counter-text">{item.text}</p>
              <p className="counter-why">{item.justification}</p>
              <p className="counter-meta"><code>{item.citation_token}</code> {item.relation ? '· ' + item.relation : '· отношение недоступно'}</p>
            </li>
          ))}
        </ol>
      )}
      {data.limitation && <section className="limitation"><h4>Ограничение</h4><p>{data.limitation}</p></section>}
      <section className="decisive-test">
        <h4>Решающий тест</h4>
        <p>{data.test}</p>
      </section>
    </div>
  );
}
