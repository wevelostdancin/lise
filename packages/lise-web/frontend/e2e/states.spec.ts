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
    await page.getByTestId('question-input').fill('');
    await page.getByTestId('run-button').click();
    await expect(page.getByTestId('form-error')).toContainText('Напишите вопрос');
    await expect(page.getByTestId('run-id')).toContainText('запуск не выбран');
  });

  test('mismatched server quote is refused instead of highlighted', async ({ page }) => {
    await page.getByTestId('run-button').click();
    await page.getByTestId('tab-matrix').click();
    await expect(page.getByTestId('matrix-pair').first()).toBeVisible();
    const original = fx.getExcerpt('demo-nutlin-01', 361, 443, 160);
    if (!original) throw new Error('demo fixture lost its excerpt');
    await page.route('**/api/papers/*/excerpt*', route => route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ ...original, quote: 'A different sentence that is not the claim quote.' }),
    }));
    await page.getByTestId('matrix-pair').first().click();
    await expect(page.getByTestId('drawer')).toContainText('Провенанс недоступен');
    await expect(page.getByTestId('quote-span')).toHaveCount(0);
  });
});
