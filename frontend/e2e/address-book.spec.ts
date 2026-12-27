import { test, expect } from '@playwright/test'
import { spawn, type ChildProcess } from 'node:child_process'
import { mkdir } from 'node:fs/promises'
import { resolve } from 'node:path'
import { tmpdir } from 'node:os'
import type { AddressBookView, AddressCommand, AddressReceipt } from '../src/commerce/addressBookApi'

// Browser plugin not available. These explicit synthetic HTTP UI fixtures are
// separate from the real JWT/PostgreSQL/restart/snapshot integration evidence.
const origin = 'http://127.0.0.1:5194'
let server: ChildProcess
test.beforeAll(async () => {
  server = spawn(process.execPath, [resolve('node_modules/vite/bin/vite.js'), '--host', '127.0.0.1', '--port', '5194', '--strictPort'], { cwd: process.cwd(), windowsHide: true, stdio: 'ignore' })
  for (let attempt = 0; attempt < 100; attempt++) {
    if (server.exitCode !== null) throw new Error('Owned address-book preview exited')
    try { if ((await fetch(origin)).ok) return } catch { /* starting owned preview */ }
    await new Promise(resolve => setTimeout(resolve, 100))
  }
  throw new Error('Address-book preview did not start')
})
test.afterAll(() => server?.kill())

for (const viewport of [{ width: 1440, height: 900 }, { width: 976, height: 644 }, { width: 390, height: 844 }]) {
  test(`address create retry default edit selection refresh delete ${viewport.width}`, async ({ page }) => {
    await page.setViewportSize(viewport)
    const id = 'a1000000-0000-4000-8000-000000000001', now = new Date().toISOString()
    const book: AddressBookView = { version: 0, items: [], default_address_id: null }
    let failFirst = true
    const receipts = new Map<string, AddressReceipt>(), writes: AddressCommand[] = [], errors: string[] = []
    page.on('pageerror', error => errors.push(error.message))
    page.on('console', event => {
      if (['error', 'warning'].includes(event.type()) && !(event.location().url.endsWith('/commerce/addresses/changes') && event.text().includes('503'))) errors.push(event.text())
    })
    await page.route(/^https?:\/\/[^/]+\/(auth|commerce|storefront|agent|health)\//, async route => {
      const request = route.request(), path = new URL(request.url()).pathname
      const json = (value: unknown, status = 200) => route.fulfill({ status, contentType: 'application/json', headers: { 'Cache-Control': 'no-store' }, body: JSON.stringify(value) })
      if (path === '/auth/session') return json({ authenticated: true, login_available: true, tenant_id: id, customer_id: id, subject: 'address-customer', csrf_token: 'c'.repeat(43), expires_at: new Date(Date.now() + 3600000).toISOString() })
      if (path === '/commerce/access') return json({ role: null })
      if (path === '/commerce/cart') return json({ version: 1, items: [{ product_id: id, sku: 'HEADPHONE', name: '无线降噪耳机', quantity: 1, unit_price_minor: 29900, currency: 'CNY', line_total_minor: 29900, available_quantity: 9, purchasable: true }], currency: 'CNY', total_amount_minor: 29900, quote_digest: 'a'.repeat(64) })
      if (path === '/commerce/addresses') return json(book)
      if (path === '/commerce/addresses/changes') {
        const body = request.postDataJSON() as AddressCommand
        writes.push(body)
        expect(request.headers()['x-csrf-token']).toBe('c'.repeat(43))
        const replay = receipts.get(body.client_request_id)
        if (replay) return json(replay)
        expect(body.expected_version).toBe(book.version)
        if (body.operation === 'create' || body.operation === 'update') book.items = [{ address_id: id, label: body.label ?? '', shipping: body.shipping!, updated_at: now }]
        if (body.operation === 'default') book.default_address_id = id
        if (body.operation === 'delete') { book.items = []; book.default_address_id = null }
        book.version++
        const result: AddressReceipt = { client_request_id: body.client_request_id, address_id: id, version: book.version, operation: body.operation }
        receipts.set(body.client_request_id, result)
        if (failFirst) { failFirst = false; return json({ error: { code: 'ADDRESS_STORAGE_UNAVAILABLE' } }, 503) }
        return json(result)
      }
      if (path === '/agent/sessions') return json({ sessions: [], has_more: false, next_cursor: null })
      if (path.startsWith('/health/')) return json({ status: 'ok' })
      return json({ items: [], has_more: false, next_cursor: null })
    })
    await page.goto(`${origin}/app#purchases`)
    await page.getByRole('button', { name: '去结算', exact: true }).click()
    const dialog = page.getByRole('dialog', { name: '确认订单', exact: true })
    const checkout = dialog.getByRole('region', { name: '收货与结算' })
    const toggle = checkout.getByRole('button', { name: '常用收货地址' })
    await toggle.focus(); await page.keyboard.press('Enter')
    await expect(toggle).toHaveAttribute('aria-expanded', 'true')
    await checkout.getByRole('button', { name: '新增地址' }).click()
    const editor = checkout.getByRole('form', { name: '编辑收货地址' })
    for (const [label, value] of [['地址备注（可选）', '家'], ['收货人', '林顾客'], ['联系电话', '13800000000'], ['省 / 州', '浙江省'], ['城市', '杭州市'], ['详细地址', '滨江区示例路 18 号']]) await editor.getByLabel(label, { exact: true }).fill(value)
    await editor.getByRole('button', { name: '保存地址' }).click()
    await checkout.getByRole('button', { name: '重试原地址请求' }).click()
    await expect(editor).toHaveCount(0)
    expect(writes[1]).toEqual(writes[0])
    expect(book.items).toHaveLength(1)
    await checkout.getByRole('button', { name: '设为默认' }).click()
    await expect(checkout.getByText('默认地址', { exact: true })).toBeVisible()
    await checkout.getByRole('button', { name: '编辑地址' }).click()
    await editor.getByLabel('详细地址', { exact: true }).fill('滨江区示例路 28 号 2 楼')
    await editor.getByRole('button', { name: '保存地址' }).click()
    await expect(editor).toHaveCount(0)
    const confirmation = dialog.getByRole('checkbox', { name: /我已核对/ })
    await confirmation.check()
    await checkout.getByRole('button', { name: '使用此地址' }).click()
    await expect(confirmation).not.toBeChecked()
    await expect(checkout.getByLabel('详细地址', { exact: true })).toHaveValue('滨江区示例路 28 号 2 楼')
    await dialog.getByRole('button', { name: '返回订单', exact: true }).click()
    await page.getByRole('button', { name: '商品浏览', exact: true }).click()
    await page.getByRole('button', { name: '购物车与订单', exact: true }).click()
    await page.getByRole('button', { name: '去结算', exact: true }).click()
    await expect(checkout.getByLabel('收货人', { exact: true })).toHaveValue('林顾客')
    await page.reload()
    await page.getByRole('button', { name: '去结算', exact: true }).click()
    await toggle.click()
    await expect(checkout.getByText('默认地址', { exact: true })).toBeVisible()
    await checkout.getByRole('button', { name: '使用此地址' }).click()
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
    const storage = await page.evaluate(() => JSON.stringify([localStorage, sessionStorage]))
    expect(storage).not.toContain('13800000000'); expect(storage).not.toContain('示例路')
    const evidence = resolve(tmpdir(), 'supershop-audit-20261105', 'address-book')
    await mkdir(evidence, { recursive: true })
    await page.screenshot({ path: resolve(evidence, `address-book-${viewport.width}.png`), fullPage: true })
    await checkout.getByRole('button', { name: '删除地址' }).click()
    await checkout.getByRole('button', { name: '保留地址' }).click()
    expect(book.items).toHaveLength(1)
    await checkout.getByRole('button', { name: '删除地址' }).click()
    await checkout.getByRole('button', { name: '确认删除地址' }).click()
    await expect(checkout.getByText('尚未保存常用地址。')).toBeVisible()
    expect(errors).toEqual([])
  })
}
