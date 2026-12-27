import { StrictMode } from 'react'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import { detailFixture, fulfillmentFixture, merchantSummary } from './fulfillmentFixtures'

it('role revocation aborts dispatch and removes private details; logout removes the restored workspace', async () => {
  let role = 'catalog_manager', dispatchSignal: AbortSignal | undefined, finish!: (value: Response) => void
  const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } })
  const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input), window.location.origin).pathname
    if (path === '/auth/session') return json({ authenticated: true, login_available: true, tenant_id: merchantSummary.order_id, customer_id: merchantSummary.order_id, subject: 'fulfillment-role-test', csrf_token: 'c'.repeat(43), expires_at: new Date(Date.now() + 3600000).toISOString() })
    if (path === '/auth/logout') return new Response(null, { status: 204 })
    if (path === '/commerce/access') return json({ role })
    if (path === '/commerce/merchant/orders') return json({ items: [merchantSummary], has_more: false, next_cursor: null })
    if (path === `/commerce/merchant/orders/${merchantSummary.order_id}`) return json(detailFixture)
    if (path.endsWith('/dispatch')) { dispatchSignal = init?.signal as AbortSignal; return new Promise<Response>(resolve => { finish = resolve }) }
    if (path === '/agent/sessions') return json({ sessions: [], has_more: false, next_cursor: null })
    if (path.startsWith('/health/')) return json({ status: 'ok' })
    return json({ items: [], has_more: false, next_cursor: null })
  })
  vi.stubGlobal('fetch', fetcher); window.history.replaceState(null, '', '/app#fulfillment')
  try {
    const { CommerceApp } = await import('./CommerceApp'), user = userEvent.setup()
    render(<StrictMode><CommerceApp /></StrictMode>)
    await user.click(await screen.findByRole('button', { name: /查看履约详情/ }, { timeout: 5000 }))
    await user.type(await screen.findByLabelText('承运商'), '测试快递'); await user.type(screen.getByLabelText('运单号'), 'TEST-001')
    await user.click(screen.getByRole('button', { name: '确认登记整单发货' }))
    await waitFor(() => expect(dispatchSignal).toBeDefined())
    role = 'catalog_editor'; fireEvent(window, new Event('focus'))
    await screen.findByText('当前账号没有订单履约权限。')
    await waitFor(() => expect(dispatchSignal?.aborted).toBe(true))
    expect(screen.queryByText(/13800000000/)).not.toBeInTheDocument()
    await act(async () => finish(json(fulfillmentFixture)))
    expect(screen.queryByText('发货登记已确认。物流信息来源为商家录入。')).not.toBeInTheDocument()
    role = 'catalog_manager'; fireEvent(window, new Event('focus'))
    await user.click(await screen.findByRole('button', { name: /查看履约详情/ }, { timeout: 5000 })); await screen.findByText(/13800000000/)
    await user.click(screen.getByRole('button', { name: '退出本站' }))
    await screen.findByRole('button', { name: '安全登录' })
    expect(screen.queryByText(/13800000000/)).not.toBeInTheDocument()
  } finally { window.history.replaceState(null, '', '/app'); vi.unstubAllGlobals() }
}, 15000)
