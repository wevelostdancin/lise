import type { ClaimRef, MatrixPair, MatrixResponse, ProofRef } from '../types';
import { verdictClass, verdictWord } from '../components/Common';

export function MatrixTab({ data, onOpen }: {
  data: MatrixResponse;
  onOpen: (claim: ClaimRef, proof: ProofRef | null) => void;
}) {
  const groups = new Map<string, MatrixPair[]>();
  for (const pair of data.pairs) {
    const key = pair.group ?? [pair.a.facets.system, pair.a.facets.outcome, pair.a.facets.study_type].join(' · ');
    groups.set(key, [...(groups.get(key) ?? []), pair]);
  }

  return (
    <div className="tab-content">
      <div className="tab-toolbar">
        <div className="verdict-counts" aria-label="Verdict counts">
          {(['support', 'refute', 'neutral'] as const).map(key => (
            <span key={key} className={'count ' + key}>
              <b data-testid={'verdict-count-' + key}>{data.summary[key] ?? 0}</b>
              <span>{verdictWord(key)}</span>
            </span>
          ))}
          <span className="count tiers">
            <b data-testid="tier-full_text">{data.tiers.full_text}</b><span>full text</span>
            <b data-testid="tier-abstract">{data.tiers.abstract}</b><span>abstract</span>
          </span>
        </div>
      </div>

      {data.pairs.length === 0 ? (
        <div className="empty-state">
          <p className="empty-title">No disagreements found for this filter.</p>
          <p>The server reports no evidence pairs at this level. Show all evidence levels to see abstract-stage claims.</p>
        </div>
      ) : (
        <div className="matrix-groups">
          {[...groups.entries()].map(([group, pairs]) => (
            <section className="matrix-group" key={group} aria-label={group}>
              <h3 className="group-heading">{group}</h3>
              <div className="matrix-rows">
                {pairs.map((pair, i) => (
                  <button
                    key={pair.a.claim_id + '-' + pair.b.claim_id + '-' + i}
                    type="button"
                    className={'matrix-row ' + verdictClass(pair.verdict)}
                    data-testid="matrix-pair"
                    onClick={() => onOpen(pair.a, pair.proof)}
                    aria-label={'Open provenance for ' + verdictWord(pair.verdict) + ': ' + pair.a.text}
                  >
                    <span className="verdict-cell"><span className="verdict-rule" aria-hidden="true" /><b>{verdictWord(pair.verdict)}</b></span>
                    <span className="claim-cell">
                      <span className="claim-main">{pair.a.text}</span>
                      <span className="claim-sub">versus {pair.b.text}</span>
                      <span className="claim-reason">{pair.reason}</span>
                    </span>
                    <span className="meta-cell">
                      <span className="axes">{pair.axes.map(axis => <span className="axis-chip" key={axis}>{axis}</span>)}</span>
                      <span className="badges">
                        <span className={'badge ' + pair.a.evidence_tier} data-testid="evidence-badge">{pair.a.evidence_tier}</span>
                        <span className={'badge ' + pair.b.evidence_tier} data-testid="evidence-badge">{pair.b.evidence_tier}</span>
                      </span>
                      <span className="paper-line">{pair.a.paper.year ?? '—'} · {pair.a.paper.title}</span>
                    </span>
                    <span className="row-arrow" aria-hidden="true">↗</span>
                  </button>
                ))}
              </div>
            </section>
          ))}
        </div>
      )}
    </div>
  );
}
