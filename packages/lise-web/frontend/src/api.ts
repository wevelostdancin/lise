import type {
  AnswerResponse, BioResponse, ContextsResponse, DemoInfo, ExcerptResponse, FalsificationResponse,
  FeedbackList, FeedbackRecord, FeedbackVerdict,
  Health, ImportReport, Json, MatrixResponse, PrismaResponse, RunCreated, RunListItem,
  RunSummary, SearchKind, SearchResponse, Settings, SettingsPatch, SettingsTest, SetupStatus, UsageTotals, WaveFrame,
} from './types';
import { t } from './i18n';

declare const __LISE_MOCKS__: boolean;

/** Vite build-time constant; production builds contain no mock corpus. */
export const USE_MOCKS = __LISE_MOCKS__;

export class ApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
    this.name = 'ApiError';
  }
}

/** Human-readable text for the UI; never an alert() and never a raw stack. */
export function errorText(error: unknown): string {
  return error instanceof ApiError
    ? error.message
    : t('error.server');
}

function friendly(status: number, detail: unknown): string {
  const text = typeof detail === 'string' && detail.trim() ? detail : '';
  if (status === 404) return text || t('error.404');
  if (status === 403) return t('error.403');
  if (status === 409) return t('error.409');
  if (status === 422) return text || t('error.422');
  if (status >= 500) return t('error.500');
  return text || t('error.generic');
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, init);
  } catch {
    throw new ApiError(t('error.server'), 0);
  }
  if (!response.ok) {
    let detail: unknown = null;
    try { detail = (await response.json() as { detail?: unknown }).detail; } catch { /* non-JSON error */ }
    throw new ApiError(friendly(response.status, detail), response.status);
  }
  return response.json() as Promise<T>;
}

export interface RunForm {
  question: string;
  domain: string;
  year_from: number | null;
  year_to: number | null;
  max_abstracts: number;
  max_fulltexts: number;
  token_budget: number;
  paper_ids?: string[];
}

export const api = {
  async health(): Promise<Health> {
    if (USE_MOCKS) return (await import('./mocks/demo')).health;
    return request<Health>('/api/health');
  },
  async healthDeep(): Promise<Health> {
    if (USE_MOCKS) return (await import('./mocks/demo')).healthDeep;
    return request<Health>('/api/health?deep=1');
  },
  async demo(): Promise<DemoInfo> {
    if (USE_MOCKS) return (await import('./mocks/demo')).demoInfo;
    return request<DemoInfo>('/api/demo');
  },
  async runs(): Promise<{ runs: RunListItem[] }> {
    if (USE_MOCKS) return { runs: (await import('./mocks/demo')).runs };
    return request<{ runs: RunListItem[] }>('/api/runs');
  },
  async createRun(form: RunForm): Promise<RunCreated> {
    if (USE_MOCKS) return (await import('./mocks/demo')).runCreated;
    return request<RunCreated>('/api/runs', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify(form),
    });
  },
  async summary(runId: string): Promise<RunSummary> {
    if (USE_MOCKS) return (await import('./mocks/demo')).summary;
    return request<RunSummary>('/api/runs/' + encodeURIComponent(runId));
  },
  async matrix(runId: string, evidence: 'all' | 'full_text'): Promise<MatrixResponse> {
    if (USE_MOCKS) return (await import('./mocks/demo')).matrix(evidence);
    return request<MatrixResponse>('/api/runs/' + encodeURIComponent(runId) + '/matrix?evidence=' + evidence);
  },
  async contexts(runId: string): Promise<ContextsResponse> {
    if (USE_MOCKS) return (await import('./mocks/demo')).contexts;
    return request<ContextsResponse>('/api/runs/' + encodeURIComponent(runId) + '/contexts');
  },
  async falsification(runId: string): Promise<FalsificationResponse> {
    if (USE_MOCKS) return (await import('./mocks/demo')).falsification;
    return request<FalsificationResponse>('/api/runs/' + encodeURIComponent(runId) + '/falsification');
  },
  async prisma(runId: string): Promise<PrismaResponse> {
    if (USE_MOCKS) return (await import('./mocks/demo')).prisma;
    return request<PrismaResponse>('/api/runs/' + encodeURIComponent(runId) + '/prisma');
  },
  async bio(runId: string): Promise<BioResponse> {
    if (USE_MOCKS) return (await import('./mocks/demo')).bio;
    return request<BioResponse>('/api/runs/' + encodeURIComponent(runId) + '/bio');
  },
  async answer(runId: string): Promise<AnswerResponse> {
    if (USE_MOCKS) return (await import('./mocks/demo')).answerFor(runId);
    return request<AnswerResponse>('/api/runs/' + encodeURIComponent(runId) + '/answer');
  },
  async search(query: string, kind: SearchKind, limit = 20): Promise<SearchResponse> {
    const trimmed = query.trim();
    if (!trimmed) throw new ApiError(t('error.search.empty'), 422);
    if (kind !== 'claims' && kind !== 'papers') throw new ApiError(t('error.search.kind'), 422);
    if (USE_MOCKS) return (await import('./mocks/demo')).search(trimmed, kind, limit);
    const params = new URLSearchParams({ q: trimmed, kind, limit: String(limit) });
    return request<SearchResponse>('/api/search?' + params.toString());
  },
  async zoom(runId: string, focusQuery: string, maxBlocks = 10): Promise<{ run_id: string; status: string }> {
    if (USE_MOCKS) return (await import('./mocks/demo')).zoom(focusQuery);
    return request<{ run_id: string; status: string }>(
      '/api/runs/' + encodeURIComponent(runId) + '/zoom',
      {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ focus_query: focusQuery, max_blocks: maxBlocks }),
      },
    );
  },
  async excerpt(paperId: string, start: number, end: number, pad = 160): Promise<ExcerptResponse> {
    if (USE_MOCKS) {
      const value = (await import('./mocks/demo')).getExcerpt(paperId, start, end, pad);
      return value ? value : Promise.reject(new ApiError(t('error.excerpt'), 400));
    }
    const q = new URLSearchParams({ start: String(start), end: String(end), pad: String(pad) });
    return request<ExcerptResponse>('/api/papers/' + encodeURIComponent(paperId) + '/excerpt?' + q);
  },
  /** The note is optional: an empty field is omitted, not sent as ''. */
  async sendFeedback(claimId: string, verdict: FeedbackVerdict, note?: string): Promise<FeedbackRecord> {
    const trimmed = note?.trim() ? note.trim() : undefined;
    if (USE_MOCKS) return (await import('./mocks/demo')).sendFeedback(claimId, verdict, trimmed);
    return request<FeedbackRecord>('/api/claims/' + encodeURIComponent(claimId) + '/feedback', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify(trimmed ? { verdict, note: trimmed } : { verdict }),
    });
  },
  async runFeedback(runId: string): Promise<FeedbackList> {
    if (USE_MOCKS) return (await import('./mocks/demo')).runFeedback(runId);
    return request<FeedbackList>('/api/runs/' + encodeURIComponent(runId) + '/feedback');
  },
  async bibtex(runId: string): Promise<string> {
    if (USE_MOCKS) return (await import('./mocks/demo')).bibtex;
    const response = await fetch('/api/runs/' + encodeURIComponent(runId) + '/bibtex');
    if (!response.ok) throw new ApiError(t('error.bibtex'), response.status);
    return response.text();
  },
  async pack(runId: string): Promise<Blob> {
    if (USE_MOCKS) return new Blob([(await import('./mocks/demo')).packBytes], { type: 'application/gzip' });
    const response = await fetch('/api/runs/' + encodeURIComponent(runId) + '/pack');
    if (!response.ok) throw new ApiError(t('error.pack'), response.status);
    return response.blob();
  },
  async settings(): Promise<Settings> {
    if (USE_MOCKS) return (await import('./mocks/demo')).settings;
    return request<Settings>('/api/settings');
  },
  async saveSettings(patch: SettingsPatch): Promise<Settings> {
    if (USE_MOCKS) return (await import('./mocks/demo')).saveSettings(patch);
    return request<Settings>('/api/settings', {
      method: 'PUT',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify(patch),
    });
  },
  async testSettings(): Promise<SettingsTest> {
    if (USE_MOCKS) return (await import('./mocks/demo')).settingsTest;
    return request<SettingsTest>('/api/settings/test', { method: 'POST' });
  },
  async setupStatus(): Promise<SetupStatus> {
    if (USE_MOCKS) return (await import('./mocks/demo')).setupStatus;
    return request<SetupStatus>('/api/setup/status');
  },
  async importPack(path: string): Promise<ImportReport> {
    if (USE_MOCKS) return (await import('./mocks/demo')).importPack(path);
    return request<ImportReport>('/api/setup/import', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ path }),
    });
  },
  async cancelRun(runId: string): Promise<{ run_id: string; status: string; stopped?: string } | null> {
    if (USE_MOCKS) return (await import('./mocks/demo')).cancelRun();
    const response = await fetch('/api/runs/' + encodeURIComponent(runId), { method: 'DELETE' });
    if (response.status === 204) return null;
    if (!response.ok) throw new ApiError(friendly(response.status, null), response.status);
    return response.json() as Promise<{ run_id: string; status: string; stopped?: string }>;
  },
};

export interface StreamHandlers {
  onWave(frame: WaveFrame & { kind: 'wave' }, id: string): void;
  /** Cumulative tokens: the last frame equals the finished run's spend. */
  onUsage(usage: UsageTotals): void;
  onDone(frame: Extract<WaveFrame, { kind: 'done' }>): void;
  onErrorFrame(detail: string): void;
  onTransportError(): void;
}

/** Opens one stream; the returned function always disconnects it. */
export function subscribe(runId: string, handlers: StreamHandlers, lastId = ''): () => void {
  if (USE_MOCKS) {
    let stopped = false;
    let timers: number[] = [];
    void import('./mocks/demo').then(fx => {
      if (stopped) return;
      timers = fx.events.map((frame, index) => window.setTimeout(() => {
        if (frame.kind === 'wave') handlers.onWave(frame, String(index + 1));
        else if (frame.kind === 'usage') handlers.onUsage(frame);
        else if (frame.kind === 'done') handlers.onDone(frame);
        else handlers.onErrorFrame(frame.detail);
      }, 120 * (index + 1)));
    });
    return () => { stopped = true; timers.forEach(window.clearTimeout); };
  }
  const query = lastId ? '?last_event_id=' + encodeURIComponent(lastId) : '';
  const source = new EventSource('/api/runs/' + encodeURIComponent(runId) + '/events' + query);
  source.addEventListener('wave', event => {
    const message = event as MessageEvent<string>;
    try {
      const data = JSON.parse(message.data) as Record<string, unknown>;
      handlers.onWave({
        kind: 'wave',
        stage: String(data.stage ?? ''),
        message: String(data.message ?? ''),
        counters: (data.counters ?? {}) as Record<string, Json>,
      }, message.lastEventId);
    } catch { /* a malformed frame is ignored; the stream stays live */ }
  });
  source.addEventListener('usage', event => {
    try {
      const data = JSON.parse((event as MessageEvent<string>).data) as Record<string, unknown>;
      handlers.onUsage({
        prompt_tokens: Number(data.prompt_tokens ?? 0),
        completion_tokens: Number(data.completion_tokens ?? 0),
        extractor_calls: Number(data.extractor_calls ?? 0),
      });
    } catch { /* a malformed frame is ignored; the stream stays live */ }
  });
  source.addEventListener('done', event => {
    try { handlers.onDone(JSON.parse((event as MessageEvent<string>).data) as Extract<WaveFrame, { kind: 'done' }>); }
    catch { handlers.onErrorFrame(t('run.error.unreadable')); }
  });
  source.addEventListener('error', event => {
    if ('data' in event && typeof (event as MessageEvent<string>).data === 'string') {
      try {
        const data = JSON.parse((event as MessageEvent<string>).data) as { detail?: string; message?: string };
        handlers.onErrorFrame(data.detail ?? data.message ?? t('run.error.default'));
      } catch { handlers.onErrorFrame(t('run.error.default')); }
      return;
    }
    handlers.onTransportError();
  });
  return () => source.close();
}
