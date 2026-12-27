import { StrictMode } from 'react'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import { managedPaymentFixture as payment, paymentRecheckFixture as operation, resolvedRecheckFixture as resolved } from './paymentReviewFixtures'
import type { RecheckInput } from './paymentReviewApi'

it.each([503, 403] as const)('workspace handles access failure %s with identity-safe recheck recovery', async accessStatus => {
  let accessFailure = false, offList = false, writes = 0, recoveryReads = 0, body: RecheckInput | null = null
  const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } })
  const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input), window.location.origin).pathname
    if (path === '/auth/session') return json({ authenticated: true, login_available: true, tenant_id: payment.order_id, customer_id: payment.order_id, subject: 'payment-review-workspace', csrf_token: 'c'.repeat(43), expires_at: new Date(Date.now() + 3600000).toISOString() })
    if (path === '/auth/logout') return new Response(null, { status: 204 })
    if (path === '/commerce/access') return accessFailure ? new Response(accessStatus === 403 ? JSON.stringify({ error: { code: 'FORBIDDEN' } }) : null, { status: accessStatus }) : json({ role: 'catalog_manager' })
    if (path === '/commerce/merchant/payments') return json({ items: offList ? [] : [payment], has_more: false, next_cursor: null })
    if (path === `/commerce/merchant/payments/${payment.payment_id}`) return json({ payment, rechecks: [] })
    if (path.endsWith('/rechecks')) {
      writes++; body = JSON.parse(init!.body as string) as RecheckInput
      return json({ ...operation, ...body, unexpected_private_field: 'must not display' })
    }
    if (path.includes('/rechecks/')) { recoveryReads++; expect(path).toBe(`/commerce/merchant/payments/${payment.payment_id}/rechecks/${body!.client_request_id}`); return json({ ...resolved, ...body }) }
    if (path === '/agent/sessions') return json({ sessions: [], has_more: false, next_cursor: null })
    if (path.startsWith('/health/')) return json({ status: 'ok' })
    return json({ items: [], has_more: false, next_cursor: null })
  })
  vi.stubGlobal('fetch', fetcher); window.history.replaceState(null, '', '/app#payment-reviews')
  try {
    vi.resetModules(); const { CommerceApp } = await import('./CommerceApp'), user = userEvent.setup(); render(<StrictMode><CommerceApp /></StrictMode>)
    await user.click(await screen.findByRole('button', { name: `查看核查详情 · ${payment.order_no}` }, { timeout: 5000 }))
    await user.type(await screen.findByLabelText('核查原因'), operation.reason); await user.click(screen.getByRole('button', { name: '提交支付核查' }))
    await screen.findByRole('button', { name: '查询并恢复原核查请求' }); expect(writes).toBe(1)
    await user.click(screen.getByRole('button', { name: '商品浏览' })); expect(screen.queryByRole('button', { name: '查询并恢复原核查请求' })).not.toBeInTheDocument()
    offList = true; await user.click(screen.getByRole('button', { name: '支付核查' })); await screen.findByRole('button', { name: '查询并恢复原核查请求' })
    accessFailure = true; fireEvent(window, new Event('focus')); await screen.findByText('无法确认商家权限，请重试。')
    expect(screen.queryByText(operation.reason)).not.toBeInTheDocument()
    accessFailure = false; await user.click(screen.getByRole('button', { name: '重新检查权限' }))
    await screen.findByRole('heading', { name: '支付核查', level: 1 })
    if (accessStatus === 503) {
      await user.click(await screen.findByRole('button', { name: '查询并恢复原核查请求' })); await screen.findByRole('region', { name: '本次核查请求' })
      expect(recoveryReads).toBe(1); expect(writes).toBe(1)
    } else {
      await waitFor(() => expect(screen.queryByRole('button', { name: '查询并恢复原核查请求' })).not.toBeInTheDocument()); expect(recoveryReads).toBe(0)
    }
    expect(JSON.stringify(localStorage)).not.toContain(operation.reason)
    await user.click(screen.getByRole('button', { name: '退出本站' })); await screen.findByRole('button', { name: '安全登录' })
    expect(screen.queryByRole('region', { name: '本次核查请求' })).not.toBeInTheDocument()
  } finally { vi.unstubAllGlobals(); window.history.replaceState(null, '', '/app') }
}, 15000)
