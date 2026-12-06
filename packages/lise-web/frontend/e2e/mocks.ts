import type { Page, Route } from '@playwright/test';
import * as fx from '../src/mocks/demo';

function json(route: Route, body: unknown, status = 200) {
  return route.fulfill({ status, contentType: 'application/json', headers: { 'access-control-allow-origin': '*' }, body: JSON.stringify(body) });
}

function sseBody(mode: 'full' | 'wave1'): string {
  return fx.events.map(e => {
    if (e.kind === 'wave') {
      if (mode === 'wave1' && e.stage === 'wave_2_deep_delta') return '';
      return 'id: ' + e.id + '\nevent: wave\ndata: ' + JSON.stringify({ stage: e.stage, message: e.message, counters: e.counters }) + '\n\n';
    }
    if (e.kind === 'done' && mode === 'full') {
      return 'id: 4\nevent: done\ndata: ' + JSON.stringify({ status: e.status, run_id: e.run_id }) + '\n\n';
    }
    return '';
  }).join('');
}

export async function installPageMocks(page: Page, options: { holdWave1?: boolean } = {}): Promise<{ releaseStream: () => void }> {
  let hold = Boolean(options.holdWave1);
  await page.route('**/api/**', async route => {
    const url = new URL(route.request().url());
    const p = url.pathname;
    const method = route.request().method();
    if (p === '/api/health') return json(route, fx.health);
    if (p === '/api/demo') return json(route, fx.demoInfo);
    if (p === '/api/runs' && method === 'GET') return json(route, { runs: fx.runs });
    if (p === '/api/runs' && method === 'POST') return json(route, fx.runCreated, 201);
    if (p === '/api/runs/' + fx.runId + '/events') {
      return route.fulfill({ status: 200, contentType: 'text/event-stream', headers: { 'cache-control': 'no-cache', 'access-control-allow-origin': '*' }, body: sseBody(hold ? 'wave1' : 'full') });
    }
    if (p === '/api/runs/' + fx.runId) return json(route, fx.summary);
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
  return { releaseStream: () => { hold = false; } };
}
