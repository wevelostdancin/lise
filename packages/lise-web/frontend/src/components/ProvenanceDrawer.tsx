import { useEffect, useRef, useState, type KeyboardEvent } from 'react';
import { api } from '../api';
import type { ClaimRef, ContextsResponse, ExcerptResponse, ProofRef } from '../types';
import { doiUrl, pmcUrl, pubmedUrl, TIER_LABELS } from '../links';
import { axisLabel, ShortSha, verdictWord } from './Common';

interface DrawerProps {
  claim: ClaimRef;
  proof: ProofRef | null;
  contexts: ContextsResponse;
  onClose: () => void;
}

function focusable(container: HTMLElement): HTMLElement[] {
  return [...container.querySelectorAll<HTMLElement>('button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])')]
    .filter(el => !el.hasAttribute('disabled'));
}

export function ProvenanceDrawer({ claim, proof, contexts, onClose }: DrawerProps) {
  const [excerpt, setExcerpt] = useState<ExcerptResponse | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const dialogRef = useRef<HTMLDivElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  const returnRef = useRef<HTMLElement | null>(null);
  const [start, end] = claim.quote_offsets;

  useEffect(() => {
    returnRef.current = document.activeElement as HTMLElement | null;
    closeRef.current?.focus();
    return () => returnRef.current?.focus();
  }, []);

  useEffect(() => {
    // Escape must close the dialog even if focus was moved out of it (e.g. by a
    // screenshot tool, an assistive technology or a stray click); a handler on
    // the dialog alone silently loses the key in that state.
    function onDocumentKey(event: globalThis.KeyboardEvent) {
      if (event.key === 'Escape') {
        event.preventDefault();
        onClose();
      }
    }
    document.addEventListener('keydown', onDocumentKey);
    return () => document.removeEventListener('keydown', onDocumentKey);
  }, [onClose]);

  useEffect(() => {
    let active = true;
    setExcerpt(null);
    setProblem(null);
    api.excerpt(claim.paper.paper_id, start, end, 160)
      .then(value => {
        if (!active) return;
        const from = value.start - value.context_start;
        const to = value.end - value.context_start;
        const valid = value.quote === claim.quote
          && value.start === start && value.end === end
          && from >= 0 && from < to && to <= value.context_text.length
          && value.context_text.slice(from, to) === claim.quote;
        if (!valid) {
          setProblem('Провенанс недоступен: фрагмент сервера не совпадает с цитатой утверждения. Подсветка не показана.');
          return;
        }
        setExcerpt(value);
      })
      .catch(error => {
        if (active) setProblem('Провенанс недоступен. ' + (error instanceof Error ? error.message : ''));
      });
    return () => { active = false; };
  }, [claim, start, end]);

  async function copyCitation() {
    const text = '«' + claim.quote + '»\n' + claim.citation_token;
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2000);
    } catch {
      setCopied(false);
    }
  }

  function onKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key !== 'Tab' || !dialogRef.current) return;
    const items = focusable(dialogRef.current);
    if (!items.length) return;
    const first = items[0];
    const last = items[items.length - 1];
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  }

  const context = contexts.contexts.find(c => c.context_id === claim.context_id) ?? null;
  const from = excerpt ? excerpt.start - excerpt.context_start : 0;
  const to = excerpt ? excerpt.end - excerpt.context_start : 0;
  const chainGroups = new Map<string, Array<[string, string]>>();
  for (const [axisSide, kind, curie] of proof?.chain ?? []) {
    chainGroups.set(axisSide, [...(chainGroups.get(axisSide) ?? []), [kind, curie]]);
  }

  return (
    <div className="drawer-backdrop" onMouseDown={e => { if (e.target === e.currentTarget) onClose(); }}>
      <div
        className="drawer"
        role="dialog"
        aria-modal="true"
        aria-labelledby="provenance-title"
        data-testid="drawer"
        ref={dialogRef}
        onKeyDown={onKeyDown}
      >
        <header className="drawer-head">
          <div>
            <p className="drawer-eyebrow">инспектор провенанса</p>
            <h2 id="provenance-title">Происхождение утверждения</h2>
          </div>
          <button className="drawer-close" type="button" ref={closeRef} onClick={onClose} aria-label="Закрыть инспектор провенанса">×</button>
        </header>

        <div className="drawer-scroll">
          {problem ? (
            <div className="error-state" role="alert">
              <p className="error-title">{problem}</p>
              <p>Цитата не подсвечена. Откройте пару снова после повторной проверки артефакта.</p>
            </div>
          ) : !excerpt ? (
            <div className="skeleton" role="status" aria-label="Загрузка фрагмента">
              <span className="skeleton-line" style={{ width: '90%' }} />
              <span className="skeleton-line" style={{ width: '75%' }} />
              <span className="skeleton-line" style={{ width: '82%' }} />
              <span className="sr-only">Загрузка фрагмента</span>
            </div>
          ) : (
            <>
              <section className="drawer-section" aria-label="Канонический текст">
                <div className="drawer-section-head"><h3>Канонический текст</h3><code>{excerpt.locator}</code></div>
                <p className="excerpt-text">
                  {excerpt.context_start > 0 && '… '}
                  {excerpt.context_text.slice(0, from)}
                  <mark data-testid="quote-span" data-quote={excerpt.quote}>{excerpt.context_text.slice(from, to)}</mark>
                  {excerpt.context_text.slice(to)}
                  {excerpt.context_end < excerpt.artifact_chars && ' …'}
                </p>
                <p className="source-note">цитата приведена дословно, язык оригинала сохранён</p>
                <p className="offset-line">абсолютные смещения <b>{excerpt.start}–{excerpt.end}</b> из {excerpt.artifact_chars} символов · контекст {excerpt.context_start}–{excerpt.context_end}</p>
              </section>

              <section className="drawer-section" aria-label="Утверждение">
                <div className="drawer-section-head">
                  <h3>Утверждение</h3>
                  <span className={'tier-badge ' + claim.evidence_tier} data-testid="claim-tier">
                    {TIER_LABELS[claim.evidence_tier] ?? claim.evidence_tier}
                  </span>
                </div>
                <p className="claim-quote">«{claim.quote}»</p>
                <p className="claim-text">{claim.text}</p>
                <div className="drawer-actions">
                  <button type="button" className="filter" data-testid="copy-citation" onClick={() => void copyCitation()}>
                    {copied ? 'Скопировано' : 'Скопировать цитату + токен'}
                  </button>
                </div>
                <dl className="drawer-meta">
                  <div><dt>Токен цитирования</dt><dd><code>{claim.citation_token}</code></dd></div>
                  <div><dt>Идентификатор</dt><dd><code>{claim.claim_id}</code></dd></div>
                  <div><dt>Локатор</dt><dd>{claim.locator}</dd></div>
                  <div><dt>Смещения</dt><dd>{start}–{end}</dd></div>
                </dl>
              </section>

              <section className="drawer-section" aria-label="Статья">
                <div className="drawer-section-head"><h3>Статья</h3><span className={'retraction ' + (excerpt.paper.is_retracted ? 'bad' : 'clear')}>{excerpt.paper.is_retracted ? 'отозвана' : 'ретракция не найдена'}</span></div>
                <p className="paper-title">{excerpt.paper.title}</p>
                <dl className="drawer-meta">
                  <div><dt>Год</dt><dd>{excerpt.paper.year ?? '—'}</dd></div>
                  <div><dt>DOI</dt><dd>{excerpt.paper.doi ?? '—'}</dd></div>
                  <div><dt>Лицензия</dt><dd>{excerpt.paper.license ?? '—'}</dd></div>
                  <div><dt>SHA артефакта</dt><dd><ShortSha value={excerpt.paper.artifact_sha256} /></dd></div>
                </dl>
                <p className="external-links">
                  {doiUrl(excerpt.paper.doi) && (
                    <a data-testid="link-doi" href={doiUrl(excerpt.paper.doi) ?? undefined} target="_blank" rel="noopener noreferrer">DOI ↗</a>
                  )}
                  {pmcUrl(excerpt.paper.pmcid) && (
                    <a data-testid="link-pmc" href={pmcUrl(excerpt.paper.pmcid) ?? undefined} target="_blank" rel="noopener noreferrer">PMC ↗</a>
                  )}
                  {pubmedUrl(excerpt.paper.pmid) && (
                    <a data-testid="link-pubmed" href={pubmedUrl(excerpt.paper.pmid) ?? undefined} target="_blank" rel="noopener noreferrer">PubMed ↗</a>
                  )}
                </p>
                {excerpt.paper.license && <p className="source-note">Разрешённое использование: {excerpt.paper.allowed_use ?? 'см. лицензию'}</p>}
              </section>

              {context && (
                <section className="drawer-section" aria-label="Контекст исследования">
                  <div className="drawer-section-head"><h3>Контекст исследования</h3><code>{context.study_type}</code></div>
                  <p className="context-quote">«{context.quote}» <span>{context.locator} · {context.quote_offsets[0]}–{context.quote_offsets[1]}</span></p>
                  <p className="source-note">{context.system} · {context.dosage_regime} · {context.assay_method}</p>
                  {context.pitfalls.length > 0 && <p className="pitfalls"><b>Оговорки:</b> {context.pitfalls.join('; ')}</p>}
                </section>
              )}

              <section className="drawer-section" aria-label="Цепочка доказательств">
                <div className="drawer-section-head"><h3>Цепочка доказательств</h3></div>
                {proof ? (
                  <>
                    <p className="proof-citations" data-testid="proof-citations">
                      A: <code>{proof.a_citation}</code> · B: <code>{proof.b_citation}</code> · вердикт: {verdictWord(proof.verdict)}
                    </p>
                    <ul className="proof-axes" data-testid="proof-axes">
                      {Object.entries(proof.axes).map(([axis, values]) => (
                        <li key={axis}><b>{axisLabel(axis)}</b><span>{values.split('|').map(v => v.trim()).join('  против  ')}</span></li>
                      ))}
                    </ul>
                    <ul className="proof-chain" data-testid="proof-chain">
                      {[...chainGroups.entries()].map(([axisSide, items]) => (
                        <li key={axisSide}>
                          <b>{axisLabel(axisSide.split('_')[0])}</b>
                          {items.map(([kind, curie], i) => <span key={kind + '-' + i}>{kind === 'text' ? 'текст' : kind === 'curie' ? 'CURIE' : kind} · <code>{curie}</code></span>)}
                        </li>
                      ))}
                    </ul>
                    <p className="proof-tiers">
                      Уровни: {proof.evidence_tiers.map(t => TIER_LABELS[t] ?? t).join(' · ')}
                    </p>
                  </>
                ) : <p className="rail-quiet">Для этой пары цепочка доказательств не сохранена.</p>}
              </section>

              {excerpt.claims.length > 1 && (
                <section className="drawer-section" aria-label="Другие утверждения статьи">
                  <div className="drawer-section-head"><h3>Другие утверждения статьи</h3></div>
                  <p className="source-note">{excerpt.claims.filter(c => c.claim_id !== claim.claim_id).map(c => c.citation_token).join(' · ')}</p>
                </section>
              )}
            </>
          )}
        </div>
      </div>
    </div>
  );
}
