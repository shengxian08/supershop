import { test, expect } from '@playwright/test'
import { spawn } from 'node:child_process'
import type { ChildProcess } from 'node:child_process'
import { mkdir } from 'node:fs/promises'
import { resolve } from 'node:path'
import type { BillReviewDetail, BillReviewEvent, BillReviewInput } from '../src/commerce/reconciliationReviewApi'

// Browser plugin unavailable: Playwright uses the actual build with synthetic HTTP facts.
const origin = 'http://127.0.0.1:5191', report = '20000000-0000-4000-8000-000000000001', stamp = '2026-09-12T12:00:00+08:00'
let server: ChildProcess
test.beforeAll(async () => {
  server = spawn(process.execPath, [resolve('node_modules/vite/bin/vite.js'), 'preview', '--host', '127.0.0.1', '--port', '5191', '--strictPort'], { windowsHide: true, stdio: 'ignore' })
  for (let i = 0; i < 100; i++) { try { if ((await fetch(origin)).ok) return } catch { /* starting */ } await new Promise(resolve => setTimeout(resolve, 100)) }
  throw new Error('Bill investigation preview did not start')
})
test.afterAll(() => server?.kill())

for (const viewport of [{ width: 1440, height: 900 }, { width: 976, height: 644 }, { width: 390, height: 844 }]) {
  test(`human bill findings and original request recovery ${viewport.width}`, async ({ page }) => {
    await page.setViewportSize(viewport)
    const errors: string[] = [], external: string[] = []
    page.on('pageerror', e => errors.push(e.message))
    page.on('request', r => { if (!r.url().startsWith(origin) && !r.url().startsWith('data:')) external.push(r.url()) })
    let detail: BillReviewDetail = { item: { reconciliation_id: report, bill_date: '2026-09-12', entry: { ordinal: 1, kind: 'payment', issue: 'amount_mismatch', trade_no: 'WECHAT-SYNTHETIC-20260912', refund_no: null, order_no: 'ORDER-SYNTHETIC-001', payment_id: report, refund_id: null, order_id: report, channel_amount_minor: 29900, local_amount_minor: 25900, channel_state: 'SUCCESS', local_state: 'paid', occurred_at: stamp, local_occurred_at: stamp, fee_minor: 179 }, review: { case_id: null, state: 'unreviewed', version: 0, created_at: null, updated_at: null } }, events: [], has_more: false, next_cursor: null }
    const receipts = new Map<string, BillReviewEvent>()
    let writes = 0, recoveries = 0
    const base = '/commerce/merchant/reconciliation-reviews', csrf = 'c'.repeat(43)
    await page.route(/^https?:\/\/[^/]+\/(auth|commerce|storefront|agent|health)\//, async route => {
      const req = route.request(), url = new URL(req.url()), path = url.pathname
      const json = (value: unknown) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(value) })
      if (path === '/auth/session') return json({ authenticated: true, login_available: true, tenant_id: report, customer_id: report, subject: 'synthetic-merchant', csrf_token: csrf, expires_at: new Date(Date.now() + 3600000).toISOString() })
      if (path === '/commerce/access') return json({ role: 'catalog_manager' })
      if (path === base + '/queue') return json({ items: url.searchParams.get('state') === 'attention' && detail.item.review.state === 'recorded' ? [] : [detail.item], has_more: false, next_cursor: null })
      if (path.startsWith(base + '/requests/')) {
        recoveries++
        const event = receipts.get(path.split('/').at(-1)!)
        expect(event).toBeDefined()
        return json({ event, current: detail, replayed: true })
      }
      if (path === `${base}/${report}/entries/1` && req.method() === 'POST') {
        expect(req.headers()['x-csrf-token']).toBe(csrf)
        const input = req.postDataJSON() as BillReviewInput
        expect(input.expected_version).toBe(detail.item.review.version)
        writes++
        const event: BillReviewEvent = { version: detail.item.review.version + 1, client_request_id: input.client_request_id, action: input.action, before_state: detail.item.review.state, after_state: input.action === 'record' ? 'recorded' : 'in_progress', note: input.note, actor_subject: 'synthetic-merchant', created_at: stamp }
        receipts.set(input.client_request_id, event)
        detail = { ...detail, item: { ...detail.item, review: { case_id: report, version: event.version, state: event.after_state, created_at: stamp, updated_at: stamp } }, events: [event, ...detail.events] }
        return json({ event, current: detail, replayed: false, unexpected_raw: 'PRIVATE_UNSAFE_REPLY' })
      }
      if (path === `${base}/${report}/entries/1`) return json(detail)
      if (path === '/commerce/cart') return json({ version: 0, items: [], currency: null, total_amount_minor: 0, quote_digest: 'a'.repeat(64) })
      return json({ items: [], has_more: false, next_cursor: null })
    })
    const evidence = resolve('../docs/reviews/phase21/screenshots'); await mkdir(evidence, { recursive: true })
    await page.goto(origin + '/app#reconciliation-reviews')
    await expect(page.getByRole('navigation', { name: '商城导航' }).getByRole('button')).toHaveCount(8)
    await page.getByRole('button', { name: /处理差异.*#1/ }).click()
    await expect(page.getByRole('heading', { name: '差异详情', exact: true })).toBeFocused()
    await expect(page.getByRole('heading', { name: '差异详情', exact: true })).toBeInViewport()
    await expect(page.getByRole('button', { name: '开始核对' })).toBeDisabled()
    expect(writes).toBe(0)
    await page.getByLabel('核对说明').fill('正在核实订单成交金额和渠道原始交易。')
    await page.getByRole('button', { name: '开始核对' }).click()
    await expect(page.getByRole('alert')).toBeVisible()
    await page.getByRole('button', { name: '商品浏览', exact: true }).click()
    await page.getByRole('navigation', { name: '商城导航' }).getByRole('button', { name: '支付核查', exact: true }).click()
    await page.getByRole('button', { name: '差异处理', exact: true }).click()
    await page.getByRole('button', { name: '查询并恢复原处理请求' }).click()
    await expect(page.getByText(/已确认原操作.*第 1 次/)).toBeVisible()
    expect(writes).toBe(1); expect(recoveries).toBe(1)
    await page.getByLabel('核对说明').fill('已核实差异来源，记录核对结论并保留原始账单。')
    await page.getByRole('button', { name: '记录结论', exact: true }).click()
    await page.getByRole('button', { name: '查询并恢复原处理请求' }).click()
    await expect(page.getByRole('heading', { name: '人工核对 · 已记录结论' })).toBeVisible()
    await page.screenshot({ path: resolve(evidence, `bill-review-recorded-${viewport.width}.png`), fullPage: true })
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    await page.reload()
    await page.getByLabel('处理范围').selectOption('recorded')
    await page.getByRole('button', { name: /处理差异.*#1/ }).click()
    await expect(page.getByText('已核实差异来源，记录核对结论并保留原始账单。', { exact: true })).toBeVisible()
    await page.getByLabel('核对说明').fill('收到新证据，重新核对。')
    await page.getByRole('button', { name: '重新核对', exact: true }).click()
    await page.getByRole('button', { name: '查询并恢复原处理请求' }).click()
    await expect(page.getByRole('heading', { name: '人工核对 · 核对中' })).toBeVisible()
    expect(writes).toBe(3); expect(recoveries).toBe(3)
    await expect(page.getByText('PRIVATE_UNSAFE_REPLY')).toHaveCount(0)
    expect(errors).toEqual([]); expect(external).toEqual([])
  })
}
