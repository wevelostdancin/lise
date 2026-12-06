import type { Page, Route } from '@playwright/test';
import * as fx from '../src/mocks/demo';

function json(route: Route, body: unknown, status = 200) {
  return route.fulfill({ status, contentType: 'application/json', headers: { 'access-control-allow-origin': '*' }, body: JSON.stringify(body) });
}

export function sseBody(): string {
  return fx.events.map((e, i) => {
    const id = i + 1;
    if (e.kind === 'wave') {
      return 'id: ' + id + '\nevent: wave\ndata: ' + JSON.stringify({ stage: e.stage, message: e.message, counters: e.counters }) + '\n\n';
    }
    if (e.kind === 'usage') {
      return 'id: ' + id + '\nevent: usage\ndata: ' + JSON.stringify({ prompt_tokens: e.prompt_tokens, completion_tokens: e.completion_tokens, extractor_calls: e.extractor_calls }) + '\n\n';
    }
    if (e.kind === 'done') {
      return 'id: ' + id + '\nevent: done\ndata: ' + JSON.stringify({ status: e.status, run_id: e.run_id }) + '\n\n';
    }
    return '';
  }).join('');
}

type FeedbackVerdict = 'wrong' | 'quote_mismatch' | 'ok';

type StreamFrame = {
  kind: string;
  stage?: string;
  message?: string;
  counters?: Record<string, number>;
  status?: string;
  run_id?: string;
  prompt_tokens?: number;
  completion_tokens?: number;
  extractor_calls?: number;
};

/** Test-only EventSource that holds the run live until the test releases it. */
function installLiveStreamStub(page: Page, frames: StreamFrame[]): void {
  void page.addInitScript((sourceFrames) => {
    type Frame = { kind: string; stage?: string; message?: string; counters?: Record<string, number>; status?: string; run_id?: string; prompt_tokens?: number; completion_tokens?: number; extractor_calls?: number };
    class StubEventSource {
      private handlers = new Map<string, Array<(event: { data: string; lastEventId: string }) => void>>();
      private index = 0;
      private readonly frames: Frame[];
      constructor() {
        this.frames = sourceFrames as Frame[];
        const win = window as unknown as { __LISE_RELEASE__?: boolean };
        // A test may release the stream before this instance exists; never
        // overwrite an earlier release with a fresh hold.
        if (win.__LISE_RELEASE__ === undefined) win.__LISE_RELEASE__ = false;
        window.setTimeout(() => this.advance(), 80);
      }
      addEventListener(type: string, fn: (event: { data: string; lastEventId: string }) => void) {
        this.handlers.set(type, [...(this.handlers.get(type) ?? []), fn]);
      }
      close() { this.handlers.clear(); }
      private emit(type: string, data: unknown, id: string) {
        for (const fn of this.handlers.get(type) ?? []) fn({ data: JSON.stringify(data), lastEventId: id });
      }
      private emitFrame(frame: Frame | undefined, id: number) {
        if (!frame) return;
        if (frame.kind === 'wave') this.emit('wave', { stage: frame.stage, message: frame.message, counters: frame.counters }, String(id));
        else if (frame.kind === 'usage') this.emit('usage', { prompt_tokens: frame.prompt_tokens, completion_tokens: frame.completion_tokens, extractor_calls: frame.extractor_calls }, String(id));
        else if (frame.kind === 'done') this.emit('done', { status: frame.status, run_id: frame.run_id }, String(id));
      }
      private advance(): void {
        const frame = this.frames[this.index];
        if (!frame) return;
        this.emitFrame(frame, this.index + 1);
        this.index += 1;
        // Hold after three frames (Wave 0, the first usage frame and Wave 1):
        // the screenshot then shows a live run with a non-zero token counter.
        if (this.index < 3) {
          window.setTimeout(() => this.advance(), 180);
          return;
        }
        this.waitForRelease();
      }
      private waitForRelease(): void {
        if (!(window as unknown as { __LISE_RELEASE__: boolean }).__LISE_RELEASE__) {
          window.setTimeout(() => this.waitForRelease(), 40);
          return;
        }
        while (this.index < this.frames.length) {
          this.emitFrame(this.frames[this.index], this.index + 1);
          this.index += 1;
        }
      }
    }
    (window as unknown as { EventSource: unknown }).EventSource = StubEventSource;
  }, frames);
}

export async function installPageMocks(page: Page, options: { holdWave1?: boolean } = {}): Promise<{ releaseStream: () => Promise<void> }> {
  fx.resetDemo();
  if (options.holdWave1) installLiveStreamStub(page, fx.events as unknown as StreamFrame[]);
  await page.route('**/api/**', async route => {
    const url = new URL(route.request().url());
    const p = url.pathname;
    const method = route.request().method();
    if (p === '/api/health') return json(route, url.searchParams.get('deep') === '1' ? fx.healthDeep : fx.health);
    if (p === '/api/demo') return json(route, fx.demoInfo);
    if (p === '/api/runs' && method === 'GET') return json(route, { runs: fx.runs });
    if (p === '/api/runs' && method === 'POST') return json(route, fx.runCreated, 201);
    if (p === '/api/runs/' + fx.runId + '/events') {
      return route.fulfill({ status: 200, contentType: 'text/event-stream', headers: { 'cache-control': 'no-cache', 'access-control-allow-origin': '*' }, body: sseBody() });
    }
    if (p === '/api/runs/' + fx.runId && method === 'DELETE') {
      return route.fulfill({ status: 202, contentType: 'application/json', body: JSON.stringify(fx.cancelRun()) });
    }
    const summaryMatch = p.match(/^\/api\/runs\/([^/]+)$/);
    if (summaryMatch && method === 'GET') {
      const id = decodeURIComponent(summaryMatch[1]);
      const item = fx.runs.find(run => run.run_id === id);
      return json(route, {
        ...fx.summary,
        run_id: id,
        question: item?.question ?? fx.summary.question,
        status: item?.status ?? 'completed',
      });
    }
    const claimFeedback = p.match(/^\/api\/claims\/([^/]+)\/feedback$/);
    if (claimFeedback && method === 'POST') {
      try {
        const raw = route.request().postDataJSON() as { verdict?: FeedbackVerdict; note?: string };
        return json(route, fx.sendFeedback(decodeURIComponent(claimFeedback[1]), raw.verdict as FeedbackVerdict, raw.note));
      } catch (error) {
        return json(route, { detail: error instanceof Error ? error.message : 'invalid feedback' }, 422);
      }
    }
    const runFeedback = p.match(/^\/api\/runs\/([^/]+)\/feedback$/);
    if (runFeedback && method === 'GET') return json(route, fx.runFeedback(decodeURIComponent(runFeedback[1])));
    if (p === '/api/runs/' + fx.runId + '/zoom' && method === 'POST') {
      fx.enableZoom();
      return json(route, { run_id: fx.runId, status: 'running' }, 202);
    }
    if (p === '/api/runs/' + fx.runId + '/matrix') return json(route, fx.matrix(url.searchParams.get('evidence') === 'full_text' ? 'full_text' : 'all'));
    if (p === '/api/runs/' + fx.runId + '/contexts') return json(route, fx.contexts);
    if (p === '/api/runs/' + fx.runId + '/falsification') return json(route, fx.falsification);
    if (p === '/api/runs/' + fx.runId + '/prisma') return json(route, fx.prisma);
    if (p === '/api/runs/' + fx.runId + '/bio') return json(route, fx.bio);
    const answerMatch = p.match(/^\/api\/runs\/([^/]+)\/answer$/);
    if (answerMatch) return json(route, fx.answerFor(decodeURIComponent(answerMatch[1])));
    if (/^\/api\/runs\/[^/]+\/answer\.md$/.test(p)) {
      return route.fulfill({ status: 200, contentType: 'text/markdown; charset=utf-8', body: fx.answer.markdown });
    }
    if (p === '/api/search') {
      const q = url.searchParams.get('q') ?? '';
      const kind = url.searchParams.get('kind') === 'papers' ? 'papers' : 'claims';
      const limit = Number(url.searchParams.get('limit') ?? 20);
      if (!q.trim()) return json(route, { detail: 'query must not be empty' }, 422);
      return json(route, fx.search(q, kind, Number.isFinite(limit) ? limit : 20));
    }
    if (p.startsWith('/api/papers/') && p.endsWith('/excerpt')) {
      const paperId = p.split('/')[3];
      const s = Number(url.searchParams.get('start'));
      const e = Number(url.searchParams.get('end'));
      const pad = Number(url.searchParams.get('pad') ?? 160);
      const excerpt = fx.getExcerpt(paperId, s, e, pad);
      return excerpt ? json(route, excerpt) : json(route, { detail: 'invalid span' }, 400);
    }
    if (p === '/api/runs/' + fx.runId + '/bibtex' || p === '/api/topics/' + fx.demoInfo.topic_id + '/bibtex') {
      return route.fulfill({ status: 200, contentType: 'text/plain; charset=utf-8', body: fx.bibtex });
    }
    if (p === '/api/runs/' + fx.runId + '/pack' || p === '/api/topics/' + fx.demoInfo.topic_id + '/pack') {
      return route.fulfill({ status: 200, contentType: 'application/gzip', body: Buffer.from(fx.packBytes) });
    }
    return json(route, { detail: 'not found in E2E mocks' }, 404);
  });
  return { releaseStream: async () => {
    await page.evaluate(() => { (window as unknown as { __LISE_RELEASE__: boolean }).__LISE_RELEASE__ = true; });
  } };
}
