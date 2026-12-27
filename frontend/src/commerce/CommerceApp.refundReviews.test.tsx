import { StrictMode } from 'react'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import { managedRefundFixture as refund, refundRecheckFixture as operation, resolvedRecheckFixture as resolved } from './refundReviewFixtures'
import type { RecheckInput } from './refundReviewApi'

it.each([503, 403, 502, 401] as const)('workspace handles access failure %s with identity-safe recheck recovery', async accessStatus => {
  let accessFailure = false, offList = false, writes = 0, recoveryReads = 0, body: RecheckInput | null = null
  const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } })
  const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input), window.location.origin).pathname
    if (path === '/auth/session') return json({ authenticated: true, login_available: true, tenant_id: refund.order_id, customer_id: refund.order_id, subject: 'refund-review-workspace', csrf_token: 'c'.repeat(43), expires_at: new Date(Date.now() + 3600000).toISOString() })
    if (path === '/auth/logout') return new Response(null, { status: 204 })
    if (path === '/commerce/access') return accessFailure ? new Response(accessStatus === 403 ? JSON.stringify({ error: { code: 'FORBIDDEN' } }) : null, { status: accessStatus === 502 ? 403 : accessStatus }) : json({ role: 'catalog_manager' })
    if (path === '/commerce/merchant/refunds') return json({ items: offList ? [] : [refund], has_more: false, next_cursor: null })
    if (path === `/commerce/merchant/refunds/${refund.refund_id}`) return json({ refund, rechecks: [], rechecks_has_more: false, notifications: [], notifications_has_more: false })
    if (path.endsWith('/rechecks')) {
      writes++; body = JSON.parse(init!.body as string) as RecheckInput
      return accessStatus === 401 ? new Response('<html>proxy401</html>', { status: 401 }) : json({ ...operation, ...body, unexpected_private_field: 'must not display' })
    }
    if (path.includes('/rechecks/')) { recoveryReads++; expect(path).toBe(`/commerce/merchant/refunds/${refund.refund_id}/rechecks/requests/${body!.client_request_id}`); return json({ ...resolved, ...body }) }
    if (path === '/agent/sessions') return json({ sessions: [], has_more: false, next_cursor: null })
    if (path.startsWith('/health/')) return json({ status: 'ok' })
    return json({ items: [], has_more: false, next_cursor: null })
  })
  vi.stubGlobal('fetch', fetcher); window.history.replaceState(null, '', '/app#refund-reviews')
  try {
    vi.resetModules(); const { CommerceApp } = await import('./CommerceApp'), user = userEvent.setup(); render(<StrictMode><CommerceApp /></StrictMode>)
    await screen.findByRole('button', { name: '售后审核' }, { timeout: 5000 })
    expect(screen.getByRole('complementary', { name: '工作台导航' })).toBeVisible()
    expect(screen.queryByRole('textbox', { name: '消息' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '售后审核' })).toHaveAttribute('aria-current', 'page')
    await user.click(await screen.findByRole('button', { name: `查看核查详情 · ${refund.order_no}` }, { timeout: 5000 }))
    await user.type(await screen.findByLabelText('核查原因'), operation.reason); await user.click(screen.getByRole('button', { name: '提交退款核查' }))
    await screen.findByRole('button', { name: '查询并恢复原核查请求' }); expect(writes).toBe(1)
    await user.click(screen.getByRole('button', { name: '售后申请' })); await user.click(screen.getByRole('button', { name: '退款核查' })); await screen.findByRole('button', { name: '查询并恢复原核查请求' })
    await user.click(screen.getByRole('button', { name: '商品浏览' })); expect(screen.queryByRole('button', { name: '查询并恢复原核查请求' })).not.toBeInTheDocument()
    offList = true; await user.click(screen.getByRole('button', { name: '售后审核' })); await user.click(screen.getByRole('button', { name: '退款核查' })); await screen.findByRole('button', { name: '查询并恢复原核查请求' })
    accessFailure = true; fireEvent(window, new Event('focus')); await screen.findByText('无法确认商家权限，请重试。')
    expect(screen.getByText('正在确认身份')).toBeInTheDocument()
    expect(screen.getByText('暂时无法确认售后审核权限，请重新检查权限。')).toBeInTheDocument()
    expect(screen.queryByText('顾客')).not.toBeInTheDocument()
    expect(screen.queryByText('当前账号没有售后审核权限。')).not.toBeInTheDocument()
    expect(screen.queryByText(operation.reason)).not.toBeInTheDocument()
    accessFailure = false; await user.click(screen.getByRole('button', { name: '重新检查权限' }))
    await screen.findByRole('heading', { name: '退款核查', level: 1 })
    if (accessStatus !== 403) {
      await user.click(await screen.findByRole('button', { name: '查询并恢复原核查请求' })); await screen.findByRole('region', { name: '本次核查请求' })
      expect(recoveryReads).toBe(1); expect(writes).toBe(1)
    } else {
      await waitFor(() => expect(screen.queryByRole('button', { name: '查询并恢复原核查请求' })).not.toBeInTheDocument()); expect(recoveryReads).toBe(0)
    }
    expect(JSON.stringify(localStorage)).not.toContain(operation.reason)
    await user.click(screen.getByLabelText('打开账户菜单'))
    await user.click(screen.getByRole('button', { name: '退出本站' })); await screen.findByRole('button', { name: '安全登录' })
    expect(screen.queryByRole('region', { name: '本次核查请求' })).not.toBeInTheDocument()
  } finally { vi.unstubAllGlobals(); window.history.replaceState(null, '', '/app') }
}, 15000)
