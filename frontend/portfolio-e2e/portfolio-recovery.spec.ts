import { expect, test, type Page } from '@playwright/test'
import { mkdirSync, readFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

// Browser plugin not available: use the repository Playwright workflow.
const evidence = process.env.PORTFOLIO_AUDIT_EVIDENCE_DIR ?? join(tmpdir(), 'supershop-audit-20261105', 'browser')

async function enter(page: Page, persona: 'customer' | 'merchant') {
  await page.goto(persona === 'merchant' ? '/demo?role=merchant' : '/demo')
  await page.getByRole('textbox', { name: '账号' }).fill(persona === 'customer' ? 'linxiao' : 'zhouning')
  await page.getByLabel('密码').fill('demo2026')
  await page.getByRole('button', { name: persona === 'customer' ? /登录顾客空间/ : /登录商家工作台/ }).click()
  await expect(page).toHaveURL(/\/demo\/app/)
}

test('committed demo state survives an application restart', async ({ page }) => {
  mkdirSync(evidence, { recursive: true })
  const dispatch = JSON.parse(readFileSync(join(evidence, 'portfolio-dispatch.json'), 'utf8')) as { order_no: string; tracking_number: string }
  expect(dispatch.order_no).toBe('SYNTH-20260916-001')
  expect(dispatch.tracking_number).toMatch(/^SYNTH-[A-Z0-9-]+$/)
  const consoleErrors: string[] = []
  page.on('console', message => { if (message.type() === 'error') consoleErrors.push(message.text()) })
  page.on('pageerror', error => consoleErrors.push(error.message))

  await enter(page, 'customer')
  await page.getByRole('button', { name: '购物车与订单', exact: true }).click()
  await expect(page.getByLabel(/数量 · 青岚降噪耳机/)).toHaveValue('2')
  const order = page.locator('article.purchase-order').filter({ has: page.getByRole('heading', { name: dispatch.order_no, exact: true }) })
  await order.getByRole('button', { name: '物流与收货', exact: true }).click()
  const logistics = page.getByRole('dialog', { name: '物流与收货', exact: true })
  await expect(logistics.getByText(dispatch.tracking_number, { exact: true })).toBeVisible()
  await page.screenshot({ path: join(evidence, 'recovery-customer-logistics.png'), fullPage: false })
  await logistics.getByRole('button', { name: '关闭物流与收货', exact: true }).click()

  await enter(page, 'merchant')
  await page.getByRole('button', { name: '售后审核', exact: true }).click()
  await page.locator('article.aftersale-summary').filter({ hasText: dispatch.order_no }).getByRole('button', { name: '查看售后详情', exact: true }).click()
  const aftersales = page.getByRole('dialog', { name: '售后详情', exact: true })
  await expect(aftersales.getByText('等待寄回商品', { exact: true })).toBeVisible()
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
  await page.screenshot({ path: join(evidence, 'recovery-merchant-aftersale.png'), fullPage: false })
  expect(consoleErrors).toEqual([])
})
