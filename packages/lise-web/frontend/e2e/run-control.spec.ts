import { test, expect } from '@playwright/test';
import { installPageMocks, sseBody } from './mocks';
import * as fx from '../src/mocks/demo';

test.describe('run control (mock mode)', () => {
  test.beforeEach(async ({ page }) => {
    test.skip(process.env.LISE_E2E_MOCKS !== '1', 'mock-only run-control fixtures');
    await page.addInitScript(() => { try { localStorage.clear(); } catch { /* storage disabled */ } });
  });

  test('the live token counter grows, Stop sends DELETE and the spend is kept', async ({ page }) => {
    await installPageMocks(page, { holdWave1: true });
    await page.goto('/');
    await page.getByTestId('run-button').click();
    await expect(page.getByTestId('wave-step-current')).toContainText('Волна 1');
    // The counter comes from the usage frames, not from the finished manifest.
    await expect(page.getByTestId('spend-live')).toContainText('61');

    const deleted = page.waitForRequest(
      request => request.method() === 'DELETE' && request.url().includes('/api/runs/'),
    );
    await page.getByTestId('run-stop').click();
    await deleted;
    await expect(page.getByTestId('run-state')).toContainText('остановлен');
    await expect(page.getByTestId('run-stop')).toHaveCount(0);
    // A cancelled run has no manifest: the spent tokens must still be visible.
    await expect(page.getByTestId('spend-tokens')).toContainText('61');
  });

  test('finished run exports from the run, not from a topic', async ({ page }) => {
    // The whole stream comes from the route here: this test is about the
    // export links, not about holding a live run.
    await installPageMocks(page);
    await page.goto('/');
    await page.getByTestId('run-button').click();
    await expect(page.getByTestId('run-state')).toContainText('завершён');
    await page.getByTestId('tab-prisma').click();
    await expect(page.getByTestId('export-bibtex')).toHaveAttribute('href', /\/api\/runs\/run-demo-01\/bibtex$/);
    await expect(page.getByTestId('export-pack')).toHaveAttribute('href', /\/api\/runs\/run-demo-01\/pack$/);
  });

  test('a failed zoom is reported and the loaded matrix is kept', async ({ page }) => {
    const mocks = await installPageMocks(page, { holdWave1: true });
    await page.route('**/api/runs/run-demo-01/zoom', route => route.fulfill({
      status: 202, contentType: 'application/json',
      body: JSON.stringify({ run_id: 'run-demo-01', status: 'running' }),
    }));
    await page.route('**/api/runs/run-demo-01', route => route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ ...fx.summary, zoom_status: 'failed', zoom_error: 'zoom_failed' }),
    }));
    await page.goto('/');
    await page.getByTestId('run-button').click();
    await mocks.releaseStream();
    await expect(page.getByTestId('run-state')).toContainText('завершён');
    // The matrix must be on screen before the zoom, or "unchanged" proves nothing.
    await page.getByTestId('tab-matrix').click();
    await expect(page.getByTestId('matrix-pair')).toHaveCount(4);
    await page.getByTestId('zoom-input').fill('increased cell viability');
    await page.getByTestId('zoom-submit').click();
    await expect(page.getByTestId('zoom-error')).toBeVisible();
    await expect(page.getByTestId('matrix-pair')).toHaveCount(4);
  });

  test('a dropped stream reconnects and still reaches the finished run', async ({ page }) => {
    await installPageMocks(page);
    let attempts = 0;
    await page.route('**/api/runs/run-demo-01/events*', route => {
      attempts += 1;
      // The first connection dies before a single frame; the client must retry
      // with Last-Event-ID and replay the stream from the start.
      if (attempts === 1) return route.fulfill({ status: 503, contentType: 'text/plain', body: 'down' });
      return route.fulfill({
        status: 200,
        contentType: 'text/event-stream',
        body: sseBody(),
      });
    });
    await page.goto('/');
    await page.getByTestId('run-button').click();
    await expect(page.getByTestId('run-state')).toContainText('завершён', { timeout: 20_000 });
    expect(attempts).toBeGreaterThanOrEqual(2);
    await expect(page.getByTestId('spend-tokens')).toContainText('184');
  });


  test('a stop that lost the race reports the finished run, not a cancel', async ({ page }) => {
    await installPageMocks(page, { holdWave1: true });
    await page.route('**/api/runs/run-demo-01', route => {
      if (route.request().method() === 'DELETE') return route.fulfill({ status: 204, body: '' });
      return route.fallback();
    });
    await page.goto('/');
    await page.getByTestId('run-button').click();
    await expect(page.getByTestId('run-stop')).toBeVisible();
    await expect(page.getByTestId('wave-step-current')).toContainText('Волна 1');
    await page.getByTestId('run-stop').click();
    // 204 means the run finished before the stop arrived: the phase must be
    // "завершён", never "остановлен".
    await expect(page.getByTestId('run-state')).toContainText('завершён');
    await expect(page.getByTestId('spend-tokens')).toContainText('184');
  });

  test('a failed run keeps its tabs and export links', async ({ page }) => {
    await installPageMocks(page);
    await page.route('**/api/runs/run-demo-00', route => route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ...fx.summary,
        run_id: 'run-demo-00',
        status: 'failed',
        error: 'missing_key',
        error_message: 'the model key is missing',
        spend: {},
        spend_live: { prompt_tokens: 10, completion_tokens: 5, extractor_calls: 1 },
      }),
    }));
    await page.goto('/');
    await page.getByRole('button', { name: /ROCK/u }).click();
    await expect(page.getByTestId('run-state')).toContainText('ошибка');
    await page.getByTestId('tab-prisma').click();
    await expect(page.getByTestId('export-bibtex')).toHaveAttribute('href', /\/api\/runs\/run-demo-00\/bibtex$/);
    await expect(page.getByTestId('export-pack')).toHaveAttribute('href', /\/api\/runs\/run-demo-00\/pack$/);
  });

  test('a zoom poll for an abandoned run cannot banner the new one', async ({ page }) => {
    const mocks = await installPageMocks(page, { holdWave1: true });
    await page.route('**/api/runs/run-demo-01', async route => {
      if (route.request().method() !== 'GET') return route.fallback();
      // Slow status answer: the user switches runs while this request is in
      // flight, so the failure arrives after its run was abandoned. The delay
      // is generous on purpose: a slow CI must not close the window early.
      await new Promise(resolve => setTimeout(resolve, 3000));
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ ...fx.summary, zoom_status: 'failed', zoom_error: 'zoom_failed' }),
      });
    });
    // The run the user switches to is a normal finished run.
    await page.route('**/api/runs/run-demo-00', route => route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ ...fx.summary, run_id: 'run-demo-00' }),
    }));
    await page.goto('/');
    await page.getByTestId('run-button').click();
    await mocks.releaseStream();
    await expect(page.getByTestId('run-state')).toContainText('завершён');
    await page.getByTestId('tab-matrix').click();
    await expect(page.getByTestId('matrix-pair')).toHaveCount(4);
    await page.getByTestId('zoom-input').fill('increased cell viability');
    await page.getByTestId('zoom-submit').click();
    // Wait until the poll has issued its (slow) status request, then switch
    // runs; the failure must not land on the run the user looks at now.
    await page.waitForTimeout(800);
    await page.getByRole('button', { name: /ROCK/u }).click();
    await expect(page.getByTestId('run-state')).toContainText('завершён');
    // Longer than the delayed status answer, so a leaked banner would be seen.
    await page.waitForTimeout(3500);
    await expect(page.getByTestId('zoom-error')).toHaveCount(0);
  });
});
