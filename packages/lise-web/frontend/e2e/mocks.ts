import type { Page, Route } from '@playwright/test';
import * as fx from '../src/mocks/demo';

function json(route: Route, body: unknown, status = 200) {
  return route.fulfill({ status, contentType: 'application/json', headers: { 'access-control-allow-origin': '*' }, body: JSON.stringify(body) });
}

function sseBody(): string {
  return fx.events.map((e, i) => {
    if (e.kind === 'wave') {
      return 'id: ' + (i + 1) + '\nevent: wave\ndata: ' + JSON.stringify({ stage: e.stage, message: e.message, counters: e.counters }) + '\n\n';
    }
    if (e.kind === 'done') {
      return 'id: 4\nevent: done\ndata: ' + JSON.stringify({ status: e.status, run_id: e.run_id }) + '\n\n';
    }
    return '';
  }).join('');
}

type StreamFrame = {
  kind: string;
  stage?: string;
  message?: string;
  counters?: Record<string, number>;
  status?: string;
  run_id?: string;
};

/** Test-only EventSource that stays open after Wave 1 so the screenshot shows a live state. */
function installLiveStreamStub(page: Page, frames: StreamFrame[]): void {
  void page.addInitScript((sourceFrames) => {
    type Frame = { kind: string; stage?: string; message?: string; counters?: Record<string, number>; status?: string; run_id?: string };
    class StubEventSource {
      private handlers = new Map<string, Array<(event: { data: string; lastEventId: string }) => void>>();
      constructor() {
        (window as unknown as { __LISE_RELEASE__: boolean }).__LISE_RELEASE__ = false;
        let index = 0;
        const tick = () => {
          const frame = sourceFrames[index] as Frame | undefined;
          if (!frame) return;
          this.emit('wave', { stage: frame.stage, message: frame.message, counters: frame.counters }, String(index + 1));
          index += 1;
          if (index < 2) window.setTimeout(tick, 180);
          else this.waitForRelease(index);
        };
        window.setTimeout(tick, 80);
      }
      addEventListener(type: string, fn: (event: { data: string; lastEventId: string }) => void) {
        this.handlers.set(type, [...(this.handlers.get(type) ?? []), fn]);
      }
      close() { this.handlers.clear(); }
      private emit(type: string, data: unknown, id: string) {
        for (const fn of this.handlers.get(type) ?? []) fn({ data: JSON.stringify(data), lastEventId: id });
      }
      private waitForRelease(index: number) {
        if (!(window as unknown as { __LISE_RELEASE__: boolean }).__LISE_RELEASE__) {
          window.setTimeout(() => this.waitForRelease(index), 40);
          return;
        }
        const frame = sourceFrames[index] as Frame | undefined;
        if (frame?.kind === 'wave') this.emit('wave', { stage: frame.stage, message: frame.message, counters: frame.counters }, String(index + 1));
        const done = sourceFrames[index + 1] as Frame | undefined;
        if (done?.kind === 'done') this.emit('done', { status: done.status, run_id: done.run_id }, String(index + 2));
      }
    }
    (window as unknown as { EventSource: unknown }).EventSource = StubEventSource;
  }, frames);
}

export async function installPageMocks(page: Page, options: { holdWave1?: boolean } = {}): Promise<{ releaseStream: () => Promise<void> }> {
  if (options.holdWave1) installLiveStreamStub(page, fx.events as unknown as StreamFrame[]);
  await page.route('**/api/**', async route => {
    const url = new URL(route.request().url());
    const p = url.pathname;
    const method = route.request().method();
    if (p === '/api/health') return json(route, fx.health);
    if (p === '/api/demo') return json(route, fx.demoInfo);
    if (p === '/api/runs' && method === 'GET') return json(route, { runs: fx.runs });
    if (p === '/api/runs' && method === 'POST') return json(route, fx.runCreated, 201);
    if (p === '/api/runs/' + fx.runId + '/events') {
      return route.fulfill({ status: 200, contentType: 'text/event-stream', headers: { 'cache-control': 'no-cache', 'access-control-allow-origin': '*' }, body: sseBody() });
    }
    if (p === '/api/runs/' + fx.runId) return json(route, fx.summary);
    if (p === '/api/runs/' + fx.runId + '/zoom' && method === 'POST') {
      fx.enableZoom();
      return json(route, { run_id: fx.runId, status: 'running' }, 202);
    }
    if (p === '/api/runs/' + fx.runId + '/matrix') return json(route, fx.matrix(url.searchParams.get('evidence') === 'full_text' ? 'full_text' : 'all'));
    if (p === '/api/runs/' + fx.runId + '/contexts') return json(route, fx.contexts);
    if (p === '/api/runs/' + fx.runId + '/falsification') return json(route, fx.falsification);
    if (p === '/api/runs/' + fx.runId + '/prisma') return json(route, fx.prisma);
    if (p === '/api/runs/' + fx.runId + '/bio') return json(route, fx.bio);
    if (p.startsWith('/api/papers/') && p.endsWith('/excerpt')) {
      const paperId = p.split('/')[3];
      const s = Number(url.searchParams.get('start'));
      const e = Number(url.searchParams.get('end'));
      const pad = Number(url.searchParams.get('pad') ?? 160);
      const excerpt = fx.getExcerpt(paperId, s, e, pad);
      return excerpt ? json(route, excerpt) : json(route, { detail: 'invalid span' }, 400);
    }
    if (p === '/api/topics/' + fx.demoInfo.topic_id + '/bibtex') {
      return route.fulfill({ status: 200, contentType: 'text/plain; charset=utf-8', body: fx.bibtex });
    }
    if (p === '/api/topics/' + fx.demoInfo.topic_id + '/pack') {
      return route.fulfill({ status: 200, contentType: 'application/gzip', body: Buffer.from(fx.packBytes) });
    }
    return json(route, { detail: 'not found in E2E mocks' }, 404);
  });
  return { releaseStream: async () => {
    await page.evaluate(() => { (window as unknown as { __LISE_RELEASE__: boolean }).__LISE_RELEASE__ = true; });
  } };
}
