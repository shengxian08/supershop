import { test, expect } from '@playwright/test'
import { spawn, type ChildProcess } from 'node:child_process'
import { mkdir } from 'node:fs/promises'
import { resolve } from 'node:path'

// Browser plugin not available. Synthetic HTTP tests exercise the real React UI;
// JWT/PostgreSQL/model-adapter evidence lives in test_production_cart_query.py.
const origin = 'http://127.0.0.1:5195'
let server: ChildProcess
test.beforeAll(async () => {
  server = spawn(process.execPath, [resolve('node_modules/vite/bin/vite.js'), '--host', '127.0.0.1', '--port', '5195', '--strictPort'], { windowsHide: true, stdio: 'ignore' })
  for (let attempt = 0; attempt < 100; attempt++) {
    if (server.exitCode !== null) throw new Error('Owned cart preview exited')
    try { if ((await fetch(origin)).ok) return } catch { /* owned preview starting */ }
    await new Promise(resolve => setTimeout(resolve, 100))
  }
  throw new Error('Cart preview did not start')
})
test.afterAll(() => server?.kill())

for (const viewport of [{ width: 1440, height: 900 }, { width: 976, height: 644 }, { width: 390, height: 844 }]) {
  test(`cart query follow-ups and restored history ${viewport.width}`, async ({ page }) => {
    await page.setViewportSize(viewport)
    const id = 'a1000000-0000-4000-8000-000000000001', now = '2026-09-13T12:00:00Z'
    let completed = false, requestId = id
    const writes: string[] = [], errors: string[] = []
    const presentation = { version: 1, truncated: false, blocks: [{ kind: 'cart', data: { cart_version: 1, item_count: 12, currency: 'CNY', total_amount_minor: 79900, has_more: true, next_offset: 10, items: [
      { product_id: id, sku: 'HEADPHONE-01', name: '无线降噪耳机', quantity: 2, unit_price_minor: 29900, currency: 'CNY', line_total_minor: 59800, available_quantity: 1, purchasable: true },
      { product_id: 'a1000000-0000-4000-8000-000000000002', sku: 'CASE-02', name: '便携收纳盒', quantity: 1, unit_price_minor: 4900, currency: 'CNY', line_total_minor: 4900, available_quantity: 0, purchasable: false },
    ] } }] }
    const run = () => ({ session_id: id, run_id: id, trace_id: id, client_request_id: requestId, status: 'succeeded', started_at: now, completed_at: now, model_step_count: 2, tool_call_count: 1, failure_category: null, stage: 'succeeded', progress_sequence: 5, tool_name: null, cancel_requested: false, usage: null })
    const session = { session_id: id, title: '查询我的购物车', status: 'active', created_at: now, updated_at: now, last_activity_at: now, version: 1 }
    page.on('pageerror', e => errors.push(e.message))
    page.on('console', e => { if (['error', 'warning'].includes(e.type())) errors.push(e.text()) })
    await page.route(/^https?:\/\/[^/]+\/(auth|commerce|storefront|agent|health)\//, async route => {
      const req = route.request(), path = new URL(req.url()).pathname
      const json = (value: unknown, status = 200) => route.fulfill({ status, contentType: 'application/json', headers: { 'Cache-Control': 'no-store' }, body: JSON.stringify(value) })
      if (req.method() === 'POST') writes.push(path)
      if (path === '/auth/session') return json({ authenticated: true, login_available: true, tenant_id: id, customer_id: id, subject: 'cart-customer', csrf_token: 'c'.repeat(43), expires_at: new Date(Date.now() + 3600000).toISOString() })
      if (path === '/commerce/access') return json({ role: null })
      if (path === '/commerce/cart') return json({ version: 0, items: [], currency: null, total_amount_minor: 0, quote_digest: 'a'.repeat(64) })
      if (path === '/commerce/addresses') return json({ version: 0, items: [], default_address_id: null })
      if (path === '/agent/requests' && req.method() === 'POST') { requestId = req.postDataJSON().client_request_id; completed = true; return json(run(), 202) }
      if (path.endsWith('/result')) return json({ status: 'success', session_id: id, run_id: id, trace_id: id, answer: '已查询购物车，请在结算前核对库存与当前价格。', model_steps: 2, tool_calls: 1, replayed: false, presentation })
      if (path.startsWith('/agent/requests/')) return json(run())
      if (path === '/agent/sessions') return json({ sessions: completed ? [session] : [], has_more: false, next_cursor: null })
      if (path.endsWith('/turns')) return json({ turns: [{ run_id: id, completed_at: now, messages: [{ role: 'user', content: '查询我的购物车。' }, { role: 'assistant', content: '已查询购物车，请在结算前核对库存与当前价格。' }], presentation }], has_more: false, next_cursor: null })
      if (path.endsWith('/runs')) return json({ runs: [run()], has_more: false, next_offset: null })
      if (path.endsWith('/steps')) return json({ version: 1, run_id: id, run_status: 'succeeded', access_role: null, items: [{ sequence: 2, model_step: 1, kind: 'tool', tool_name: 'get_cart', status: 'succeeded', started_at: now, completed_at: now, duration_ms: 0, error: null, display: { input: [{ key: 'offset', value: 0, currency: null }, { key: 'limit', value: 10, currency: null }], output: [], proposal: null, presentation, truncated: false } }], has_more: false, next_after: null })
      if (path.startsWith('/health/')) return json({ status: 'ok' })
      if (path.endsWith('/proposals')) return json({ version: 1, run_id: id, access_role: null, items: [], has_more: false, next_cursor: null })
      return json({ items: [], has_more: false, next_cursor: null })
    })
    await page.goto(`${origin}/app#agent`)
    const input = page.getByRole('textbox', { name: '消息', exact: true })
    await input.fill('查询我的购物车。')
    await page.getByRole('button', { name: '发送消息', exact: true }).click()
    const card = page.getByRole('region', { name: '购物车查询结果' })
    await expect(card).toBeVisible()
    await expect(card.getByText(/库存不足/)).toBeVisible()
    await expect(card.getByText('当前不可购买')).toBeVisible()
    await expect(page.getByRole('article', { name: '用户消息' })).toHaveCount(1)
    await card.getByRole('button', { name: '查询下一页购物车' }).click()
    await expect(input).toHaveValue('查询我的购物车，从第 11 种商品开始，最多 10 种。')
    await expect(input).toBeFocused()
    expect(writes).toEqual(['/agent/requests'])
    await page.reload()
    await expect(card).toBeVisible()
    await card.getByRole('button', { name: '查看商品详情' }).first().click()
    await expect(input).toHaveValue(`查看商品 ${id} 的详情。`)
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    await expect(input).toBeInViewport()
    await card.evaluate(node => node.scrollIntoView({ block: 'start' }))
    await expect(card.getByRole('heading', { name: '查询时的购物车' })).toBeInViewport()
    await mkdir(resolve('../docs/reviews/phase31'), { recursive: true })
    await page.screenshot({ path: resolve(`../docs/reviews/phase31/cart-${viewport.width}.png`), fullPage: true })
    await expect(page.getByRole('button', { name: '运行详情', exact: true })).toHaveCount(0)
    await card.getByRole('button', { name: '重新查询购物车', exact: true }).click()
    await expect(input).toHaveValue('查询我的购物车。')
    await expect(input).toBeFocused()
    expect(writes).toEqual(['/agent/requests'])
    expect(errors).toEqual([])
  })
}
