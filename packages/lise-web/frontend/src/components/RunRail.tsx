import { useState, type FormEvent } from 'react';
import type { RunForm } from '../api';
import type { Phase } from '../hooks/useRun';
import type { DemoInfo, RunListItem, RunSummary, WaveFrame } from '../types';
import { num } from './Common';

export interface FormState {
  question: string;
  domain: string;
  year_from: string;
  year_to: string;
  max_abstracts: string;
  max_fulltexts: string;
  token_budget: string;
}

interface RailProps {
  phase: Phase;
  runId: string | null;
  events: WaveFrame[];
  summary: RunSummary | null;
  error: string | null;
  form: FormState;
  onFormChange: (next: FormState) => void;
  onSubmit: (form: RunForm) => void;
  history: RunListItem[];
  onOpenRun: (runId: string) => void;
  onRetry: () => void;
  demo: DemoInfo | null;
}

function validate(form: FormState): string | null {
  const question = form.question.trim();
  if (!question) return 'Write a question before starting a run.';
  if (question.length > 2000) return 'Keep the question under 2,000 characters.';
  const years = [form.year_from, form.year_to].filter(Boolean).map(Number);
  if (years.some(y => !Number.isInteger(y) || y < 1900 || y > 2100)) return 'Years must be whole numbers between 1900 and 2100.';
  if (years.length === 2 && years[0] > years[1]) return 'The start year must not be after the end year.';
  if (!Number.isFinite(Number(form.max_abstracts)) || !Number.isFinite(Number(form.max_fulltexts)) || !Number.isFinite(Number(form.token_budget))) return 'Caps must be numbers.';
  if (Number(form.max_abstracts) < 1 || Number(form.max_abstracts) > 300) return 'Abstracts must be between 1 and 300.';
  if (Number(form.max_fulltexts) < 1 || Number(form.max_fulltexts) > 40) return 'Full texts must be between 1 and 40.';
  if (Number(form.token_budget) < 1000 || Number(form.token_budget) > 500000) return 'Token budget must be between 1,000 and 500,000.';
  return null;
}

const funnelStages: Array<[string, string]> = [
  ['identified', 'identified'],
  ['screened', 'screened'],
  ['eligible', 'eligible'],
  ['included', 'included'],
];

export function RunRail({ phase, runId, events, summary, error, form, onFormChange, onSubmit, history, onOpenRun, onRetry, demo }: RailProps) {
  const [validation, setValidation] = useState<string | null>(null);
  const busy = phase === 'connecting' || phase === 'live' || phase === 'reconnecting';
  const latest = events.at(-1);
  const liveText = latest && latest.kind === 'wave' ? latest.message : phase === 'completed' ? 'Run completed. Evidence is ready.' : error ?? 'Waiting for a run.';
  const funnel = summary?.prisma ?? {};
  const funnelMax = Math.max(1, ...funnelStages.map(pair => Number(funnel[pair[0]]) || 0));
  const counters = summary?.counters ?? {};
  const spend = summary?.spend ?? {};
  const bars = events.filter(e => e.kind === 'wave');
  const barMax = Math.max(1, ...bars.map(e => e.kind === 'wave' ? Math.max(...Object.values(e.counters).filter(v => typeof v === 'number')) as number : 0));

  function submit(event: FormEvent) {
    event.preventDefault();
    const problem = validate(form);
    setValidation(problem);
    if (problem) return;
    onSubmit({
      question: form.question.trim(),
      domain: form.domain || 'biomed',
      year_from: form.year_from ? Number(form.year_from) : null,
      year_to: form.year_to ? Number(form.year_to) : null,
      max_abstracts: Number(form.max_abstracts),
      max_fulltexts: Number(form.max_fulltexts),
      token_budget: Number(form.token_budget),
    });
  }

  const update = (key: keyof FormState, value: string) => onFormChange({ ...form, [key]: value });

  return (
    <aside className="rail" aria-label="Run controls and telemetry" role="region">
      <div className="rail-scroll">
        <section className="rail-section">
          <div className="section-heading"><h2>Ask the corpus</h2><span className="section-index">01</span></div>
          <form onSubmit={submit} noValidate>
            <label className="field-label" htmlFor="question">Research question</label>
            <textarea
              id="question"
              className="question-input"
              rows={3}
              value={form.question}
              maxLength={2000}
              onChange={e => update('question', e.target.value)}
              aria-invalid={validation ? true : undefined}
              aria-describedby={validation ? 'form-error' : 'question-help'}
              placeholder={demo?.question ?? 'What should the corpus settle?'}
            />
            {validation ? <p className="field-error" id="form-error">{validation}</p>
              : <p className="field-help" id="question-help">One question, one run. Quotes stay attached to their papers.</p>}

            <div className="field-row">
              <div>
                <label className="field-label" htmlFor="domain">Domain</label>
                <select id="domain" value={form.domain} onChange={e => update('domain', e.target.value)}>
                  <option value="biomed">biomed</option>
                  <option value="molecular_biology">molecular biology</option>
                  <option value="chemistry_materials">chemistry &amp; materials</option>
                  <option value="general_science">general science</option>
                </select>
              </div>
              <div>
                <label className="field-label" htmlFor="year-from">Year from</label>
                <input id="year-from" type="number" min={1900} max={2100} value={form.year_from} onChange={e => update('year_from', e.target.value)} />
              </div>
              <div>
                <label className="field-label" htmlFor="year-to">Year to</label>
                <input id="year-to" type="number" min={1900} max={2100} value={form.year_to} onChange={e => update('year_to', e.target.value)} />
              </div>
            </div>

            <details className="advanced">
              <summary>Advanced caps</summary>
              <div className="advanced-body">
                <label className="field-label" htmlFor="max-abstracts">Max abstracts</label>
                <input id="max-abstracts" type="number" min={1} max={300} value={form.max_abstracts} onChange={e => update('max_abstracts', e.target.value)} />
                <label className="field-label" htmlFor="max-fulltexts">Max full texts</label>
                <input id="max-fulltexts" type="number" min={1} max={40} value={form.max_fulltexts} onChange={e => update('max_fulltexts', e.target.value)} />
                <label className="field-label" htmlFor="token-budget">Token budget</label>
                <input id="token-budget" type="number" min={1000} max={500000} step={1000} value={form.token_budget} onChange={e => update('token_budget', e.target.value)} />
              </div>
            </details>

            <button className="run-button" type="submit" disabled={busy}>
              {busy ? 'Running…' : 'Run analysis'}
            </button>
            {runId ? <p className="run-id" data-testid="run-id">run {runId}</p> : <p className="run-id" data-testid="run-id">no run selected</p>}
          </form>
        </section>

        <section className="rail-section" aria-label="Wave telemetry">
          <div className="section-heading"><h2>Wave telemetry</h2><span className="section-index">02</span></div>
          <div className="wave-bars" aria-hidden="true">
            {[0, 1, 2].map(i => {
              const frame = bars[i];
              const value = frame && frame.kind === 'wave' ? Math.max(...Object.values(frame.counters).filter(v => typeof v === 'number')) as number : 0;
              return <span key={i} className={frame ? 'wave-bar on' : 'wave-bar'} style={{ height: String(Math.max(8, (value / barMax) * 100)) + '%' }} />;
            })}
          </div>
          <div className="telemetry-live" role="status" aria-live="polite" aria-atomic="true">
            {phase === 'reconnecting' ? 'Reconnecting…' : phase === 'offline' ? 'Offline — last known telemetry' : liveText}
          </div>
          {(phase === 'reconnecting' || phase === 'offline') && (
            <button className="text-button" type="button" onClick={onRetry}>Retry stream</button>
          )}
          {error && <p className="field-error" role="alert">{error}</p>}
          <ol className="wave-list">
            {bars.length === 0 && <li className="wave-empty">No wave events yet. Start a run to see the swarm work.</li>}
            {bars.map((frame, i) => (
              <li key={frame.stage + '-' + i} data-testid="wave-event">
                <span className="wave-mark" aria-hidden="true" />
                <span>{frame.kind === 'wave' ? frame.message : ''}</span>
              </li>
            ))}
          </ol>
        </section>

        <section className="rail-section" aria-label="PRISMA funnel">
          <div className="section-heading"><h2>PRISMA funnel</h2><span className="section-index">03</span></div>
          <div className="funnel">
            {funnelStages.map(pair => (
              <div className="funnel-row" key={pair[0]}>
                <span className="funnel-label">{pair[1]}</span>
                <span className="funnel-track"><span style={{ width: String(((Number(funnel[pair[0]]) || 0) / funnelMax) * 100) + '%' }} /></span>
                <b>{num(funnel[pair[0]])}</b>
              </div>
            ))}
          </div>
          <dl className="rail-stats">
            <div><dt>Tokens</dt><dd>{num(spend.tokens)}</dd></div>
            <div><dt>Est. USD</dt><dd>{typeof spend.estimated_usd === 'number' ? spend.estimated_usd.toFixed(2) : '—'}</dd></div>
            <div><dt>Resumed</dt><dd>{num(counters.resumed)}</dd></div>
            <div><dt>Rejected</dt><dd>{num(counters.rejections)}</dd></div>
          </dl>
        </section>

        <section className="rail-section" aria-label="Run history">
          <div className="section-heading"><h2>Run history</h2><span className="section-index">04</span></div>
          {history.length === 0 ? <p className="rail-quiet">No previous runs in this workspace.</p> : (
            <ul className="history-list">
              {history.map(run => (
                <li key={run.run_id}>
                  <button type="button" onClick={() => onOpenRun(run.run_id)} aria-current={run.run_id === runId ? 'true' : undefined}>
                    <span className="history-question">{run.question}</span>
                    <span className="history-meta">{run.status} · {run.created_at.slice(0, 10)}</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </section>
      </div>
    </aside>
  );
}
