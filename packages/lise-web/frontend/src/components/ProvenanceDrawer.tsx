import { useEffect, useRef, useState, type KeyboardEvent } from 'react';
import { api } from '../api';
import type { ClaimRef, ContextsResponse, ExcerptResponse, ProofRef } from '../types';
import { ShortSha } from './Common';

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
          setProblem('Provenance unavailable: the server span does not match the claim quote. No highlight was rendered.');
          return;
        }
        setExcerpt(value);
      })
      .catch(error => {
        if (active) setProblem(error instanceof Error ? error.message : 'Provenance unavailable.');
      });
    return () => { active = false; };
  }, [claim, start, end]);

  function onKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key === 'Escape') {
      event.preventDefault();
      onClose();
      return;
    }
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

  return (
    <div className="drawer-backdrop" onMouseDown={e => { if (e.target === e.currentTarget) onClose(); }}>
      <div
        className="drawer"
        role="dialog"
        aria-modal="true"
        aria-labelledby="provenance-title"
        ref={dialogRef}
        onKeyDown={onKeyDown}
      >
        <header className="drawer-head">
          <div>
            <p className="drawer-eyebrow">provenance inspector</p>
            <h2 id="provenance-title">Provenance of this claim</h2>
          </div>
          <button className="drawer-close" type="button" ref={closeRef} onClick={onClose} aria-label="Close provenance drawer">×</button>
        </header>

        <div className="drawer-scroll">
          {problem ? (
            <div className="error-state" role="alert">
              <p className="error-title">{problem}</p>
              <p>The quote was not highlighted. Reopen the pair after the artifact has been re-verified.</p>
            </div>
          ) : !excerpt ? (
            <div className="skeleton" role="status" aria-label="Loading excerpt">
              <span className="skeleton-line" style={{ width: '90%' }} />
              <span className="skeleton-line" style={{ width: '75%' }} />
              <span className="skeleton-line" style={{ width: '82%' }} />
              <span className="sr-only">Loading excerpt</span>
            </div>
          ) : (
            <>
              <section className="drawer-section" aria-label="Canonical excerpt">
                <div className="drawer-section-head"><h3>Canonical text</h3><code>{excerpt.locator}</code></div>
                <p className="excerpt-text">
                  {excerpt.context_text.slice(0, from)}
                  <mark data-testid="quote-span" data-quote={excerpt.quote}>{excerpt.context_text.slice(from, to)}</mark>
                  {excerpt.context_text.slice(to)}
                </p>
                <p className="offset-line">absolute offsets <b>{excerpt.start}–{excerpt.end}</b> of {excerpt.artifact_chars} chars · context {excerpt.context_start}–{excerpt.context_end}</p>
              </section>

              <section className="drawer-section" aria-label="Claim">
                <div className="drawer-section-head"><h3>Claim</h3><code>{claim.evidence_tier}</code></div>
                <p className="claim-quote">“{claim.quote}”</p>
                <p className="claim-text">{claim.text}</p>
                <dl className="drawer-meta">
                  <div><dt>Citation token</dt><dd><code>{claim.citation_token}</code></dd></div>
                  <div><dt>Claim id</dt><dd><code>{claim.claim_id}</code></dd></div>
                  <div><dt>Locator</dt><dd>{claim.locator}</dd></div>
                  <div><dt>Offsets</dt><dd>{start}–{end}</dd></div>
                </dl>
              </section>

              <section className="drawer-section" aria-label="Paper">
                <div className="drawer-section-head"><h3>Paper</h3><span className={'retraction ' + (excerpt.paper.is_retracted ? 'bad' : 'clear')}>{excerpt.paper.is_retracted ? 'retracted' : 'retraction clear'}</span></div>
                <p className="paper-title">{excerpt.paper.title}</p>
                <dl className="drawer-meta">
                  <div><dt>Year</dt><dd>{excerpt.paper.year ?? '—'}</dd></div>
                  <div><dt>DOI</dt><dd>{excerpt.paper.doi ?? '—'}</dd></div>
                  <div><dt>Licence</dt><dd>{excerpt.paper.license ?? '—'}</dd></div>
                  <div><dt>Artifact sha</dt><dd><ShortSha value={excerpt.paper.artifact_sha256} /></dd></div>
                </dl>
                {excerpt.paper.license && <p className="source-note">Allowed use: {excerpt.paper.allowed_use ?? 'see licence'}</p>}
              </section>

              {context && (
                <section className="drawer-section" aria-label="Study context">
                  <div className="drawer-section-head"><h3>Study context</h3><code>{context.study_type}</code></div>
                  <p className="context-quote">“{context.quote}” <span>{context.locator} · {context.quote_offsets[0]}–{context.quote_offsets[1]}</span></p>
                  <p className="source-note">{context.system} · {context.dosage_regime} · {context.assay_method}</p>
                  {context.pitfalls.length > 0 && <p className="pitfalls"><b>Pitfalls:</b> {context.pitfalls.join('; ')}</p>}
                </section>
              )}

              <section className="drawer-section" aria-label="Proof chain">
                <div className="drawer-section-head"><h3>Proof chain</h3></div>
                {proof?.steps?.length ? (
                  <ol className="proof-chain">{proof.steps.map((step, i) => <li key={i}>{step}</li>)}</ol>
                ) : <p className="rail-quiet">No proof chain was stored for this pair.</p>}
                {proof?.note && <p className="proof-note">{proof.note}</p>}
              </section>

              {excerpt.claims.length > 1 && (
                <section className="drawer-section" aria-label="Other claims in this paper">
                  <div className="drawer-section-head"><h3>Other claims in this paper</h3></div>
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
