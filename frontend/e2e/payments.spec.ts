import { test, expect } from '@playwright/test'
import { spawn } from 'node:child_process'
import type { ChildProcess } from 'node:child_process'
import { mkdir } from 'node:fs/promises'
import { resolve } from 'node:path'
import type { PaymentView } from '../src/commerce/paymentApi'
import type { PurchaseOrder } from '../src/commerce/purchasingApi'

// Synthetic HTTP contract UI QA: no merchant key, real WeChat, or real charge.
// Browser plugin not available; repository Playwright is the permitted fallback.
// Flow: historical pending order -> locally generated Native QR -> simulated
// provider confirmation -> server paid order -> refreshed history -> logout.
const origin = 'http://127.0.0.1:5183'
let server: ChildProcess
test.beforeAll(async () => {
  server = spawn(process.execPath, [resolve('node_modules/vite/bin/vite.js'), '--host', '127.0.0.1', '--port', '5183'], { cwd: process.cwd(), windowsHide: true, stdio: 'ignore' })
  for (let i = 0; i < 100; i++) {
    try { if ((await fetch(origin)).ok) return } catch { /* starting */ }
    await new Promise(resolve => setTimeout(resolve, 100))
  }
  throw new Error('Payment frontend server did not start')
})
test.afterAll(() => server?.kill())

for (const viewport of [{ width: 1440, height: 900 }, { width: 976, height: 644 }, { width: 390, height: 844 }]) {
  test(`synthetic HTTP Native QR server confirmation and history ${viewport.width}`, async ({ page }) => {
    await page.setViewportSize(viewport)
    const errors: string[] = [], externalRequests: string[] = []
    page.on('pageerror', error => errors.push(error.message))
    page.on('console', entry => {
      // A 404 payment GET is the specified not-started state, handled in the UI.
      if (['error', 'warning'].includes(entry.type()) && !(entry.location().url.endsWith('/payment') && entry.text().includes('404'))) errors.push(entry.text())
    })
    page.on('request', req => { if (!req.url().startsWith(origin) && !req.url().startsWith('data:')) externalRequests.push(req.url()) })
    const id = '10000000-0000-4000-8000-000000000001', paymentId = '20000000-0000-4000-8000-000000000001'
    const csrf = 'c'.repeat(43), now = new Date().toISOString(), expiry = new Date(Date.now() + 900000).toISOString()
    let authenticated = true, created = false, providerConfirmed = false, starts = 0, cartReads = 0, orderReads = 0
    const order: PurchaseOrder = { order_id: id, order_no: 'WX-SYNTHETIC-001', status: 'pending_payment', currency: 'CNY', total_amount_minor: 29900,
      items: [{ product_id: id, sku: 'HEADPHONE-01', name: '无线降噪耳机', quantity: 1, unit_price_minor: 29900, line_total_minor: 29900, currency: 'CNY' }],
      shipping: { recipient: '合成测试顾客', phone: '13800000000', country: 'CN', region: '上海市', city: '上海市', address_line: '合成测试地址 1 号', postal_code: '' },
      created_at: now, expires_at: expiry, cancelled_reason: null }
    const payment: PaymentView = { payment_id: paymentId, order_id: id, provider: 'wechatpay', state: 'open', amount_minor: 29900, currency: 'CNY',
      code_url: 'weixin://wxpay/bizpayurl/up?pr=synthetic_native_qr', cancel_requested: false, expires_at: expiry, updated_at: now, failure_code: null }
    await page.route(/^https?:\/\/[^/]+\/(auth|commerce|storefront|agent|health)\//, async route => {
      const request = route.request(), path = new URL(request.url()).pathname, method = request.method()
      const json = (value: unknown, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(value) })
      if (path === '/auth/session') return json(authenticated ? { authenticated: true, login_available: true, tenant_id: id, customer_id: id, subject: 'payment-fixture', csrf_token: csrf, expires_at: new Date(Date.now() + 3600000).toISOString() } : { authenticated: false, login_available: true })
      if (method !== 'GET') expect(request.headers()['x-csrf-token']).toBe(csrf)
      if (path === '/auth/logout') { authenticated = false; return route.fulfill({ status: 204 }) }
      if (path === '/commerce/access') return json({ role: null })
      if (path === '/commerce/payments/config') return json({ enabled: true, provider: 'wechatpay', mode: 'native' })
      if (path === `/commerce/orders/${id}/payment`) {
        if (method === 'POST') {
          expect(request.postDataJSON()).toEqual({ client_request_id: expect.stringMatching(/^[0-9a-f-]{36}$/) })
          created = true; starts++; return json({ ...payment, state: 'creating', code_url: null }, 202)
        }
        if (!created) return json({ error: { code: 'PAYMENT_NOT_FOUND' } }, 404)
        return json(providerConfirmed ? { ...payment, state: 'paid', code_url: null } : payment)
      }
      if (path === '/commerce/orders') return json({ items: [{ ...order, status: providerConfirmed ? 'paid' : 'pending_payment' }], has_more: false, next_cursor: null })
      if (path === `/commerce/orders/${id}`) { orderReads++; return json({ ...order, status: providerConfirmed ? 'paid' : 'pending_payment' }) }
      if (path === '/commerce/cart') { cartReads++; return json({ version: 2, items: [], total_amount_minor: 0, currency: null, quote_digest: 'a'.repeat(64) }) }
      if (path === '/agent/sessions') return json({ sessions: [], has_more: false, next_cursor: null })
      if (path.startsWith('/health/')) return json({ status: 'ok' })
      return json({ items: [], has_more: false, next_cursor: null })
    })
    const evidence = resolve('../docs/reviews/phase13/screenshots'); await mkdir(evidence, { recursive: true })
    await page.goto(origin + '/app#purchases')
    await expect(page).toHaveTitle('电商 Agent · 交互演示')
    await expect(page.getByRole('heading', { name: '购物车与订单' })).toBeVisible()
    await page.screenshot({ path: resolve(evidence, `purchases-entry-${viewport.width}.png`) })
    await page.getByRole('button', { name: '微信支付', exact: true }).click()
    await page.getByRole('button', { name: '生成微信付款码' }).click()
    await expect(page.getByText('正在生成微信付款码…')).toBeVisible()
    await expect(page.getByAltText('微信支付付款二维码')).toBeVisible()
    expect(starts).toBe(1)
    await expect(page.getByAltText('微信支付付款二维码')).toHaveAttribute('src', /^data:image\/png;base64,/)
    await expect(page.getByText('等待微信扫码付款')).toBeVisible()
    await expect(page.getByText(/手机上浏览时，可在另一台设备/)).toBeVisible()
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    await page.getByRole('region', { name: '历史订单' }).screenshot({ path: resolve(evidence, `wechat-qr-${viewport.width}.png`) })
    // Reload restores the server's original payment with GET; never creates another.
    await page.reload()
    await page.getByRole('button', { name: '微信支付', exact: true }).click()
    await expect(page.getByAltText('微信支付付款二维码')).toBeVisible()
    expect(starts).toBe(1)
    const beforeCart = cartReads
    providerConfirmed = true // Synthetic provider callback has been verified by the fixture server.
    await expect(page.getByRole('region', { name: '历史订单' })).toContainText('已付款')
    await expect(page.getByAltText('微信支付付款二维码')).toHaveCount(0)
    expect(orderReads).toBeGreaterThan(0); expect(cartReads).toBeGreaterThan(beforeCart)
    await page.getByRole('button', { name: '刷新订单', exact: true }).click()
    await expect(page.getByRole('region', { name: '历史订单' })).toContainText('已付款')
    await page.getByRole('region', { name: '历史订单' }).screenshot({ path: resolve(evidence, `wechat-paid-${viewport.width}.png`) })
    await page.reload()
    await expect(page.getByRole('region', { name: '历史订单' })).toContainText('已付款')
    expect(await page.locator('vite-error-overlay').count()).toBe(0)
    expect(await page.evaluate(() => JSON.stringify(localStorage))).not.toContain('weixin:')
    await page.getByRole('button', { name: '退出本站' }).click()
    await expect(page.getByRole('button', { name: '安全登录' })).toBeVisible()
    await expect(page.getByText('WX-SYNTHETIC-001')).toHaveCount(0)
    expect(errors).toEqual([]); expect(externalRequests).toEqual([])
  })
}
