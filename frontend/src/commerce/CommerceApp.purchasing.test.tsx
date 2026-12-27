import { StrictMode } from 'react'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import { cartFixture } from './purchasingFixtures'

it.each(['catalog_manager', 'catalog_editor'])('preserves production %s checkout while the customer workspace permissions are verified', async role => {
  const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } })
  const fetcher = vi.fn(async (input: RequestInfo | URL) => {
    const path = new URL(String(input), window.location.origin).pathname
    if (path === '/auth/session') return json({ authenticated: true, login_available: true,
      tenant_id: cartFixture.items[0].product_id, customer_id: cartFixture.items[0].product_id, subject: `production-${role}`,
      csrf_token: 'c'.repeat(43), expires_at: new Date(Date.now() + 3600000).toISOString() })
    if (path === '/commerce/cart') return json(cartFixture)
    if (path === '/commerce/access') return json({ role })
    if (path === '/agent/sessions') return json({ sessions: [], has_more: false, next_cursor: null })
    if (path.startsWith('/health/')) return json({ status: 'ok' })
    return json({ items: [], has_more: false, next_cursor: null })
  })
  vi.stubGlobal('fetch', fetcher)
  window.history.replaceState(null, '', '/app#purchases')
  try {
    const { CommerceApp } = await import('./CommerceApp')
    render(<CommerceApp />)
    const checkout = await screen.findByRole('button', { name: '去结算' })
    await waitFor(() => expect(checkout).toBeEnabled())
    fireEvent.click(checkout)
    const dialog = await screen.findByRole('dialog', { name: '确认订单' })
    expect(within(dialog).getByLabelText('收货人')).toBeVisible()
    expect(within(dialog).getByRole('button', { name: '确认提交订单' })).toBeDisabled()
    expect(fetcher.mock.calls.some(([input]) => new URL(String(input), window.location.origin).pathname === '/demo/meta')).toBe(false)
  } finally {
    window.history.replaceState(null, '', '/app')
    vi.unstubAllGlobals()
  }
})

it('loads the initial purchases route after StrictMode replays the identity lifetime', async () => {
  const cartSignals: AbortSignal[] = []
  const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } })
  const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input), window.location.origin).pathname
    if (path === '/auth/session') return json({ authenticated: true, login_available: true,
      tenant_id: cartFixture.items[0].product_id, customer_id: cartFixture.items[0].product_id, subject: 'strictmode-customer',
      csrf_token: 'c'.repeat(43), expires_at: new Date(Date.now() + 3600000).toISOString() })
    if (path === '/commerce/cart') {
      cartSignals.push(init!.signal as AbortSignal)
      // Let the first request settle after StrictMode cleanup and setup.
      // The real request layer must reject its aborted identity lifetime.
      await new Promise(resolve => setTimeout(resolve, 30))
      return json(cartFixture)
    }
    if (path === '/commerce/access') return json({ role: null })
    if (path === '/agent/sessions') return json({ sessions: [], has_more: false, next_cursor: null })
    if (path.startsWith('/health/')) return json({ status: 'ok' })
    return json({ items: [], has_more: false, next_cursor: null })
  })
  vi.stubGlobal('fetch', fetcher)
  window.history.replaceState(null, '', '/app#purchases')
  try {
    // Imports the real CommerceApp, createCommerceApi and Workspace lifetime.
    const { CommerceApp } = await import('./CommerceApp')
    render(<StrictMode><CommerceApp /></StrictMode>)
    await waitFor(() => expect(cartSignals).toHaveLength(2))
    expect(cartSignals[0].aborted).toBe(true)
    expect(cartSignals[1].aborted).toBe(false)
    const cart = await screen.findByRole('region', { name: '购物车' })
    expect(await within(cart).findByText('耳机')).toBeVisible()
    await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument())
  } finally {
    window.history.replaceState(null, '', '/app')
    vi.unstubAllGlobals()
  }
})
