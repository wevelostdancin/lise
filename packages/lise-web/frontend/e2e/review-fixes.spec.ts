import { test, expect } from '@playwright/test';
import { installPageMocks } from './mocks';
import * as fx from '../src/mocks/demo';

test.describe('review fixes: toasts, combobox and citation-only drawer', () => {
  test.beforeEach(async ({ page }) => {
    test.skip(process.env.LISE_E2E_MOCKS !== '1');
    await page.addInitScript(() => { try { localStorage.clear(); } catch { /* disabled */ } });
  });

  test('two runs finishing while hidden produce two toasts', async ({ page }) => {
    await installPageMocks(page);
    let statuses = ['running', 'running'];
    await page.route('**/api/runs', route => route.request().method() === 'GET'
      ? route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ runs: [
          { ...fx.runs[0], status: statuses[0] }, { ...fx.runs[1], status: statuses[1] },
        ] }) })
      : route.fallback());
    await page.goto('/');
    await expect(page.getByRole('button', { name: /MDM2/u })).toContainText('выполняется');
    statuses = ['completed', 'completed'];
    await page.evaluate(() => window.dispatchEvent(new Event('focus')));
    await expect(page.getByTestId('background-finish-toast')).toHaveCount(2);
  });

  test('combobox roles, active descendant and no panel overflow at 800-1100', async ({ page }) => {
    await installPageMocks(page);
    await page.goto('/');
    const input = page.getByTestId('search-input');
    await expect(input).toHaveAttribute('role', 'combobox');
    await input.fill('p21');
    await expect(input).toHaveAttribute('aria-expanded', 'true');
    await expect(page.getByRole('listbox')).toBeVisible();
    await expect(page.getByRole('option').first()).toBeVisible();
    await input.press('ArrowDown');
    await expect(input).toHaveAttribute('aria-activedescendant', /corpus-search-option/);
    for (const width of [800, 900, 1024, 1100]) {
      await page.setViewportSize({ width, height: 900 });
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
      expect(overflow, 'overflow at ' + width).toBeLessThanOrEqual(0);
    }
  });

  test('citation-only chip never shows a fabricated tier or token', async ({ page }) => {
    await installPageMocks(page);
    const cited = {
      ...fx.answer,
      markdown: fx.answer.markdown + '\n\n[claim-z]',
      citations: [...fx.answer.citations, {
        claim_id: 'claim-z', paper_id: 'demo-nutlin-01', locator: 'Results, ¶ 4',
        quote_offsets: fx.answer.citations[0].quote_offsets, quote: fx.answer.citations[0].quote,
      }],
    };
    await page.route('**/api/runs/run-demo-01/answer', route => route.fulfill({
      status: 200, contentType: 'application/json', body: JSON.stringify(cited),
    }));
    await page.goto('/');
    await page.getByTestId('run-button').click();
    await expect(page.getByTestId('run-state')).toContainText('завершён');
    await page.getByTestId('citation-chip').filter({ hasText: 'claim-z' }).first().click();
    await expect(page.getByTestId('drawer')).toBeVisible();
    await expect(page.getByTestId('claim-tier')).toHaveCount(0);
    await expect(page.getByTestId('tier-unknown')).toHaveText('уровень неизвестен');
  });
});
