import { test, expect, type Page, type Route } from '@playwright/test';
import { installPageMocks } from './mocks';

const stubSettings = {
  model: 'mock-model',
  base_url: 'http://127.0.0.1:11434/v1',
  api_key_env: 'LISE_LLM_API_KEY', // pragma: allowlist secret — env var name, not a value
  key_configured: false,
  lang: 'ru',
  data_dir: '/data/lise',
  config_path: '/data/lise/config.toml',
  version: '0.1.0',
};

const stubStatus = {
  needs_setup: true,
  data_dir: stubSettings.data_dir,
  config_path: stubSettings.config_path,
  papers: 0,
  model_configured: true,
  key_configured: false,
  lang: 'ru',
  version: '0.1.0',
};

function json(route: Route, body: unknown, status = 200) {
  return route.fulfill({
    status,
    contentType: 'application/json',
    headers: { 'access-control-allow-origin': '*' },
    body: JSON.stringify(body),
  });
}

/** A non-demo stand with the new endpoints; returns the captured PUT bodies. */
async function stand(page: Page, setupStatus: unknown = stubStatus): Promise<Record<string, unknown>[]> {
  const puts: Record<string, unknown>[] = [];
  await installPageMocks(page);
  await page.route('**/api/health*', route => {
    const deep = new URL(route.request().url()).searchParams.get('deep') === '1';
    return json(route, deep
      ? { status: 'ok', version: '0.1.0', demo: false, model: stubSettings.model, checks: { model_key: 'configured' } }
      : { status: 'ok', version: '0.1.0', demo: false });
  });
  await page.route('**/api/setup/status', route => setupStatus === null
    ? json(route, { detail: 'Not Found' }, 404)
    : json(route, setupStatus));
  await page.route('**/api/settings', route => {
    if (route.request().method() === 'PUT') {
      puts.push(route.request().postDataJSON() as Record<string, unknown>);
      return json(route, stubSettings);
    }
    return json(route, stubSettings);
  });
  await page.route('**/api/settings/test', route => json(route, {
    ok: true, model: stubSettings.model, latency_ms: 42, error: null,
  }));
  await page.route('**/api/setup/import', route => {
    const body = route.request().postDataJSON() as { path?: string };
    expect(body.path).toBeTruthy();
    // Exactly what lise_web.settings.import_pack_path returns: imported is a
    // mapping of kind -> count and there is no "valid" field.
    return json(route, {
      ok: true,
      path: body.path,
      imported: { paper: 3 },
      links: 2,
      artifacts: 3,
      quotes_checked: 12,
    });
  });
  return puts;
}

test.describe('setup wizard and settings (mock mode)', () => {
  test.beforeEach(async ({ page }) => {
    test.skip(process.env.LISE_E2E_MOCKS !== '1', 'mock-only setup/settings fixtures');
    await page.addInitScript(() => { try { localStorage.clear(); } catch { /* storage disabled */ } });
  });

  test('first-run wizard walks model, data import and start', async ({ page }) => {
    const pageErrors: string[] = [];
    page.on('pageerror', error => pageErrors.push(String(error)));
    await stand(page);
    await page.goto('/');

    const wizard = page.getByTestId('setup-wizard');
    await expect(wizard).toBeVisible();
    await expect(wizard).toHaveAttribute('role', 'dialog');
    await expect(wizard).toHaveAttribute('aria-modal', 'true');
    await expect(page.getByTestId('wizard-model')).toContainText('mock-model');
    await expect(page.getByTestId('wizard-key-env')).toContainText('LISE_LLM_API_KEY');
    await expect(page.getByTestId('wizard-key-status')).toContainText('не задан');

    await page.getByTestId('wizard-test').click();
    await expect(page.getByTestId('wizard-test-result')).toContainText('42');

    await page.getByTestId('wizard-next').click();
    await expect(page.getByTestId('wizard-data-dir')).toContainText('/data/lise');
    await page.getByTestId('wizard-pack-path').fill('/data/packs/oncology.pack');
    await page.getByTestId('wizard-import').click();
    await expect(page.getByTestId('wizard-import-result')).toContainText('3');
    await expect(page.getByTestId('wizard-import-result')).toContainText('12');
    await expect(page.getByTestId('wizard-import-result')).toContainText('2');
    expect(pageErrors).toEqual([]);

    await page.getByTestId('wizard-next').click();
    expect(pageErrors, 'rendering an imported mapping as a React child').toEqual([]);
    await expect(page.getByTestId('wizard-finish')).toBeVisible();
    await page.getByTestId('wizard-finish').click();
    await expect(wizard).toHaveCount(0);
    await expect(page.getByTestId('settings-toggle')).toBeVisible();
  });

  test('settings saves language with a complete PUT body and never shows the key', async ({ page }) => {
    const puts = await stand(page, { ...stubStatus, needs_setup: false });
    await page.goto('/');
    await expect(page.getByTestId('setup-wizard')).toHaveCount(0);

    await page.getByTestId('settings-toggle').click();
    await expect(page.getByTestId('settings-page')).toBeVisible();
    await expect(page.getByTestId('settings-key-env')).toContainText('LISE_LLM_API_KEY');
    await expect(page.getByTestId('settings-key-status')).toContainText('не задан');
    await expect(page.getByTestId('settings-model')).toHaveValue('mock-model');

    await page.getByTestId('settings-lang').selectOption('en');
    await page.getByTestId('settings-save').click();
    await expect.poll(() => puts.length).toBe(1);
    expect(puts[0]).toMatchObject({
      model: 'mock-model',
      base_url: 'http://127.0.0.1:11434/v1',
      lang: 'en',
      data_dir: '/data/lise',
    });
    expect(puts[0]).not.toHaveProperty('api_key');
    // The language has already switched to en by the time the save result renders.
    await expect(page.getByTestId('settings-save-result')).toContainText(/Сохранено|Saved/);

    await page.getByTestId('settings-test').click();
    await expect(page.getByTestId('settings-test-result')).toContainText('42');
  });

  test('switching to English updates workspace and settings without a reload', async ({ page }) => {
    const puts = await stand(page, { ...stubStatus, needs_setup: false });
    await page.goto('/');
    await page.getByTestId('settings-toggle').click();
    await expect(page.getByRole('heading', { name: 'Настройки' })).toBeVisible();

    await page.getByTestId('settings-lang').selectOption('en');
    await page.getByTestId('settings-save').click();
    await expect.poll(() => puts.length).toBe(1);
    expect(puts[0].lang).toBe('en');
    // Settings switches in place, with no navigation or reload.
    await expect(page.getByRole('heading', { name: 'Settings' })).toBeVisible();
    await expect(page.getByLabel('Interface language')).toBeVisible();

    await page.getByTestId('settings-close').click();
    await expect(page.getByTestId('empty-workspace')).toContainText('No run selected yet');
    await expect(page.getByTestId('tab-answer')).toHaveText('Answer');
    await expect(page.locator('html')).toHaveAttribute('lang', 'en');

    await page.getByTestId('settings-toggle').click();
    await expect(page.getByRole('heading', { name: 'Settings' })).toBeVisible();
    await expect(page.getByTestId('settings-close')).toHaveText('Back to workspace');
  });

  test('wizard traps focus, wraps on shift+Tab and restores focus on Escape', async ({ page }) => {
    await stand(page);
    await page.goto('/');
    const wizard = page.getByTestId('setup-wizard');
    await expect(wizard).toBeVisible();
    expect(await page.evaluate(() => !!document.activeElement?.closest('[data-testid="setup-wizard"]'))).toBe(true);
    for (let i = 0; i < 12; i += 1) await page.keyboard.press('Tab');
    expect(await page.evaluate(() => !!document.activeElement?.closest('[data-testid="setup-wizard"]'))).toBe(true);

    await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur());
    await page.keyboard.press('Shift+Tab');
    expect(await page.evaluate(() => document.activeElement?.getAttribute('data-testid'))).toBe('wizard-next');

    await page.keyboard.press('Escape');
    await expect(wizard).toHaveCount(0);
    expect(await page.evaluate(() => document.activeElement?.getAttribute('data-testid'))).toBe('settings-toggle');
  });

  test('a 404 from setup status keeps the old UI without a wizard', async ({ page }) => {
    await stand(page, null);
    await page.goto('/');
    await expect(page.getByTestId('setup-wizard')).toHaveCount(0);
    await expect(page.getByTestId('settings-toggle')).toBeVisible();
  });

  test('a write-only key is sent once and never stored', async ({ page }) => {
    const puts = await stand(page, { ...stubStatus, needs_setup: false });
    await page.goto('/');
    await page.getByTestId('settings-toggle').click();
    await page.getByTestId('settings-api-key').fill('dummy-value');
    await page.getByTestId('settings-save').click();
    await expect.poll(() => puts.length).toBe(1);
    expect(puts[0].api_key).toBe('dummy-value');
    await expect(page.getByTestId('settings-api-key')).toHaveValue('');
    const stored = await page.evaluate(() => JSON.stringify({
      local: Object.keys(localStorage), session: Object.keys(sessionStorage),
    }));
    expect(stored).not.toContain('dummy-value');
  });

  test('a 422 PUT detail is shown as human text', async ({ page }) => {
    await stand(page, { ...stubStatus, needs_setup: false });
    await page.route('**/api/settings', route => route.request().method() === 'PUT'
      ? json(route, { detail: 'unknown setting(s): lang' }, 422)
      : json(route, stubSettings));
    await page.goto('/');
    await page.getByTestId('settings-toggle').click();
    await page.getByTestId('settings-save').click();
    await expect(page.getByTestId('settings-error')).toContainText('unknown setting(s): lang');
  });

  test('a second save click without changes does not send another PUT', async ({ page }) => {
    const puts = await stand(page, { ...stubStatus, needs_setup: false });
    await page.goto('/');
    await page.getByTestId('settings-toggle').click();
    await page.getByTestId('settings-save').click();
    await page.getByTestId('settings-save').click();
    await expect.poll(() => puts.length).toBe(1);
    await page.waitForTimeout(400);
    expect(puts.length).toBe(1);
  });

  test('demo stands do not expose settings', async ({ page }) => {
    await installPageMocks(page);
    await page.goto('/');
    await expect(page.getByTestId('demo-badge')).toBeVisible();
    await expect(page.getByTestId('settings-toggle')).toHaveCount(0);
  });
});
