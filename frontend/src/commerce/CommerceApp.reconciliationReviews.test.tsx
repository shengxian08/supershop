import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import type { BillReviewInput } from './reconciliationReviewApi'

it('opens bill investigations directly under the existing payment navigation', async () => {
  const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } })
  const fetcher = vi.fn(async (input: RequestInfo | URL) => {
    const path = new URL(String(input), window.location.origin).pathname
    if (path === '/auth/session') return json({ authenticated: true, login_available: true, tenant_id: '20000000-0000-4000-8000-000000000001', customer_id: '20000000-0000-4000-8000-000000000001', subject: 'merchant', csrf_token: 'c'.repeat(43), expires_at: new Date(Date.now() + 3600000).toISOString() })
    if (path === '/commerce/access') return json({ role: 'catalog_manager' })
    if (path === '/agent/sessions') return json({ sessions: [], has_more: false, next_cursor: null })
    if (path.endsWith('/reconciliations/config')) return json({ enabled: false, min_bill_date: '2026-06-13', max_bill_date: '2026-09-12', timezone: 'Asia/Shanghai' })
    return json({ items: [], has_more: false, next_cursor: null })
  })
  vi.stubGlobal('fetch', fetcher); window.history.replaceState(null, '', '/app#reconciliation-reviews')
  try {
    vi.resetModules()
    const { CommerceApp } = await import('./CommerceApp'), user = userEvent.setup()
    render(<CommerceApp />)
    await screen.findByRole('heading', { name: '差异处理', level: 1 })
    const top = screen.getByRole('navigation', { name: '商城导航' })
    expect(within(top).getAllByRole('button').map(button => button.getAttribute('aria-label') || button.textContent)).toEqual(['商家工作台', 'Agent', '商品浏览', '发货与履约', '支付核查', '营销', '售后审核'])
    expect(screen.getByRole('complementary', { name: '工作台导航' })).toBeVisible()
    expect(screen.queryByRole('textbox', { name: '消息' })).not.toBeInTheDocument()
    expect(within(top).getByRole('button', { name: '支付核查' })).toHaveAttribute('aria-current', 'page')
    const secondary = screen.getByRole('navigation', { name: '支付运营类型' })
    expect(within(secondary).getAllByRole('button')).toHaveLength(3)
    await user.click(within(secondary).getByRole('button', { name: '交易账单' }))
    await screen.findByRole('heading', { name: '交易账单', level: 1 })
    await user.click(within(secondary).getByRole('button', { name: '差异处理' }))
    await screen.findByRole('heading', { name: '差异处理', level: 1 })
    expect(window.location.hash).toBe('#reconciliation-reviews')
  } finally { vi.unstubAllGlobals(); window.history.replaceState(null, '', '/app') }
})

it.each(['proxy', 'revoked'] as const)('handles workspace permission changes with %s evidence', async failure => {
  const id = '20000000-0000-4000-8000-000000000001', stamp = '2026-09-12T12:00:00Z'
  const entry = { ordinal: 1, kind: 'payment', issue: 'missing_local', trade_no: 'synthetic-trade', refund_no: null, order_no: null, payment_id: null, refund_id: null, order_id: null, channel_amount_minor: 200, local_amount_minor: null, channel_state: 'SUCCESS', local_state: null, occurred_at: stamp, local_occurred_at: null, fee_minor: 1 }
  const original = { reconciliation_id: id, bill_date: '2026-09-12', entry, review: { case_id: null, state: 'unreviewed', version: 0, created_at: null, updated_at: null } }
  let accessFailure = false, writes = 0, recoveries = 0, body: BillReviewInput | null = null
  const base = '/commerce/merchant/reconciliation-reviews'
  const json = (v: unknown) => new Response(JSON.stringify(v), { headers: { 'Content-Type': 'application/json' } })
  const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input), window.location.origin).pathname
    if (path === '/auth/session') return json({ authenticated: true, login_available: true, tenant_id: id, customer_id: id, subject: 'merchant', csrf_token: 'c'.repeat(43), expires_at: new Date(Date.now() + 3600000).toISOString() })
    if (path === '/commerce/access') return accessFailure ? new Response(failure === 'revoked' ? JSON.stringify({ error: { code: 'FORBIDDEN' } }) : '<html>proxy</html>', { status: 403 }) : json({ role: 'catalog_manager' })
    if (path === '/agent/sessions') return json({ sessions: [], has_more: false, next_cursor: null })
    if (path === base + '/queue') return json({ items: [original], has_more: false, next_cursor: null })
    if (path === `${base}/${id}/entries/1`) {
      if (init?.method === 'POST') { writes++; body = JSON.parse(init.body as string); return new Response('<html>proxy</html>', { status: 502 }) }
      return json({ item: original, events: [], has_more: false, next_cursor: null })
    }
    if (path.startsWith(base + '/requests/')) {
      recoveries++
      expect(path).toBe(base + '/requests/' + body!.client_request_id)
      const event = { version: 1, client_request_id: body!.client_request_id, action: 'begin', before_state: 'unreviewed', after_state: 'in_progress', note: body!.note, actor_subject: 'merchant', created_at: stamp }
      return json({ event, current: { item: { ...original, review: { case_id: id, state: 'in_progress', version: 1, created_at: stamp, updated_at: stamp } }, events: [event], has_more: false, next_cursor: null }, replayed: true })
    }
    return json({ items: [], has_more: false, next_cursor: null })
  })
  vi.stubGlobal('fetch', fetcher); window.history.replaceState(null, '', '/app#reconciliation-reviews')
  try {
    vi.resetModules()
    const { CommerceApp } = await import('./CommerceApp'), user = userEvent.setup()
    render(<CommerceApp />)
    await user.click(await screen.findByRole('button', { name: /处理差异.*#1/ }))
    await user.type(await screen.findByLabelText('核对说明'), 'PRIVATE_ORIGINAL_NOTE')
    await user.click(screen.getByRole('button', { name: '开始核对' }))
    await screen.findByRole('alert')
    expect(writes).toBe(1)
    accessFailure = true; fireEvent(window, new Event('focus'))
    await screen.findByText('无法确认商家权限，请重试。')
    expect(screen.queryByLabelText('核对说明')).not.toBeInTheDocument()
    expect(screen.queryByText(/PRIVATE_ORIGINAL_NOTE/)).not.toBeInTheDocument()
    accessFailure = false
    await user.click(screen.getByRole('button', { name: '重新检查权限' }))
    await screen.findByRole('heading', { name: '差异处理', level: 1 })
    if (failure === 'proxy') {
      await user.click(screen.getByRole('button', { name: '查询并恢复原处理请求' }))
      await waitFor(() => expect(recoveries).toBe(1))
      await screen.findByText(/已确认原操作/)
    } else expect(screen.queryByRole('button', { name: '查询并恢复原处理请求' })).not.toBeInTheDocument()
    expect(writes).toBe(1)
    expect(JSON.stringify(localStorage)).not.toContain('PRIVATE_ORIGINAL_NOTE')
  } finally { vi.unstubAllGlobals(); window.history.replaceState(null, '', '/app') }
})
