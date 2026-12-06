import { useState, type FormEvent } from 'react';
import type { RunForm } from '../api';
import type { Phase } from '../hooks/useRun';
import type { DemoInfo, RunListItem, RunSummary, UsageTotals, WaveFrame } from '../types';
import { num, plural, runStatusLabel } from './Common';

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

function validate(form: FormState): string | null {
  const question = form.question.trim();
  if (!question) return 'Напишите вопрос перед запуском.';
  if (question.length > 2000) return 'Вопрос должен быть короче 2 000 символов.';
  const years = [form.year_from, form.year_to].filter(Boolean).map(Number);
  if (years.some(y => !Number.isInteger(y) || y < 1900 || y > 2100)) return 'Год — целое число от 1900 до 2100.';
  if (years.length === 2 && years[0] > years[1]) return 'Начальный год не должен быть позже конечного.';
  if (!Number.isFinite(Number(form.max_abstracts)) || !Number.isFinite(Number(form.max_fulltexts)) || !Number.isFinite(Number(form.token_budget))) return 'Лимиты должны быть числами.';
  if (Number(form.max_abstracts) < 1 || Number(form.max_abstracts) > 300) return 'Абстракты: от 1 до 300.';
  if (Number(form.max_fulltexts) < 1 || Number(form.max_fulltexts) > 40) return 'Полные тексты: от 1 до 40.';
  if (Number(form.token_budget) < 1000 || Number(form.token_budget) > 500000) return 'Бюджет токенов: от 1 000 до 500 000.';
  return null;
}

const funnelStages: Array<[string, string]> = [
  ['identified', 'найдено'],
  ['screened', 'отобрано'],
  ['eligible', 'подходящих'],
  ['included', 'включено'],
];

type WordForms = [string, string, string];

interface WaveStep {
  stage: string;
  index: string;
  label: string;
  countKey: string;
  secondary: Array<[string, WordForms]>;
}

const waveSteps: WaveStep[] = [
  { stage: 'wave_0_pool', index: '0', label: 'Волна 0 · пул', countKey: 'pool', secondary: [] },
  { stage: 'wave_1_abstract_map', index: '1', label: 'Волна 1 · абстракты', countKey: 'papers', secondary: [['claims', ['утверждение', 'утверждения', 'утверждений']]] },
  { stage: 'wave_2_deep_delta', index: '2', label: 'Волна 2 · полные тексты', countKey: 'papers', secondary: [['claims', ['утверждение', 'утверждения', 'утверждений']], ['contexts', ['контекст', 'контекста', 'контекстов']], ['zoom_claims', ['zoom\u2011утверждение', 'zoom\u2011утверждения', 'zoom\u2011утверждений']]] },
];

function countersOf(frame: WaveFrame | undefined): Record<string, number> {
  return frame && frame.kind === 'wave' ? frame.counters as Record<string, number> : {};
}

const secondaryLabels: Record<string, string> = {
  claims: 'утверждений',
  contexts: 'контекстов',
  zoom_claims: 'zoom\u2011утверждений',
};

function secondaryText(frame: WaveFrame | undefined, step: WaveStep): string {
  const counters = countersOf(frame);
  return step.secondary
    .filter(([key]) => typeof counters[key] === 'number' && counters[key] > 0)
    .map(([key]) => (secondaryLabels[key] ?? key) + ': ' + num(counters[key]))
    .join(', ');
}

function localizedWave(frame: WaveFrame | undefined, step: WaveStep | undefined): string {
  if (!frame || !step) return 'Ожидание волны.';
  const counters = countersOf(frame);
  const count = counters[step.countKey];
  const noun = step.countKey === 'papers'
    ? ' ' + plural(count || 0, ['статья', 'статьи', 'статей'])
    : '';
  const extra = secondaryText(frame, step);
  return step.label + ': ' + num(count) + noun + (extra ? ' · ' + extra : '');
}

export function RunRail({ phase, runId, events, summary, error, form, onFormChange, onSubmit, history, onOpenRun, onRetry, onCancel, usage, demo }: RailProps) {
  const [validation, setValidation] = useState<string | null>(null);
  const busy = phase === 'connecting' || phase === 'live' || phase === 'reconnecting';
  const latest = events.at(-1);
  const currentStage = latest && latest.kind === 'wave' ? latest.stage : '';
  const latestStep = waveSteps.find(step => step.stage === currentStage);
  const liveText = phase === 'completed' ? 'Запуск завершён. Доказательства готовы.'
    : phase === 'cancelled' ? 'Запуск остановлен. Потраченные токены сохранены.'
      : error ?? 'Ожидание запуска.';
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
    <aside className="rail" aria-label="Управление запуском и телеметрия" role="region">
      <div className="rail-scroll">
        <section className="rail-section">
          <div className="section-heading"><h2>Вопрос к корпусу</h2><span className="section-index">01</span></div>
          <form onSubmit={submit} noValidate>
            <label className="field-label" htmlFor="question">Вопрос исследования</label>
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
              placeholder={demo?.question ?? 'Что должен ответить корпус?'}
            />
            {validation ? <p className="field-error" id="form-error" data-testid="form-error">{validation}</p>
              : <p className="field-help" id="question-help">Один вопрос — один запуск. Цитаты остаются привязанными к статьям.</p>}

            <div className="field-row">
              <div>
                <label className="field-label" htmlFor="domain">Домен</label>
                <select id="domain" value={form.domain} onChange={e => update('domain', e.target.value)}>
                  <option value="biomed">biomed</option>
                  <option value="molecular_biology">molecular biology</option>
                  <option value="chemistry_materials">chemistry &amp; materials</option>
                  <option value="general_science">general science</option>
                </select>
              </div>
              <div>
                <label className="field-label" htmlFor="year-from">Год от</label>
                <input id="year-from" type="number" min={1900} max={2100} value={form.year_from} onChange={e => update('year_from', e.target.value)} />
              </div>
              <div>
                <label className="field-label" htmlFor="year-to">Год до</label>
                <input id="year-to" type="number" min={1900} max={2100} value={form.year_to} onChange={e => update('year_to', e.target.value)} />
              </div>
            </div>

            <details className="advanced">
              <summary>Дополнительные лимиты</summary>
              <p className="advanced-help">Ограничения выборки и бюджет токенов</p>
              <div className="advanced-body">
                <label className="field-label" htmlFor="max-abstracts">Макс. абстрактов</label>
                <input id="max-abstracts" type="number" min={1} max={300} value={form.max_abstracts} onChange={e => update('max_abstracts', e.target.value)} />
                <label className="field-label" htmlFor="max-fulltexts">Макс. полных текстов</label>
                <input id="max-fulltexts" type="number" min={1} max={40} value={form.max_fulltexts} onChange={e => update('max_fulltexts', e.target.value)} />
                <label className="field-label" htmlFor="token-budget">Бюджет токенов</label>
                <input id="token-budget" type="number" min={1000} max={500000} step={1000} value={form.token_budget} onChange={e => update('token_budget', e.target.value)} />
              </div>
            </details>

            <button className="run-button" type="submit" data-testid="run-button" disabled={busy}>
              {busy
                ? (latestStep ? 'Выполняется · ' + latestStep.label : 'Выполняется · ожидание волны')
                : 'Запустить анализ'}
            </button>
            {busy && (
              <button className="stop-button" type="button" data-testid="run-stop" onClick={onCancel}>
                Остановить запуск
              </button>
            )}
            <p className="run-id" data-testid="run-id">{runId ? 'запуск ' + runId : 'запуск не выбран'}</p>
          </form>
        </section>

        <section className="rail-section" aria-label="Телеметрия волн">
          <div className="section-heading"><h2>Телеметрия волн</h2><span className="section-index">02</span></div>
          <ol className="wave-steps">
            {waveSteps.map(step => {
              const frame = waves.find(e => e.kind === 'wave' && e.stage === step.stage);
              const counters = countersOf(frame);
              const state = currentStage === step.stage ? 'current' : currentStage && frame ? 'done' : 'pending';
              return (
                <li key={step.stage} className={'wave-step ' + state} {...(state === 'current' ? { 'data-testid': 'wave-step-current' } : {})}>
                  <span className="wave-step-index" aria-hidden="true">{step.index}</span>
                  <span className="wave-step-label">{step.label}</span>
                  <b>{num(counters[step.countKey])}</b>
                  {step.secondary.length > 0 && (
                    <span className="wave-step-detail">{secondaryText(frame, step)}</span>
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
            {phase === 'reconnecting' ? 'Переподключение…'
              : phase === 'offline' ? 'Не в сети — последняя известная телеметрия'
                : phase === 'completed' || phase === 'cancelled' ? liveText
                  : localizedWave(latest, latestStep)}
          </div>
          {(phase === 'reconnecting' || phase === 'offline') && (
            <button className="text-button" type="button" onClick={onRetry}>Повторить подключение</button>
          )}
          {error && <p className="field-error" role="alert">{error}</p>}
        </section>

        <section className="rail-section" aria-label="Воронка отбора">
          <div className="section-heading"><h2>Воронка отбора</h2><span className="section-index">03</span></div>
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
            <div data-testid="spend-tokens"><dt>Токены</dt><dd>{num(tokens)}</dd></div>
            <div data-testid="spend-extractor"><dt>Вызовов экстрактора</dt><dd>{num(extractorCalls)}</dd></div>
            <div data-testid="spend-resumed"><dt>Возобновлено статей</dt><dd>{num(spend.resumed_papers)}</dd></div>
            <div data-testid="spend-rejected"><dt>Отклонено утверждений</dt><dd>{num(spend.rejected_claims)}</dd></div>
            {busy && (
              <div data-testid="spend-live">
                <dt>Токены сейчас</dt>
                <dd>{num(usage.prompt_tokens + usage.completion_tokens)}</dd>
              </div>
            )}
          </dl>
        </section>

        <section className="rail-section" aria-label="История запусков">
          <div className="section-heading"><h2>История запусков</h2><span className="section-index">04</span></div>
          {history.length === 0 ? <p className="rail-quiet">В этом рабочем месте ещё нет запусков.</p> : (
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
