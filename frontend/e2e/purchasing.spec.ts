import { test, expect } from '@playwright/test'
import { spawn } from 'node:child_process'
import type { ChildProcess } from 'node:child_process'
import { mkdir } from 'node:fs/promises'
import { resolve } from 'node:path'
import { tmpdir } from 'node:os'
import type { CartChange, CartView, CheckoutInput, InventoryAdjustment, InventoryEvent, PurchaseOrder } from '../src/commerce/purchasingApi'

// Explicit synthetic HTTP contract fixtures: no payment provider, live identity,
// model, backend process or PostgreSQL is invoked by this rendered-UI suite.
// Browser plugin not available; repository Playwright is the permitted fallback.
const origin = 'http://127.0.0.1:5182'
let server: ChildProcess
test.beforeAll(async () => {
  server = spawn(process.execPath, [resolve('node_modules/vite/bin/vite.js'), '--host', '127.0.0.1', '--port', '5182'], { cwd: process.cwd(), windowsHide: true, stdio: 'ignore' })
  for (let i = 0; i < 100; i++) {
    try { if ((await fetch(origin)).ok) return } catch { /* server starting */ }
    await new Promise(resolve => setTimeout(resolve, 100))
  }
  throw new Error('Purchasing frontend server did not start')
})
test.afterAll(() => server?.kill())

for (const viewport of [{ width: 1440, height: 900 }, { width: 976, height: 644 }, { width: 390, height: 844 }]) {
  test(`synthetic HTTP inventory cart checkout retry recovery cancellation ${viewport.width}`, async ({ page }) => {
    await page.setViewportSize(viewport)
    const errors: string[] = []
    page.on('pageerror', error => errors.push(error.message))
    page.on('console', entry => { if (['error', 'warning'].includes(entry.type()) && !(entry.location().url.endsWith('/payment') && entry.text().includes('404'))) errors.push(entry.text()) })
    const id = '10000000-0000-4000-8000-000000000001', olderId = '10000000-0000-4000-8000-000000000002'
    const csrf = 'c'.repeat(43), now = new Date().toISOString()
    const product = { product_id: id, sku: 'HEADPHONE-01', name: '无线降噪耳机', description: '舒适佩戴，适合通勤与日常聆听。', price_minor: 29900, currency: 'CNY', category: 'digital', images: [],
      status: 'active', version: 1, draft_revision: 1, published_revision: 1, has_unpublished_changes: false, created_at: now, updated_at: now, archived_at: null }
    let stock = { product_id: id, on_hand: 10, reserved: 0, available: 10, version: 1 }
    const events: InventoryEvent[] = []
    let cart: CartView = { version: 0, items: [], currency: null, total_amount_minor: 0, quote_digest: 'a'.repeat(64) }
    let order: PurchaseOrder | null = null, authenticated = true
    const checkoutBodies: CheckoutInput[] = []
    await page.route(/^https?:\/\/[^/]+\/(auth|commerce|storefront|agent|health)\//, async route => {
      const req = route.request(), url = new URL(req.url()), path = url.pathname, method = req.method()
      const json = (data: unknown, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(data) })
      if (path === '/auth/session') return json(authenticated ? { authenticated: true, login_available: true, tenant_id: id, customer_id: id, subject: 'purchase-fixture', csrf_token: csrf, expires_at: new Date(Date.now() + 3600000).toISOString() } : { authenticated: false, login_available: true })
      if (method !== 'GET') expect(req.headers()['x-csrf-token']).toBe(csrf)
      if (path === '/auth/logout') { authenticated = false; return route.fulfill({ status: 204 }) }
      if (path === '/commerce/access') return json({ role: 'catalog_manager' })
      if (path === '/commerce/payments/config') return json({ enabled: false, provider: 'wechatpay', mode: 'native' })
      if (path === `/commerce/orders/${id}/payment`) return json({ error: { code: 'PAYMENT_NOT_FOUND' } }, 404)
      if (path === '/commerce/products' || path === '/storefront/products') return json({ items: [product], has_more: false, next_cursor: null })
      if (path === `/commerce/products/${id}` || path === `/storefront/products/${id}`) return json(product)
      if (path === `/commerce/inventory/${id}`) return json(stock)
      if (path === `/commerce/inventory/${id}/events`) return json({ items: events })
      if (path === `/commerce/inventory/${id}/adjust`) {
        const body = req.postDataJSON() as InventoryAdjustment
        expect(body.expected_version).toBe(stock.version)
        stock = { ...stock, on_hand: stock.on_hand + body.delta, available: stock.available + body.delta, version: stock.version + 1 }
        events.unshift({ event_id: id, product_id: id, operation: 'adjust', order_no: null, delta_on_hand: body.delta, delta_reserved: 0, on_hand: stock.on_hand, reserved: stock.reserved, version: stock.version, reason: body.reason, occurred_at: now })
        return json(stock)
      }
      if (path === '/commerce/cart') return json(cart)
      if (path === '/commerce/cart/items') {
        const body = req.postDataJSON() as CartChange
        expect(body.expected_version).toBe(cart.version)
        cart = { version: cart.version + 1, items: body.quantity ? [{ product_id: id, sku: product.sku, name: product.name, quantity: body.quantity, unit_price_minor: product.price_minor, currency: 'CNY', line_total_minor: body.quantity * product.price_minor, available_quantity: stock.available, purchasable: true }] : [], currency: body.quantity ? 'CNY' : null, total_amount_minor: body.quantity * product.price_minor, quote_digest: 'b'.repeat(64) }
        return json(cart)
      }
      if (path === '/commerce/checkout') {
        const body = req.postDataJSON() as CheckoutInput
        checkoutBodies.push(body)
        if (!order) {
          expect(body.cart_version).toBe(cart.version); expect(body.quote_digest).toBe(cart.quote_digest)
          order = { order_id: id, order_no: 'SYNTHETIC-ORDER-001', status: 'pending_payment', currency: 'CNY', total_amount_minor: cart.total_amount_minor!, items: cart.items,
            shipping: body.shipping, created_at: now, expires_at: new Date(Date.now() + 900000).toISOString(), cancelled_reason: null }
          const reserved = cart.items.reduce((sum, line) => sum + line.quantity, 0)
          stock = { ...stock, reserved, available: stock.on_hand - reserved, version: stock.version + 1 }
          cart = { ...cart, version: cart.version + 1, items: [], total_amount_minor: 0, currency: null }
          // A committed write with a malformed success body is an unknown outcome.
          return route.fulfill({ status: 200, contentType: 'application/json', body: '{' })
        }
        expect(body).toEqual(checkoutBodies[0]); return json(order)
      }
      if (path === '/commerce/orders') {
        if (!order) return json({ items: [], has_more: false, next_cursor: null })
        if (url.searchParams.has('cursor')) return json({ items: [{ ...order, order_id: olderId, order_no: 'SYNTHETIC-OLDER-002', status: 'cancelled', cancelled_reason: 'expired' }], has_more: false, next_cursor: null })
        return json({ items: [order], has_more: true, next_cursor: id })
      }
      if (path === `/commerce/orders/${id}/cancel-before-dispatch` && order) {
        expect(req.postDataJSON().client_request_id).toEqual(expect.any(String))
        order = { ...order, status: 'cancelled', cancelled_reason: 'user', cancellation_requested: true }
        stock = { ...stock, reserved: 0, available: stock.on_hand, version: stock.version + 1 }; return json(order)
      }
      if (path === `/commerce/orders/${id}`) return json(order)
      if (path === '/agent/sessions') return json({ sessions: [], has_more: false, next_cursor: null })
      if (path.startsWith('/health/')) return json({ status: 'ok' })
      return json({ items: [], has_more: false, next_cursor: null })
    })
    const openPurchases = async () => {
      await page.getByLabel('打开账户菜单', { exact: true }).click()
      await page.getByRole('button', { name: '购物车与订单', exact: true }).click()
      await page.getByLabel('打开账户菜单', { exact: true }).click()
    }
    const evidence = resolve(tmpdir(), 'supershop-audit-20261105', 'purchasing')
    await mkdir(evidence, { recursive: true })
    await page.goto(origin + '/app#merchant')
    await expect(page).toHaveTitle('商枢')
    await expect(page.getByRole('heading', { name: '商品管理' })).toBeVisible()
    await page.getByRole('button', { name: '管理商品 · 无线降噪耳机 · SKU: HEADPHONE-01', exact: true }).click()
    await page.getByRole('button', { name: '库存与台账' }).click()
    await expect(page.locator('.stock-counters')).toContainText('10')
    await page.getByLabel('调整数量').fill('2')
    await page.getByLabel('调整原因').fill('合成HTTP测试：新批次入库')
    await page.getByRole('button', { name: '确认调整库存' }).click()
    await expect(page.locator('.stock-counters')).toContainText('12')
    await expect(page.getByText('合成HTTP测试：新批次入库', { exact: true })).toBeVisible()
    await page.getByRole('region', { name: '商品库存' }).screenshot({ path: resolve(evidence, `inventory-${viewport.width}.png`) })
    await page.getByRole('button', { name: '关闭商品编辑', exact: true }).click()
    await page.getByRole('button', { name: '商品浏览', exact: true }).click()
    await page.getByRole('button', { name: '加入购物车', exact: true }).click()
    await expect(page.getByText('加入购物车成功', { exact: true })).toBeVisible()
    await openPurchases()
    await page.getByLabel('数量 · 无线降噪耳机').fill('2')
    await page.getByRole('button', { name: '更新数量' }).click()
    await expect(page.getByRole('region', { name: '购物车', exact: true }).locator('.purchase-total')).toContainText('598.00')
    await page.getByRole('button', { name: '移除 无线降噪耳机' }).click()
    await expect(page.getByText('购物车为空，先去商品浏览添加商品。')).toBeVisible()
    await page.getByRole('button', { name: '商品浏览', exact: true }).click()
    await page.getByRole('button', { name: '加入购物车', exact: true }).click()
    await expect(page.getByRole('button', { name: '加入购物车', exact: true })).toBeEnabled()
    await openPurchases()
    await page.getByRole('button', { name: '去结算', exact: true }).click()
    const checkout = page.getByRole('dialog', { name: '确认订单', exact: true })
    await checkout.getByLabel('收货人', { exact: true }).fill('合成测试顾客')
    await checkout.getByRole('button', { name: '返回订单', exact: true }).click()
    await page.getByRole('button', { name: '商品浏览', exact: true }).click()
    await openPurchases()
    await page.getByRole('button', { name: '去结算', exact: true }).click()
    await expect(checkout.getByLabel('收货人', { exact: true })).toHaveValue('合成测试顾客')
    await checkout.getByLabel('联系电话').fill('13800000000')
    await checkout.getByLabel('省 / 州').fill('上海市')
    await checkout.getByLabel('城市', { exact: true }).fill('上海市')
    await checkout.getByLabel('详细地址').fill('合成测试地址 1 号')
    await checkout.getByRole('checkbox', { name: /我已核对/ }).check()
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    await page.screenshot({ path: resolve(evidence, `checkout-${viewport.width}.png`), fullPage: true })
    await checkout.getByRole('button', { name: '确认提交订单' }).click()
    await expect(checkout.getByRole('button', { name: '重试原结算请求' })).toBeVisible()
    await expect(checkout.getByLabel('收货人', { exact: true })).toBeDisabled()
    await checkout.getByRole('button', { name: '重试原结算请求' }).click()
    await expect(checkout).not.toBeVisible()
    await page.getByRole('button', { name: '刷新订单', exact: true }).click()
    await expect(page.getByRole('region', { name: '历史订单' }).getByRole('heading', { name: 'SYNTHETIC-ORDER-001', exact: true })).toBeVisible()
    await expect(page.getByRole('region', { name: '本次订单' })).toContainText('待付款')
    expect(checkoutBodies).toHaveLength(2)
    expect(checkoutBodies[0]).toEqual(checkoutBodies[1])
    expect(stock.reserved).toBe(1)
    await page.getByRole('region', { name: '本次订单' }).screenshot({ path: resolve(evidence, `pending-order-${viewport.width}.png`) })
    await page.reload()
    await expect(page.getByRole('region', { name: '历史订单' })).toContainText('SYNTHETIC-ORDER-001')
    await expect(page.getByRole('region', { name: '购物车', exact: true })).toContainText('购物车为空，先去商品浏览添加商品。')
    await expect(page.getByRole('alert')).toHaveCount(0)
    await expect(page.getByRole('button', { name: '去结算', exact: true })).toBeDisabled()
    await expect(page.getByLabel('收货人', { exact: true })).toHaveCount(0)
    await page.getByRole('button', { name: '加载更多订单' }).click()
    await expect(page.getByRole('region', { name: '历史订单' })).toContainText('SYNTHETIC-OLDER-002')
    await page.getByRole('button', { name: '取消订单 · SYNTHETIC-ORDER-001', exact: true }).click()
    await page.getByRole('dialog', { name: '取消订单', exact: true }).getByRole('button', { name: '确认取消订单', exact: true }).click()
    await expect(page.getByRole('region', { name: '历史订单' })).toContainText('主动取消，库存预留已释放。')
    expect(stock.reserved).toBe(0)
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    expect(await page.locator('vite-error-overlay').count()).toBe(0)
    expect(await page.evaluate(() => JSON.stringify(localStorage))).not.toContain('合成测试地址')
    await page.screenshot({ path: resolve(evidence, `cancelled-order-${viewport.width}.png`), fullPage: true })
    await page.getByLabel('打开账户菜单', { exact: true }).click()
    await page.getByRole('button', { name: '退出本站' }).click()
    await expect(page.getByRole('button', { name: '安全登录' })).toBeVisible()
    await expect(page.getByText('合成测试顾客')).toHaveCount(0)
    expect(errors).toEqual([])
  })
}
