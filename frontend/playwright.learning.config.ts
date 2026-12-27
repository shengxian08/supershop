import { defineConfig } from '@playwright/test'

export default defineConfig({
  testDir: './learning-e2e',
  fullyParallel: false,
  workers: 1,
  timeout: 30_000,
  expect: { timeout: 5_000 },
  reporter: 'list',
  use: { baseURL: 'http://127.0.0.1:5174', browserName: 'chromium', viewport: { width: 1560, height: 1000 } },
})
