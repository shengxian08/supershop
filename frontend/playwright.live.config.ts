import { defineConfig } from '@playwright/test'

export default defineConfig({
  testDir: './live-e2e', workers: 1, fullyParallel: false, timeout: 180_000,
  expect: { timeout: 15_000 }, reporter: 'list',
  use: { baseURL: 'http://127.0.0.1:8002', browserName: 'chromium', viewport: { width: 1548, height: 1016 } },
})
