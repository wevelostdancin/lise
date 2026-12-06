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
});
