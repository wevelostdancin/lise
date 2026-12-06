import type { ClaimRef, MatrixPair, MatrixResponse, ProofRef } from '../types';
import { plural, verdictClass, verdictWord } from '../components/Common';

export function MatrixTab({ data, onOpen }: {
  data: MatrixResponse;
  onOpen: (claim: ClaimRef, proof: ProofRef | null) => void;
}) {
  const groups = new Map<string, MatrixPair[]>();
  for (const pair of data.pairs) {
    const key = pair.group ?? [pair.a.facets.system, pair.a.facets.outcome, pair.a.facets.study_type].join(' · ');
    groups.set(key, [...(groups.get(key) ?? []), pair]);
  }
  const tierWords: Record<string, [string, string, string]> = {
    full_text: ['полный текст', 'полных текста', 'полных текстов'],
    table: ['таблица', 'таблицы', 'таблиц'],
    supplement: ['сапплемент', 'сапплемента', 'сапплементов'],
    abstract: ['абстракт', 'абстракта', 'абстрактов'],
  };
  const tierLabel = (tier: string, count?: number) => {
    const words = tierWords[tier] ?? [tier, tier, tier];
    return count === undefined ? words[0] : count + ' ' + plural(count, words);
  };
  const pairsCount = data.summary.pairs ?? data.pairs.length;
  const contradiction = data.summary.contradiction ?? 0;
  const conditional = data.summary.conditional_divergence ?? 0;

  return (
    <div className="tab-content">
      <div className="tab-toolbar">
        <div className="verdict-counts" aria-label="Счётчики вердиктов">
          <span className="count contradiction">
            <b data-testid="count-contradiction">{contradiction}</b>
            <span data-testid="count-contradiction-label">{plural(contradiction, ['противоречие', 'противоречия', 'противоречий'])}</span>
          </span>
          <span className="count conditional_divergence">
            <b data-testid="count-conditional_divergence">{conditional}</b>
            <span data-testid="count-conditional-label">{plural(conditional, ['условное расхождение', 'условных расхождения', 'условных расхождений'])}</span>
          </span>
          <span className="count tiers" title="Уровни перечислены по двум утверждениям каждой пары">
            <span className="tier-group"><b data-testid="count-pairs">{pairsCount}</b> {plural(pairsCount, ['пара', 'пары', 'пар'])}</span>
            <span className="tier-group tier-prefix">по сторонам:</span>
            <span className="tier-group"><b data-testid="tier-full_text">{data.tiers.full_text}</b> {plural(data.tiers.full_text, tierWords.full_text)}</span>
            <span className="tier-group"><b data-testid="tier-table">{data.tiers.table}</b> {plural(data.tiers.table, tierWords.table)}</span>
            <span className="tier-group"><b data-testid="tier-supplement">{data.tiers.supplement}</b> {plural(data.tiers.supplement, tierWords.supplement)}</span>
            <span className="tier-group"><b data-testid="tier-abstract">{data.tiers.abstract}</b> {plural(data.tiers.abstract, tierWords.abstract)}</span>
          </span>
        </div>
      </div>

      {data.pairs.length === 0 ? (
        <div className="empty-state">
          <p className="empty-title">Для этого фильтра расхождений не найдено.</p>
          <p>Сервер не вернул пар на этом уровне. Покажите все уровни, чтобы увидеть утверждения из абстрактов.</p>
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
                    aria-label={'Открыть провенанс: ' + verdictWord(pair.verdict) + '. ' + pair.a.text}
                  >
                    <span className="verdict-cell"><span className="verdict-rule" aria-hidden="true" /><b>{verdictWord(pair.verdict)}</b></span>
                    <span className="claim-cell">
                      <span className="claim-main">{pair.a.text}</span>
                      <span className="claim-sub">против: {pair.b.text}</span>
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
                        <span className="retracted-badge" data-testid="retracted-badge">отозвана</span>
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
