import { test, expect } from '@playwright/test'
import { spawn } from 'node:child_process'
import type { ChildProcess } from 'node:child_process'
import { mkdir } from 'node:fs/promises'
import { resolve } from 'node:path'
import { managedRefundFixture, refundRecheckFixture, resolvedRecheckFixture, refundNotificationFixture } from '../src/commerce/refundReviewFixtures'
import type { RefundRecheck, RecheckInput } from '../src/commerce/refundReviewApi'

// Browser plugin not available; repository Playwright is the authorized fallback.
// Synthetic HTTP -> real CommerceApi/CSRF/parser -> review reason -> unknown POST
// -> navigation -> existing-request GET -> running poll -> confirmed refund, plus unresolved
// provider-mismatch history. Never contacts a refund provider or uses payer data.
const origin = 'http://127.0.0.1:5189'
let server: ChildProcess
test.beforeAll(async () => {
  server = spawn(process.execPath, [resolve('node_modules/vite/bin/vite.js'), 'preview', '--host', '127.0.0.1', '--port', '5189'], { cwd: process.cwd(), windowsHide: true, stdio: 'ignore' })
  for (let i = 0; i < 100; i++) { try { if ((await fetch(origin)).ok) return } catch { /* starting */ } await new Promise(resolve => setTimeout(resolve, 100)) }
  throw new Error('Refund review frontend server did not start')
})
test.afterAll(() => server?.kill())

for (const viewport of [{ width: 1440, height: 900 }, { width: 976, height: 644 }, { width: 390, height: 844 }]) {
  test(`synthetic HTTP refund review workspace ${viewport.width}`, async ({ page }) => {
    await page.setViewportSize(viewport)
    const errors: string[] = [], external: string[] = [], writes: { path: string; body: unknown }[] = []
    page.on('pageerror', error => errors.push(error.message))
    page.on('console', entry => { if (['error', 'warning'].includes(entry.type())) errors.push(entry.text()) })
    page.on('request', request => { if (!request.url().startsWith(origin) && !request.url().startsWith('data:')) external.push(request.url()) })
    const refund = { ...managedRefundFixture, order_no: '合成退款核查订单-001' }, mismatch = { ...managedRefundFixture, refund_id: '61000000-0000-4000-8000-000000000002', order_id: '63000000-0000-4000-8000-000000000002', order_no: '合成退款核查订单-002', provider_matches: false, failure_code: 'REFUND_VERIFICATION_FAILED' }
    const unresolved = { ...resolvedRecheckFixture, operation_id: '64000000-0000-4000-8000-000000000002', refund_id: mismatch.refund_id, outcome: 'unresolved', refund_state: 'review', observed_state: 'succeeded', failure_code: 'REFUND_VERIFICATION_FAILED', reason: '核对合成异常交易与库存状态' }
    const csrf = 'c'.repeat(43)
    let input: RecheckInput | null = null, recovered = false, completed = false, detailPolls = 0, recoverGets = 0, authenticated = true
    function operation(status: 'queued' | 'running' | 'succeeded'): RefundRecheck {
      return status === 'succeeded' ? { ...resolvedRecheckFixture, ...input! } : { ...refundRecheckFixture, ...input!, status, started_at: status === 'running' ? refundRecheckFixture.created_at : null }
    }
    function currentRefund() { return completed ? { ...refund, state: 'succeeded', case_status: 'refunded', order_status: 'refunded', needs_attention: false, failure_code: null } : { ...refund, recheck_pending: !!input } }
    function notifications() { return [refundNotificationFixture, { ...refundNotificationFixture, notification_id: '66000000-0000-4000-8000-000000000002', status: 'done', next_attempt_at: null }, { ...refundNotificationFixture, notification_id: '66000000-0000-4000-8000-000000000003', status: 'failed', attempts: 3, failure_code: 'REFUND_UNAVAILABLE', next_attempt_at: null }] }
    await page.route(/^https?:\/\/[^/]+\/(auth|commerce|storefront|agent|health)\//, async route => {
      const request = route.request(), url = new URL(request.url()), path = url.pathname
      const json = (value: unknown) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(value) })
      if (path === '/auth/session') return json(authenticated ? { authenticated: true, login_available: true, tenant_id: refund.order_id, customer_id: refund.order_id, subject: 'refund-review-synthetic', csrf_token: csrf, expires_at: new Date(Date.now() + 3600000).toISOString() } : { authenticated: false, login_available: true })
      if (request.method() !== 'GET') expect(request.headers()['x-csrf-token']).toBe(csrf)
      if (path === '/auth/logout') { authenticated = false; return route.fulfill({ status: 204 }) }
      if (path === '/commerce/access') return json({ role: 'catalog_manager' })
      if (path === '/commerce/merchant/refunds') {
        if (url.searchParams.get('state') === 'all') return json({ items: [currentRefund(), mismatch], has_more: false, next_cursor: null })
        if (url.searchParams.get('cursor') || completed) return json({ items: [mismatch], has_more: false, next_cursor: null })
        expect(url.searchParams.get('state')).toBe('attention')
        return json({ items: [currentRefund()], has_more: true, next_cursor: refund.refund_id })
      }
      if (path === `/commerce/merchant/refunds/${mismatch.refund_id}`) return json({ refund: mismatch, rechecks: [unresolved], rechecks_has_more: false, notifications: [refundNotificationFixture], notifications_has_more: false })
      if (path === `/commerce/merchant/refunds/${refund.refund_id}`) {
        if (recovered) { detailPolls++; if (detailPolls >= 2) completed = true }
        return json({ refund: currentRefund(), rechecks: input ? [operation(completed ? 'succeeded' : recovered ? 'running' : 'queued')] : [], rechecks_has_more: false, notifications: notifications(), notifications_has_more: false })
      }
      if (path === `/commerce/merchant/refunds/${refund.refund_id}/rechecks`) {
        input = request.postDataJSON() as RecheckInput; writes.push({ path, body: input })
        expect(input).toEqual({ client_request_id: expect.stringMatching(/^[0-9a-f-]{36}$/), reason: '核实合成订单退款结果' })
        // Committed durable operation; malformed reply exercises the real parser.
        return json({ ...operation('queued'), raw_payload: 'must not display' })
      }
      if (path.includes('/rechecks/')) {
        expect(path).toBe(`/commerce/merchant/refunds/${refund.refund_id}/rechecks/requests/${input!.client_request_id}`)
        recoverGets++; recovered = true; return json(operation('queued'))
      }
      if (path === '/commerce/cart') return json({ version: 0, items: [], currency: null, total_amount_minor: 0, quote_digest: 'a'.repeat(64) })
      if (path === '/agent/sessions') return json({ sessions: [], has_more: false, next_cursor: null })
      if (path.startsWith('/health/')) return json({ status: 'ok' })
      return json({ items: [], has_more: false, next_cursor: null })
    })
    const evidence = resolve('../docs/reviews/phase19/screenshots'); await mkdir(evidence, { recursive: true })
    await page.goto(origin + '/app#refund-reviews'); await expect(page).toHaveTitle('电商 Agent · 交互演示')
    await expect(page.getByRole('heading', { name: '退款核查', exact: true })).toBeVisible(); await expect(page.getByRole('navigation', { name: '商城导航' }).getByRole('button')).toHaveCount(8); await expect(page.getByRole('button', { name: '售后审核', exact: true })).toHaveAttribute('aria-current', 'page')
    await expect(page.getByRole('button', { name: `查看核查详情 · ${refund.order_no}` })).toBeVisible()
    await page.screenshot({ path: resolve(evidence, `refund-review-list-${viewport.width}.png`) })
    await page.getByRole('button', { name: '下一页退款' }).click(); await expect(page.getByRole('button', { name: `查看核查详情 · ${mismatch.order_no}` })).toBeVisible()
    await page.getByRole('button', { name: '上一页退款' }).click(); await page.getByRole('button', { name: `查看核查详情 · ${refund.order_no}` }).click()
    await page.getByLabel('核查原因', { exact: true }).fill('  核实合成订单退款结果  ')
    expect(writes).toHaveLength(0)
    await expect(page.getByRole('button', { name: '提交退款核查' })).toBeEnabled()
    const detail = page.getByRole('region', { name: '退款核查详情', exact: true })
    await detail.screenshot({ path: resolve(evidence, `refund-review-reason-${viewport.width}.png`) })
    await page.getByRole('button', { name: '提交退款核查' }).click(); await expect(page.getByRole('button', { name: '查询并恢复原核查请求' })).toBeVisible(); await page.getByRole('button', { name: '售后申请', exact: true }).click(); await page.getByRole('button', { name: '退款核查', exact: true }).click(); await expect(page.getByRole('button', { name: '查询并恢复原核查请求' })).toBeVisible()
    await page.getByRole('button', { name: '商品浏览', exact: true }).click(); await expect(page.getByRole('button', { name: '查询并恢复原核查请求' })).toHaveCount(0)
    await page.getByRole('button', { name: '售后审核', exact: true }).click(); await page.getByRole('button', { name: '退款核查', exact: true }).click(); await page.getByRole('button', { name: '查询并恢复原核查请求' }).click()
    const current = page.getByRole('region', { name: '本次核查请求', exact: true })
    await expect(current.getByText('正在查询原退款')).toBeVisible()
    await expect(current.getByText('核查已确认退款')).toBeVisible()
    await expect(current.getByText('本次查询观察：渠道报告退款成功')).toBeVisible(); await expect(current.getByText('本次处理后的退款状态：已确认退款')).toBeVisible()
    await expect(detail.getByText('本地退款结果：已确认退款', { exact: true })).toBeVisible(); await expect(detail.getByText('退款已确认，历史通知处理失败', { exact: true })).toBeVisible(); await expect(page.getByRole('button', { name: '提交退款核查' })).toHaveCount(0)
    expect(writes).toHaveLength(1); expect(recoverGets).toBe(1)
    await detail.screenshot({ path: resolve(evidence, `refund-review-confirmed-${viewport.width}.png`) })
    await page.getByLabel('筛选退款状态').selectOption('all'); await page.getByRole('button', { name: `查看核查详情 · ${mismatch.order_no}` }).click()
    await expect(detail.getByText('核查后仍未解决')).toBeVisible(); await expect(detail.getByText('本次查询观察：渠道报告退款成功')).toBeVisible(); await expect(detail.getByText('本次处理后的退款状态：待核实')).toBeVisible()
    await expect(detail.getByText('退款渠道配置不匹配或未启用。可查看历史记录，当前不能提交核查。')).toBeVisible()
    await expect(page.getByRole('button', { name: '提交退款核查' })).toHaveCount(0)
    await detail.screenshot({ path: resolve(evidence, `refund-review-unresolved-${viewport.width}.png`) })
    await page.reload(); await expect(page.getByRole('heading', { name: '退款核查', exact: true })).toBeVisible(); await page.getByLabel('筛选退款状态').selectOption('all'); await page.getByRole('button', { name: `查看核查详情 · ${refund.order_no}` }).click(); await expect(detail.getByText('核查已确认退款')).toBeVisible(); await expect(detail.getByText('通知处理：待处理')).toBeVisible(); await expect(detail.getByText('通知处理：已处理')).toBeVisible(); await expect(detail.getByText('通知处理：处理失败')).toBeVisible()
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    expect(await page.locator('vite-error-overlay').count()).toBe(0)
    expect(await page.evaluate(() => JSON.stringify(localStorage))).not.toContain('核实合成订单退款结果')
    await expect(page.locator('img[alt*="二维码"]')).toHaveCount(0)
    await page.getByRole('button', { name: '退出本站' }).click(); await expect(page.getByRole('button', { name: '安全登录' })).toBeVisible()
    expect(errors).toEqual([]); expect(external).toEqual([]); expect(writes).toHaveLength(1)
  })
}

// Fault injection proves that uncertain requests survive proxy failures and that
// current, authenticated role revocation clears only the identity workspace.
for (const viewport of [{ width: 1440, height: 900 }, { width: 976, height: 644 }, { width: 390, height: 844 }]) {
  test(`synthetic HTTP refund loading, history and permission recovery ${viewport.width}`, async ({ page }) => {
    await page.setViewportSize(viewport)
    const evidence = resolve('../docs/reviews/phase19/screenshots'); await mkdir(evidence, { recursive: true })
    const errors: string[] = [], external: string[] = []
    page.on('pageerror', error => errors.push(error.message))
    page.on('request', request => { if (!request.url().startsWith(origin) && !request.url().startsWith('data:')) external.push(request.url()) })
    const refund = { ...managedRefundFixture, order_no: '合成故障恢复订单-003', notification_failed: 42 }
    let releaseList!: () => void
    const listGate = new Promise<void>(resolve => { releaseList = resolve })
    let access: 'manager' | 'proxy401' | 'revoked' = 'manager', writes = 0, reads = 0, input: RecheckInput | null = null
    const history = Array.from({ length: 20 }, (_, i) => ({ ...resolvedRecheckFixture, outcome: 'unresolved', refund_state: 'review', observed_state: 'processing', operation_id: `64000000-0000-4000-8000-${String(i + 10).padStart(12, '0')}` }))
    const notifications = Array.from({ length: 20 }, (_, i) => ({ ...refundNotificationFixture, status: 'failed', attempts: 3, next_attempt_at: null, failure_code: 'REFUND_UNAVAILABLE', notification_id: `66000000-0000-4000-8000-${String(i + 10).padStart(12, '0')}` }))
    await page.route(/^https?:\/\/[^/]+\/(auth|commerce|storefront|agent|health)\//, async route => {
      const request = route.request(), path = new URL(request.url()).pathname
      const json = (value: unknown) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(value) })
      if (path === '/auth/session') return json({ authenticated: true, login_available: true, tenant_id: refund.order_id, customer_id: refund.order_id, subject: 'refund-recovery-synthetic', csrf_token: 'c'.repeat(43), expires_at: new Date(Date.now() + 3600000).toISOString() })
      if (path === '/commerce/access') return access === 'proxy401' ? route.fulfill({ status: 401, contentType: 'text/html', body: '<html>synthetic proxy 401</html>' }) : json({ role: access === 'manager' ? 'catalog_manager' : null })
      if (path === '/commerce/merchant/refunds') { await listGate; return json({ items: [refund], has_more: false, next_cursor: null }) }
      if (path === `/commerce/merchant/refunds/${refund.refund_id}`) return json({ refund, rechecks: history, rechecks_has_more: true, notifications, notifications_has_more: true })
      if (path.endsWith('/rechecks')) {
        expect(request.headers()['x-csrf-token']).toBe('c'.repeat(43))
        writes++; input = request.postDataJSON() as RecheckInput
        return route.fulfill({ status: 401, contentType: 'text/html', body: '<html>synthetic proxy 401 after commit</html>' })
      }
      if (path.includes('/rechecks/requests/')) {
        expect(path).toBe(`/commerce/merchant/refunds/${refund.refund_id}/rechecks/requests/${input!.client_request_id}`)
        reads++
        return route.fulfill({ status: 404, contentType: 'text/html', body: '<html>synthetic proxy 404</html>' })
      }
      if (path === '/commerce/cart') return json({ version: 0, items: [], currency: null, total_amount_minor: 0, quote_digest: 'a'.repeat(64) })
      if (path === '/agent/sessions') return json({ sessions: [], has_more: false, next_cursor: null })
      if (path.startsWith('/health/')) return json({ status: 'ok' })
      return json({ items: [], has_more: false, next_cursor: null })
    })
    await page.goto(origin + '/app#refund-reviews')
    await expect(page).toHaveTitle('电商 Agent · 交互演示')
    await expect(page.getByText('正在读取退款记录…')).toBeVisible()
    await page.screenshot({ path: resolve(evidence, `refund-review-loading-${viewport.width}.png`) })
    releaseList()
    await page.getByRole('button', { name: `查看核查详情 · ${refund.order_no}` }).click()
    const detail = page.getByRole('region', { name: '退款核查详情', exact: true })
    await expect(detail.getByText('42', { exact: true })).toBeVisible()
    await expect(detail.getByText('仅最近 20 条核查记录。还有更早的核查记录未展示。')).toBeVisible()
    const truncated = detail.getByText('仅最近 20 条通知记录。还有更早的通知记录未展示；上方计数包含全部记录。')
    await truncated.scrollIntoViewIfNeeded(); await expect(truncated).toBeVisible()
    await page.screenshot({ path: resolve(evidence, `refund-review-history-${viewport.width}.png`) })
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    await page.getByLabel('核查原因', { exact: true }).fill('合成未知退款请求恢复')
    await page.getByRole('button', { name: '提交退款核查' }).click()
    const recovery = page.getByRole('region', { name: '待恢复退款核查' })
    await expect(recovery).toBeVisible(); expect(writes).toBe(1)
    await recovery.getByRole('button', { name: '查询并恢复原核查请求' }).click()
    await expect(recovery.getByRole('button')).toBeEnabled(); expect(reads).toBe(1); expect(writes).toBe(1)
    await recovery.scrollIntoViewIfNeeded(); await page.screenshot({ path: resolve(evidence, `refund-review-unknown-${viewport.width}.png`) })
    access = 'proxy401'; await page.evaluate(() => window.dispatchEvent(new Event('focus')))
    await expect(page.getByText('无法确认商家权限，请重试。')).toBeVisible(); await expect(page.getByText('权限待确认', { exact: true })).toBeVisible(); await expect(page.getByText('暂时无法确认售后审核权限，请重新检查权限。')).toBeVisible(); await expect(page.getByText('顾客', { exact: true })).toHaveCount(0); await expect(page.getByText('当前账号没有售后审核权限。')).toHaveCount(0); await expect(recovery).toHaveCount(0)
    await page.screenshot({ path: resolve(evidence, `refund-review-access-error-${viewport.width}.png`) })
    access = 'manager'; await page.getByRole('button', { name: '重新检查权限' }).click(); await expect(recovery).toBeVisible()
    await expect(recovery.getByText('原核查原因：合成未知退款请求恢复')).toBeVisible()
    access = 'revoked'; await page.evaluate(() => window.dispatchEvent(new Event('focus')))
    await expect(page.getByText('当前账号没有售后审核权限。')).toBeVisible(); await expect(recovery).toHaveCount(0)
    await page.screenshot({ path: resolve(evidence, `refund-review-revoked-${viewport.width}.png`) })
    access = 'manager'; await page.evaluate(() => window.dispatchEvent(new Event('focus')))
    await expect(page.getByRole('heading', { name: '退款核查', exact: true })).toBeVisible(); await expect(recovery).toHaveCount(0)
    expect(writes).toBe(1); expect(reads).toBe(1)
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    expect(await page.locator('vite-error-overlay').count()).toBe(0)
    expect(errors).toEqual([]); expect(external).toEqual([])
  })
}
