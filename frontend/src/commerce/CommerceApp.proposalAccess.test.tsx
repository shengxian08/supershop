import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'

// The read-only overview has its own integration tests; these tests count
// reads and writes made by the approval panel and its recovery flow.
vi.mock('./AgentWorkspaceChrome', async importOriginal => {
  const actual = await importOriginal<typeof import('./AgentWorkspaceChrome')>()
  return { ...actual, AgentApprovalBar: ({ open }: { open: () => void }) => <button type="button" onClick={open}>待确认操作</button> }
})

const id = '10000000-0000-4000-8000-000000000001'
const common = { proposal_id: id, client_request_id: id, digest: 'a'.repeat(64), status: 'pending', created_at: '2026-09-12T00:00:00Z', expires_at: '2099-09-12T00:15:00Z', finished_at: null }
const catalog = { ...common, input: { operation: 'create', product_id: null, expected_version: null, sku: 'PRIVATE-SKU', content: { name: 'private-catalog-name', description: 'private-description', price_minor: 100, currency: 'CNY', images: [] } }, before: null, published_before: null, result: null }
const image = { ...common, model: 'image-fixture', input: { prompt: 'private-image-prompt', operation: 'generate', input_asset_ids: [], size: '1024x1024', quality: 'high', output_format: 'png', background: 'opaque' }, references: [], job_id: null }

it('lets a customer open aftersale proposals without a false merchant-permission notice', async () => {
  const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } })
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
    const path = new URL(String(input), window.location.origin).pathname
    if (path === '/auth/session') return json({ authenticated: true, login_available: true, tenant_id: id, customer_id: id, subject: 'customer', csrf_token: 'c'.repeat(43), expires_at: new Date(Date.now() + 3600000).toISOString() })
    if (path === '/commerce/access') return json({ role: null })
    if (path === '/agent/sessions') return json({ sessions: [], has_more: false, next_cursor: null })
    if (path.startsWith('/health/')) return json({ status: 'ok' })
    return json({ items: [], has_more: false, next_cursor: null })
  }))
  window.history.replaceState(null, '', '/app#agent')
  try {
    vi.resetModules()
    const { CommerceApp } = await import('./CommerceApp'), user = userEvent.setup()
    render(<CommerceApp />)
    await user.click(await screen.findByRole('button', { name: '待确认操作' }))
    await user.click(await screen.findByRole('button', { name: '售后申请' }))
    expect(await screen.findByText('从运行记录选择售后申请提案，核对后独立确认。')).toBeVisible()
    expect(screen.queryByText('当前账号没有Agent 提案权限。')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '商品操作提案' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '订单发货' })).not.toBeInTheDocument()
  } finally { vi.unstubAllGlobals(); window.history.replaceState(null, '', '/app') }
})

it.each(['catalog', 'image'])('unmounts %s approval on navigation and uncertain access without replaying a write', async kind => {
  const fixture = kind === 'catalog' ? catalog : image, privateText = kind === 'catalog' ? 'private-description' : 'private-image-prompt'
  const base = kind === 'catalog' ? '/commerce/proposals' : '/commerce/image-proposals'
  let listReads = 0, writes = 0, holdAccess = false
  let listSignal: AbortSignal | null = null, writeSignal: AbortSignal | null = null
  let finishWrite!: (response: Response) => void, finishAccess!: (response: Response) => void
  const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } })
  const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input), window.location.origin).pathname
    if (path === '/auth/session') return json({ authenticated: true, login_available: true, tenant_id: id, customer_id: id, subject: 'merchant', csrf_token: 'c'.repeat(43), expires_at: new Date(Date.now() + 3600000).toISOString() })
    if (path === '/commerce/access') return holdAccess ? new Promise<Response>(resolve => { finishAccess = resolve }) : json({ role: 'catalog_manager' })
    if (path === base) { listReads++; listSignal = init!.signal!; return json({ items: [fixture] }) }
    if (path === `${base}/${id}/confirm`) { writes++; writeSignal = init!.signal!; return new Promise<Response>(resolve => { finishWrite = resolve }) }
    if (path === '/agent/sessions') return json({ sessions: [], has_more: false, next_cursor: null })
    if (path.startsWith('/health/')) return json({ status: 'ok' })
    return json({ items: [], has_more: false, next_cursor: null })
  })
  vi.stubGlobal('fetch', fetcher); window.history.replaceState(null, '', '/app#agent')
  try {
    vi.resetModules()
    const { CommerceApp } = await import('./CommerceApp'), user = userEvent.setup()
    render(<CommerceApp />)
    await user.click(await screen.findByRole('button', { name: '待确认操作' }))
    if (kind === 'image') await user.click(screen.getByRole('button', { name: '图片任务提案' }))
    await screen.findByText(privateText)
    await user.click(screen.getByRole('button', { name: kind === 'catalog' ? '确认执行：新建草稿' : '确认并提交图片任务' }))
    await waitFor(() => expect(writes).toBe(1))
    await user.click(screen.getByRole('button', { name: '商品浏览' }))
    expect(listSignal!.aborted).toBe(true)
    expect(writeSignal!.aborted).toBe(true)
    expect(screen.queryByText(privateText)).not.toBeInTheDocument()
    await act(async () => finishWrite(json(fixture)))
    await user.click(screen.getByRole('button', { name: 'Agent' }))
    await screen.findByText(privateText)
    expect(listReads).toBe(2); expect(writes).toBe(1)
    holdAccess = true; fireEvent(window, new Event('focus'))
    await waitFor(() => expect(screen.queryByText(privateText)).not.toBeInTheDocument())
    await act(async () => finishAccess(json({ role: 'catalog_manager' })))
    await screen.findByText(privateText)
    expect(listReads).toBe(3); expect(writes).toBe(1)
    const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden')
    fireEvent(document, new Event('visibilitychange'))
    await waitFor(() => expect(screen.queryByText(privateText)).not.toBeInTheDocument())
    expect(listSignal!.aborted).toBe(true)
    visibility.mockReturnValue('visible'); fireEvent(document, new Event('visibilitychange'))
    await act(async () => finishAccess(json({ role: 'catalog_manager' })))
    await screen.findByText(privateText)
    expect(listReads).toBe(4); expect(writes).toBe(1)
    visibility.mockRestore()
    fireEvent(window, new Event('focus'))
    await act(async () => finishAccess(json({ role: null })))
    expect(screen.queryByText(privateText)).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '待确认操作' })).toBeVisible()
    expect(screen.queryByRole('button', { name: '商品操作提案' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '图片任务提案' })).not.toBeInTheDocument()
    expect(JSON.stringify(localStorage)).not.toContain(privateText)
  } finally { vi.restoreAllMocks(); vi.unstubAllGlobals(); window.history.replaceState(null, '', '/app') }
})

it('does not loop when a proposal is forbidden but the account still has a catalog role', async () => {
  let reads = 0, accessReads = 0, rejectRead = true
  const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status, headers: { 'Content-Type': 'application/json' } })
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
    const path = new URL(String(input), window.location.origin).pathname
    if (path === '/auth/session') return json({ authenticated: true, login_available: true, tenant_id: id, customer_id: id, subject: 'merchant', csrf_token: 'c'.repeat(43), expires_at: new Date(Date.now() + 3600000).toISOString() })
    if (path === '/commerce/access') { accessReads++; return json({ role: accessReads > 3 ? null : 'catalog_manager' }) }
    if (path === '/commerce/proposals') { reads++; return reads === 1 || !rejectRead ? json({ items: [catalog] }) : json({ error: { code: 'FORBIDDEN' } }, 403) }
    if (path === '/agent/sessions') return json({ sessions: [], has_more: false, next_cursor: null })
    if (path.startsWith('/health/')) return json({ status: 'ok' })
    return json({ items: [], has_more: false, next_cursor: null })
  }))
  window.history.replaceState(null, '', '/app#agent')
  try {
    vi.resetModules(); const { CommerceApp } = await import('./CommerceApp'), user = userEvent.setup()
    render(<CommerceApp />)
    await user.click(await screen.findByRole('button', { name: '待确认操作' }))
    await screen.findByText('private-description')
    await user.click(screen.getByRole('button', { name: '刷新提案' }))
    await screen.findByRole('button', { name: '重新检查提案权限' })
    expect(reads).toBe(2); expect(accessReads).toBe(2)
    expect(screen.queryByText('private-description')).not.toBeInTheDocument()
    rejectRead = false
    await user.click(screen.getByRole('button', { name: '重新检查提案权限' }))
    await screen.findByText('private-description')
    expect(reads).toBe(3); expect(accessReads).toBe(3)
  } finally { vi.unstubAllGlobals(); window.history.replaceState(null, '', '/app') }
})
