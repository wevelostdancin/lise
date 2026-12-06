import { test, expect } from '@playwright/test';
import { installPageMocks } from './mocks';
import * as fx from '../src/mocks/demo';

test.describe('answer tab, corpus search and background signal (mock mode)', () => {
  test.beforeEach(async ({ page }) => {
    test.skip(process.env.LISE_E2E_MOCKS !== '1', 'mock-only answer/search fixtures');
    await page.addInitScript(() => { try { localStorage.clear(); } catch { /* storage disabled */ } });
  });

  test('answer is the first tab: counters, safe markdown, .md link and a working citation chip', async ({ page }) => {
    await installPageMocks(page);
    await page.goto('/');
    await page.getByTestId('run-button').click();
    await expect(page.getByTestId('run-state')).toContainText('завершён');

    await expect(page.getByRole('tab').first()).toHaveAttribute('data-testid', 'tab-answer');
    await expect(page.getByTestId('tab-answer')).toHaveAttribute('aria-selected', 'true');
    for (const [key, value] of [['confirmed', '2'], ['conflicts', '5'], ['nulls', '1'], ['risks', '2']]) {
      await expect(page.getByTestId('answer-count-' + key)).toHaveText(value);
    }
    await expect(page.getByTestId('answer-verdict')).toContainText('не переносится');

    const body = page.getByTestId('answer-body');
    await expect(body.locator('h2').first()).toBeVisible();
    await expect(body.locator('strong').first()).toBeVisible();
    await expect(body.locator('ul li').first()).toBeVisible();
    await expect(body.locator('table tbody tr').first()).toBeVisible();
    // The renderer must never inject raw HTML: there is no script to execute.
    await expect(body.locator('script')).toHaveCount(0);

    const download = page.getByTestId('answer-download');
    await expect(download).toHaveAttribute('href', '/api/runs/run-demo-01/answer.md');
    await expect(download).toHaveAttribute('download', /.+/);

    await page.getByTestId('citation-chip').filter({ hasText: 'claim-a' }).first().click();
    const drawer = page.getByTestId('drawer');
    await expect(drawer).toBeVisible();
    await expect(page.getByTestId('quote-span')).toHaveText(fx.mouseQuote);
    await page.keyboard.press('Escape');
    await expect(drawer).toHaveCount(0);
  });

  test('search finds a claim, opens it by keyboard, and Esc closes the panel', async ({ page }) => {
    await installPageMocks(page);
    await page.goto('/');
    // A claim chip can only open a verified drawer once its run is loaded.
    await page.getByTestId('run-button').click();
    await expect(page.getByTestId('run-state')).toContainText('завершён');
    const input = page.getByTestId('search-input');
    await input.fill('p21');
    await expect(page.getByTestId('search-panel')).toBeVisible();
    await expect(page.getByTestId('search-result').first()).toBeVisible();
    await expect(page.getByTestId('search-result').first()).toContainText('p21');

    await input.press('ArrowDown');
    await input.press('Enter');
    await expect(page.getByTestId('drawer')).toBeVisible();
    await expect(page.getByTestId('quote-span')).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(page.getByTestId('drawer')).toHaveCount(0);

    await input.click();
    await expect(page.getByTestId('search-panel')).toBeVisible();
    await input.press('Escape');
    await expect(page.getByTestId('search-panel')).toHaveCount(0);
  });

  test('empty query clears, 422 stays human, no results are explained, papers open a panel', async ({ page }) => {
    await installPageMocks(page);
    await page.goto('/');
    const input = page.getByTestId('search-input');

    await input.fill('p21');
    await expect(page.getByTestId('search-result').first()).toBeVisible();
    await input.fill('   ');
    await expect(page.getByTestId('search-panel')).toHaveCount(0);
    await expect(page.getByTestId('search-result')).toHaveCount(0);

    await page.route('**/api/search*', route => route.fulfill({
      status: 422, contentType: 'application/json',
      body: JSON.stringify({ detail: 'query must not be empty' }),
    }));
    await input.fill('p21');
    await expect(page.getByTestId('search-error')).toContainText('Запрос');
    await expect(page.getByTestId('search-error')).not.toContainText('query must not be empty');
    await page.unroute('**/api/search*');

    await input.fill('zzzznot-in-corpus');
    await expect(page.getByTestId('search-empty')).toContainText('Ничего не найдено');

    await page.getByTestId('search-kind-papers').click();
    await input.fill('MDM2');
    await expect(page.getByTestId('search-result').first()).toBeVisible();
    await page.getByTestId('search-result').first().click();
    await expect(page.getByTestId('paper-panel')).toContainText('MDM2');
  });

  test('a run that finishes in a hidden tab is announced on focus and can be opened', async ({ page }) => {
    await installPageMocks(page);
    // The list endpoint is the only authority the badge may read; a closure
    // switches its answer between before and after the tab was away.
    let historyStatus = 'running';
    await page.route('**/api/runs', route => route.request().method() === 'GET'
      ? route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify({ runs: [{ ...fx.runs[0], status: historyStatus }, fx.runs[1]] }),
      })
      : route.fallback());
    await page.goto('/');
    await expect(page.getByRole('button', { name: /MDM2/u })).toContainText('выполняется');
    historyStatus = 'completed';
    await page.evaluate(() => window.dispatchEvent(new Event('focus')));
    const toast = page.getByTestId('background-finish-toast');
    await expect(toast).toBeVisible();
    await expect(toast).toContainText('завершился, пока вкладка была неактивна');
    await toast.getByRole('button', { name: 'Открыть' }).click();
    await expect(page.getByTestId('tab-answer')).toHaveAttribute('aria-selected', 'true');
  });

  test('empty answer, a 409 artifact mismatch and a failed run are explained', async ({ page }) => {
    await installPageMocks(page);
    await page.route('**/api/runs/run-demo-01/answer', route => route.fulfill({
      status: 409, contentType: 'application/json', body: JSON.stringify({ detail: 'artifact mismatch' }),
    }));
    await page.goto('/');
    await page.getByTestId('run-button').click();
    await expect(page.getByTestId('run-state')).toContainText('завершён');
    await expect(page.getByTestId('answer-error')).toContainText('Провенанс недоступен');

    await page.getByRole('button', { name: /ROCK/u }).click();
    await expect(page.getByTestId('tab-answer')).toHaveAttribute('aria-selected', 'true');
    await expect(page.getByTestId('answer-empty')).toContainText('Ответ пуст');
    await expect(page.getByTestId('answer-count-confirmed')).toHaveText('0');

    await page.route('**/api/runs/run-demo-00', route => route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({
        ...fx.summary, run_id: 'run-demo-00', status: 'failed',
        error: 'missing_key', error_message: 'the model key is missing',
      }),
    }));
    await page.getByRole('button', { name: /ROCK/u }).click();
    await expect(page.getByTestId('run-state')).toContainText('ошибка');
    await expect(page.getByTestId('answer-error')).toContainText('Запуск завершился ошибкой');
  });
});
