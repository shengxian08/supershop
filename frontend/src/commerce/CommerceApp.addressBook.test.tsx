import { StrictMode } from 'react'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import { cartFixture, shippingFixture } from './purchasingFixtures'

it('selects a saved address into checkout, resets confirmation, and retains the draft across navigation', async () => {
  const id = cartFixture.items[0].product_id
  const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } })
  const writes: string[] = []
  const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input), window.location.origin).pathname
    if (init?.method !== 'GET') writes.push(path)
    if (path === '/auth/session') return json({ authenticated: true, login_available: true, tenant_id: id, customer_id: id, subject: 'address-customer', csrf_token: 'c'.repeat(43), expires_at: new Date(Date.now() + 3600000).toISOString() })
    if (path === '/commerce/access') return json({ role: null })
    if (path === '/commerce/cart') return json(cartFixture)
    if (path === '/commerce/addresses') return json({ version: 1, default_address_id: id, items: [{ address_id: id, label: '家', shipping: shippingFixture, updated_at: new Date().toISOString() }] })
    if (path === '/agent/sessions') return json({ sessions: [], has_more: false, next_cursor: null })
    if (path.startsWith('/health/')) return json({ status: 'ok' })
    return json({ items: [], has_more: false, next_cursor: null })
  })
  vi.stubGlobal('fetch', fetcher)
  window.history.replaceState(null, '', '/app#purchases')
  try {
    const { CommerceApp } = await import('./CommerceApp')
    render(<StrictMode><CommerceApp /></StrictMode>)
    const beginCheckout = await screen.findByRole('button', { name: '去结算' })
    await waitFor(() => expect(beginCheckout).toBeEnabled())
    fireEvent.click(beginCheckout)
    const checkout = await screen.findByRole('region', { name: '收货与结算' })
    fireEvent.change(within(checkout).getByLabelText('收货人'), { target: { value: '尚未保存的草稿' } })
    fireEvent.click(within(checkout).getByRole('button', { name: '常用收货地址' }))
    const select = await within(checkout).findByRole('button', { name: '使用此地址' })
    expect(within(checkout).getByLabelText('收货人')).toHaveValue('尚未保存的草稿')
    const dialog = screen.getByRole('dialog', { name: '确认订单' })
    const confirmation = within(dialog).getByRole('checkbox', { name: /我已核对/ })
    await waitFor(() => expect(confirmation).toBeEnabled())
    fireEvent.click(confirmation)
    expect(confirmation).toBeChecked()
    fireEvent.click(select)
    expect(confirmation).not.toBeChecked()
    expect(within(checkout).getByLabelText('收货人')).toHaveValue(shippingFixture.recipient)
    fireEvent.click(within(dialog).getByRole('button', { name: '返回订单' }))
    fireEvent.click(screen.getByRole('button', { name: '商品浏览' }))
    fireEvent.click(screen.getByRole('button', { name: '购物车与订单' }))
    const reopen = await screen.findByRole('button', { name: '去结算' })
    await waitFor(() => expect(reopen).toBeEnabled())
    fireEvent.click(reopen)
    expect(within(checkout).getByLabelText('联系电话')).toHaveValue(shippingFixture.phone)
    expect(writes).toEqual([])
  } finally { window.history.replaceState(null, '', '/app'); vi.unstubAllGlobals() }
})
