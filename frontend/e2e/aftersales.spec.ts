import { test, expect } from '@playwright/test'
import { spawn } from 'node:child_process'
import type { ChildProcess } from 'node:child_process'
import { mkdir } from 'node:fs/promises'
import { resolve } from 'node:path'
import { aftersaleDetail as fixture, aftersaleSummary } from '../src/commerce/aftersalesFixtures'
import { orderFixture, shippingFixture } from '../src/commerce/purchasingFixtures'
import type { AfterSaleActionInput, AfterSaleDetail, AfterSaleInput, AfterSaleReceipt } from '../src/commerce/aftersalesApi'

// Browser plugin not available; existing Playwright is the authorized fallback.
// All identity, orders, addresses and channel outcomes are synthetic HTTP data.
const origin = 'http://127.0.0.1:5187', csrf = 'c'.repeat(43)
let server: ChildProcess
test.beforeAll(async () => {
  server = spawn(process.execPath, [resolve('node_modules/vite/bin/vite.js'), '--host', '127.0.0.1', '--port', '5187'], { cwd: process.cwd(), windowsHide: true, stdio: 'ignore' })
  for (let i = 0; i < 100; i++) { try { if ((await fetch(origin)).ok) return } catch { /* starting */ } await new Promise(r => setTimeout(r, 100)) }
  throw new Error('Aftersales frontend server did not start')
})
test.afterAll(() => server?.kill())
for (const viewport of [{ width: 1440, height: 900 }, { width: 976, height: 644 }, { width: 390, height: 844 }]) {
  test(`synthetic HTTP merchant aftersales ${viewport.width}`, async ({ page }) => {
    await page.setViewportSize(viewport)
    const errors: string[] = [], external: string[] = [], writes: AfterSaleActionInput[] = []
    page.on('pageerror', e => errors.push(e.message)); page.on('console', e => { if (['error', 'warning'].includes(e.type())) errors.push(e.text()) }); page.on('request', r => { if (!r.url().startsWith(origin) && !r.url().startsWith('data:')) external.push(r.url()) })
    let current: AfterSaleDetail = structuredClone(fixture), receipt: AfterSaleReceipt | null = null, recovered = false, polls = 0, recoveryGets = 0
    const returned: AfterSaleDetail = { ...fixture, case: { ...fixture.case, case_id: '61000000-0000-4000-8000-000000000002', order_no: '合成已寄回订单-002', order_status: 'shipped', status: 'return_in_transit', return_required: true, return_instructions: '合成退货收件地址，仅用于页面测试', carrier: '合成快递', tracking_no: 'SYNTHETIC-RETURN-002' } }
    let second = false
    await page.route(/^https?:\/\/[^/]+\/(auth|commerce|storefront|agent|health)\//, async route => {
      const request = route.request(), path = new URL(request.url()).pathname, json = (v: unknown) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(v) })
      if (request.method() !== 'GET') expect(request.headers()['x-csrf-token']).toBe(csrf)
      if (path === '/auth/session') return json({ authenticated: true, login_available: true, tenant_id: fixture.case.order_id, customer_id: fixture.case.order_id, subject: 'aftersales-synthetic-manager', csrf_token: csrf, expires_at: new Date(Date.now() + 3600000).toISOString() })
      if (path === '/commerce/access') return json({ role: 'catalog_manager' })
      if (path === '/commerce/merchant/aftersales') return json({ items: [aftersaleSummary(current), ...(second ? [] : [aftersaleSummary(returned)])], has_more: false, next_cursor: null })
      if (path.endsWith('/actions')) {
        const body = request.postDataJSON() as AfterSaleActionInput; writes.push(body)
        expect(body.expected_version).toBe(current.case.version)
        current = { ...current, case: { ...current.case, status: 'refund_queued', order_status: 'refund_pending', refund_state: 'queued', refund_id: current.case.refund_id ?? '66000000-0000-4000-8000-000000000001', version: current.case.version + 1, merchant_note: body.note!, restocked: body.action === 'approve' ? true : body.action === 'accept_return' ? body.restock! : current.case.restocked, failure_code: null } }
        receipt = { client_request_id: body.client_request_id, case_id: current.case.case_id, action: body.action, version: current.case.version, result: structuredClone(current) }
        if (writes.length === 1) return json({ ...receipt, private_payload: 'invalid-response-must-not-render' })
        return json(receipt)
      }
      if (path.includes('/aftersales/requests/')) { recoveryGets++; recovered = true; expect(path).toBe(`/commerce/aftersales/requests/${writes[0].client_request_id}`); return json(receipt) }
      if (path === `/commerce/merchant/aftersales/${returned.case.case_id}` && !second) { second = true; current = structuredClone(returned); recovered = false; return json(current) }
      if (path === `/commerce/merchant/aftersales/${current.case.case_id}`) {
        if (recovered && !second) { polls++; current = { ...current, case: { ...current.case, status: polls < 2 ? 'refund_processing' : 'refunded', order_status: polls < 2 ? 'refund_pending' : 'refunded', refund_state: polls < 2 ? 'processing' : 'succeeded' } } }
        else if (second && writes.length === 2) current = { ...current, case: { ...current.case, status: 'review', refund_state: 'review', failure_code: 'REFUND_REVIEW_REQUIRED' } }
        return json(current)
      }
      if (path === '/agent/sessions') return json({ sessions: [], has_more: false, next_cursor: null })
      if (path.startsWith('/health/')) return json({ status: 'ok' })
      return json({ items: [], has_more: false, next_cursor: null })
    })
    const evidence = resolve('../docs/reviews/phase17/screenshots'); await mkdir(evidence, { recursive: true })
    await page.goto(origin + '/app#merchant-aftersales'); await expect(page).toHaveTitle('电商 Agent · 交互演示'); await expect(page.getByRole('heading', { name: '售后审核', exact: true })).toBeVisible()
    await expect(page.getByRole('button', { name: `查看售后详情 · ${fixture.case.order_no}` })).toBeVisible(); await expect(page.getByText(fixture.case.reason, { exact: true })).toHaveCount(0)
    await page.screenshot({ path: resolve(evidence, `aftersales-list-${viewport.width}.png`) })
    await page.getByRole('button', { name: `查看售后详情 · ${fixture.case.order_no}` }).click(); await page.getByLabel('处理说明', { exact: true }).fill('合成订单已核实，同意整单退款')
    const confirm = page.getByRole('button', { name: '确认批准售后' }); await expect(confirm).toBeDisabled(); await page.getByRole('checkbox').check(); await expect(confirm).toBeEnabled(); expect(writes).toHaveLength(0)
    const detail = page.getByRole('region', { name: '售后详情', exact: true }); await detail.screenshot({ path: resolve(evidence, `aftersales-approve-${viewport.width}.png`) })
    await confirm.click(); await expect(page.getByRole('button', { name: '查询并恢复原售后请求' })).toBeVisible()
    await page.getByRole('button', { name: '商品浏览', exact: true }).click(); await page.getByRole('button', { name: '售后审核', exact: true }).click(); await page.getByRole('button', { name: '查询并恢复原售后请求' }).click()
    await expect(detail.getByText('退款结果：渠道处理中，尚未确认到账')).toBeVisible(); await expect(detail.getByText('退款结果：已确认原路退款成功')).toBeVisible(); await expect(detail.getByText('原支付：已付款（收款事实）')).toBeVisible()
    expect(writes).toHaveLength(1); expect(recoveryGets).toBe(1); await detail.screenshot({ path: resolve(evidence, `aftersales-refunded-${viewport.width}.png`) })
    await page.getByRole('button', { name: `查看售后详情 · ${returned.case.order_no}` }).click(); await page.getByLabel('处理说明', { exact: true }).fill('合成退回商品损坏，退款但不恢复库存'); await page.getByLabel('验收后的库存处理').selectOption('no'); await page.getByRole('checkbox').check(); await page.getByRole('button', { name: '确认验收退货并退款' }).click()
    await expect(detail.getByText('退款结果：待核实，尚未确认退款成功')).toBeVisible(); expect(writes[1].restock).toBe(false)
    await page.getByLabel('处理说明', { exact: true }).fill('已检查合成配置，恢复原退款处理'); await page.getByRole('checkbox').check(); await detail.screenshot({ path: resolve(evidence, `aftersales-review-${viewport.width}.png`) }); const originalRefund = current.case.refund_id
    await page.getByRole('button', { name: '确认恢复原退款处理' }).click(); await expect(detail.getByText('退款结果：已排队，尚未确认到账')).toBeVisible(); expect(current.case.refund_id).toBe(originalRefund); expect(writes[2].action).toBe('resume_refund')
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true); expect(await page.locator('vite-error-overlay').count()).toBe(0); expect(await page.evaluate(() => JSON.stringify(localStorage))).not.toContain('合成订单已核实')
    expect(errors).toEqual([]); expect(external).toEqual([])
  })
  test(`synthetic HTTP customer order and return ${viewport.width}`, async ({ page }) => {
    await page.setViewportSize(viewport)
    const errors: string[] = [], external: string[] = [], writes: unknown[] = []
    page.on('pageerror', e => errors.push(e.message)); page.on('console', e => { if (['error', 'warning'].includes(e.type())) errors.push(e.text()) }); page.on('request', r => { if (!r.url().startsWith(origin) && !r.url().startsWith('data:')) external.push(r.url()) })
    let current: AfterSaleDetail | null = null
    const order = { ...orderFixture, order_id: fixture.case.order_id, order_no: fixture.case.order_no, status: 'shipped', items: fixture.case.items, shipping: { ...shippingFixture, recipient: '合成顾客', address_line: '合成地址，仅供测试' } }
    await page.route(/^https?:\/\/[^/]+\/(auth|commerce|storefront|agent|health)\//, async route => {
      const request = route.request(), path = new URL(request.url()).pathname, json = (v: unknown) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(v) })
      if (request.method() !== 'GET') expect(request.headers()['x-csrf-token']).toBe(csrf)
      if (path === '/auth/session') return json({ authenticated: true, login_available: true, tenant_id: fixture.case.order_id, customer_id: fixture.case.order_id, subject: 'aftersales-synthetic-customer', csrf_token: csrf, expires_at: new Date(Date.now() + 3600000).toISOString() })
      if (path === '/commerce/access') return json({ role: null })
      if (path === '/commerce/cart') return json({ version: 0, items: [], currency: null, total_amount_minor: 0, quote_digest: 'a'.repeat(64) })
      if (path === '/commerce/orders') return json({ items: [order], has_more: false, next_cursor: null })
      if (path === `/commerce/orders/${order.order_id}/fulfillment`) return json({ order_id: order.order_id, shipment: null, events: [] })
      if (path === '/commerce/aftersales') return json({ items: current ? [aftersaleSummary(current)] : [], has_more: false, next_cursor: null })
      if (path === `/commerce/orders/${order.order_id}/aftersales`) { const body = request.postDataJSON() as AfterSaleInput; writes.push(body); expect(Object.keys(body).sort()).toEqual(['client_request_id', 'reason']); current = { ...fixture, case: { ...fixture.case, order_status: 'shipped', reason: body.reason } }; return json({ client_request_id: body.client_request_id, case_id: current.case.case_id, action: 'create', version: 1, result: current }) }
      if (path === `/commerce/aftersales/${fixture.case.case_id}/actions`) { const body = request.postDataJSON() as AfterSaleActionInput; writes.push(body); expect(body.action).toBe('ship_return'); expect(body.expected_version).toBe(2); current = { ...current!, case: { ...current!.case, status: 'return_in_transit', carrier: body.carrier!, tracking_no: body.tracking_no!, version: 3 } }; return json({ client_request_id: body.client_request_id, case_id: current.case.case_id, action: body.action, version: 3, result: current }) }
      if (path === `/commerce/aftersales/${fixture.case.case_id}`) { if (current?.case.status === 'requested') current = { ...current, case: { ...current.case, status: 'return_required', return_required: true, return_instructions: '合成商家退货说明：请寄回合成收件地址，运费与商家协商。', merchant_note: '合成商家已人工审核', version: 2 } }; return json(current) }
      if (path === '/agent/sessions') return json({ sessions: [], has_more: false, next_cursor: null })
      if (path.startsWith('/health/')) return json({ status: 'ok' })
      return json({ items: [], has_more: false, next_cursor: null })
    })
    const evidence = resolve('../docs/reviews/phase17/screenshots'); await mkdir(evidence, { recursive: true })
    await page.goto(origin + '/app#purchases'); await expect(page).toHaveTitle('电商 Agent · 交互演示'); await page.getByRole('button', { name: `申请整单售后 · ${order.order_no}` }).click()
    await expect(page.getByRole('heading', { name: '售后与退款', exact: true })).toBeVisible(); await expect(page.getByRole('button', { name: '售后审核', exact: true })).toHaveCount(0)
    await page.getByLabel('申请原因', { exact: true }).fill('合成测试整单退货申请'); const submit = page.getByRole('button', { name: '确认提交售后申请' }); await expect(submit).toBeDisabled(); await page.getByRole('checkbox').check(); expect(writes).toHaveLength(0)
    await page.getByRole('region', { name: '申请整单售后', exact: true }).screenshot({ path: resolve(evidence, `aftersales-customer-create-${viewport.width}.png`) }); await submit.click()
    const detail = page.getByRole('region', { name: '售后详情', exact: true }); await expect(detail.getByText(/合成商家退货说明/)).toBeVisible(); await page.getByLabel('退货承运商').fill('合成快递'); await page.getByLabel('退货运单号').fill('SYNTHETIC-RETURN-001'); await page.getByRole('checkbox').check(); await page.getByRole('button', { name: '确认提交退货运单' }).click()
    await expect(detail.getByText('退货运输中', { exact: true })).toBeVisible(); await expect(detail.getByText('合成快递 · SYNTHETIC-RETURN-001')).toBeVisible(); await expect(page.getByRole('button', { name: '确认撤回申请' })).toHaveCount(0)
    await detail.screenshot({ path: resolve(evidence, `aftersales-customer-return-${viewport.width}.png`) }); expect(writes).toHaveLength(2)
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true); expect(await page.locator('vite-error-overlay').count()).toBe(0); expect(errors).toEqual([]); expect(external).toEqual([])
  })
}
