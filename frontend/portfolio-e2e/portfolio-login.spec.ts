import { expect, test, type Page } from '@playwright/test'
import { mkdirSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

const evidence = process.env.PORTFOLIO_LOGIN_EVIDENCE_DIR ?? join(tmpdir(), 'ecommerce-agent-login-qa')

async function login(page: Page, persona: 'customer' | 'merchant' = 'customer') {
  await page.goto(persona === 'customer' ? '/demo' : '/demo?role=merchant')
  await page.getByRole('textbox', { name: '账号' }).fill(persona === 'customer' ? 'linxiao' : 'zhouning')
  await page.getByLabel('密码').fill('demo2026')
  await page.getByRole('button', { name: persona === 'customer' ? /登录顾客空间/ : /登录商家工作台/ }).click()
  await expect(page).toHaveURL(/\/demo\/app/)
  await expect(page.getByRole('heading', { name: persona === 'customer' ? '购物助手' : '店铺助手', exact: true })).toBeVisible()
  await expect(page.locator('.workbench-side-panel')).toHaveCount(0)
  await expect(page.getByRole('button', { name: '展开信息栏' })).toHaveCount(0)
}

function observeErrors(page: Page, errors: string[]) {
  page.on('pageerror', error => errors.push(error.message))
  page.on('console', message => {
    if (message.type() === 'error' && !message.text().includes('status of 401')) errors.push(message.text())
  })
}

test.beforeEach(async ({ request }) => {
  mkdirSync(evidence, { recursive: true })
  const metadata = await request.get('/demo/meta')
  expect(metadata.ok()).toBe(true)
  expect((await metadata.json()).external_calls).toBe('disabled-or-simulated')
})

test('twenty browser relogins, persona switching and an expired cookie all recover', async ({ page }) => {
  const errors: string[] = []
  observeErrors(page, errors)
  await login(page)
  const original = (await page.context().cookies()).find(cookie => cookie.name === 'portfolio_demo_session')!
  for (let index = 1; index < 20; index++) await login(page)
  await login(page, 'merchant')
  await login(page, 'customer')
  const authenticated = await page.request.get('/auth/session')
  expect((await authenticated.json()).subject).toBe('portfolio:synthetic-customer')
  await page.screenshot({ path: join(evidence, 'login-recovered-desktop.png'), fullPage: false })

  await page.context().addCookies([original])
  await page.reload()
  await expect(page.getByRole('alert')).toHaveText('登录已失效，请重新登录。')
  await expect(page.getByRole('link', { name: '重新登录' })).toHaveAttribute('href', '/demo')
  await expect(page).toHaveURL(/\/demo\/app/)
  await page.screenshot({ path: join(evidence, 'session-expired-desktop.png'), fullPage: false })
  await page.setViewportSize({ width: 390, height: 844 })
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
  await page.screenshot({ path: join(evidence, 'session-expired-mobile.png'), fullPage: false })
  await page.getByRole('link', { name: '重新登录' }).click()
  await expect(page).toHaveURL(/\/demo$/)
  await login(page)
  expect(errors).toEqual([])
})

test('an eleventh customer browser evicts the oldest and leaves the merchant signed in', async ({ browser }, testInfo) => {
  const contexts = []
  const errors: string[] = []
  try {
    const merchantContext = await browser.newContext({ baseURL: String(testInfo.project.use.baseURL) })
    contexts.push(merchantContext)
    const merchant = await merchantContext.newPage()
    observeErrors(merchant, errors)
    await login(merchant, 'merchant')
    const customers: Page[] = []
    for (let index = 0; index < 11; index++) {
      const context = await browser.newContext({ baseURL: String(testInfo.project.use.baseURL) })
      contexts.push(context)
      const page = await context.newPage()
      observeErrors(page, errors)
      await login(page)
      customers.push(page)
    }
    await customers[0].reload()
    await expect(customers[0].getByRole('alert')).toHaveText('登录已失效，请重新登录。')
    const merchantSession = await merchant.request.get('/auth/session')
    expect(merchantSession.ok()).toBe(true)
    expect((await merchantSession.json()).subject).toBe('portfolio:synthetic-merchant')
    await customers[0].getByRole('link', { name: '重新登录' }).click()
    await login(customers[0])
    expect(errors).toEqual([])
  } finally {
    for (const context of contexts) await context.close()
  }
})
