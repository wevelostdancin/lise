import { defineConfig, devices } from '@playwright/test';

const mockMode = process.env.LISE_E2E_MOCKS === '1';
const baseURL = mockMode ? 'http://127.0.0.1:4173' : 'http://127.0.0.1:8791';

export default defineConfig({
  testDir: '.',
  testMatch: '*.spec.ts',
  fullyParallel: false,
  workers: 1,
  timeout: 45_000,
  expect: { timeout: 10_000 },
  reporter: [['list']],
  outputDir: 'test-results',
  use: {
    ...devices['Desktop Chrome'],
    baseURL,
    viewport: { width: 1440, height: 900 },
    trace: 'retain-on-failure',
  },
  webServer: mockMode
    ? {
        command: 'npm run preview -- --host 127.0.0.1 --port 4173 --strictPort',
        url: 'http://127.0.0.1:4173/',
        reuseExistingServer: true,
        timeout: 30_000,
      }
    : {
        command: 'UV_CACHE_DIR=/Users/vitalypesnev/Projects/lise/.uv-cache uv run lise-web demo --host 127.0.0.1 --port 8791 --no-browser --reset',
        cwd: '../../..',
        url: 'http://127.0.0.1:8791/api/health',
        reuseExistingServer: true,
        timeout: 120_000,
      },
});
