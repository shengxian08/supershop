import { defineConfig } from '@playwright/test'

export default defineConfig({
  testDir: './portfolio-e2e',
  fullyParallel: false,
  workers: 1,
  retries: 0,
  timeout: 240_000,
  expect: { timeout: 20_000 },
  reporter: 'list',
  use: {
    browserName: 'chromium',
    baseURL: process.env.PORTFOLIO_BASE_URL ?? 'http://127.0.0.1:8002',
    viewport: { width: 1440, height: 900 },
    trace: 'retain-on-failure',
  },
})
