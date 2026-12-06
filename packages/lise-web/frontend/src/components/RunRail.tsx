import { useState, type FormEvent } from 'react';
import type { RunForm } from '../api';
import type { Phase } from '../hooks/useRun';
import type { DemoInfo, RunListItem, RunSummary, UsageTotals, WaveFrame } from '../types';
import { num, runStatusLabel } from './Common';
import { useI18n, type I18nValue, type Key } from '../i18n';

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
  onCancel: () => void;
  usage: UsageTotals;
  demo: DemoInfo | null;
}

function validate(form: FormState, t: I18nValue['t']): string | null {
  const question = form.question.trim();
  if (!question) return t('validation.empty');
  if (question.length > 2000) return t('validation.long');
  const years = [form.year_from, form.year_to].filter(Boolean).map(Number);
  if (years.some(y => !Number.isInteger(y) || y < 1900 || y > 2100)) return t('validation.year');
  if (years.length === 2 && years[0] > years[1]) return t('validation.year.order');
  if (!Number.isFinite(Number(form.max_abstracts)) || !Number.isFinite(Number(form.max_fulltexts)) || !Number.isFinite(Number(form.token_budget))) return t('validation.limits');
  if (Number(form.max_abstracts) < 1 || Number(form.max_abstracts) > 300) return t('validation.abstracts');
  if (Number(form.max_fulltexts) < 1 || Number(form.max_fulltexts) > 40) return t('validation.fulltexts');
  if (Number(form.token_budget) < 1000 || Number(form.token_budget) > 500000) return t('validation.budget');
  return null;
}

const funnelStages: Array<[string, Key]> = [
  ['identified', 'rail.funnel.identified'],
  ['screened', 'rail.funnel.screened'],
  ['eligible', 'rail.funnel.eligible'],
  ['included', 'rail.funnel.included'],
];

interface WaveStep {
  stage: string;
  index: string;
  labelKey: Key;
  countKey: string;
  secondary: Array<[string, Key]>;
}

const waveSteps: WaveStep[] = [
  { stage: 'wave_0_pool', index: '0', labelKey: 'rail.wave.0', countKey: 'pool', secondary: [] },
  { stage: 'wave_1_abstract_map', index: '1', labelKey: 'rail.wave.1', countKey: 'papers', secondary: [['claims', 'plural.claim.many']] },
  { stage: 'wave_2_deep_delta', index: '2', labelKey: 'rail.wave.2', countKey: 'papers', secondary: [['claims', 'plural.claim.many'], ['contexts', 'plural.context.many'], ['zoom_claims', 'plural.zoom_claim.many']] },
];

function countersOf(frame: WaveFrame | undefined): Record<string, number> {
  return frame && frame.kind === 'wave' ? frame.counters as Record<string, number> : {};
}

function secondaryText(frame: WaveFrame | undefined, step: WaveStep, t: I18nValue['t']): string {
  const counters = countersOf(frame);
  return step.secondary
    .filter(([key]) => typeof counters[key] === 'number' && counters[key] > 0)
    .map(([key, labelKey]) => t('rail.wave.detail', { label: t(labelKey), count: num(counters[key]) }))
    .join(', ');
}

function localizedWave(frame: WaveFrame | undefined, step: WaveStep | undefined, t: I18nValue['t'], p: I18nValue['p']): string {
  if (!frame || !step) return t('rail.wave.wait');
  const counters = countersOf(frame);
  const count = counters[step.countKey];
  const noun = step.countKey === 'papers'
    ? ' ' + p(count || 0, 'plural.article.one', 'plural.article.few', 'plural.article.many')
    : '';
  const extra = secondaryText(frame, step, t);
  return t('rail.wave.detail', { label: t(step.labelKey) + noun, count: num(count) }) + (extra ? ' · ' + extra : '');
}

export function RunRail({ phase, runId, events, summary, error, form, onFormChange, onSubmit, history, onOpenRun, onRetry, onCancel, usage, demo }: RailProps) {
  const { t, p } = useI18n();
  const [validation, setValidation] = useState<string | null>(null);
  const busy = phase === 'connecting' || phase === 'live' || phase === 'reconnecting';
  const latest = events.at(-1);
  const currentStage = latest && latest.kind === 'wave' ? latest.stage : '';
  const latestStep = waveSteps.find(step => step.stage === currentStage);
  const liveText = phase === 'completed' ? t('rail.completed')
    : phase === 'cancelled' ? t('rail.cancelled')
      : error ?? t('rail.waiting');
  const funnel = summary?.prisma ?? {};
  const funnelMax = Math.max(1, ...funnelStages.map(pair => Number(funnel[pair[0]]) || 0));
  const spend = summary?.spend ?? {};
  // The manifest is the final word for a completed run. A cancelled or failed
  // run has no manifest, and then the live counter is the only true number:
  // showing zero there would hide tokens that were really spent.
  const spendLive = summary?.spend_live;
  const prompt = Number(spend.prompt_tokens) || 0;
  const completion = Number(spend.completion_tokens) || 0;
  const livePrompt = Number(spendLive?.prompt_tokens) || usage.prompt_tokens || 0;
  const liveCompletion = Number(spendLive?.completion_tokens) || usage.completion_tokens || 0;
  const tokens = prompt + completion || livePrompt + liveCompletion;
  const extractorCalls = Number(spend.extractor_calls) || Number(spendLive?.extractor_calls) || usage.extractor_calls;
  const waves = events.filter(e => e.kind === 'wave');

  function submit(event: FormEvent) {
    event.preventDefault();
    const problem = validate(form, t);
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
    <aside className="rail" aria-label={t('rail.aria')} role="region">
      <div className="rail-scroll">
        <section className="rail-section">
          <div className="section-heading"><h2>{t('rail.section.question')}</h2><span className="section-index">01</span></div>
          <form onSubmit={submit} noValidate>
            <label className="field-label" htmlFor="question">{t('rail.question.label')}</label>
            <textarea
              id="question"
              className="question-input"
              data-testid="question-input"
              rows={3}
              value={form.question}
              maxLength={2000}
              onChange={e => update('question', e.target.value)}
              aria-invalid={validation ? true : undefined}
              aria-describedby={validation ? 'form-error' : 'question-help'}
              placeholder={demo?.question ?? t('rail.question.placeholder')}
            />
            {validation ? <p className="field-error" id="form-error" data-testid="form-error">{validation}</p>
              : <p className="field-help" id="question-help">{t('rail.question.help')}</p>}

            <div className="field-row">
              <div>
                <label className="field-label" htmlFor="domain">{t('rail.domain')}</label>
                <select id="domain" value={form.domain} onChange={e => update('domain', e.target.value)}>
                  <option value="biomed">biomed</option>
                  <option value="molecular_biology">molecular biology</option>
                  <option value="chemistry_materials">chemistry &amp; materials</option>
                  <option value="general_science">general science</option>
                </select>
              </div>
              <div>
                <label className="field-label" htmlFor="year-from">{t('rail.year.from')}</label>
                <input id="year-from" type="number" min={1900} max={2100} value={form.year_from} onChange={e => update('year_from', e.target.value)} />
              </div>
              <div>
                <label className="field-label" htmlFor="year-to">{t('rail.year.to')}</label>
                <input id="year-to" type="number" min={1900} max={2100} value={form.year_to} onChange={e => update('year_to', e.target.value)} />
              </div>
            </div>

            <details className="advanced">
              <summary>{t('rail.advanced')}</summary>
              <p className="advanced-help">{t('rail.advanced.help')}</p>
              <div className="advanced-body">
                <label className="field-label" htmlFor="max-abstracts">{t('rail.max.abstracts')}</label>
                <input id="max-abstracts" type="number" min={1} max={300} value={form.max_abstracts} onChange={e => update('max_abstracts', e.target.value)} />
                <label className="field-label" htmlFor="max-fulltexts">{t('rail.max.fulltexts')}</label>
                <input id="max-fulltexts" type="number" min={1} max={40} value={form.max_fulltexts} onChange={e => update('max_fulltexts', e.target.value)} />
                <label className="field-label" htmlFor="token-budget">{t('rail.budget')}</label>
                <input id="token-budget" type="number" min={1000} max={500000} step={1000} value={form.token_budget} onChange={e => update('token_budget', e.target.value)} />
              </div>
            </details>

            <button className="run-button" type="submit" data-testid="run-button" disabled={busy}>
              {busy
                ? (latestStep ? t('rail.running', { label: t(latestStep.labelKey) }) : t('rail.running.wait'))
                : t('rail.run')}
            </button>
            {busy && (
              <button className="stop-button" type="button" data-testid="run-stop" onClick={onCancel}>
                {t('rail.stop')}
              </button>
            )}
            <p className="run-id" data-testid="run-id">{runId ? t('run.id', { id: runId }) : t('run.id.none')}</p>
          </form>
        </section>

        <section className="rail-section" aria-label={t('rail.telemetry')}>
          <div className="section-heading"><h2>{t('rail.telemetry')}</h2><span className="section-index">02</span></div>
          <ol className="wave-steps">
            {waveSteps.map(step => {
              const frame = waves.find(e => e.kind === 'wave' && e.stage === step.stage);
              const counters = countersOf(frame);
              const state = currentStage === step.stage ? 'current' : currentStage && frame ? 'done' : 'pending';
              return (
                <li key={step.stage} className={'wave-step ' + state} {...(state === 'current' ? { 'data-testid': 'wave-step-current' } : {})}>
                  <span className="wave-step-index" aria-hidden="true">{step.index}</span>
                  <span className="wave-step-label">{t(step.labelKey)}</span>
                  <b>{num(counters[step.countKey])}</b>
                  {step.secondary.length > 0 && (
                    <span className="wave-step-detail">{secondaryText(frame, step, t)}</span>
                  )}
                </li>
              );
            })}
          </ol>
          <div
            className={'telemetry-live' + (phase === 'completed' || phase === 'cancelled' ? ' sr-only' : '')}
            role="status"
            aria-live="polite"
            aria-atomic="true"
            data-testid="telemetry-live"
          >
            {phase === 'reconnecting' ? t('rail.reconnect')
              : phase === 'offline' ? t('rail.offline')
                : phase === 'completed' || phase === 'cancelled' ? liveText
                  : localizedWave(latest, latestStep, t, p)}
          </div>
          {(phase === 'reconnecting' || phase === 'offline') && (
            <button className="text-button" type="button" onClick={onRetry}>{t('rail.retry')}</button>
          )}
          {error && <p className="field-error" role="alert">{error}</p>}
        </section>

        <section className="rail-section" aria-label={t('rail.funnel')}>
          <div className="section-heading"><h2>{t('rail.funnel')}</h2><span className="section-index">03</span></div>
          <div className="funnel">
            {funnelStages.map(pair => (
              <div className="funnel-row" key={pair[0]}>
                <span className="funnel-label">{t(pair[1])}</span>
                <span className="funnel-track"><span style={{ width: String(((Number(funnel[pair[0]]) || 0) / funnelMax) * 100) + '%' }} /></span>
                <b>{num(funnel[pair[0]])}</b>
              </div>
            ))}
          </div>
          <dl className="rail-stats">
            <div data-testid="spend-tokens"><dt>{t('rail.tokens')}</dt><dd>{num(tokens)}</dd></div>
            <div data-testid="spend-extractor"><dt>{t('rail.extractor')}</dt><dd>{num(extractorCalls)}</dd></div>
            <div data-testid="spend-resumed"><dt>{t('rail.resumed')}</dt><dd>{num(spend.resumed_papers)}</dd></div>
            <div data-testid="spend-rejected"><dt>{t('rail.rejected')}</dt><dd>{num(spend.rejected_claims)}</dd></div>
            {busy && (
              <div data-testid="spend-live">
                <dt>{t('rail.tokens.now')}</dt>
                <dd>{num(usage.prompt_tokens + usage.completion_tokens)}</dd>
              </div>
            )}
          </dl>
        </section>

        <section className="rail-section" aria-label={t('rail.history')}>
          <div className="section-heading"><h2>{t('rail.history')}</h2><span className="section-index">04</span></div>
          {history.length === 0 ? <p className="rail-quiet">{t('rail.history.empty')}</p> : (
            <ul className="history-list">
              {history.map(run => (
                <li key={run.run_id}>
                  <button type="button" onClick={() => onOpenRun(run.run_id)} aria-current={run.run_id === runId ? 'true' : undefined}>
                    <span className="history-question">{run.question}</span>
                    <span className="history-meta">{runStatusLabel(run.status)} · {run.created_at.slice(0, 10)}</span>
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
