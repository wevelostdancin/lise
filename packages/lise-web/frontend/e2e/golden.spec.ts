import { test, expect } from '@playwright/test';
import { mkdir } from 'node:fs/promises';
import path from 'node:path';
import { installPageMocks } from './mocks';
import { mouseQuote, runId } from '../src/mocks/demo';

const ART = path.resolve('e2e/artifacts');
const mockMode = process.env.LISE_E2E_MOCKS === '1';

test('golden path: submit, waves, matrix, wet lab, provenance, filter, keyboard', async ({ page }) => {
  await mkdir(ART, { recursive: true });
  await page.addInitScript(() => { try { localStorage.clear(); } catch { /* storage disabled */ } });
  const consoleErrors: string[] = [];
  const pageErrors: string[] = [];
  const badResponses: string[] = [];
  page.on('console', m => { if (m.type() === 'error') consoleErrors.push(m.text()); });
  page.on('pageerror', e => pageErrors.push(String(e)));
  page.on('response', r => { if (r.status() >= 500) badResponses.push(r.status() + ' ' + r.url()); });
  if (mockMode) await installPageMocks(page);

  await page.goto('/');
  await expect(page.getByRole('banner').getByText('lise', { exact: true })).toBeVisible();
  await expect(page.getByText('No run loaded yet')).toBeVisible();
  const question = page.getByRole('textbox', { name: /research question/i });
  await question.fill('Does MDM2 inhibition in mouse models translate to human cells at the same dose?');
  await page.getByRole('button', { name: /^run analysis$/i }).click();

  await expect(page.getByTestId('wave-event').filter({ hasText: 'Wave 1' })).toBeVisible();
  await expect(page.getByRole('status', { name: /run state/i })).toContainText('completed');
  await expect(page.getByTestId('run-id')).toContainText(mockMode ? runId : 'run-');
  await page.screenshot({ path: path.join(ART, '01-telemetry.png'), fullPage: true });

  await expect(page.getByRole('tab', { name: /Дельта-матрица/ })).toHaveAttribute('aria-selected', 'true');
  const pairs = page.getByTestId('matrix-pair');
  await expect(pairs.first()).toBeVisible();
  if (mockMode) {
    await expect(pairs).toHaveCount(4);
    await expect(page.getByTestId('verdict-count-support')).toHaveText('2');
  }
  await expect(page.getByTestId('evidence-badge').first()).toBeVisible();
  await page.screenshot({ path: path.join(ART, '02-matrix.png'), fullPage: true });

  await page.getByRole('tab', { name: /Pre-Wet-Lab/ }).click();
  const high = page.getByTestId('risk-flag').filter({ has: page.locator('.severity-tag', { hasText: 'high' }) });
  await expect(high.first()).toBeVisible();
  if (mockMode) {
    await expect(page.getByTestId('risk-flag').filter({ hasText: 'ortholog_site_mismatch' })).toContainText('high');
    await expect(page.getByTestId('db-fact')).toHaveCount(3);
  }
  await expect(page.getByTestId('verified-badge').first()).toBeVisible();
  await page.screenshot({ path: path.join(ART, '03-prewetlab.png'), fullPage: true });

  await page.getByRole('tab', { name: /Дельта-матрица/ }).click();
  const trigger = pairs.first();
  await trigger.click();
  const dialog = page.getByRole('dialog', { name: /provenance/i });
  await expect(dialog).toBeVisible();
  const mark = page.getByTestId('quote-span');
  await expect(mark).toBeVisible();
  if (mockMode) {
    await expect(mark).toHaveText(mouseQuote);
    await expect(mark).toHaveAttribute('data-quote', mouseQuote);
    await expect(dialog.getByText('retraction clear', { exact: false })).toBeVisible();
  }
  await page.screenshot({ path: path.join(ART, '04-drawer.png'), fullPage: true });

  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
  await expect(trigger).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(dialog).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);

  if (mockMode) {
    await page.getByRole('button', { name: /full text only/i }).click();
    await expect(pairs).toHaveCount(3);
    await expect(page.getByTestId('verdict-count-support')).toHaveText('1');
    await page.getByRole('button', { name: /all evidence/i }).click();
    await expect(pairs).toHaveCount(4);
  }

  await page.getByRole('tab', { name: /PRISMA/ }).click();
  const prismaTab = page.getByRole('tab', { name: /PRISMA/ });
  await expect(prismaTab).toBeFocused();
  await page.keyboard.press('ArrowLeft');
  await expect(page.getByRole('tab', { name: /Фальсификатор/ })).toHaveAttribute('aria-selected', 'true');
  await page.keyboard.press('ArrowRight');
  await expect(prismaTab).toHaveAttribute('aria-selected', 'true');
  await expect(page.getByRole('table').locator('tbody tr')).toHaveCount(8);
  await expect(page.getByRole('link', { name: /bibtex/i })).toBeVisible();
  await expect(page.getByRole('link', { name: /lise pack/i })).toBeVisible();
  await page.screenshot({ path: path.join(ART, '05-prisma.png'), fullPage: true });

  await page.getByRole('button', { name: /void/i }).click();
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'void');
  await page.screenshot({ path: path.join(ART, '06-void.png'), fullPage: true });

  for (const width of [1280, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    expect(overflow, 'horizontal overflow at ' + width + 'px').toBeLessThanOrEqual(0);
  }

  expect(consoleErrors, 'console.error output').toEqual([]);
  expect(pageErrors, 'uncaught page errors').toEqual([]);
  expect(badResponses, '5xx responses').toEqual([]);
});
