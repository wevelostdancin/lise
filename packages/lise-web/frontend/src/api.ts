import * as fx from './mocks/demo';
import type {
  BioResponse, ContextsResponse, DemoInfo, ExcerptResponse, FalsificationResponse,
  Health, Json, MatrixResponse, PrismaResponse, RunCreated, RunListItem, RunSummary, WaveFrame,
} from './types';

/** Vite build-time flag. Production builds always use the real API. */
export const USE_MOCKS = import.meta.env.VITE_USE_MOCKS === '1';

export class ApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
    this.name = 'ApiError';
  }
}

function friendly(status: number, detail: unknown): string {
  const text = typeof detail === 'string' && detail.trim() ? detail : '';
  if (status === 404) return text || 'The requested resource was not found.';
  if (status === 409) return 'The stored artifact does not match its digest. Provenance cannot be shown.';
  if (status >= 500) return 'The server could not complete this request. Try again.';
  return text || 'The request was rejected. Check the form and try again.';
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, init);
  } catch {
    throw new ApiError('The server is unreachable. Check the connection and retry.', 0);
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
  health(): Promise<Health> {
    return USE_MOCKS ? Promise.resolve(fx.health) : request<Health>('/api/health');
  },
  demo(): Promise<DemoInfo> {
    return USE_MOCKS ? Promise.resolve(fx.demoInfo) : request<DemoInfo>('/api/demo');
  },
  runs(): Promise<{ runs: RunListItem[] }> {
    return USE_MOCKS ? Promise.resolve({ runs: fx.runs }) : request<{ runs: RunListItem[] }>('/api/runs');
  },
  createRun(form: RunForm): Promise<RunCreated> {
    if (USE_MOCKS) return Promise.resolve(fx.runCreated);
    return request<RunCreated>('/api/runs', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify(form),
    });
  },
  summary(runId: string): Promise<RunSummary> {
    return USE_MOCKS ? Promise.resolve(fx.summary) : request<RunSummary>(`/api/runs/${encodeURIComponent(runId)}`);
  },
  matrix(runId: string, evidence: 'all' | 'full_text'): Promise<MatrixResponse> {
    if (USE_MOCKS) return Promise.resolve(fx.matrix(evidence));
    return request<MatrixResponse>(`/api/runs/${encodeURIComponent(runId)}/matrix?evidence=${evidence}`);
  },
  contexts(runId: string): Promise<ContextsResponse> {
    return USE_MOCKS ? Promise.resolve(fx.contexts) : request<ContextsResponse>(`/api/runs/${encodeURIComponent(runId)}/contexts`);
  },
  falsification(runId: string): Promise<FalsificationResponse> {
    return USE_MOCKS ? Promise.resolve(fx.falsification) : request<FalsificationResponse>(`/api/runs/${encodeURIComponent(runId)}/falsification`);
  },
  prisma(runId: string): Promise<PrismaResponse> {
    return USE_MOCKS ? Promise.resolve(fx.prisma) : request<PrismaResponse>(`/api/runs/${encodeURIComponent(runId)}/prisma`);
  },
  bio(runId: string): Promise<BioResponse> {
    return USE_MOCKS ? Promise.resolve(fx.bio) : request<BioResponse>(`/api/runs/${encodeURIComponent(runId)}/bio`);
  },
  excerpt(paperId: string, start: number, end: number, pad = 160): Promise<ExcerptResponse> {
    if (USE_MOCKS) {
      const value = fx.getExcerpt(paperId, start, end, pad);
      return value ? Promise.resolve(value) : Promise.reject(new ApiError('Provenance unavailable for this span.', 400));
    }
    const q = new URLSearchParams({ start: String(start), end: String(end), pad: String(pad) });
    return request<ExcerptResponse>(`/api/papers/${encodeURIComponent(paperId)}/excerpt?${q}`);
  },
  async bibtex(topicId: string): Promise<string> {
    if (USE_MOCKS) return fx.bibtex;
    const response = await fetch(`/api/topics/${encodeURIComponent(topicId)}/bibtex`);
    if (!response.ok) throw new ApiError('BibTeX export is unavailable.', response.status);
    return response.text();
  },
  async pack(topicId: string): Promise<Blob> {
    if (USE_MOCKS) return new Blob([fx.packBytes], { type: 'application/gzip' });
    const response = await fetch(`/api/topics/${encodeURIComponent(topicId)}/pack`);
    if (!response.ok) throw new ApiError('Pack export is unavailable.', response.status);
    return response.blob();
  },
};

export interface StreamHandlers {
  onWave(frame: WaveFrame & { kind: 'wave' }, id: string): void;
  onDone(frame: Extract<WaveFrame, { kind: 'done' }>): void;
  onErrorFrame(detail: string): void;
  onTransportError(): void;
}

/** Opens exactly one stream; the returned function always disconnects it. */
export function subscribe(runId: string, handlers: StreamHandlers, lastId = ''): () => void {
  if (USE_MOCKS) {
    const timers = fx.events.map((frame, index) => window.setTimeout(() => {
      if (frame.kind === 'wave') handlers.onWave(frame, String(index + 1));
      else if (frame.kind === 'done') handlers.onDone(frame);
      else handlers.onErrorFrame(frame.detail);
    }, 120 * (index + 1)));
    return () => timers.forEach(window.clearTimeout);
  }
  const query = lastId ? `?last_event_id=${encodeURIComponent(lastId)}` : '';
  const source = new EventSource(`/api/runs/${encodeURIComponent(runId)}/events${query}`);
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
  source.addEventListener('done', event => {
    try { handlers.onDone(JSON.parse((event as MessageEvent<string>).data) as Extract<WaveFrame, { kind: 'done' }>); }
    catch { handlers.onErrorFrame('The run finished with an unreadable status. Reload the run.'); }
  });
  source.addEventListener('error', event => {
    if ('data' in event && typeof (event as MessageEvent<string>).data === 'string') {
      try {
        const data = JSON.parse((event as MessageEvent<string>).data) as { detail?: string };
        handlers.onErrorFrame(data.detail ?? 'The run failed. Start a new run.');
      } catch { handlers.onErrorFrame('The run failed. Start a new run.'); }
      return;
    }
    handlers.onTransportError();
  });
  return () => source.close();
}
