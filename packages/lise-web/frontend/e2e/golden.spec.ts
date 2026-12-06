import { test, expect, type Page } from '@playwright/test';
import { mkdir } from 'node:fs/promises';
import path from 'node:path';
import { installPageMocks } from './mocks';
import { mouseQuote, runId } from '../src/mocks/demo';

const mockMode = process.env.LISE_E2E_MOCKS === '1';
// Mock and real captures must not overwrite each other: the real stand is the
// acceptance evidence, the mock run only guards the UI logic.
const ART = path.resolve(mockMode ? 'e2e/artifacts/mock' : 'e2e/artifacts/real');

async function capture(page: Page, name: string, fullPage = false): Promise<void> {
  // A keyboard-driven tab focus is correct a11y, but it makes the screenshot
  // look like a stuck outline; blur only for the capture, not in the test.
  await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur());
  await page.screenshot({ path: path.join(ART, name), fullPage });
}

test('golden path: submit, waves, matrix, wet lab, provenance, filter, keyboard', async ({ page }) => {
  await mkdir(ART, { recursive: true });
  await page.addInitScript(() => { try { localStorage.clear(); } catch { /* storage disabled */ } });
  const consoleErrors: string[] = [];
  const pageErrors: string[] = [];
  const badResponses: string[] = [];
  const answer404: string[] = [];
  page.on('console', m => { if (m.type() === 'error') consoleErrors.push(m.text()); });
  page.on('response', r => {
    if (r.status() === 404 && /\/answer(?:\.md)?$/.test(r.url())) answer404.push(r.url());
  });
  page.on('pageerror', e => pageErrors.push(String(e)));
  page.on('response', r => { if (r.status() >= 500) badResponses.push(r.status() + ' ' + r.url()); });
  const mocks = mockMode ? await installPageMocks(page, { holdWave1: true }) : null;

  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto('/');
  await expect(page.getByRole('banner').getByText('lise', { exact: true })).toBeVisible();
  await expect(page.getByTestId('demo-badge')).toBeVisible();
  await expect(page.getByTestId('empty-workspace')).toBeVisible();
  await page.getByTestId('question-input').fill('Does MDM2 inhibition in mouse models translate to human cells at the same dose?');
  await page.getByTestId('run-button').click();

  await expect(page.getByTestId('wave-step-current')).toContainText('Волна 1');
  if (mockMode) await expect(page.getByTestId('run-state')).toContainText('выполняется');
  // The live token counter is visible while the run is costing money.
  await expect(page.getByTestId('spend-live')).toBeVisible();
  await expect(page.getByTestId('run-id')).toContainText(mockMode ? runId : 'web-');
  await capture(page, '01-telemetry.png');
  await mocks?.releaseStream();

  await expect(page.getByTestId('run-state')).toContainText('завершён');
  await expect(page.getByTestId('run-id')).toContainText(mockMode ? runId : 'web-');
  // Before any follow-up zoom the live counter and the manifest spend are the
  // same number; the zoom below adds calls of its own, and only the counter
  // can know about them.
  const runLabel = ((await page.getByTestId('run-id').textContent()) ?? '').replace('запуск', '').trim();
  if (!mockMode) {
    const detail = await page.request.get('/api/runs/' + runLabel);
    const body = (await detail.json()) as {
      spend: { prompt_tokens: number; completion_tokens: number; extractor_calls: number };
      spend_live: { prompt_tokens: number; completion_tokens: number; extractor_calls: number };
      zoom_status: string;
    };
    expect(body.spend_live.prompt_tokens).toBe(body.spend.prompt_tokens);
    expect(body.spend_live.completion_tokens).toBe(body.spend.completion_tokens);
    expect(body.spend_live.extractor_calls).toBe(body.spend.extractor_calls);
    expect(body.zoom_status).toBe('idle');
  }
  if (mockMode) {
    await expect(page.getByTestId('spend-tokens')).toContainText('184');
    await expect(page.getByTestId('spend-extractor')).toContainText('96');
    await expect(page.getByTestId('spend-resumed')).toContainText('2');
    await expect(page.getByTestId('spend-rejected')).toContainText('34');
    await expect(page.getByText(/USD|₽|руб/u)).toHaveCount(0);
  }
  // 11.D: the answer is the first tab and the default view of a finished run.
  await expect(page.getByTestId('tab-answer')).toHaveAttribute('aria-selected', 'true');
  await page.getByTestId('tab-matrix').click();
  const pairs = page.getByTestId('matrix-pair');
  await expect(pairs.first()).toBeVisible();
  if (mockMode) {
    await expect(pairs).toHaveCount(4);
    await expect(page.getByTestId('count-contradiction')).toHaveText('2');
    await expect(page.getByTestId('count-conditional_divergence')).toHaveText('2');
    await expect(page.getByTestId('count-pairs')).toHaveText('4');
    await expect(page.getByTestId('count-conditional-label')).toContainText('условных расхождения');
    await expect(page.getByTestId('tier-full_text')).toHaveText('7');
    await expect(page.getByTestId('tier-table')).toHaveText('0');
    await expect(page.getByTestId('retracted-badge').first()).toContainText('отозвана');
    await expect(page.getByTestId('pair-evidence').first()).toContainText('полный текст');
  }
  await capture(page, '02-matrix.png');

  await page.getByTestId('tab-bio').click();
  // The severity is stated once, by the group heading; the card carries the
  // finding, not a second copy of its level.
  const highGroup = page.locator('.flag-group.high');
  await expect(highGroup.locator('h4')).toContainText('высокая');
  await expect(highGroup.getByTestId('risk-flag').first()).toBeVisible();
  if (mockMode) {
    await expect(page.getByTestId('risk-flag').filter({ hasText: 'Неконсервативный сайт ортолога' })).toBeVisible();
    await expect(page.getByTestId('db-fact')).toHaveCount(3);
    const link = page.getByTestId('fact-link').first();
    await expect(link).toBeVisible();
    expect(await link.getAttribute('href')).toMatch(/^https:\/\//);
    expect(await link.getAttribute('rel')).toBe('noopener noreferrer');
  }
  await expect(page.getByTestId('verified-badge').first()).toBeVisible();
  if (!mockMode) {
    await expect(page.locator('.flag-group.medium').getByTestId('risk-flag')).toHaveCount(1);
    await expect(page.getByTestId('db-fact')).toHaveCount(6);
  }
  await capture(page, '03-prewetlab.png', true);
  await page.getByTestId('risk-flag').last().scrollIntoViewIfNeeded();
  await capture(page, '03c-flag-medium.png');
  await page.getByTestId('db-fact').last().scrollIntoViewIfNeeded();
  await capture(page, '03b-bio-facts.png');

  await page.getByTestId('tab-matrix').click();
  const trigger = pairs.first();
  await trigger.click();
  const dialog = page.getByTestId('drawer');
  await expect(dialog).toBeVisible();
  const mark = page.getByTestId('quote-span');
  await expect(mark).toBeVisible();
  if (mockMode) {
    await expect(mark).toHaveText(mouseQuote);
    await expect(mark).toHaveAttribute('data-quote', mouseQuote);
    await expect(dialog.getByText('ретракция не найдена', { exact: false })).toBeVisible();
    await expect(dialog.getByText('цитата приведена дословно', { exact: false })).toBeVisible();
    await expect(page.getByTestId('proof-axes')).toContainText('дозировка');
    await expect(page.getByTestId('proof-chain')).toContainText('UniProt:');
  } else {
    // Real mode: the highlighted span must equal the claim quote the server
    // returned for the same pair, not merely be non-empty.
    const response = await page.request.get('/api/runs/' + runLabel + '/matrix');
    expect(response.ok()).toBeTruthy();
    const matrix = (await response.json()) as { pairs: Array<{ a: { quote: string } }> };
    expect(await mark.getAttribute('data-quote')).toBe(matrix.pairs[0].a.quote);
  }
  if (mockMode) {
    await expect(page.getByTestId('claim-tier')).toContainText('полный текст');
    const doi = page.getByTestId('link-doi');
    await expect(doi).toBeVisible();
    expect(await doi.getAttribute('href')).toContain('doi.org/10.1000/lise.demo.01');
    expect(await doi.getAttribute('rel')).toBe('noopener noreferrer');
    await page.context().grantPermissions(['clipboard-read', 'clipboard-write']);
    await page.getByTestId('copy-citation').click();
    await expect(page.getByTestId('copy-citation')).toContainText('Скопировано');
    const clipboard = await page.evaluate(() => navigator.clipboard.readText());
    expect(clipboard).toContain(mouseQuote);
  }
  await capture(page, '04-drawer.png');

  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
  await expect(trigger).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(dialog).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);

  if (mockMode) {
    await page.getByTestId('filter-full').click();
    await expect(pairs).toHaveCount(3);
    await expect(page.getByTestId('count-pairs')).toHaveText('3');
    await page.getByTestId('filter-all').click();
    await expect(pairs).toHaveCount(4);
  }

  await page.getByTestId('zoom-input').fill('increased cell viability');
  await page.getByTestId('zoom-submit').click();
  await expect(page.getByTestId('tier-table')).not.toHaveText('0', { timeout: 20_000 });
  const tablePair = page.getByTestId('matrix-pair').filter({ has: page.locator('.tier-badge.table') });
  await expect(tablePair.first()).toBeVisible();
  await tablePair.first().click();
  await expect(page.getByTestId('claim-tier')).toContainText('таблица');
  await expect(page.getByTestId('quote-span')).toBeVisible();
  await capture(page, '04b-zoom.png', true);
  await page.keyboard.press('Escape');

  await page.getByTestId('tab-prisma').click();
  const prismaTab = page.getByTestId('tab-prisma');
  await expect(prismaTab).toBeFocused();
  await page.keyboard.press('ArrowLeft');
  await expect(page.getByTestId('tab-falsifier')).toHaveAttribute('aria-selected', 'true');
  await page.keyboard.press('ArrowRight');
  await expect(prismaTab).toHaveAttribute('aria-selected', 'true');
  if (mockMode) {
    await expect(page.getByRole('table').locator('tbody tr')).toHaveCount(8);
    await page.getByTestId('prisma-filter-excluded').click();
    await expect(page.getByRole('table').locator('tbody tr')).toHaveCount(4);
    await page.getByTestId('prisma-filter-included').click();
    await expect(page.getByRole('table').locator('tbody tr')).toHaveCount(4);
    await page.getByTestId('prisma-filter-all').click();
    await expect(page.getByRole('table').locator('tbody tr')).toHaveCount(8);
  } else {
    await expect(page.getByRole('table').locator('tbody tr').first()).toBeVisible();
  }
  await expect(page.getByTestId('export-bibtex')).toContainText('BibTeX');
  await expect(page.getByTestId('export-pack')).toContainText('пакет lise');
  await expect(page.getByText('включено', { exact: false }).first()).toBeVisible();
  await expect(page.getByText('исключено', { exact: false }).first()).toBeVisible();
  if (!mockMode) {
    // The pack and the bibliography come from the run itself: a serve run has
    // no topic, so a run-scoped endpoint is the only path that can answer.
    const bibtex = await page.request.get('/api/runs/' + runLabel + '/bibtex');
    expect(bibtex.status()).toBe(200);
    expect(await bibtex.text()).toContain('@article');
    const pack = await page.request.get('/api/runs/' + runLabel + '/pack');
    expect(pack.status()).toBe(200);
    expect(pack.headers()['content-type']).toContain('gzip');
    const detail = await page.request.get('/api/runs/' + runLabel);
    const summary = (await detail.json()) as {
      spend: { prompt_tokens: number };
      spend_live: { prompt_tokens: number };
      zoom_status: string;
    };
    // The follow-up zoom spent real tokens after the manifest was written; the
    // live counter carries them, the immutable spend does not.
    expect(summary.spend_live.prompt_tokens).toBeGreaterThanOrEqual(summary.spend.prompt_tokens);
    expect(summary.zoom_status).toBe('idle');
  }
  await capture(page, '05-prisma.png', true);

  await page.getByTestId('theme-toggle').click();
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'void');
  await expect(page.getByTestId('theme-toggle')).toContainText('Тема: Void');
  await capture(page, '06-void.png');

  for (const width of [1024, 1280, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    for (const tab of ['matrix', 'bio', 'falsifier', 'prisma']) {
      await page.getByTestId('tab-' + tab).click();
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
      expect(overflow, 'horizontal overflow at ' + width + 'px on ' + tab).toBeLessThanOrEqual(0);
    }
  }

  // The answer endpoint lands in parallel with this UI. Until the backend is
  // merged, a 404 is shown honestly in the Answer tab; account for exactly the
  // browser's 404 resource messages that endpoint produced and nothing more.
  const unexpectedConsole = [...consoleErrors];
  const resource404 = 'Failed to load resource: the server responded with a status of 404 (Not Found)';
  for (let i = 0; i < answer404.length; i += 1) {
    const at = unexpectedConsole.indexOf(resource404);
    if (at >= 0) unexpectedConsole.splice(at, 1);
  }
  expect(unexpectedConsole, 'console.error output').toEqual([]);
  expect(pageErrors, 'uncaught page errors').toEqual([]);
  expect(badResponses, '5xx responses').toEqual([]);
});
