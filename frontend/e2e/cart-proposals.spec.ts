import { test, expect } from '@playwright/test'
import { spawn, type ChildProcess } from 'node:child_process'
import { mkdir } from 'node:fs/promises'
import { resolve } from 'node:path'
import type { CartProposal } from '../src/commerce/cartProposalApi'

// Browser plugin not available. Synthetic HTTP exercises the real React flow;
// production JWT/model-adapter/PostgreSQL evidence is recorded separately.
const origin = 'http://127.0.0.1:5196'
let server: ChildProcess
test.beforeAll(async () => {
  server = spawn(process.execPath, [resolve('node_modules/vite/bin/vite.js'), '--host', '127.0.0.1', '--port', '5196', '--strictPort'], { windowsHide: true, stdio: 'ignore' })
  for (let attempt = 0; attempt < 100; attempt++) {
    if (server.exitCode !== null) throw new Error('Owned cart proposal preview exited')
    try { if ((await fetch(origin)).ok) return } catch { /* starting owned preview */ }
    await new Promise(resolve => setTimeout(resolve, 100))
  }
  throw new Error('Cart proposal preview did not start')
})
test.afterAll(() => server?.kill())

for (const viewport of [{ width: 1440, height: 900 }, { width: 976, height: 644 }, { width: 390, height: 844 }]) {
  test(`customer cart proposal confirm unknown restore checkout navigation ${viewport.width}`, async ({ page }) => {
    await page.setViewportSize(viewport)
    const id = 'a1000000-0000-4000-8000-000000000001', clock = Date.now(), now = new Date(clock).toISOString()
    const proposal: CartProposal = { proposal_id: id, client_request_id: id, digest: 'a'.repeat(64), input: { product_id: id, quantity: 3 }, snapshot: { product: { product_id: id, sku: 'HEADPHONE', name: '无线降噪耳机', unit_price_minor: 29900, currency: 'CNY', purchasable: true }, before_quantity: 1, cart_version: 1, available_quantity: 2 }, status: 'pending', created_at: now, expires_at: new Date(clock + 900000).toISOString(), finished_at: null, result: null }
    let generated = false, requestId = id, confirms = 0
    const errors: string[] = [], writes: string[] = []
    const run = () => ({ session_id: id, run_id: id, trace_id: id, client_request_id: requestId, status: 'succeeded', started_at: now, completed_at: now, model_step_count: 2, tool_call_count: 1, failure_category: null, stage: 'succeeded', progress_sequence: 5, tool_name: null, cancel_requested: false, usage: null })
    page.on('pageerror', e => errors.push(e.message))
    page.on('console', e => { if (['error', 'warning'].includes(e.type()) && !(e.location().url.endsWith('/confirm') && e.text().includes('503'))) errors.push(e.text()) })
    await page.route(/^https?:\/\/[^/]+\/(auth|commerce|storefront|agent|health)\//, async route => {
      const req = route.request(), path = new URL(req.url()).pathname
      const json = (value: unknown, status = 200) => route.fulfill({ status, contentType: 'application/json', headers: { 'Cache-Control': 'no-store' }, body: JSON.stringify(value) })
      if (req.method() === 'POST') writes.push(path)
      if (path === '/auth/session') return json({ authenticated: true, login_available: true, tenant_id: id, customer_id: id, subject: 'cart-buyer', csrf_token: 'c'.repeat(43), expires_at: new Date(clock + 3600000).toISOString() })
      if (path === '/commerce/access') return json({ role: null })
      if (path === '/commerce/cart') {
        const quantity = proposal.status === 'applied' ? 3 : 1
        return json({ version: quantity === 3 ? 2 : 1, items: [{ ...proposal.snapshot.product, quantity, line_total_minor: quantity * 29900, available_quantity: 2 }], currency: 'CNY', total_amount_minor: quantity * 29900, quote_digest: (quantity === 3 ? 'b' : 'a').repeat(64) })
      }
      if (path === '/commerce/addresses') return json({ version: 0, items: [], default_address_id: null })
      if (path === '/commerce/cart-proposals') return json({ items: generated ? [proposal] : [] })
      if (path === `/commerce/cart-proposals/${id}`) return json(proposal)
      if (path === `/commerce/cart-proposals/${id}/confirm`) {
        expect(req.headers()['x-csrf-token']).toBe('c'.repeat(43))
        expect(req.postDataJSON()).toEqual({ digest: proposal.digest }); confirms++
        proposal.status = 'applied'; proposal.finished_at = new Date().toISOString(); proposal.result = { product_id: id, quantity: 3, cart_version: 2 }
        return json({ error: { code: 'PURCHASE_STORAGE_UNAVAILABLE' } }, 503)
      }
      if (path === '/agent/requests' && req.method() === 'POST') { generated = true; requestId = req.postDataJSON().client_request_id; return json(run(), 202) }
      if (path.endsWith('/result')) return json({ status: 'success', session_id: id, run_id: id, trace_id: id, answer: '购物车修改方案已保存，请核对后确认。', model_steps: 2, tool_calls: 1, replayed: false, presentation: null })
      if (path.startsWith('/agent/requests/')) return json(run())
      if (path === '/agent/sessions') return json({ sessions: generated ? [{ session_id: id, title: '耳机数量改为3件', status: 'active', created_at: now, updated_at: now, last_activity_at: now, version: 1 }] : [], has_more: false, next_cursor: null })
      if (path.endsWith('/turns')) return json({ turns: [{ run_id: id, completed_at: now, messages: [{ role: 'user', content: '把耳机数量改成3件。' }, { role: 'assistant', content: '购物车修改方案已保存，请核对后确认。' }], presentation: null }], has_more: false, next_cursor: null })
      if (path.endsWith('/runs')) return json({ runs: [run()], has_more: false, next_offset: null })
      if (path.endsWith('/steps')) return json({ version: 1, run_id: id, run_status: 'succeeded', access_role: null, items: [{ sequence: 2, model_step: 1, kind: 'tool', tool_name: 'propose_cart_change', status: 'succeeded', started_at: now, completed_at: now, duration_ms: 0, error: null, display: { input: [{ key: 'product_id', value: id, currency: null }, { key: 'quantity', value: 3, currency: null }], output: [], presentation: null, proposal: { kind: 'cart', proposal_id: id }, truncated: false } }], has_more: false, next_after: null })
      if (path.endsWith('/proposals')) return json({ version: 1, run_id: id, access_role: null, items: [{ kind: 'cart', proposal_id: id, status: proposal.status, created_at: now, expires_at: proposal.expires_at }], has_more: false, next_cursor: null })
      if (path.startsWith('/health/')) return json({ status: 'ok' })
      return json({ items: [], has_more: false, next_cursor: null })
    })
    await page.goto(`${origin}/app#agent`)
    await page.getByRole('textbox', { name: '消息', exact: true }).fill('把耳机数量改成3件。')
    await page.getByRole('button', { name: '发送消息', exact: true }).click()
    await expect(page.getByRole('article', { name: '助手消息' })).toBeVisible()
    expect(confirms).toBe(0)
    await expect(page.getByRole('button', { name: '运行详情', exact: true })).toHaveCount(0)
    await page.getByRole('region', { name: '购物车调整方案', exact: true }).getByRole('button', { name: '查看详情', exact: true }).click()
    const panel = page.getByRole('region', { name: 'Agent 购物车修改提案' })
    await expect(panel.getByText('1 件 → 3 件', { exact: true })).toBeVisible()
    await panel.getByRole('button', { name: '核对购物车修改', exact: true }).click()
    expect(confirms).toBe(0)
    await mkdir(resolve('../docs/reviews/phase32'), { recursive: true })
    await panel.getByRole('button', { name: '已核对，确认修改购物车' }).scrollIntoViewIfNeeded()
    await page.screenshot({ path: resolve(`../docs/reviews/phase32/cart-confirm-${viewport.width}.png`), fullPage: true })
    await panel.getByRole('button', { name: '已核对，确认修改购物车' }).click()
    await expect(panel.getByRole('button', { name: '查询并恢复原操作' })).toBeVisible()
    await page.getByRole('button', { name: '商品浏览', exact: true }).click()
    await page.getByRole('button', { name: 'Agent', exact: true }).click()
    await expect(panel.getByText('已修改购物车', { exact: true })).toBeVisible()
    await expect(panel.getByRole('button', { name: '查询并恢复原操作' })).toHaveCount(0)
    expect(confirms).toBe(1)
    await panel.getByRole('button', { name: '前往购物车核对' }).click()
    await expect(page.getByText(/CNY\s*897.00/).first()).toBeVisible()
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    await page.screenshot({ path: resolve(`../docs/reviews/phase32/cart-applied-${viewport.width}.png`), fullPage: true })
    await page.reload()
    await expect(page.getByText(/CNY\s*897.00/).first()).toBeVisible()
    expect(writes).toEqual(['/agent/requests', `/commerce/cart-proposals/${id}/confirm`])
    expect(errors).toEqual([])
  })
}
