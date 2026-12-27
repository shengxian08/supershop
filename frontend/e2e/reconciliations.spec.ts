import { test, expect } from '@playwright/test'
import { spawn } from 'node:child_process'
import type { ChildProcess } from 'node:child_process'
import { mkdir } from 'node:fs/promises'
import { resolve } from 'node:path'
import type { ReconciliationDetail, ReconciliationInput } from '../src/commerce/reconciliationApi'
import { managedPaymentFixture, managedDetailFixture } from '../src/commerce/paymentReviewFixtures'

// Browser plugin unavailable: existing Playwright exercises the actual built UI with synthetic HTTP.
const origin = 'http://127.0.0.1:5190', id = '20000000-0000-4000-8000-000000000001', requestId = '20000000-0000-4000-8000-000000000002'
let server: ChildProcess
test.beforeAll(async () => {
  server = spawn(process.execPath, [resolve('node_modules/vite/bin/vite.js'), 'preview', '--host', '127.0.0.1', '--port', '5190'], { windowsHide: true, stdio: 'ignore' })
  for (let i = 0; i < 100; i++) { try { if ((await fetch(origin)).ok) return } catch { /* starting */ } await new Promise(resolve => setTimeout(resolve, 100)) }
  throw new Error('Trade bill preview did not start')
})
test.afterAll(() => server?.kill())
const snapshot: ReconciliationDetail = {
  report: { reconciliation_id: id, bill_date: '2026-09-12', state: 'succeeded', outcome: 'differences', failure_code: null,
    created_at: '2026-09-13T04:00:00Z', started_at: '2026-09-13T04:00:01Z', finished_at: '2026-09-13T04:00:02Z',
    total_count: 2, matched_count: 0, difference_count: 1, undated_local_count: 1,
    bill_payment_minor: 29900, bill_refund_minor: 0, local_payment_minor: 25900, local_refund_minor: 0, currency: 'CNY' },
  client_request_id: requestId, reason: '核对合成交易账单', snapshot_at: '2026-09-13T04:00:02Z', sha256: 'a'.repeat(64), channel_sha1: 'b'.repeat(40),
}
const entry = { ordinal: 1, kind: 'payment', issue: 'amount_mismatch', trade_no: managedPaymentFixture.payment_id.replaceAll('-', ''), refund_no: null, order_no: managedPaymentFixture.order_no,
  payment_id: managedPaymentFixture.payment_id, refund_id: null, order_id: managedPaymentFixture.order_id, channel_amount_minor: 29900, local_amount_minor: 25900,
  channel_state: 'SUCCESS', local_state: 'paid', occurred_at: '2026-09-12T03:00:00Z', local_occurred_at: '2026-09-12T03:00:00Z', fee_minor: 179 }

for (const viewport of [{ width: 1440, height: 900 }, { width: 976, height: 644 }, { width: 390, height: 844 }]) {
  test(`trade bill snapshot and unknown request recovery ${viewport.width}`, async ({ page }) => {
    await page.setViewportSize(viewport)
    const errors: string[] = [], external: string[] = []
    page.on('pageerror', error => errors.push(error.message))
    page.on('request', req => { if (!req.url().startsWith(origin) && !req.url().startsWith('data:')) external.push(req.url()) })
    let input: ReconciliationInput | null = null, writes = 0, recoveries = 0
    const base = '/commerce/merchant/reconciliations', csrf = 'c'.repeat(43)
    const latest = () => input ? { ...snapshot, client_request_id: input.client_request_id, reason: input.reason } : snapshot
    await page.route(/^https?:\/\/[^/]+\/(auth|commerce|storefront|agent|health)\//, async route => {
      const req = route.request(), path = new URL(req.url()).pathname
      const json = (value: unknown) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(value) })
      if (path === '/auth/session') return json({ authenticated: true, login_available: true, tenant_id: id, customer_id: id, subject: 'synthetic-bills', csrf_token: csrf, expires_at: new Date(Date.now() + 3600000).toISOString() })
      if (path === '/commerce/access') return json({ role: 'catalog_manager' })
      if (path === base + '/config') return json({ enabled: true, min_bill_date: '2026-06-13', max_bill_date: '2026-09-12', timezone: 'Asia/Shanghai' })
      if (path === base && req.method() === 'POST') {
        expect(req.headers()['x-csrf-token']).toBe(csrf)
        input = req.postDataJSON(); writes++
        return json({ ...latest(), unexpected_raw: 'PRIVATE_MALFORMED_REPLY' })
      }
      if (path === base) return json({ items: [snapshot.report], has_more: false, next_cursor: null })
      if (path.startsWith(base + '/requests/')) { recoveries++; expect(path).toBe(base + '/requests/' + input!.client_request_id); return json(latest()) }
      if (path === base + '/' + id) return json(latest())
      if (path === base + '/' + id + '/entries') return json({ items: [entry, { ...entry, ordinal: 2, issue: 'undated_local', trade_no: 'undated-synthetic', channel_amount_minor: null, channel_state: null, occurred_at: null, local_occurred_at: null, fee_minor: null }], has_more: false, next_cursor: null })
      if (path === '/commerce/merchant/payments') return json({ items: [managedPaymentFixture], has_more: false, next_cursor: null })
      if (path === '/commerce/merchant/payments/' + managedPaymentFixture.payment_id) return json(managedDetailFixture)
      if (path === '/commerce/cart') return json({ version: 0, items: [], currency: null, total_amount_minor: 0, quote_digest: 'a'.repeat(64) })
      if (path === '/agent/sessions') return json({ sessions: [], has_more: false, next_cursor: null })
      if (path.startsWith('/health/')) return json({ status: 'ok' })
      return json({ items: [], has_more: false, next_cursor: null })
    })
    const evidence = resolve('../docs/reviews/phase20/screenshots'); await mkdir(evidence, { recursive: true })
    await page.goto(origin + '/app#reconciliations')
    await expect(page.getByRole('heading', { name: '交易账单', exact: true })).toBeVisible()
    await expect(page.getByRole('navigation', { name: '商城导航' }).getByRole('button')).toHaveCount(8)
    await page.getByRole('button', { name: '查看对账快照 · 2026-09-12' }).click()
    await expect(page.getByRole('heading', { name: '#1 · 支付 · 金额不一致' })).toBeVisible()
    await page.screenshot({ path: resolve(evidence, `trade-bill-differences-${viewport.width}.png`), fullPage: true })
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    await page.getByRole('button', { name: '查看本地支付记录' }).first().click()
    await expect(page.getByRole('region', { name: '支付核查详情', exact: true })).toContainText(managedPaymentFixture.order_no)
    expect(writes).toBe(0)
    await page.getByRole('button', { name: '交易账单', exact: true }).click()
    await page.getByLabel('对账原因', { exact: true }).fill('核对合成交易账单')
    await page.getByRole('button', { name: '创建交易账单快照' }).click()
    await expect(page.getByRole('button', { name: '查询并恢复原对账请求' })).toBeVisible()
    await page.screenshot({ path: resolve(evidence, `trade-bill-recovery-${viewport.width}.png`), fullPage: true })
    await page.getByRole('button', { name: '商品浏览', exact: true }).click()
    await page.getByRole('navigation', { name: '商城导航' }).getByRole('button', { name: '支付核查', exact: true }).click()
    await page.getByRole('button', { name: '交易账单', exact: true }).click()
    await page.getByRole('button', { name: '查询并恢复原对账请求' }).click()
    await expect(page.getByRole('heading', { name: '#1 · 支付 · 金额不一致' })).toBeVisible()
    expect(writes).toBe(1); expect(recoveries).toBe(1)
    await expect(page.getByRole('button', { name: '查询并恢复原对账请求' })).toHaveCount(0)
    await page.reload()
    await page.getByRole('button', { name: '查看对账快照 · 2026-09-12' }).click()
    await expect(page.getByRole('heading', { name: '#1 · 支付 · 金额不一致' })).toBeVisible()
    await expect(page.getByText('PRIVATE_MALFORMED_REPLY')).toHaveCount(0)
    expect(errors).toEqual([]); expect(external).toEqual([])
  })
}
