// Actual browser smoke of the published Docker endpoint; no API interception.
import { chromium, expect } from '@playwright/test'
import { mkdir, writeFile } from 'node:fs/promises'
import { resolve } from 'node:path'

const [url, sessionId, evidenceDirectory] = process.argv.slice(2)
if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(url ?? '') || !/^[0-9a-f-]{36}$/.test(sessionId ?? '') || !evidenceDirectory) {
  throw new Error('Expected an owned local Demo endpoint, session and evidence directory.')
}
const browser = await chromium.launch({ headless: true })
try {
  const page = await browser.newPage({ viewport: { width: 1536, height: 1024 } })
  const errors = []
  let expectedAdmission404 = 0
  const foreignRequests = []
  page.on('console', message => {
    if (!['error', 'warning'].includes(message.type())) return
    const location = message.location().url
    if (location.startsWith(`${url}/agent/requests/`) && /404.*Not Found/.test(message.text())) {
      expectedAdmission404 += 1
      return
    }
    errors.push('browser-console-error')
  })
  page.on('pageerror', () => errors.push('browser-page-error'))
  page.on('request', request => { if (new URL(request.url()).origin !== url) foreignRequests.push('unexpected-origin') })
  const response = await page.goto(`${url}/?session=${sessionId}`)
  expect(response?.status()).toBe(200)
  await expect(page).toHaveTitle('电商 Agent · 交互演示')
  await expect(page.getByText('离线确定性演示，不代表真实模型效果')).toBeVisible()
  await expect(page.getByRole('article', { name: '助手消息' })).toContainText('Demo Express')
  await expect(page.locator('vite-error-overlay, nextjs-portal')).toHaveCount(0)
  await page.getByRole('button', { name: '搜索耳机', exact: true }).click()
  const reply = page.waitForResponse(result => result.url().endsWith('/result') && result.request().method() === 'GET')
  await page.getByRole('button', { name: '发送消息', exact: true }).click()
  expect((await reply).status()).toBe(200)
  await expect(page.getByRole('article', { name: '助手消息' })).toHaveCount(2)
  await page.reload()
  await expect(page.getByRole('article', { name: '助手消息' })).toHaveCount(2)
  await expect(page.getByRole('article', { name: '用户消息' })).toHaveCount(2)
  const inspector = page.getByRole('complementary', { name: '运行详情' })
  await page.getByRole('button', { name: '运行详情', exact: true }).click()
  await expect(inspector.getByText(sessionId, { exact: true })).toBeVisible()
  await page.getByRole('button', { name: '关闭运行详情', exact: true }).click()
  await mkdir(evidenceDirectory, { recursive: true })
  await page.screenshot({ path: resolve(evidenceDirectory, 'container-browser-desktop.png') })
  await page.setViewportSize({ width: 390, height: 844 })
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
  expect(errors).toEqual([])
  expect(foreignRequests).toEqual([])
  await writeFile(resolve(evidenceDirectory, 'container-browser.json'), JSON.stringify({
    host: '127.0.0.1', session_id: sessionId, homepage_status: 200, title_verified: true,
    actual_history_restored: true, browser_query_then_reload: true, complete_pairs: 2,
    console_errors: 0, expected_admission_404: expectedAdmission404,
    foreign_requests: 0, desktop: [1536, 1024], mobile: [390, 844],
  }, null, 2) + '\n')
} finally { await browser.close() }
