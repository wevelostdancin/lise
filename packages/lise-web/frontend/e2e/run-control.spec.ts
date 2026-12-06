import { test, expect } from '@playwright/test';
import { installPageMocks } from './mocks';
import * as fx from '../src/mocks/demo';

test.describe('run control (mock mode)', () => {
  test.beforeEach(async ({ page }) => {
    test.skip(process.env.LISE_E2E_MOCKS !== '1', 'mock-only run-control fixtures');
    await page.addInitScript(() => { try { localStorage.clear(); } catch { /* storage disabled */ } });
  });

  test('the live token counter grows and Stop cancels the run', async ({ page }) => {
    await installPageMocks(page, { holdWave1: true });
    await page.goto('/');
    await page.getByTestId('run-button').click();
    await expect(page.getByTestId('wave-step-current')).toContainText('Волна 1');
    // The counter comes from the usage frames, not from the finished manifest.
    await expect(page.getByTestId('spend-live')).toContainText('61');
    await page.getByTestId('run-stop').click();
    await expect(page.getByTestId('run-state')).toContainText('остановлен');
    await expect(page.getByTestId('run-stop')).toHaveCount(0);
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

  test('a failed zoom is reported and the old matrix is kept', async ({ page }) => {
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
    const before = await page.getByTestId('matrix-pair').count();
    await page.getByTestId('zoom-input').fill('increased cell viability');
    await page.getByTestId('zoom-submit').click();
    await expect(page.getByTestId('zoom-error')).toBeVisible();
    expect(await page.getByTestId('matrix-pair').count()).toBe(before);
  });
});
