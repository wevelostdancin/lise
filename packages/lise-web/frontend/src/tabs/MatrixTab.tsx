import type { ClaimRef, MatrixPair, MatrixResponse, ProofRef } from '../types';
import { verdictClass, verdictWord } from '../components/Common';
import { useI18n, type Key } from '../i18n';

export function MatrixTab({ data, onOpen }: {
  data: MatrixResponse;
  onOpen: (claim: ClaimRef, proof: ProofRef | null) => void;
}) {
  const { t, p } = useI18n();
  const groups = new Map<string, MatrixPair[]>();
  for (const pair of data.pairs) {
    const key = pair.group ?? [pair.a.facets.system, pair.a.facets.outcome, pair.a.facets.study_type].join(' · ');
    groups.set(key, [...(groups.get(key) ?? []), pair]);
  }
  const tierKeys: Record<string, [Key, Key, Key]> = {
    full_text: ['plural.full_text.one', 'plural.full_text.few', 'plural.full_text.many'],
    table: ['plural.table.one', 'plural.table.few', 'plural.table.many'],
    supplement: ['plural.supplement.one', 'plural.supplement.few', 'plural.supplement.many'],
    abstract: ['plural.abstract.one', 'plural.abstract.few', 'plural.abstract.many'],
  };
  const tierLabel = (tier: string, count?: number) => {
    const keys = tierKeys[tier];
    if (!keys) return tier;
    return count === undefined ? t(keys[0]) : count + ' ' + p(count, ...keys);
  };
  const pairsCount = data.summary.pairs ?? data.pairs.length;
  const contradiction = data.summary.contradiction ?? 0;
  const conditional = data.summary.conditional_divergence ?? 0;

  return (
    <div className="tab-content">
      <div className="tab-toolbar">
        <div className="verdict-counts" aria-label={t('matrix.verdicts.aria')}>
          <span className="count contradiction">
            <b data-testid="count-contradiction">{contradiction}</b>
            <span data-testid="count-contradiction-label">{p(contradiction, 'plural.contradiction.one', 'plural.contradiction.few', 'plural.contradiction.many')}</span>
          </span>
          <span className="count conditional_divergence">
            <b data-testid="count-conditional_divergence">{conditional}</b>
            <span data-testid="count-conditional-label">{p(conditional, 'plural.conditional.one', 'plural.conditional.few', 'plural.conditional.many')}</span>
          </span>
          <span className="count tiers" title={t('matrix.tiers.title')}>
            <span className="tier-group"><b data-testid="count-pairs">{pairsCount}</b> {p(pairsCount, 'plural.pair.one', 'plural.pair.few', 'plural.pair.many')}</span>
            <span className="tier-group tier-prefix">{t('common.by.sides')}</span>
            <span className="tier-group"><b data-testid="tier-full_text">{data.tiers.full_text}</b> {p(data.tiers.full_text, ...tierKeys.full_text)}</span>
            <span className="tier-group"><b data-testid="tier-table">{data.tiers.table}</b> {p(data.tiers.table, ...tierKeys.table)}</span>
            <span className="tier-group"><b data-testid="tier-supplement">{data.tiers.supplement}</b> {p(data.tiers.supplement, ...tierKeys.supplement)}</span>
            <span className="tier-group"><b data-testid="tier-abstract">{data.tiers.abstract}</b> {p(data.tiers.abstract, ...tierKeys.abstract)}</span>
          </span>
        </div>
      </div>

      {data.pairs.length === 0 ? (
        <div className="empty-state">
          <p className="empty-title">{t('matrix.empty.title')}</p>
          <p>{t('matrix.empty.body')}</p>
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
                    onClick={() => onOpen(
                      // A follow-up zoom adds a table fact to an existing pair;
                      // the table side is the evidence the reader just asked for.
                      pair.b.evidence_tier === 'table' ? pair.b : pair.a,
                      pair.proof,
                    )}
                    aria-label={t('common.open.provenance', { verdict: verdictWord(pair.verdict), text: pair.a.text })}
                  >
                    <span className="verdict-cell"><span className="verdict-rule" aria-hidden="true" /><b>{verdictWord(pair.verdict)}</b></span>
                    <span className="claim-cell">
                      <span className="claim-main">{pair.a.text}</span>
                      <span className="claim-sub">{t('common.against', { text: pair.b.text })}</span>
                      <span className="claim-reason">{pair.reason}</span>
                    </span>
                    <span className="meta-cell">
                      <span className="axes">{pair.axes.map(axis => <span className="axis-chip" key={axis}>{axis}</span>)}</span>
                      <span className="pair-evidence" data-testid="pair-evidence">
                        A: <span className={'tier-badge ' + pair.a.evidence_tier}>{tierLabel(pair.a.evidence_tier)}</span>
                        {' · '}
                        B: <span className={'tier-badge ' + pair.b.evidence_tier}>{tierLabel(pair.b.evidence_tier)}</span>
                      </span>
                      {(pair.a.paper.is_retracted || pair.b.paper.is_retracted) && (
                        <span className="retracted-badge" data-testid="retracted-badge">{t('drawer.retracted')}</span>
                      )}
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
