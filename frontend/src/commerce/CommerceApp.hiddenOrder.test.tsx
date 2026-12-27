import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import { orderFixture, cartFixture } from './purchasingFixtures'
import type { ReactNode } from 'react'

vi.mock('../App', () => ({ App: ({ onOpenPurchaseOrder, workbench }: { onOpenPurchaseOrder?: (id: string) => void; workbench?: { businessView?: { content: ReactNode; active: boolean } } }) => <><div hidden={!workbench?.businessView?.active}>{workbench?.businessView?.content}</div><button type="button" disabled={!onOpenPurchaseOrder} onClick={() => onOpenPurchaseOrder?.(orderFixture.order_id)}>查看指定订单</button></> }))

it('opens a hidden order discovered by the first explicit read in a dialog instead of leaving an empty target', async () => {
  const id = orderFixture.items[0].product_id, writes: string[] = []
  const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } })
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input), window.location.origin).pathname
    if (init?.method === 'POST') writes.push(path)
    if (path === '/auth/session') return json({ authenticated: true, login_available: true, tenant_id: id, customer_id: id, subject: 'hidden-link-customer', csrf_token: 'c'.repeat(43), expires_at: new Date(Date.now() + 3600000).toISOString() })
    if (path === '/commerce/access') return json({ role: null })
    if (path === '/commerce/cart') return json(cartFixture)
    if (path === '/commerce/orders') return json({ items: [], has_more: false, next_cursor: null })
    if (path === `/commerce/orders/${orderFixture.order_id}`) return json({ ...orderFixture, status: 'delivered', hidden_from_customer: true })
    if (path === '/commerce/cart-proposals/expired-summary') return json({ expired_count: 0, cutoff: new Date().toISOString() })
    return json({ items: [], has_more: false, next_cursor: null })
  }))
  window.history.replaceState(null, '', '/demo/app#agent')
  try {
    const { CommerceApp } = await import('./CommerceApp'), user = userEvent.setup()
    render(<CommerceApp />)
    const open = await screen.findByRole('button', { name: '查看指定订单' })
    await waitFor(() => expect(open).toBeEnabled())
    await user.click(open)
    const dialog = await screen.findByRole('dialog', { name: '订单详情' })
    await waitFor(() => expect(dialog).toHaveTextContent(orderFixture.order_no))
    expect(screen.queryByRole('region', { name: '本次订单' })).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: '关闭订单详情' }))
    expect(screen.queryByRole('dialog', { name: '订单详情' })).not.toBeInTheDocument()
    expect(writes).toEqual([])
  } finally { vi.unstubAllGlobals(); window.history.replaceState(null, '', '/app') }
})

it('keeps a focused historical order readable without deletion or mutation controls', async () => {
  const id = orderFixture.items[0].product_id
  const hidden = false
  const writes: string[] = []
  const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } })
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input), window.location.origin).pathname
    if (init?.method && init.method !== 'GET') writes.push(path)
    if (path === '/auth/session') return json({ authenticated: true, login_available: true, tenant_id: id, customer_id: id, subject: 'focused-hide-customer', csrf_token: 'c'.repeat(43), expires_at: new Date(Date.now() + 3600000).toISOString() })
    if (path === '/commerce/access') return json({ role: null })
    if (path === '/commerce/cart') return json(cartFixture)
    if (path === '/commerce/orders') return json({ items: hidden ? [] : [{ ...orderFixture, status: 'delivered', hidden_from_customer: false }], has_more: false, next_cursor: null })
    if (path === `/commerce/orders/${orderFixture.order_id}`) return json({ ...orderFixture, status: 'delivered', hidden_from_customer: hidden })
    if (path === '/commerce/cart-proposals/expired-summary') return json({ expired_count: 0, cutoff: new Date().toISOString() })
    return json({ items: [], has_more: false, next_cursor: null })
  }))
  window.history.replaceState(null, '', '/demo/app#agent')
  try {
    const { CommerceApp } = await import('./CommerceApp'), user = userEvent.setup()
    render(<CommerceApp />)
    const open = await screen.findByRole('button', { name: '查看指定订单' })
    await waitFor(() => expect(open).toBeEnabled())
    await user.click(open)
    const focused = await screen.findByRole('region', { name: '本次订单' })
    expect(within(focused).queryByRole('button', { name: /删除订单|取消订单/ })).not.toBeInTheDocument()
    await user.click(within(focused).getByRole('button', { name: '刷新此订单' }))
    expect(await within(focused).findByText(orderFixture.order_no)).toBeVisible()
    expect(writes).toEqual([])
  } finally { vi.unstubAllGlobals(); window.history.replaceState(null, '', '/app') }
})
