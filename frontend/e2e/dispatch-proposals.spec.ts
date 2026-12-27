import { test, expect } from '@playwright/test'
import { spawn } from 'node:child_process'
import type { ChildProcess } from 'node:child_process'
import { mkdir } from 'node:fs/promises'
import { resolve } from 'node:path'
import { dispatchProposalFixture, appliedDispatchFixture } from '../src/commerce/dispatchProposalFixtures'
import { detailFixture } from '../src/commerce/fulfillmentFixtures'

// Browser plugin not available; repository Playwright is the authorized fallback.
// Flow: Agent -> pending dispatch review -> explicit confirmation -> uncertain
// reply -> switch tabs -> GET recovery -> immutable result -> expiry -> logout.
// All HTTP records are synthetic; no customer or live carrier is contacted.
const origin = 'http://127.0.0.1:5185'
let server: ChildProcess
test.beforeAll(async () => {
  server = spawn(process.execPath, [resolve('node_modules/vite/bin/vite.js'), '--host', '127.0.0.1', '--port', '5185'], { cwd: process.cwd(), windowsHide: true, stdio: 'ignore' })
  for (let i = 0; i < 100; i++) { try { if ((await fetch(origin)).ok) return } catch { /* starting */ } await new Promise(resolve => setTimeout(resolve, 100)) }
  throw new Error('Dispatch proposal frontend server did not start')
})
test.afterAll(() => server?.kill())

for (const viewport of [{ width: 1440, height: 900 }, { width: 976, height: 644 }, { width: 390, height: 844 }]) {
  test(`synthetic HTTP dispatch review recovery and expiry ${viewport.width}`, async ({ page }) => {
    await page.setViewportSize(viewport)
    const errors: string[] = [], external: string[] = []
    page.on('pageerror', error => errors.push(error.message))
    page.on('console', entry => { if (['error', 'warning'].includes(entry.type())) errors.push(entry.text()) })
    page.on('request', req => { if (!req.url().startsWith(origin) && !req.url().startsWith('data:')) external.push(req.url()) })
    const pending = structuredClone(dispatchProposalFixture), applied = structuredClone(appliedDispatchFixture), csrf = 'c'.repeat(43)
    pending.order.order_no = '合成测试发货订单-001'; applied.order.order_no = pending.order.order_no
    const fixtureNow = Date.now()
    const expired = { ...pending, proposal_id: '30000000-0000-4000-8000-000000000002', status: 'expired', created_at: new Date(fixtureNow - 1800000).toISOString(), expires_at: new Date(fixtureNow - 900000).toISOString(), finished_at: new Date(fixtureNow).toISOString(), order: { ...pending.order, order_no: '合成测试过期订单-002', created_at: new Date(fixtureNow - 3600000).toISOString() } }
    let writes = 0, detailReads = 0, recoveryReads = 0, recovered = false, authenticated = true
    await page.route(/^https?:\/\/[^/]+\/(auth|commerce|storefront|agent|health)\//, async route => {
      const req = route.request(), path = new URL(req.url()).pathname
      const json = (value: unknown) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(value) })
      if (path === '/auth/session') return json(authenticated ? { authenticated: true, login_available: true, tenant_id: pending.order.order_id, customer_id: pending.order.order_id, subject: 'dispatch-synthetic', csrf_token: csrf, expires_at: new Date(Date.now() + 3600000).toISOString() } : { authenticated: false, login_available: true })
      if (req.method() !== 'GET') expect(req.headers()['x-csrf-token']).toBe(csrf)
      if (path === '/auth/logout') { authenticated = false; return route.fulfill({ status: 204 }) }
      if (path === '/commerce/access') return json({ role: 'catalog_manager' })
      if (path === '/commerce/dispatch-proposals') return json({ items: [recovered ? applied : pending, expired] })
      if (path === `/commerce/dispatch-proposals/${pending.proposal_id}`) { recoveryReads++; recovered = true; return json(applied) }
      if (path === `/commerce/dispatch-proposals/${pending.proposal_id}/confirm`) {
        writes++; expect(req.postDataJSON()).toEqual({ digest: pending.digest })
        // Simulated committed write with malformed response through the real parser.
        return json({ ...applied, result: { ...applied.result, order_id: pending.proposal_id } })
      }
      if (path === `/commerce/merchant/orders/${pending.order.order_id}`) { detailReads++; return json(detailFixture) }
      if (path === '/commerce/proposals' || path === '/commerce/image-proposals') return json({ items: [] })
      if (path === '/commerce/cart') return json({ version: 0, items: [], total_amount_minor: 0, currency: null, quote_digest: 'a'.repeat(64) })
      if (path === '/agent/sessions') return json({ sessions: [], has_more: false, next_cursor: null })
      if (path.startsWith('/health/')) return json({ status: 'ok' })
      return json({ items: [], has_more: false, next_cursor: null })
    })
    const evidence = resolve('../docs/reviews/phase15/screenshots'); await mkdir(evidence, { recursive: true })
    await page.goto(origin + '/app#agent'); await expect(page).toHaveTitle('电商 Agent · 交互演示')
    await page.getByRole('button', { name: '待确认操作' }).click(); await page.getByRole('button', { name: '订单发货', exact: true }).click()
    const panel = page.getByRole('region', { name: 'Agent 订单发货提案' }), card = panel.getByRole('article').filter({ has: page.getByRole('heading', { name: pending.order.order_no }) })
    await expect(card.getByText('待确认 · 尚未发货')).toBeVisible(); expect(detailReads).toBe(0); expect(writes).toBe(0)
    await panel.scrollIntoViewIfNeeded(); await page.screenshot({ path: resolve(evidence, `dispatch-review-${viewport.width}.png`) })
    await card.getByRole('button', { name: '查看收货地址' }).click(); await expect(card.getByText(/13800000000/)).toBeVisible(); expect(detailReads).toBe(1)
    await page.getByRole('button', { name: '图片任务提案', exact: true }).click(); await expect(page.getByText(/13800000000/)).toHaveCount(0)
    await page.getByRole('button', { name: '订单发货', exact: true }).click(); await expect(card.getByRole('button', { name: '确认发货方案' })).toBeVisible(); expect(detailReads).toBe(1)
    await card.getByRole('button', { name: '确认发货方案' }).click(); expect(writes).toBe(0)
    await expect(card.getByRole('group', { name: '明确确认整单发货' })).toBeVisible()
    await card.getByRole('button', { name: '暂不执行' }).click(); expect(writes).toBe(0)
    await card.getByRole('button', { name: '确认发货方案' }).click(); await card.getByRole('button', { name: '已核对，确认登记整单发货' }).click()
    await expect(panel.getByRole('button', { name: '查询并恢复原操作' })).toBeVisible(); expect(writes).toBe(1)
    await page.getByRole('button', { name: '待确认操作' }).click(); await page.getByRole('button', { name: '待确认操作' }).click()
    await panel.getByRole('button', { name: '查询并恢复原操作' }).click(); await expect(card.getByRole('heading', { name: '本次执行结果' })).toBeVisible()
    expect(writes).toBe(1); expect(recoveryReads).toBe(1)
    await card.screenshot({ path: resolve(evidence, `dispatch-result-${viewport.width}.png`) })
    const expiredCard = panel.getByRole('article').filter({ has: page.getByRole('heading', { name: expired.order.order_no }) })
    await expect(expiredCard.getByText('已过期 · 未执行')).toBeVisible(); await expect(expiredCard.getByRole('button', { name: '确认发货方案' })).toHaveCount(0)
    await expiredCard.screenshot({ path: resolve(evidence, `dispatch-expired-${viewport.width}.png`) })
    await page.reload(); await page.getByRole('button', { name: '待确认操作' }).click(); await page.getByRole('button', { name: '订单发货', exact: true }).click()
    await expect(card.getByRole('heading', { name: '本次执行结果' })).toBeVisible(); expect(writes).toBe(1)
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    expect(await page.locator('vite-error-overlay').count()).toBe(0)
    expect(await page.evaluate(() => JSON.stringify(localStorage))).not.toContain(pending.digest)
    expect(await page.evaluate(() => JSON.stringify(localStorage))).not.toContain('13800000000')
    await page.getByRole('button', { name: '退出本站' }).click(); await expect(page.getByRole('button', { name: '安全登录' })).toBeVisible()
    await expect(page.getByText(/13800000000/)).toHaveCount(0); expect(errors).toEqual([]); expect(external).toEqual([])
  })
}
