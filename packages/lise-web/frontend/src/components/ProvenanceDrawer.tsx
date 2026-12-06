import { useEffect, useRef, useState, type KeyboardEvent } from 'react';
import { api, errorText } from '../api';
import type { ClaimAnchor, ClaimRef, ContextsResponse, ExcerptResponse, FeedbackRecord, FeedbackVerdict, ProofRef } from '../types';
import { doiUrl, pmcUrl, pubmedUrl, tierLabel } from '../links';
import { axisLabel, ShortSha, verdictWord } from './Common';
import { useI18n } from '../i18n';

interface DrawerProps {
  claim: ClaimRef | ClaimAnchor;
  proof: ProofRef | null;
  contexts: ContextsResponse;
  /** Present when the claim belongs to an open run: read its feedback history. */
  runId?: string | null;
  onClose: () => void;
}

function focusable(container: HTMLElement): HTMLElement[] {
  return [...container.querySelectorAll<HTMLElement>('button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])')]
    .filter(el => !el.hasAttribute('disabled'));
}

export function ProvenanceDrawer({ claim, proof, contexts, runId, onClose }: DrawerProps) {
  const { t } = useI18n();
  const [excerpt, setExcerpt] = useState<ExcerptResponse | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const [note, setNote] = useState('');
  const [sending, setSending] = useState(false);
  const [sent, setSent] = useState<FeedbackRecord | null>(null);
  const [feedbackError, setFeedbackError] = useState<string | null>(null);
  const [history, setHistory] = useState<FeedbackRecord[]>([]);
  const dialogRef = useRef<HTMLDivElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  const sentRef = useRef<HTMLParagraphElement>(null);
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const returnRef = useRef<HTMLElement | null>(null);
  const [start, end] = claim.quote_offsets;
  // A citation opened from the answer has no matrix row: never invent a tier,
  // token, claim text or context for it.
  const token = 'citation_token' in claim ? claim.citation_token : null;
  const tier = 'evidence_tier' in claim ? claim.evidence_tier : null;
  const claimText = 'text' in claim ? claim.text : null;
  const contextId = 'context_id' in claim ? claim.context_id : null;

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
    if (!runId) return;
    let active = true;
    api.runFeedback(runId)
      .then(value => { if (active) setHistory(value.feedback); })
      .catch(() => { if (active) setHistory([]); });
    return () => { active = false; };
  }, [runId]);

  useEffect(() => {
    let active = true;
    setExcerpt(null);
    setProblem(null);
    setNote('');
    setSent(null);
    setFeedbackError(null);
    setSending(false);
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
          setProblem(t('drawer.problem'));
          return;
        }
        setExcerpt(value);
      })
      .catch(error => {
        if (active) setProblem(t('drawer.problem.prefix') + ' ' + (error instanceof Error ? error.message : ''));
      });
    return () => { active = false; };
  }, [claim, start, end]);

  async function copyCitation() {
    const text = '«' + claim.quote + '»' + (token ? '\n' + token : '');
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2000);
    } catch {
      setCopied(false);
    }
  }

  async function sendFeedback(verdict: FeedbackVerdict, trigger: HTMLButtonElement) {
    if (sending || sent) return;
    // A native disabled control drops focus to <body>; keep the trigger so a
    // failed request can hand focus back inside the modal.
    triggerRef.current = trigger;
    setSending(true);
    setFeedbackError(null);
    try {
      const row = await api.sendFeedback(claim.claim_id, verdict, note);
      setSent(row);
      setHistory(prev => [...prev, row]);
    } catch (error) {
      setFeedbackError(errorText(error));
    } finally {
      setSending(false);
    }
  }

  useEffect(() => { if (sent) sentRef.current?.focus(); }, [sent]);
  useEffect(() => {
    if (!sending && feedbackError) triggerRef.current?.focus();
  }, [sending, feedbackError]);

  function onKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key !== 'Tab' || !dialogRef.current) return;
    const items = focusable(dialogRef.current);
    if (!items.length) return;
    const first = items[0];
    const last = items[items.length - 1];
    // The thank-you status is focused programmatically (tabindex=-1) but is
    // not in the tab order: send Tab back into the dialog from it as well.
    if (!items.includes(document.activeElement as HTMLElement)) {
      event.preventDefault();
      (event.shiftKey ? last : first).focus();
    } else if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  }

  const context = contexts.contexts.find(c => c.context_id === contextId) ?? null;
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
            <p className="drawer-eyebrow">{t('drawer.eyebrow')}</p>
            <h2 id="provenance-title">{t('drawer.title')}</h2>
          </div>
          <button className="drawer-close" type="button" ref={closeRef} onClick={onClose} aria-label={t('drawer.close')}>×</button>
        </header>

        <div className="drawer-scroll">
          {problem ? (
            <div className="error-state" role="alert">
              <p className="error-title">{problem}</p>
              <p>{t('drawer.problem.next')}</p>
            </div>
          ) : !excerpt ? (
            <div className="skeleton" role="status" aria-label={t('common.loading.excerpt')}>
              <span className="skeleton-line" style={{ width: '90%' }} />
              <span className="skeleton-line" style={{ width: '75%' }} />
              <span className="skeleton-line" style={{ width: '82%' }} />
              <span className="sr-only">{t('common.loading.excerpt')}</span>
            </div>
          ) : (
            <>
              <section className="drawer-section" aria-label={t('drawer.canonical')}>
                <div className="drawer-section-head"><h3>{t('drawer.canonical')}</h3><code>{excerpt.locator}</code></div>
                <p className="excerpt-text">
                  {excerpt.context_start > 0 && '… '}
                  {excerpt.context_text.slice(0, from)}
                  <mark data-testid="quote-span" data-quote={excerpt.quote}>{excerpt.context_text.slice(from, to)}</mark>
                  {excerpt.context_text.slice(to)}
                  {excerpt.context_end < excerpt.artifact_chars && ' …'}
                </p>
                <p className="source-note">{t('drawer.quote.note')}</p>
                <p className="offset-line">{t('drawer.offsets', { start: excerpt.start, end: excerpt.end, total: excerpt.artifact_chars, from: excerpt.context_start, to: excerpt.context_end })}</p>
              </section>

              <section className="drawer-section" aria-label={t('drawer.claim')}>
                <div className="drawer-section-head">
                  <h3>{t('drawer.claim')}</h3>
                  {tier ? (
                    <span className={'tier-badge ' + tier} data-testid="claim-tier">{tierLabel(tier)}</span>
                  ) : (
                    <span className="rail-quiet" data-testid="tier-unknown">{t('tier.unknown')}</span>
                  )}
                </div>
                <p className="claim-quote">«{claim.quote}»</p>
                {claimText && <p className="claim-text">{claimText}</p>}
                <div className="drawer-actions">
                  <button type="button" className="filter" data-testid="copy-citation" onClick={() => void copyCitation()}>
                    {copied ? t('drawer.copied') : t('drawer.copy')}
                  </button>
                </div>
                <dl className="drawer-meta">
                  {token && <div><dt>{t('drawer.token')}</dt><dd><code>{token}</code></dd></div>}
                  <div><dt>{t('drawer.id')}</dt><dd><code>{claim.claim_id}</code></dd></div>
                  <div><dt>{t('drawer.locator')}</dt><dd>{claim.locator}</dd></div>
                  <div><dt>{t('drawer.offsets.short')}</dt><dd>{start}–{end}</dd></div>
                </dl>
              </section>

              <section className="drawer-section" aria-label={t('drawer.paper')}>
                <div className="drawer-section-head"><h3>{t('drawer.paper')}</h3><span className={'retraction ' + (excerpt.paper.is_retracted ? 'bad' : 'clear')}>{excerpt.paper.is_retracted ? t('drawer.retracted') : t('drawer.no.retraction')}</span></div>
                <p className="paper-title">{excerpt.paper.title}</p>
                <dl className="drawer-meta">
                  <div><dt>{t('drawer.year')}</dt><dd>{excerpt.paper.year ?? '—'}</dd></div>
                  <div><dt>{t('drawer.doi')}</dt><dd>{excerpt.paper.doi ?? '—'}</dd></div>
                  <div><dt>{t('drawer.license')}</dt><dd>{excerpt.paper.license ?? '—'}</dd></div>
                  <div><dt>{t('drawer.sha')}</dt><dd><ShortSha value={excerpt.paper.artifact_sha256} /></dd></div>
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
                {excerpt.paper.license && <p className="source-note">{t('drawer.allowed', { value: excerpt.paper.allowed_use ?? t('drawer.license.see') })}</p>}
              </section>

              {context && (
                <section className="drawer-section" aria-label={t('drawer.context')}>
                  <div className="drawer-section-head"><h3>{t('drawer.context')}</h3><code>{context.study_type}</code></div>
                  <p className="context-quote">«{context.quote}» <span>{context.locator} · {context.quote_offsets[0]}–{context.quote_offsets[1]}</span></p>
                  <p className="source-note">{context.system} · {context.dosage_regime} · {context.assay_method}</p>
                  {context.pitfalls.length > 0 && <p className="pitfalls"><b>{t('drawer.caveats')}</b> {context.pitfalls.join('; ')}</p>}
                </section>
              )}

              <section className="drawer-section" aria-label={t('drawer.chain')}>
                <div className="drawer-section-head"><h3>{t('drawer.chain')}</h3></div>
                {proof ? (
                  <>
                    <p className="proof-citations" data-testid="proof-citations">
                      A: <code>{proof.a_citation}</code> · B: <code>{proof.b_citation}</code> · {t('drawer.verdict', { verdict: verdictWord(proof.verdict) })}
                    </p>
                    <ul className="proof-axes" data-testid="proof-axes">
                      {Object.entries(proof.axes).map(([axis, values]) => (
                        <li key={axis}><b>{axisLabel(axis)}</b><span>{values.split('|').map(v => v.trim()).join('  ' + t('common.opposed') + '  ')}</span></li>
                      ))}
                    </ul>
                    <ul className="proof-chain" data-testid="proof-chain">
                      {[...chainGroups.entries()].map(([axisSide, items]) => (
                        <li key={axisSide}>
                          <b>{axisLabel(axisSide.split('_')[0])}</b>
                          {items.map(([kind, curie], i) => <span key={kind + '-' + i}>{kind === 'text' ? t('common.text') : kind === 'curie' ? 'CURIE' : kind} · <code>{curie}</code></span>)}
                        </li>
                      ))}
                    </ul>
                    <p className="proof-tiers">
                      {t('drawer.tiers', { tiers: proof.evidence_tiers.map(tier => tierLabel(tier)).join(' · ') })}
                    </p>
                  </>
                ) : <p className="rail-quiet">{t('drawer.no.chain')}</p>}
              </section>

              {excerpt.claims.length > 1 && (
                <section className="drawer-section" aria-label={t('drawer.other.claims')}>
                  <div className="drawer-section-head"><h3>{t('drawer.other.claims')}</h3></div>
                  <p className="source-note">{excerpt.claims.filter(c => c.claim_id !== claim.claim_id).map(c => c.citation_token).join(' · ')}</p>
                </section>
              )}
            </>
          )}

          <section className="drawer-section" aria-label={t('drawer.feedback.title')}>
            <div className="drawer-section-head"><h3>{t('drawer.feedback.title')}</h3></div>
            <div className="feedback-actions" aria-busy={sending}>
              <button type="button" className="feedback-action" data-testid="feedback-wrong" disabled={sending || !!sent} onClick={event => void sendFeedback('wrong', event.currentTarget)}>{t('drawer.feedback.wrong')}</button>
              <button type="button" className="feedback-action" data-testid="feedback-quote-mismatch" disabled={sending || !!sent} onClick={event => void sendFeedback('quote_mismatch', event.currentTarget)}>{t('drawer.feedback.quote.mismatch')}</button>
              <button type="button" className="feedback-action" data-testid="feedback-ok" disabled={sending || !!sent} onClick={event => void sendFeedback('ok', event.currentTarget)}>{t('drawer.feedback.ok')}</button>
            </div>
            <p
              className={'feedback-status' + (sent ? ' sent' : '')}
              data-testid={sent ? 'feedback-sent' : undefined}
              role={sent ? 'status' : undefined}
              tabIndex={sent ? -1 : undefined}
              ref={sentRef}
            >{sent ? t('drawer.feedback.thanks', { verdict: verdictWord(sent.verdict) }) : sending ? t('drawer.feedback.sending') : ''}</p>
            <label className="feedback-note-label" htmlFor="feedback-note">{t('drawer.feedback.note.label')}</label>
            <textarea id="feedback-note" className="feedback-note" data-testid="feedback-note" maxLength={2000} rows={3}
              value={note} disabled={sending || !!sent} placeholder={t('drawer.feedback.note.placeholder')}
              onChange={event => setNote(event.target.value)} />
            <p className="feedback-counter">{t('drawer.feedback.counter', { count: note.length, max: 2000 })}</p>
            <p className="feedback-error" role={feedbackError ? 'alert' : undefined}>{feedbackError ? t('drawer.feedback.error', { message: feedbackError }) : ''}</p>
            {runId && history.some(row => row.claim_id === claim.claim_id) && (
              <p className="feedback-history" data-testid="feedback-history">
                {t('drawer.feedback.history', { verdicts: history.filter(row => row.claim_id === claim.claim_id).map(row => verdictWord(row.verdict)).join(' · ') })}
              </p>
            )}
          </section>
        </div>
      </div>
    </div>
  );
}
