import { test, expect } from '@playwright/test'
import { spawn } from 'node:child_process'
import type { ChildProcess } from 'node:child_process'
import { mkdir } from 'node:fs/promises'
import { resolve } from 'node:path'
import { managedPaymentFixture, paymentRecheckFixture, resolvedRecheckFixture } from '../src/commerce/paymentReviewFixtures'
import type { PaymentRecheck, RecheckInput } from '../src/commerce/paymentReviewApi'

// Browser plugin not available; repository Playwright is the authorized fallback.
// Synthetic HTTP -> real CommerceApi/CSRF/parser -> review reason -> unknown POST
// -> navigation -> existing-request GET -> running poll -> paid, plus unresolved
// provider-mismatch history. Never contacts a payment provider or uses payer data.
const origin = 'http://127.0.0.1:5186'
let server: ChildProcess
test.beforeAll(async () => {
  server = spawn(process.execPath, [resolve('node_modules/vite/bin/vite.js'), '--host', '127.0.0.1', '--port', '5186'], { cwd: process.cwd(), windowsHide: true, stdio: 'ignore' })
  for (let i = 0; i < 100; i++) { try { if ((await fetch(origin)).ok) return } catch { /* starting */ } await new Promise(resolve => setTimeout(resolve, 100)) }
  throw new Error('Payment review frontend server did not start')
})
test.afterAll(() => server?.kill())

for (const viewport of [{ width: 1440, height: 900 }, { width: 976, height: 644 }, { width: 390, height: 844 }]) {
  test(`synthetic HTTP payment review workspace ${viewport.width}`, async ({ page }) => {
    await page.setViewportSize(viewport)
    const errors: string[] = [], external: string[] = [], writes: { path: string; body: unknown }[] = []
    page.on('pageerror', error => errors.push(error.message))
    page.on('console', entry => { if (['error', 'warning'].includes(entry.type())) errors.push(entry.text()) })
    page.on('request', request => { if (!request.url().startsWith(origin) && !request.url().startsWith('data:')) external.push(request.url()) })
    const payment = { ...managedPaymentFixture, order_no: '合成支付核查订单-001' }, mismatch = { ...managedPaymentFixture, payment_id: '51000000-0000-4000-8000-000000000002', order_id: '52000000-0000-4000-8000-000000000002', order_no: '合成支付核查订单-002', provider_matches: false, failure_code: 'PAYMENT_VERIFICATION_FAILED', reservation_status: 'released' }
    const unresolved = { ...resolvedRecheckFixture, operation_id: '53000000-0000-4000-8000-000000000002', payment_id: mismatch.payment_id, outcome: 'unresolved', payment_state: 'review', observed_state: 'paid', failure_code: 'PAYMENT_VERIFICATION_FAILED', reason: '核对合成异常交易与库存状态' }
    const csrf = 'c'.repeat(43)
    let input: RecheckInput | null = null, recovered = false, completed = false, detailPolls = 0, recoverGets = 0, authenticated = true
    function operation(status: 'queued' | 'running' | 'succeeded'): PaymentRecheck {
      return status === 'succeeded' ? { ...resolvedRecheckFixture, ...input! } : { ...paymentRecheckFixture, ...input!, status, started_at: status === 'running' ? paymentRecheckFixture.created_at : null }
    }
    function currentPayment() { return completed ? { ...payment, state: 'paid', order_status: 'paid', reservation_status: 'consumed', transaction_id: 'SYNTHETIC-TRANSACTION-001', failure_code: null } : { ...payment, recheck_pending: !!input } }
    await page.route(/^https?:\/\/[^/]+\/(auth|commerce|storefront|agent|health)\//, async route => {
      const request = route.request(), url = new URL(request.url()), path = url.pathname
      const json = (value: unknown) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(value) })
      if (path === '/auth/session') return json(authenticated ? { authenticated: true, login_available: true, tenant_id: payment.order_id, customer_id: payment.order_id, subject: 'payment-review-synthetic', csrf_token: csrf, expires_at: new Date(Date.now() + 3600000).toISOString() } : { authenticated: false, login_available: true })
      if (request.method() !== 'GET') expect(request.headers()['x-csrf-token']).toBe(csrf)
      if (path === '/auth/logout') { authenticated = false; return route.fulfill({ status: 204 }) }
      if (path === '/commerce/access') return json({ role: 'catalog_manager' })
      if (path === '/commerce/merchant/payments') {
        if (url.searchParams.get('state') === 'all') return json({ items: [currentPayment(), mismatch], has_more: false, next_cursor: null })
        if (url.searchParams.get('cursor') || completed) return json({ items: [mismatch], has_more: false, next_cursor: null })
        expect(url.searchParams.get('state')).toBe('review')
        return json({ items: [currentPayment()], has_more: true, next_cursor: payment.payment_id })
      }
      if (path === `/commerce/merchant/payments/${mismatch.payment_id}`) return json({ payment: mismatch, rechecks: [unresolved] })
      if (path === `/commerce/merchant/payments/${payment.payment_id}`) {
        if (recovered) { detailPolls++; if (detailPolls >= 2) completed = true }
        return json({ payment: currentPayment(), rechecks: input ? [operation(completed ? 'succeeded' : recovered ? 'running' : 'queued')] : [] })
      }
      if (path === `/commerce/merchant/payments/${payment.payment_id}/rechecks`) {
        input = request.postDataJSON() as RecheckInput; writes.push({ path, body: input })
        expect(input).toEqual({ client_request_id: expect.stringMatching(/^[0-9a-f-]{36}$/), reason: '核实合成订单支付结果' })
        // Committed durable operation; malformed reply exercises the real parser.
        return json({ ...operation('queued'), raw_payload: 'must not display' })
      }
      if (path.includes('/rechecks/')) {
        expect(path).toBe(`/commerce/merchant/payments/${payment.payment_id}/rechecks/${input!.client_request_id}`)
        recoverGets++; recovered = true; return json(operation('queued'))
      }
      if (path === '/commerce/cart') return json({ version: 0, items: [], currency: null, total_amount_minor: 0, quote_digest: 'a'.repeat(64) })
      if (path === '/agent/sessions') return json({ sessions: [], has_more: false, next_cursor: null })
      if (path.startsWith('/health/')) return json({ status: 'ok' })
      return json({ items: [], has_more: false, next_cursor: null })
    })
    const evidence = resolve('../docs/reviews/phase16/screenshots'); await mkdir(evidence, { recursive: true })
    await page.goto(origin + '/app#payment-reviews'); await expect(page).toHaveTitle('电商 Agent · 交互演示')
    await expect(page.getByRole('heading', { name: '支付核查', exact: true })).toBeVisible()
    await expect(page.getByRole('button', { name: `查看核查详情 · ${payment.order_no}` })).toBeVisible()
    await page.screenshot({ path: resolve(evidence, `payment-review-list-${viewport.width}.png`) })
    await page.getByRole('button', { name: '下一页支付' }).click(); await expect(page.getByRole('button', { name: `查看核查详情 · ${mismatch.order_no}` })).toBeVisible()
    await page.getByRole('button', { name: '上一页支付' }).click(); await page.getByRole('button', { name: `查看核查详情 · ${payment.order_no}` }).click()
    await page.getByLabel('核查原因', { exact: true }).fill('  核实合成订单支付结果  ')
    expect(writes).toHaveLength(0)
    await expect(page.getByRole('button', { name: '提交支付核查' })).toBeEnabled()
    const detail = page.getByRole('region', { name: '支付核查详情', exact: true })
    await detail.screenshot({ path: resolve(evidence, `payment-review-reason-${viewport.width}.png`) })
    await page.getByRole('button', { name: '提交支付核查' }).click(); await expect(page.getByRole('button', { name: '查询并恢复原核查请求' })).toBeVisible()
    await page.getByRole('button', { name: '商品浏览', exact: true }).click(); await expect(page.getByRole('button', { name: '查询并恢复原核查请求' })).toHaveCount(0)
    await page.getByRole('button', { name: '支付核查', exact: true }).click(); await page.getByRole('button', { name: '查询并恢复原核查请求' }).click()
    const current = page.getByRole('region', { name: '本次核查请求', exact: true })
    await expect(current.getByText('正在查询原交易')).toBeVisible()
    await expect(current.getByText('核查已确认到账')).toBeVisible()
    await expect(current.getByText('本次渠道查询结果：已支付')).toBeVisible(); await expect(current.getByText('本次处理后的支付状态：已到账')).toBeVisible()
    await expect(detail.getByText('已消费', { exact: true })).toBeVisible(); await expect(page.getByRole('button', { name: '提交支付核查' })).toHaveCount(0)
    expect(writes).toHaveLength(1); expect(recoverGets).toBe(1)
    await detail.screenshot({ path: resolve(evidence, `payment-review-paid-${viewport.width}.png`) })
    await page.getByLabel('筛选支付状态').selectOption('all'); await page.getByRole('button', { name: `查看核查详情 · ${mismatch.order_no}` }).click()
    await expect(detail.getByText('核查后仍未解决')).toBeVisible(); await expect(detail.getByText('本次渠道查询结果：已支付')).toBeVisible(); await expect(detail.getByText('本次处理后的支付状态：待核实')).toBeVisible()
    await expect(detail.getByText('支付渠道配置不匹配或未启用。可查看历史记录，当前不能提交核查。')).toBeVisible()
    await expect(page.getByRole('button', { name: '提交支付核查' })).toHaveCount(0)
    await detail.screenshot({ path: resolve(evidence, `payment-review-unresolved-${viewport.width}.png`) })
    await page.reload(); await expect(page.getByRole('heading', { name: '支付核查', exact: true })).toBeVisible()
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    expect(await page.locator('vite-error-overlay').count()).toBe(0)
    expect(await page.evaluate(() => JSON.stringify(localStorage))).not.toContain('核实合成订单支付结果')
    await expect(page.locator('img[alt*="二维码"]')).toHaveCount(0)
    await page.getByRole('button', { name: '退出本站' }).click(); await expect(page.getByRole('button', { name: '安全登录' })).toBeVisible()
    expect(errors).toEqual([]); expect(external).toEqual([]); expect(writes).toHaveLength(1)
  })
}
