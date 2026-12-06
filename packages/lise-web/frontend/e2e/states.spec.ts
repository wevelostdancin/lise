import { test, expect } from '@playwright/test';
import { installPageMocks } from './mocks';
import * as fx from '../src/mocks/demo';

test.describe('states and refusal rules (mock mode)', () => {
  test.beforeEach(async ({ page }) => {
    test.skip(process.env.LISE_E2E_MOCKS !== '1', 'mock-only state fixtures');
    await page.addInitScript(() => { try { localStorage.clear(); } catch { /* storage disabled */ } });
    await installPageMocks(page);
    await page.goto('/');
  });

  test('empty form is explained, not silently submitted', async ({ page }) => {
    await page.getByRole('textbox', { name: /research question/i }).fill('');
    await page.getByRole('button', { name: /^run analysis$/i }).click();
    await expect(page.getByText('Write a question before starting a run.')).toBeVisible();
    await expect(page.getByTestId('run-id')).toContainText('no run selected');
  });

  test('mismatched server quote is refused instead of highlighted', async ({ page }) => {
    await page.getByRole('button', { name: /^run analysis$/i }).click();
    await expect(page.getByTestId('matrix-pair').first()).toBeVisible();
    const original = fx.getExcerpt('paper-1', 361, 443, 160);
    if (!original) throw new Error('demo fixture lost its excerpt');
    await page.route('**/api/papers/*/excerpt*', route => route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ ...original, quote: 'A different sentence that is not the claim quote.' }),
    }));
    await page.getByTestId('matrix-pair').first().click();
    await expect(page.getByRole('dialog', { name: /provenance/i })).toContainText('Provenance unavailable');
    await expect(page.getByTestId('quote-span')).toHaveCount(0);
  });
});
