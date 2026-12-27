import { StrictMode } from 'react'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import { aftersaleDetail as fixture, aftersaleReceipt, aftersaleSummary } from './aftersalesFixtures'
import type { AfterSaleActionInput } from './aftersalesApi'
import { cartFixture, orderFixture } from './purchasingFixtures'
import type { AfterSaleInput } from './aftersalesApi'

it('opens the full-order request above the current orders page and cancels without a mutation', async () => {
  const writes: string[] = []
  let submitted: AfterSaleInput | null = null, receiptReads = 0
  let pauseOrders = false
  let releaseOrders: () => void = () => { throw new Error('Order read was not started') }
  const paid = { ...orderFixture, status: 'paid', items: orderFixture.items.map(({ product_id, sku, name, quantity, unit_price_minor, line_total_minor, currency }) => ({ product_id, sku, name, quantity, unit_price_minor, line_total_minor, currency, images: [] })) }
  const accepted = () => ({ ...aftersaleReceipt, client_request_id: submitted!.client_request_id,
    result: { ...fixture, case: { ...fixture.case, order_id: paid.order_id, order_no: paid.order_no, items: paid.items, reason: submitted!.reason } } })
  const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } })
  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async (input, init) => {
    const path = new URL(String(input), window.location.origin).pathname
    if (init?.method && init.method !== 'GET') writes.push(path)
    if (path === '/auth/session') return json({ authenticated: true, login_available: true, tenant_id: paid.order_id, customer_id: paid.order_id, subject: 'aftersale-dialog-customer', csrf_token: 'c'.repeat(43), expires_at: new Date(Date.now() + 3600000).toISOString() })
    if (path === '/commerce/access') return json({ role: null })
    if (path === '/commerce/cart') return json(cartFixture)
    if (path === '/commerce/orders') {
      const page = { items: [paid], has_more: false, next_cursor: null }
      if (pauseOrders) { pauseOrders = false; return new Promise<Response>(resolve => { releaseOrders = () => resolve(json(page)) }) }
      return json(page)
    }
    if (path === `/commerce/orders/${paid.order_id}/aftersales`) {
      submitted = JSON.parse(init!.body as string)
      return new Response(null, { status: 503 })
    }
    if (path.startsWith('/commerce/aftersales/requests/')) { receiptReads++; return json(accepted()) }
    if (path === `/commerce/aftersales/${fixture.case.case_id}`) return json(accepted().result)
    if (path === `/commerce/orders/${paid.order_id}/fulfillment`) return json({ order_id: paid.order_id, shipment: null, events: [] })
    if (path === '/agent/sessions') return json({ sessions: [], has_more: false, next_cursor: null })
    return json({ items: [], has_more: false, next_cursor: null })
  }))
  window.history.replaceState(null, '', '/app#purchases')
  try {
    vi.resetModules()
    const { CommerceApp } = await import('./CommerceApp'), user = userEvent.setup()
    render(<StrictMode><CommerceApp /></StrictMode>)
    await user.click(await screen.findByRole('button', { name: `申请整单售后 · ${paid.order_no}` }, { timeout: 5000 }))
    expect(window.location.hash).toBe('#purchases')
    const dialog = await screen.findByRole('dialog', { name: '申请整单售后' })
    expect(within(dialog).getByText(paid.items[0].name)).toBeVisible()
    await user.click(within(dialog).getByRole('button', { name: '取消填写' }))
    expect(screen.queryByRole('dialog', { name: '申请整单售后' })).not.toBeInTheDocument()
    expect(window.location.hash).toBe('#purchases')
    expect(screen.getByRole('region', { name: '历史订单' })).toBeVisible()
    expect(writes).toEqual([])
    // Hold a read that predates the application; release its empty reference only after success.
    pauseOrders = true
    await user.click(within(screen.getByRole('region', { name: '历史订单' })).getByRole('button', { name: '刷新订单' }))
    await user.click(screen.getByRole('button', { name: `申请整单售后 · ${paid.order_no}` }))
    await user.type(screen.getByLabelText('申请原因'), '商品与预期不符')
    await user.click(screen.getByRole('checkbox'))
    await user.click(screen.getByRole('button', { name: '确认提交售后申请' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('暂时无法确认申请结果')
    await user.click(screen.getByRole('button', { name: '关闭申请整单售后' }))
    const unload = new Event('beforeunload', { cancelable: true })
    fireEvent(window, unload); expect(unload.defaultPrevented).toBe(true)
    await user.click(screen.getByRole('button', { name: `申请整单售后 · ${paid.order_no}` }))
    expect(screen.getByLabelText('申请原因')).toHaveValue('商品与预期不符')
    expect(screen.getByLabelText('申请原因')).toBeDisabled()
    await user.click(screen.getByRole('button', { name: '查询并恢复原售后请求' }))
    expect(await screen.findByText('售后申请提交成功', { exact: true })).toBeVisible()
    expect(window.location.hash).toBe('#purchases')
    expect(writes).toHaveLength(1); expect(receiptReads).toBe(1)
    await user.click(screen.getByRole('button', { name: '完成' }))
    releaseOrders()
    const history = screen.getByRole('region', { name: '历史订单' })
    await waitFor(() => expect(within(history).getByRole('button', { name: '刷新订单' })).toBeEnabled())
    expect(within(history).getByText('售后处理中')).toBeVisible()
    expect(within(history).queryByRole('button', { name: /^申请整单售后/ })).not.toBeInTheDocument()
    // Another stale server response must not make the order eligible again either.
    await user.click(within(history).getByRole('button', { name: '刷新订单' }))
    expect(within(history).getByText('售后处理中')).toBeVisible()
    await user.click(within(history).getByRole('button', { name: `查看售后详情 · ${paid.order_no}` }))
    expect(await screen.findByRole('dialog', { name: '售后详情' })).toBeVisible()
    expect(window.location.hash).toBe('#purchases')
    expect(history).toBeVisible()
    expect(screen.queryByRole('heading', { name: '售后与退款' })).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: '关闭售后详情' }))
    expect(screen.queryByRole('dialog', { name: '售后详情' })).not.toBeInTheDocument()
    expect(history).toBeVisible()
    const after = new Event('beforeunload', { cancelable: true })
    fireEvent(window, after); expect(after.defaultPrevented).toBe(false)
  } finally { vi.unstubAllGlobals(); window.history.replaceState(null, '', '/app') }
}, 15000)

it.each([503, 403])('workspace navigation and access failure %s preserve only authorized original actions', async status => {
  let failedAccess = false, offList = false, writes = 0, reads = 0, body: AfterSaleActionInput | null = null
  const json = (v: unknown) => new Response(JSON.stringify(v), { headers: { 'Content-Type': 'application/json' } })
  const result = () => ({ ...aftersaleReceipt, ...body, action: 'approve', version: 2, result: { ...fixture, case: { ...fixture.case, status: 'refund_queued', order_status: 'refund_pending', refund_state: 'queued', refund_id: aftersaleReceipt.client_request_id, restocked: true, merchant_note: body!.note, version: 2 } } })
  const fetcher = vi.fn<typeof fetch>(async (input, init) => {
    const path = new URL(String(input), window.location.origin).pathname
    if (path === '/auth/session') return json({ authenticated: true, login_available: true, tenant_id: fixture.case.order_id, customer_id: fixture.case.order_id, subject: 'aftersales-workspace', csrf_token: 'c'.repeat(43), expires_at: new Date(Date.now() + 3600000).toISOString() })
    if (path === '/auth/logout') return new Response(null, { status: 204 })
    if (path === '/commerce/access') return failedAccess ? new Response(status === 403 ? JSON.stringify({ error: { code: 'FORBIDDEN' } }) : null, { status }) : json({ role: 'catalog_manager' })
    if (path === '/commerce/merchant/aftersales') return json({ items: offList ? [] : [aftersaleSummary()], has_more: false, next_cursor: null })
    if (path === `/commerce/merchant/aftersales/${fixture.case.case_id}`) return json(fixture)
    if (path.endsWith('/actions')) { writes++; body = JSON.parse(init!.body as string); expect(new Headers(init!.headers).get('x-csrf-token')).toBe('c'.repeat(43)); return json({ ...result(), unexpected_private_field: 'must not display' }) }
    if (path.includes('/aftersales/requests/')) { reads++; expect(path).toBe(`/commerce/aftersales/requests/${body!.client_request_id}`); const r = result(); return json({ client_request_id: body!.client_request_id, case_id: r.case_id, action: r.action, version: r.version, result: r.result }) }
    if (path === '/agent/sessions') return json({ sessions: [], has_more: false, next_cursor: null })
    if (path.startsWith('/health/')) return json({ status: 'ok' })
    return json({ items: [], has_more: false, next_cursor: null })
  })
  vi.stubGlobal('fetch', fetcher); window.history.replaceState(null, '', '/app#merchant-aftersales')
  try {
    vi.resetModules(); const { CommerceApp } = await import('./CommerceApp'), user = userEvent.setup(); render(<StrictMode><CommerceApp /></StrictMode>)
    await user.click(await screen.findByRole('button', { name: /查看售后详情/ }, { timeout: 5000 })); await user.type(await screen.findByLabelText('处理说明'), '合成售后审核'); await user.click(screen.getByRole('checkbox')); await user.click(screen.getByRole('button', { name: '确认批准售后' }))
    await screen.findByRole('button', { name: '查询并恢复原售后请求' }); expect(writes).toBe(1)
    await user.click(screen.getByRole('button', { name: '关闭售后详情' }))
    await user.click(screen.getByRole('button', { name: '商品浏览' })); offList = true; await user.click(screen.getByRole('button', { name: '售后审核' })); await screen.findByRole('button', { name: '查询并恢复原售后请求' })
    failedAccess = true; fireEvent(window, new Event('focus')); await screen.findByText('无法确认商家权限，请重试。'); expect(screen.queryByLabelText('处理说明')).not.toBeInTheDocument()
    failedAccess = false; await user.click(screen.getByRole('button', { name: '重新检查权限' })); await screen.findByRole('heading', { name: '售后审核', level: 1 })
    if (status === 503) { await user.click(await screen.findByRole('button', { name: '查询并恢复原售后请求' })); await screen.findByText(/已确认：批准售后/); expect(reads).toBe(1) }
    else await waitFor(() => expect(screen.queryByRole('button', { name: '查询并恢复原售后请求' })).not.toBeInTheDocument())
    expect(writes).toBe(1); expect(JSON.stringify(localStorage)).not.toContain('合成售后审核')
    await user.click(screen.getByRole('button', { name: '退出本站' })); await screen.findByRole('button', { name: '安全登录' }); expect(screen.queryByRole('region', { name: '售后详情' })).not.toBeInTheDocument()
  } finally { vi.unstubAllGlobals(); window.history.replaceState(null, '', '/app') }
}, 15000)
