import { test, expect, type Page } from '@playwright/test';
import { installPageMocks } from './mocks';
import { sendFeedback } from '../src/mocks/demo';

const mockMode = process.env.LISE_E2E_MOCKS === '1';

/** Open a real matrix row so the feedback controls are exercised in context. */
async function openClaimDrawer(page: Page) {
  await page.goto('/');
  await page.getByTestId('question-input').fill('Does MDM2 inhibition translate to human cells?');
  await page.getByTestId('run-button').click();
  await expect(page.getByTestId('run-state')).toContainText('завершён');
  await page.getByTestId('tab-matrix').click();
  await page.getByTestId('matrix-pair').first().click();
  const dialog = page.getByTestId('drawer');
  await expect(dialog).toBeVisible();
  return dialog;
}

test.describe('claim feedback (mock mode)', () => {
  test.skip(!mockMode, 'the feedback stand is installed only in mock mode');

  test('sends wrong with a note once and shows the thank-you state', async ({ page }) => {
    await installPageMocks(page);
    // Seed an earlier verdict through the mock stand itself: it is listed by
    // the run's GET, but it is not a browser POST and must not affect the count.
    sendFeedback('claim-a', 'quote_mismatch');
    const posts: unknown[] = [];
    page.on('request', request => {
      const path = new URL(request.url()).pathname;
      if (request.method() === 'POST' && /^\/api\/claims\/[^/]+\/feedback$/.test(path)) {
        posts.push(request.postDataJSON());
      }
    });
    const dialog = await openClaimDrawer(page);
    const wrong = dialog.getByTestId('feedback-wrong');
    await expect(wrong).toBeVisible();
    await expect(dialog.getByRole('button', { name: 'Неверно' })).toBeVisible();
    await expect(dialog.getByTestId('feedback-quote-mismatch')).toBeVisible();
    await expect(dialog.getByRole('button', { name: 'Подтверждаю' })).toBeVisible();
    await expect(dialog.getByTestId('feedback-history')).toContainText('цитата не совпадает');
    await expect(dialog.getByTestId('feedback-note')).toHaveAttribute('maxlength', '2000');
    await expect(dialog.getByText('0 / 2000')).toBeVisible();
    await dialog.getByTestId('feedback-note').fill('Цитата взята из другого абзаца');
    await wrong.click();
    await expect(dialog.getByTestId('feedback-sent')).toBeVisible();
    expect(posts).toEqual([{ verdict: 'wrong', note: 'Цитата взята из другого абзаца' }]);
    await expect(dialog.getByTestId('feedback-wrong')).toBeDisabled();
    // Focus must not escape the modal after the controls are replaced.
    expect(await dialog.evaluate(el => el.contains(document.activeElement))).toBe(true);
    await expect(dialog.getByTestId('feedback-history')).toContainText('цитата не совпадает · неверно');
  });

  test('422 response is shown as human text and does not fake success', async ({ page }) => {
    await installPageMocks(page);
    await page.route('**/api/claims/*/feedback', route => route.fulfill({
      status: 422,
      contentType: 'application/json',
      body: JSON.stringify({ detail: 'Заметка слишком длинная' }),
    }));
    const dialog = await openClaimDrawer(page);
    await dialog.getByTestId('feedback-ok').click();
    await expect(dialog.getByRole('alert')).toContainText('Заметка слишком длинная');
    await expect(dialog.getByTestId('feedback-sent')).toHaveCount(0);
    await expect(dialog.getByTestId('feedback-ok')).toBeEnabled();
    expect(await dialog.evaluate(el => el.contains(document.activeElement))).toBe(true);
  });
});
