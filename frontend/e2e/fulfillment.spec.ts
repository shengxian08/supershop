import { test, expect } from '@playwright/test'
import { spawn } from 'node:child_process'
import type { ChildProcess } from 'node:child_process'
import { mkdir } from 'node:fs/promises'
import { resolve } from 'node:path'
import type { FulfillmentView } from '../src/commerce/fulfillmentApi'
import type { PurchaseOrder } from '../src/commerce/purchasingApi'

// Browser plugin not available; repository Playwright is the authorized fallback.
// Flow: manager summary -> explicit private detail -> dispatch with unknown reply
// -> recover by GET -> customer shipment -> explicit second receipt -> logout.
// Entire HTTP domain is synthetic: no customer data or live carrier is used.
const origin = 'http://127.0.0.1:5184'
let server: ChildProcess
test.beforeAll(async () => {
  // Browser acceptance exercises the production bundle. Avoid the development
  // HMR WebSocket, which is unrelated to fulfillment and can exhaust ephemeral
  // sockets after the full PostgreSQL suite on Windows.
  server = spawn(process.execPath, [resolve('node_modules/vite/bin/vite.js'), 'preview', '--host', '127.0.0.1', '--port', '5184', '--strictPort'], { cwd: process.cwd(), windowsHide: true, stdio: 'ignore' })
  for (let i = 0; i < 100; i++) {
    try { if ((await fetch(origin)).ok) return } catch { /* starting */ }
    await new Promise(resolve => setTimeout(resolve, 100))
  }
  throw new Error('Fulfillment frontend server did not start')
})
test.afterAll(() => server?.kill())

for (const viewport of [{ width: 1440, height: 900 }, { width: 976, height: 644 }, { width: 390, height: 844 }]) {
  test(`synthetic HTTP merchant dispatch and explicit customer receipt ${viewport.width}`, async ({ page }) => {
    await page.setViewportSize(viewport)
    const errors: string[] = [], externalRequests: string[] = []
    page.on('pageerror', error => errors.push(error.message))
    page.on('console', entry => { if (['error', 'warning'].includes(entry.type())) errors.push(entry.text()) })
    page.on('request', req => { if (!req.url().startsWith(origin) && !req.url().startsWith('data:')) externalRequests.push(req.url()) })
    const id = '10000000-0000-4000-8000-000000000001', shipmentId = '20000000-0000-4000-8000-000000000001', csrf = 'c'.repeat(43), now = new Date().toISOString()
    let authenticated = true, detailReads = 0, dispatches = 0, receipts = 0
    const order: PurchaseOrder = { order_id: id, order_no: 'FULFILL-SYNTHETIC-001', status: 'paid', currency: 'CNY', total_amount_minor: 29900,
      items: [{ product_id: id, sku: 'HEADPHONE-01', name: '无线降噪耳机', quantity: 1, unit_price_minor: 29900, line_total_minor: 29900, currency: 'CNY' }],
      shipping: { recipient: '合成测试顾客', phone: '13800000000', country: 'CN', region: '上海市', city: '上海市', address_line: '合成测试地址 1 号', postal_code: '' }, created_at: now, expires_at: now, cancelled_reason: null }
    let fulfillment: FulfillmentView = { order_id: id, shipment: null, events: [] }
    await page.route(/^https?:\/\/[^/]+\/(auth|commerce|storefront|agent|health)\//, async route => {
      const request = route.request(), path = new URL(request.url()).pathname, method = request.method()
      const json = (value: unknown, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(value) })
      if (path === '/auth/session') return json(authenticated ? { authenticated: true, login_available: true, tenant_id: id, customer_id: id, subject: 'fulfillment-fixture', csrf_token: csrf, expires_at: new Date(Date.now() + 3600000).toISOString() } : { authenticated: false, login_available: true })
      if (method !== 'GET') expect(request.headers()['x-csrf-token']).toBe(csrf)
      if (path === '/auth/logout') { authenticated = false; return route.fulfill({ status: 204 }) }
      if (path === '/commerce/access') return json({ role: 'catalog_manager' })
      if (path === '/commerce/merchant/orders') return json({ items: [{ order_id: id, order_no: order.order_no, status: order.status, currency: 'CNY', total_amount_minor: 29900, created_at: now }], has_more: false, next_cursor: null })
      if (path === `/commerce/merchant/orders/${id}`) { detailReads++; return json({ order, fulfillment }) }
      if (path === `/commerce/merchant/orders/${id}/dispatch`) {
        expect(request.postDataJSON()).toEqual({ client_request_id: expect.stringMatching(/^[0-9a-f-]{36}$/), carrier: '合成测试快递', tracking_number: 'SYNTHETIC-10001' })
        dispatches++; order.status = 'shipped'
        fulfillment = { order_id: id, shipment: { shipment_id: shipmentId, carrier: '合成测试快递', tracking_number: 'SYNTHETIC-10001', status: 'label_created', source: 'merchant_recorded', created_at: now, updated_at: now }, events: [{ operation: 'dispatch', occurred_at: now }] }
        // Simulate a committed write whose reply is corrupt; recovery must GET.
        return json({ ...fulfillment, shipment: { ...fulfillment.shipment, status: 'in_transit' } })
      }
      if (path === `/commerce/orders/${id}/fulfillment`) return json(fulfillment)
      if (path === `/commerce/orders/${id}/receive`) {
        expect(request.postDataJSON()).toEqual({ client_request_id: expect.stringMatching(/^[0-9a-f-]{36}$/), shipment_id: shipmentId })
        receipts++; order.status = 'delivered'
        fulfillment = { ...fulfillment, shipment: { ...fulfillment.shipment!, status: 'delivered', source: 'customer_confirmed' }, events: [...fulfillment.events, { operation: 'receive', occurred_at: now }] }
        return json(fulfillment)
      }
      if (path === '/commerce/orders') return json({ items: [order], has_more: false, next_cursor: null })
      if (path === `/commerce/orders/${id}`) return json(order)
      if (path === '/commerce/cart') return json({ version: 2, items: [], total_amount_minor: 0, currency: null, quote_digest: 'a'.repeat(64) })
      if (path === '/agent/sessions') return json({ sessions: [], has_more: false, next_cursor: null })
      if (path.startsWith('/health/')) return json({ status: 'ok' })
      return json({ items: [], has_more: false, next_cursor: null })
    })
    const evidence = resolve('../docs/reviews/phase14/screenshots'); await mkdir(evidence, { recursive: true })
    await page.goto(origin + '/app#fulfillment')
    await expect(page).toHaveTitle('电商 Agent · 交互演示')
    await expect(page.getByRole('heading', { name: '发货与履约' })).toBeVisible()
    await expect(page.getByRole('button', { name: /查看履约详情/ })).toBeVisible()
    expect(detailReads).toBe(0)
    await expect(page.getByText('合成测试顾客', { exact: false })).toHaveCount(0)
    await page.screenshot({ path: resolve(evidence, `fulfillment-entry-${viewport.width}.png`) })
    await page.getByRole('button', { name: /查看履约详情/ }).click()
    await page.getByLabel('承运商', { exact: true }).fill('合成测试快递')
    await page.getByLabel('运单号', { exact: true }).fill('SYNTHETIC-10001')
    await expect(page.getByRole('button', { name: '确认登记整单发货' })).toBeEnabled()
    await page.getByRole('region', { name: '履约详情', exact: true }).screenshot({ path: resolve(evidence, `merchant-dispatch-${viewport.width}.png`) })
    await page.getByRole('button', { name: '确认登记整单发货' }).click()
    await page.getByRole('button', { name: '恢复并重试原发货请求' }).click()
    await expect(page.getByText('发货登记已确认。物流信息来源为商家录入。')).toBeVisible()
    expect(dispatches).toBe(1)
    await page.getByRole('button', { name: /查看履约详情/ }).click()
    await expect(page.getByText('商家已登记发货，等待承运商物流更新')).toBeVisible()
    await page.getByRole('region', { name: '履约详情', exact: true }).screenshot({ path: resolve(evidence, `merchant-recorded-${viewport.width}.png`) })
    await page.getByRole('button', { name: '购物车与订单', exact: true }).click()
    await page.getByRole('button', { name: '物流与收货' }).click()
    const customer = page.getByRole('region', { name: `订单物流 ${order.order_no}` })
    await expect(customer).toContainText('尚未接入承运商实时轨迹')
    await customer.getByRole('button', { name: '确认收货', exact: true }).click()
    expect(receipts).toBe(0)
    await expect(customer.getByRole('group', { name: '二次确认收货' })).toBeVisible()
    await customer.screenshot({ path: resolve(evidence, `customer-receive-confirm-${viewport.width}.png`) })
    await customer.getByRole('button', { name: '暂不确认' }).click(); expect(receipts).toBe(0)
    await customer.getByRole('button', { name: '确认收货', exact: true }).click()
    await customer.getByRole('button', { name: '我已收到全部商品，确认收货' }).click()
    await expect(customer.getByText('顾客已确认收货', { exact: true })).toBeVisible()
    await expect(page.getByRole('region', { name: '历史订单' })).toContainText('已送达')
    await customer.screenshot({ path: resolve(evidence, `customer-received-${viewport.width}.png`) })
    expect(receipts).toBe(1)
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    expect(await page.locator('vite-error-overlay').count()).toBe(0)
    expect(await page.evaluate(() => JSON.stringify(localStorage))).not.toContain('13800000000')
    await page.getByRole('button', { name: '退出本站' }).click()
    await expect(page.getByRole('button', { name: '安全登录' })).toBeVisible()
    await expect(page.getByText(/13800000000/)).toHaveCount(0)
    expect(errors).toEqual([]); expect(externalRequests).toEqual([])
  })
}
