import { StrictMode } from 'react'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import { dispatchProposalFixture as pending, appliedDispatchFixture as applied } from './dispatchProposalFixtures'
import { detailFixture } from './fulfillmentFixtures'

it('loads standalone dispatch photos from the verified manager queue and clears them with the panel on role loss without address reads', async () => {
  let role = 'catalog_manager', queueReads = 0, detailReads = 0
  const image = { asset_id: '50000000-0000-4000-8000-000000000003', alt: '独立方案商品照片' }
  const proposal = { ...pending, order: { ...pending.order, items: pending.order.items.map(line => ({ ...line, images: [] })) } }
  const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } })
  const fetcher = vi.fn(async (input: RequestInfo | URL) => {
    const path = new URL(String(input), window.location.origin).pathname
    if (path === '/auth/session') return json({ authenticated: true, login_available: true, tenant_id: pending.order.order_id, customer_id: pending.order.order_id, subject: 'dispatch-photos-test', csrf_token: 'c'.repeat(43), expires_at: new Date(Date.now() + 3600000).toISOString() })
    if (path === '/commerce/access') return json({ role })
    if (path === '/commerce/dispatch-proposals') return json({ items: [proposal] })
    if (path === '/commerce/merchant/orders') { queueReads++; return json({ items: [{ ...pending.order, items: pending.order.items.map(line => ({ ...line, images: [image] })) }], has_more: false, next_cursor: null }) }
    if (path === `/commerce/merchant/orders/${pending.order.order_id}`) { detailReads++; return json(detailFixture) }
    if (path === '/agent/sessions') return json({ sessions: [], has_more: false, next_cursor: null })
    if (path.startsWith('/health/')) return json({ status: 'ok' })
    return json({ items: [], has_more: false, next_cursor: null })
  })
  vi.stubGlobal('fetch', fetcher); window.history.replaceState(null, '', '/app#agent')
  try {
    vi.resetModules()
    const { CommerceApp } = await import('./CommerceApp'), user = userEvent.setup(); render(<CommerceApp />)
    await user.click(await screen.findByRole('button', { name: '待确认操作' }, { timeout: 5000 })); await user.click(screen.getByRole('button', { name: '订单发货' }))
    expect(await screen.findByRole('img', { name: image.alt })).toHaveAttribute('src', expect.stringContaining(image.asset_id))
    expect(queueReads).toBe(1); expect(detailReads).toBe(0)
    await user.click(screen.getByRole('button', { name: '确认发货方案' }))
    await screen.findByRole('dialog', { name: '确认订单发货' }); expect(detailReads).toBe(0)
    role = 'catalog_editor'; fireEvent(window, new Event('focus'))
    await waitFor(() => expect(screen.queryByRole('dialog', { name: '确认订单发货' })).not.toBeInTheDocument())
    expect(screen.queryByRole('img', { name: image.alt })).not.toBeInTheDocument()
    expect(fetcher.mock.calls.some(([input]) => /\/confirm$/.test(String(input)))).toBe(false)
  } finally { window.history.replaceState(null, '', '/app'); vi.unstubAllGlobals() }
}, 15000)

it('queue photo access denial clears a separately opened private address and the confirmation scope', async () => {
  let finish!: (response: Response) => void, queueSignal: AbortSignal | undefined
  const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } })
  const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input), window.location.origin).pathname
    if (path === '/auth/session') return json({ authenticated: true, login_available: true, tenant_id: pending.order.order_id, customer_id: pending.order.order_id, subject: 'dispatch-denied-photos-test', csrf_token: 'c'.repeat(43), expires_at: new Date(Date.now() + 3600000).toISOString() })
    if (path === '/commerce/access') return json({ role: 'catalog_manager' })
    if (path === '/commerce/dispatch-proposals') return json({ items: [pending] })
    if (path === '/commerce/merchant/orders') { queueSignal = init?.signal as AbortSignal; return new Promise<Response>(resolve => { finish = resolve }) }
    if (path === `/commerce/merchant/orders/${pending.order.order_id}`) return json(detailFixture)
    if (path === '/agent/sessions') return json({ sessions: [], has_more: false, next_cursor: null })
    if (path.startsWith('/health/')) return json({ status: 'ok' })
    return json({ items: [], has_more: false, next_cursor: null })
  })
  vi.stubGlobal('fetch', fetcher); window.history.replaceState(null, '', '/app#agent')
  try {
    vi.resetModules()
    const { CommerceApp } = await import('./CommerceApp'), user = userEvent.setup(); render(<CommerceApp />)
    await user.click(await screen.findByRole('button', { name: '待确认操作' }, { timeout: 5000 })); await user.click(screen.getByRole('button', { name: '订单发货' }))
    await user.click(await screen.findByRole('button', { name: '查看收货地址' })); await screen.findByText(/13800000000/)
    await user.click(screen.getByRole('button', { name: '确认发货方案' })); await screen.findByRole('dialog', { name: '确认订单发货' })
    await act(async () => finish(new Response(JSON.stringify({ error: { code: 'PURCHASE_FORBIDDEN' } }), { status: 403, headers: { 'Content-Type': 'application/json' } })))
    await waitFor(() => expect(screen.queryByRole('dialog', { name: '确认订单发货' })).not.toBeInTheDocument())
    expect(screen.queryByText(/13800000000/)).not.toBeInTheDocument()
    expect(screen.queryByRole('region', { name: 'Agent 订单发货提案' })).not.toBeInTheDocument()
    expect(queueSignal?.aborted).toBe(true)
    expect(fetcher.mock.calls.some(([input]) => /\/confirm$/.test(String(input)))).toBe(false)
  } finally { window.history.replaceState(null, '', '/app'); vi.unstubAllGlobals() }
}, 15000)

it.each([503, 'network'] as const)('workspace preserves off-list recovery through transient access failure %s, navigation and focus downgrade', async transientFailure => {
  let role = 'catalog_manager', detailReads = 0, writes = 0, proposal = pending as typeof pending | typeof applied
  let accessFailure: 503 | 'network' | null = null, offList = false, recoveryReads = 0
  let finish!: (response: Response) => void, writeSignal: AbortSignal | undefined
  const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } })
  const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input), window.location.origin).pathname
    if (path === '/auth/session') return json({ authenticated: true, login_available: true, tenant_id: pending.order.order_id, customer_id: pending.order.order_id, subject: 'dispatch-role-test', csrf_token: 'c'.repeat(43), expires_at: new Date(Date.now() + 3600000).toISOString() })
    if (path === '/auth/logout') return new Response(null, { status: 204 })
    if (path === '/commerce/access') {
      if (accessFailure === 'network') throw new TypeError('Synthetic network failure')
      if (accessFailure === 503) return new Response(null, { status: 503 })
      return json({ role })
    }
    if (path === '/commerce/dispatch-proposals') return json({ items: offList ? [] : [proposal] })
    if (path === `/commerce/dispatch-proposals/${pending.proposal_id}`) { recoveryReads++; return json(proposal) }
    if (path.endsWith('/confirm')) { writes++; writeSignal = init?.signal as AbortSignal; return new Promise<Response>(resolve => { finish = resolve }) }
    if (path === `/commerce/merchant/orders/${pending.order.order_id}`) { detailReads++; return json(detailFixture) }
    if (path === '/agent/sessions') return json({ sessions: [], has_more: false, next_cursor: null })
    if (path.startsWith('/health/')) return json({ status: 'ok' })
    return json({ items: [], has_more: false, next_cursor: null })
  })
  vi.stubGlobal('fetch', fetcher); window.history.replaceState(null, '', '/app#agent')
  try {
    vi.resetModules()
    const { CommerceApp } = await import('./CommerceApp'), user = userEvent.setup(); render(<StrictMode><CommerceApp /></StrictMode>)
    await user.click(await screen.findByRole('button', { name: '待确认操作' }, { timeout: 5000 })); await user.click(screen.getByRole('button', { name: '订单发货' }))
    await user.click(await screen.findByRole('button', { name: '查看收货地址' })); await screen.findByText(/13800000000/)
    await user.click(screen.getByRole('button', { name: '商品浏览' })); expect(screen.queryByText(/13800000000/)).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Agent' })); await screen.findByRole('button', { name: '确认发货方案' }); expect(detailReads).toBe(1)
    await user.click(screen.getByRole('button', { name: '确认发货方案' })); await user.click(screen.getByRole('button', { name: '已核对，确认登记整单发货' })); await waitFor(() => expect(writes).toBe(1))
    await user.click(screen.getByRole('button', { name: '待确认操作' })); expect(writeSignal?.aborted).toBe(true)
    await act(async () => finish(json(applied)))
    await user.click(screen.getByRole('button', { name: '待确认操作' })); await screen.findByRole('button', { name: '查询并恢复原操作' })
    // The pending proposal falls outside the recent list while access temporarily
    // fails. Only the workspace's original metadata can still query its ID.
    offList = true; accessFailure = transientFailure; fireEvent(window, new Event('focus'))
    await screen.findByText('无法确认商家权限，请重试。')
    expect(screen.queryByRole('region', { name: 'Agent 订单发货提案' })).not.toBeInTheDocument()
    expect(screen.queryByText(/13800000000/)).not.toBeInTheDocument()
    accessFailure = null; await user.click(screen.getByRole('button', { name: '重新检查权限' }))
    await screen.findByRole('button', { name: '查询并恢复原操作' })
    proposal = applied; await user.click(screen.getByRole('button', { name: '查询并恢复原操作' })); await screen.findByText('本次执行结果'); expect(writes).toBe(1); expect(recoveryReads).toBe(1)
    const confirmRequest = fetcher.mock.calls.find(([input]) => String(input).endsWith('/confirm'))![1]!
    expect(confirmRequest.body).toBe(JSON.stringify({ digest: pending.digest }))
    offList = false
    await user.click(screen.getByRole('button', { name: '查看收货地址' })); await screen.findByText(/13800000000/)
    role = 'catalog_editor'; fireEvent(window, new Event('focus'))
    expect(screen.queryByText(/13800000000/)).not.toBeInTheDocument()
    await waitFor(() => expect(screen.queryByRole('button', { name: '订单发货' })).not.toBeInTheDocument())
    role = 'catalog_manager'; fireEvent(window, new Event('focus')); await screen.findByRole('button', { name: '查看收货地址' })
    await user.click(screen.getByRole('button', { name: '查看收货地址' })); await screen.findByText(/13800000000/)
    await user.click(screen.getByRole('button', { name: '退出本站' })); await screen.findByRole('button', { name: '安全登录' }); expect(screen.queryByText(/13800000000/)).not.toBeInTheDocument()
  } finally { window.history.replaceState(null, '', '/app'); vi.unstubAllGlobals() }
}, 15000)
