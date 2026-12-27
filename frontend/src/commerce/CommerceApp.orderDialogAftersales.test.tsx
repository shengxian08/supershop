import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'
import { aftersaleDetail as fixture, aftersaleReceipt } from './aftersalesFixtures'
import { cartFixture, orderFixture } from './purchasingFixtures'
import type { AfterSaleInput } from './aftersalesApi'
import { parseAfterSaleDetail } from './aftersalesApi'

const sessionId = '81000000-0000-4000-8000-000000000001', runId = '82000000-0000-4000-8000-000000000001'
const paid = { ...orderFixture, status: 'paid', items: orderFixture.items.map(({ product_id, sku, name, quantity, unit_price_minor, line_total_minor, currency }) => ({ product_id, sku, name, quantity, unit_price_minor, line_total_minor, currency, images: [] })) }
afterEach(() => { vi.unstubAllGlobals(); window.history.replaceState(null, '', '/app'); document.body.style.overflow = '' })

function fixtures(mode: 'success' | 'unknown' | 'existing' = 'success') {
  const posts: AfterSaleInput[] = [], reads: string[] = []
  const detail = (body?: AfterSaleInput) => ({ ...fixture, case: { ...fixture.case, order_id: paid.order_id, order_no: paid.order_no, items: paid.items, reason: body?.reason ?? fixture.case.reason } })
  const receipt = () => ({ ...aftersaleReceipt, client_request_id: posts[0].client_request_id, result: detail(posts[0]) })
  parseAfterSaleDetail(detail())
  const linked = { case_id: fixture.case.case_id, status: fixture.case.status, version: fixture.case.version, created_at: fixture.case.created_at }
  const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status, headers: { 'Content-Type': 'application/json' } })
  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async (input, init) => {
    const path = new URL(String(input), window.location.origin).pathname
    if (init?.method === 'POST') {
      expect(path).toBe(`/commerce/orders/${paid.order_id}/aftersales`)
      posts.push(JSON.parse(String(init.body)) as AfterSaleInput)
      return mode === 'unknown' ? json({}, 503) : json(receipt())
    }
    reads.push(path)
    if (path === '/auth/session') return json({ authenticated: true, login_available: true, tenant_id: paid.order_id, customer_id: paid.order_id, subject: 'nested-aftersale-customer', csrf_token: 'c'.repeat(43), expires_at: new Date(Date.now() + 3600000).toISOString() })
    if (path === '/commerce/access') return json({ role: null })
    if (path === '/demo/meta') return json({ model_provider: 'deterministic' })
    // Deliberately stale even after successful submission: trusted receipt must win.
    if (path === `/commerce/orders/${paid.order_id}`) return json({ ...paid, ...(mode === 'existing' ? { aftersale: linked } : {}) })
    if (path === '/commerce/cart') return json(cartFixture)
    if (path === '/commerce/orders') return json({ items: [paid], has_more: false, next_cursor: null })
    if (path === `/commerce/aftersales/${fixture.case.case_id}`) return json(detail(posts[0]))
    if (path.startsWith('/commerce/aftersales/requests/')) return json(receipt())
    if (path === '/agent/sessions') return json({ sessions: [], has_more: false, next_cursor: null })
    if (path.endsWith('/turns')) return json({ turns: [{ run_id: runId, completed_at: fixture.case.created_at, messages: [{ role: 'user', content: '查看我的订单' }, { role: 'assistant', content: '订单已找到。' }], presentation: { version: 1, truncated: false, blocks: [{ kind: 'portfolio_purchase', data: { order_id: paid.order_id, order_no: paid.order_no, status: 'paid', product_id: paid.items[0].product_id, quantity: 2, total_amount_minor: paid.total_amount_minor, currency: 'CNY' } }] } }], has_more: false, next_cursor: null })
    if (path.endsWith('/runs')) return json({ runs: [], has_more: false, next_offset: null })
    return json({ items: [], has_more: false, next_cursor: null })
  }))
  window.history.replaceState(null, '', `/demo/app?session=${sessionId}#agent`)
  return { posts, reads }
}

async function openOrder() {
  const { CommerceApp } = await import('./CommerceApp'), user = userEvent.setup()
  render(<CommerceApp />)
  const view = await screen.findByRole('button', { name: '查看订单详情' })
  await waitFor(() => expect(view).toBeEnabled())
  await user.click(view)
  const order = await screen.findByRole('dialog', { name: '订单详情' })
  await within(order).findByText(paid.order_no)
  return { user, order }
}

it('applies once over order details and replaces the apply button with its processing case without leaving chat', async () => {
  const data = fixtures(), { user, order } = await openOrder()
  await user.click(within(order).getByRole('button', { name: '申请整单售后' }))
  const request = await screen.findByRole('dialog', { name: '申请整单售后' })
  expect(window.location.hash).toBe('#agent')
  await user.type(within(request).getByRole('textbox', { name: '申请原因' }), '收到商品后发现不合适')
  await user.click(within(request).getByRole('checkbox'))
  fireEvent.click(within(request).getByRole('button', { name: '确认提交售后申请' }))
  await within(request).findByText(/售后申请提交成功/)
  expect(data.posts).toHaveLength(1)
  await user.click(within(request).getByRole('button', { name: '完成' }))
  expect(within(order).getByText('售后处理中')).toBeVisible()
  expect(within(order).queryByRole('button', { name: '申请整单售后' })).not.toBeInTheDocument()
  await user.click(within(order).getByRole('button', { name: '刷新订单详情' }))
  await within(order).findByRole('button', { name: '查看售后详情' })
  expect(within(order).queryByRole('button', { name: '申请整单售后' })).not.toBeInTheDocument()
  await user.click(within(order).getByRole('button', { name: '查看售后详情' }))
  const details = await screen.findByRole('dialog', { name: '售后详情' })
  await within(details).findByText(data.posts[0].reason)
  await user.click(within(details).getByRole('button', { name: '关闭售后详情' }))
  expect(order).toBeVisible()
  expect(window.location.hash).toBe('#agent')
  expect(data.posts).toHaveLength(1)
  expect(data.reads).not.toContain('/commerce/aftersales')
})

it('recovers the same uncertain application after returning to order details instead of submitting a duplicate', async () => {
  const data = fixtures('unknown'), { user, order } = await openOrder()
  await user.click(within(order).getByRole('button', { name: '申请整单售后' }))
  let request = await screen.findByRole('dialog', { name: '申请整单售后' })
  await user.type(within(request).getByRole('textbox', { name: '申请原因' }), '尺寸不合适需要退货')
  await user.click(within(request).getByRole('checkbox'))
  await user.click(within(request).getByRole('button', { name: '确认提交售后申请' }))
  await within(request).findByRole('alert')
  await user.click(within(request).getByRole('button', { name: '关闭申请整单售后' }))
  await user.click(within(order).getByRole('button', { name: '核对售后申请' }))
  request = await screen.findByRole('dialog', { name: '申请整单售后' })
  expect(within(request).getByRole('button', { name: '确认提交售后申请' })).toBeDisabled()
  await user.click(within(request).getByRole('button', { name: '查询并恢复原售后请求' }))
  await within(request).findByText(/售后申请提交成功/)
  await user.click(within(request).getByRole('button', { name: '完成' }))
  expect(within(order).getByRole('button', { name: '查看售后详情' })).toBeVisible()
  expect(data.posts).toHaveLength(1)
})

it('opens an existing case over the order without exposing another application action', async () => {
  const data = fixtures('existing'), { user, order } = await openOrder()
  expect(within(order).getByText('售后处理中')).toBeVisible()
  expect(within(order).queryByRole('button', { name: '申请整单售后' })).not.toBeInTheDocument()
  await user.click(within(order).getByRole('button', { name: '查看售后详情' }))
  const details = await screen.findByRole('dialog', { name: '售后详情' })
  await within(details).findByText(fixture.case.reason)
  await user.click(within(details).getByRole('button', { name: '关闭售后详情' }))
  expect(order).toBeVisible()
  expect(data.posts).toEqual([])
  expect(window.location.hash).toBe('#agent')
})
