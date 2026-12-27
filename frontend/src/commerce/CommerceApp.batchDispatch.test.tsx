import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'
import { dispatchProposalFixture as pending, appliedDispatchFixture as applied } from './dispatchProposalFixtures'
import type { DispatchProposal } from './dispatchProposalApi'
import type { TaskOutcome } from '../api/taskOutcome'

const dispatchPresentation = (proposals: DispatchProposal[]) => ({ version: 1, truncated: false, blocks: [{ kind: 'agent_task', data: {
  task_mode: 'merchant_ops', outcome: 'needs_confirmation', facts: proposals.flatMap((p, i) => Object.entries({ 'order.order_no': p.order.order_no, 'input.carrier': p.input.carrier, 'input.tracking_number': p.input.tracking_number, status: 'pending' }).map(([path, value]) => ({ tool_call_id: 'batch-call', tool_name: 'propose_order_dispatch_batch', path: `items.${i}.proposal.${path}`, value, subject: p.order.order_no, observed_at: null }))), constraints: {}, constraint_origin: 'model_interpretation', free_text_support: 'unverified', issues: [], subtasks: [], summary: '等待独立确认的原始说明。',
} satisfies TaskOutcome }] })

afterEach(() => { vi.unstubAllGlobals(); window.history.replaceState(null, '', '/app') })

it('opens one batch review after preparation, refreshes real queue/messages and returns a completed batch to its captured original chat after another chat was selected', async () => {
  const sessionId = '10000000-0000-4000-8000-000000000071', runId = '10000000-0000-4000-8000-000000000072', traceId = '10000000-0000-4000-8000-000000000073'
  let sent = false, shipped = false, requestId = '', orderReads = 0, messageReads = 0
  const writes: { path: string; body: Record<string, unknown> }[] = [], date = pending.created_at
  const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } })
  const snapshot = () => ({ session_id: sessionId, run_id: runId, trace_id: traceId, client_request_id: requestId, status: 'succeeded', started_at: date, completed_at: date, model_step_count: 1, tool_call_count: 1, failure_category: null, stage: 'succeeded', progress_sequence: 1, tool_name: null, cancel_requested: false, usage: null })
  const success = { status: 'success', session_id: sessionId, run_id: runId, trace_id: traceId, answer: '已准备原订单的发货提案，等待明确核对。', presentation: dispatchPresentation([pending]), model_steps: 1, tool_calls: 1, replayed: false }
  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async (input, init) => {
    const path = new URL(String(input), window.location.origin).pathname
    if (init?.method && !['GET', 'HEAD'].includes(init.method)) {
      const body = JSON.parse(String(init.body ?? '{}')); writes.push({ path, body })
      if (path === '/agent/requests') { sent = true; requestId = body.client_request_id; return json(snapshot()) }
      if (path === '/commerce/dispatch-proposals/confirm-batch') {
        shipped = true
        return json({ items: [{ proposal_id: pending.proposal_id, status: 'applied', proposal: applied, error_code: null }], applied_count: 1, failed_count: 0, unknown_count: 0 })
      }
      throw new Error(`Unexpected fixture mutation ${path}`)
    }
    if (path === '/auth/session') return json({ authenticated: true, login_available: true, tenant_id: sessionId, customer_id: sessionId, subject: 'synthetic-batch-dispatch', csrf_token: 'c'.repeat(43), expires_at: new Date(Date.now() + 3600000).toISOString() })
    if (path === '/commerce/access') return json({ role: 'catalog_manager' })
    if (path === '/agent/sessions') return json({ sessions: sent ? [{ session_id: sessionId, status: 'active', created_at: date, updated_at: date, last_activity_at: date, version: 1, title: '原发货会话' }] : [], has_more: false, next_cursor: null })
    if (path.endsWith('/turns')) return json({ turns: sent ? [{ run_id: runId, completed_at: date, presentation: success.presentation, messages: [{ role: 'user', content: '准备待发货订单提案' }, { role: 'assistant', content: success.answer }] }] : [], has_more: false, next_cursor: null })
    if (path.endsWith('/runs')) return json({ runs: sent ? [snapshot()] : [], has_more: false, next_offset: null })
    if (path.startsWith('/agent/requests/')) return json(path.endsWith('/result') ? success : snapshot())
    if (path === `/commerce/agent-runs/${runId}/proposals`) return json({ version: 1, run_id: runId, access_role: 'catalog_manager', items: [{ kind: 'dispatch', proposal_id: pending.proposal_id, status: shipped ? 'applied' : 'pending', created_at: date, expires_at: pending.expires_at }], has_more: false, next_cursor: null })
    if (path === `/commerce/dispatch-proposals/${pending.proposal_id}`) return json(shipped ? applied : pending)
    if (path === '/commerce/dispatch-proposals') return json({ items: sent ? [shipped ? applied : pending] : [] })
    if (path === '/commerce/merchant/orders') { orderReads++; return json({ items: [{ ...pending.order, status: shipped ? 'shipped' : 'paid', items: pending.order.items.map(line => ({ ...line, images: [] })) }], has_more: false, next_cursor: null }) }
    if (path === '/commerce/merchant/notifications') { messageReads++; return json({ items: [], unread_count: 0, pending_dispatch_count: shipped ? 0 : 1, has_more: false, next_cursor: null }) }
    return json({ items: [], has_more: false, next_cursor: null })
  }))
  window.history.replaceState(null, '', '/app#agent')
  const { CommerceApp } = await import('./CommerceApp'), user = userEvent.setup(); const view = render(<CommerceApp />)
  await user.type(await screen.findByRole('textbox', { name: '消息' }), '准备待发货订单提案'); await user.click(screen.getByRole('button', { name: '发送消息' }))
  const review = await screen.findByRole('dialog', { name: '待确认操作' })
  expect(await within(review).findByRole('heading', { name: pending.order.order_no })).toBeVisible()
  expect(screen.getByText(`承运商：${pending.input.carrier}。已准备1笔发货提案，请核对下方订单后确认。`)).toBeInTheDocument()
  expect(writes.map(value => value.path)).toEqual(['/agent/requests'])
  await user.click(within(review).getByRole('button', { name: '关闭待确认操作' })); await user.click(screen.getByRole('button', { name: '新建会话' }))
  expect(new URLSearchParams(window.location.search).get('session')).toBeNull()
  await user.click(screen.getByRole('button', { name: '待确认操作' }))
  const reopened = await screen.findByRole('dialog', { name: '待确认操作' })
  const beforeMessages = messageReads, beforeOrders = orderReads
  await user.click(await within(reopened).findByRole('button', { name: /^确认发货（\d+笔）$/ }))
  const receipt = await screen.findByRole('region', { name: '批量发货结果' }, { timeout: 4000 })
  expect(receipt).toHaveTextContent('已发货 1 笔'); expect(receipt).toHaveTextContent(pending.input.tracking_number)
  const resultTable = within(receipt).getByRole('table', { name: '已核验的发货结果' })
  expect(within(resultTable).getByRole('rowheader', { name: pending.order.order_no })).toBeVisible()
  expect(within(resultTable).getByRole('cell', { name: '已发货' })).toBeVisible()
  const originalTask = screen.getByRole('region', { name: '任务核查结果' })
  expect(within(originalTask).getByText('提案确认成功')).toBeVisible()
  expect(originalTask).toHaveTextContent('已发货 1 笔')
  expect(screen.queryByText('提案等待独立确认')).not.toBeInTheDocument()
  expect(new URLSearchParams(window.location.search).get('session')).toBe(sessionId)
  await waitFor(() => expect(receipt.closest('article')).toHaveFocus())
  expect(screen.queryByRole('dialog', { name: '待确认操作' })).not.toBeInTheDocument()
  expect(writes.map(value => value.path)).toEqual(['/agent/requests', '/commerce/dispatch-proposals/confirm-batch'])
  expect(messageReads).toBeGreaterThan(beforeMessages); expect(orderReads).toBeGreaterThanOrEqual(beforeOrders)
  expect(writes[1].body).toEqual({ items: [{ proposal_id: pending.proposal_id, digest: pending.digest }] })
  view.unmount(); render(<CommerceApp />)
  const restoredTask = await screen.findByRole('region', { name: '任务核查结果' })
  await within(restoredTask).findByText('提案确认成功')
  expect(restoredTask).toHaveTextContent('已发货 1 笔')
  expect(screen.queryByText('提案等待独立确认')).not.toBeInTheDocument()
  expect(screen.queryByText('发货成功')).not.toBeInTheDocument()
  expect(writes.map(value => value.path)).toEqual(['/agent/requests', '/commerce/dispatch-proposals/confirm-batch'])
}, 15000)

function navigationFixtures(unknown = false, options: { sharedRefs?: boolean; restore?: boolean; delayRoot?: boolean } = {}) {
  const id = (n: number) => `10000000-0000-4000-8000-${String(n).padStart(12, '0')}`
  const proposal = (n: number, status: 'pending' | 'applied' = 'pending'): DispatchProposal => {
    const base = status === 'applied' ? applied : pending, orderId = id(n + 10), tracking = `SYNTH-${n}`
    return { ...base, proposal_id: id(n), client_request_id: id(n + 20), digest: String(n).repeat(64), input: { ...base.input, order_id: orderId, tracking_number: tracking }, order: { ...base.order, order_id: orderId, order_no: `NAV-ORDER-${n}` }, result: base.result ? { ...base.result, order_id: orderId, shipment: { ...base.result.shipment!, tracking_number: tracking } } : null }
  }
  const a1 = proposal(1), a2 = proposal(2), b = proposal(3), standalone = proposal(4), proposals = [a1, a2, b, standalone]
  let sent = options.restore ? 2 : 0, aConfirmed = false, resolved = false, holdRoot = !!options.delayRoot
  const deferredRoot: (() => void)[] = []
  const requests: string[] = options.restore ? [id(101), id(102)] : [], writes: { path: string; body: { items?: { proposal_id: string; digest: string }[]; client_request_id?: string } }[] = [], gets: string[] = []
  const date = pending.created_at, sessionId = id(70), runId = (n: number) => id(80 + n)
  const current = (p: DispatchProposal) => p === standalone && resolved ? proposal(4, 'applied') : p === a1 && aConfirmed || p === a2 && aConfirmed && (!unknown || resolved) ? proposal(p === a1 ? 1 : 2, 'applied') : p
  const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } })
  const snapshot = (n = sent) => ({ session_id: sessionId, run_id: runId(n), trace_id: id(90 + n), client_request_id: requests[n - 1], status: 'succeeded', started_at: date, completed_at: date, model_step_count: 1, tool_call_count: 1, failure_category: null, stage: 'succeeded', progress_sequence: 1, tool_name: null, cancel_requested: false, usage: null })
  const success = () => ({ status: 'success', session_id: sessionId, run_id: runId(sent), trace_id: id(90 + sent), answer: `已准备第 ${sent} 个批次`, model_steps: 1, tool_calls: 1, replayed: false })
  vi.resetModules()
  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async (input, init) => {
    const path = new URL(String(input), window.location.origin).pathname
    if (init?.method && !['GET', 'HEAD'].includes(init.method)) {
      const body = JSON.parse(String(init.body ?? '{}')); writes.push({ path, body })
      if (path === '/agent/requests') { sent++; requests.push(body.client_request_id); return json(snapshot()) }
      if (path === '/commerce/dispatch-proposals/confirm-batch') {
        aConfirmed = true
        return json({ items: [{ proposal_id: a1.proposal_id, status: 'applied', proposal: current(a1), error_code: null }, { proposal_id: a2.proposal_id, status: unknown ? 'unknown' : 'applied', proposal: unknown ? null : current(a2), error_code: unknown ? 'STORAGE_UNAVAILABLE' : null }], applied_count: unknown ? 1 : 2, failed_count: 0, unknown_count: unknown ? 1 : 0 })
      }
      throw new Error(`Unexpected fixture mutation ${path}`)
    }
    gets.push(path)
    if (path === '/auth/session') return json({ authenticated: true, login_available: true, tenant_id: sessionId, customer_id: sessionId, subject: 'synthetic-dispatch-navigation', csrf_token: 'c'.repeat(43), expires_at: new Date(Date.now() + 3600000).toISOString() })
    if (path === '/commerce/access') return json({ role: 'catalog_manager' })
    if (path === '/agent/sessions') return json({ sessions: sent ? [{ session_id: sessionId, status: 'active', created_at: date, updated_at: date, last_activity_at: date, version: 1, title: '发货导航回归' }] : [], has_more: false, next_cursor: null })
    if (path.endsWith('/turns')) return json({ turns: Array.from({ length: sent }, (_, i) => ({ run_id: runId(i + 1), completed_at: date, messages: [{ role: 'user', content: `准备批次 ${i + 1}` }, { role: 'assistant', content: `已准备第 ${i + 1} 个批次` }] })), has_more: false, next_cursor: null })
    if (path.endsWith('/runs')) return json({ runs: Array.from({ length: sent }, (_, i) => snapshot(i + 1)), has_more: false, next_offset: null })
    if (path.startsWith('/agent/requests/')) return json(path.endsWith('/result') ? success() : snapshot())
    if (path.startsWith('/commerce/agent-runs/')) {
      const isA = path.includes(runId(1)), rows = isA || options.sharedRefs ? [a1, a2] : [b]
      const response = () => json({ version: 1, run_id: isA ? runId(1) : runId(2), access_role: 'catalog_manager', items: rows.map(p => ({ kind: 'dispatch', proposal_id: p.proposal_id, status: current(p).status, created_at: date, expires_at: p.expires_at })), has_more: false, next_cursor: null })
      return isA && holdRoot ? new Promise<Response>(resolve => deferredRoot.push(() => resolve(response()))) : response()
    }
    if (path === '/commerce/dispatch-proposals') return json({ items: proposals.map(current) })
    const exact = proposals.find(p => path === `/commerce/dispatch-proposals/${p.proposal_id}`)
    if (exact) return json(current(exact))
    if (path === '/commerce/merchant/orders') return json({ items: proposals.map(p => ({ ...p.order, status: current(p).status === 'applied' ? 'shipped' : 'paid', items: p.order.items.map(line => ({ ...line, images: [] })) })), has_more: false, next_cursor: null })
    if (path === '/commerce/merchant/notifications') return json({ items: [], unread_count: 0, pending_dispatch_count: 2, has_more: false, next_cursor: null })
    return json({ items: [], has_more: false, next_cursor: null })
  }))
  window.history.replaceState(null, '', `/app${options.restore ? `?session=${sessionId}` : ''}#agent`)
  return { a1, a2, b, standalone, writes, gets, sessionId, runId, resolve: () => { resolved = true }, releaseRoot: () => { holdRoot = false; for (const done of deferredRoot) done() } }
}

async function prepareNavigationBatch() {
  const user = userEvent.setup(), { CommerceApp } = await import('./CommerceApp'); render(<CommerceApp />)
  await user.type(await screen.findByRole('textbox', { name: '消息' }), '准备批次 A'); await user.click(screen.getByRole('button', { name: '发送消息' }))
  const dialog = await screen.findByRole('dialog', { name: '待确认操作' })
  await within(dialog).findByRole('button', { name: /^确认发货（\d+笔）$/ })
  return { user, dialog }
}

it.each(['dispatch-tab', 'view-all', 'approval-list'])('opens the full dispatch list after completed batch navigation via %s and exposes another standalone proposal', async entry => {
  const data = navigationFixtures(), { user, dialog } = await prepareNavigationBatch()
  await user.click(within(dialog).getByRole('button', { name: /^确认发货（\d+笔）$/ }))
  await screen.findByRole('region', { name: '批量发货结果' }, { timeout: 4000 })
  if (entry === 'approval-list') await user.click(screen.getByRole('button', { name: /个发货方案待确认/ }))
  else if (entry === 'view-all') {
    await user.click(screen.getAllByRole('button', { name: '查看详情' })[0])
    await user.click(screen.getByRole('button', { name: '查看全部提案' }))
  }
  else {
    await user.click(screen.getByRole('button', { name: '待确认操作' }))
    await user.click(screen.getByRole('button', { name: '订单发货' }))
  }
  expect(await screen.findByRole('heading', { name: data.standalone.order.order_no })).toBeVisible()
  expect(screen.queryByRole('region', { name: '批量发货方案核对' })).not.toBeInTheDocument()
  expect(data.writes.filter(write => write.path.endsWith('/confirm-batch'))).toHaveLength(1)
}, 15000)

it('routes fresh batch B to original unknown A recovery after full-list navigation, without re-posting applied A items', async () => {
  const data = navigationFixtures(true), { user, dialog } = await prepareNavigationBatch()
  await user.click(within(dialog).getByRole('button', { name: /^确认发货（\d+笔）$/ }))
  await screen.findByText('已发货 1 笔 · 失败 0 笔 · 待核实 1 笔')
  await user.click(screen.getByRole('button', { name: '查看全部提案' }))
  expect(await screen.findByRole('heading', { name: data.standalone.order.order_no })).toBeVisible()
  expect(screen.getByRole('button', { name: '查看并恢复原批次' })).toBeVisible()
  expect(screen.queryByRole('button', { name: '查询并恢复原操作' })).not.toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: '关闭待确认操作' }))
  await user.type(screen.getByRole('textbox', { name: '消息' }), '准备批次 B'); await user.click(screen.getByRole('button', { name: '发送消息' }))
  const original = await screen.findByRole('dialog', { name: '待确认操作' })
  expect(await within(original).findByRole('heading', { name: data.a2.order.order_no })).toBeVisible()
  expect(within(original).queryByRole('heading', { name: data.b.order.order_no })).not.toBeInTheDocument()
  data.resolve(); const before = data.gets.length
  await user.click(within(original).getByRole('button', { name: '查询并恢复原批次' }))
  await screen.findByRole('region', { name: '批量发货结果' }, { timeout: 4000 })
  expect(data.gets.slice(before)).toContain(`/commerce/dispatch-proposals/${data.a2.proposal_id}`)
  expect(data.gets.slice(before)).not.toContain(`/commerce/dispatch-proposals/${data.a1.proposal_id}`)
  expect(data.writes.filter(write => write.path.endsWith('/confirm-batch'))).toHaveLength(1)
}, 15000)

it('routes a fresh batch to an unresolved original standalone confirmation and GETs that exact operation before any retry', async () => {
  const data = navigationFixtures(), user = userEvent.setup(), { CommerceApp } = await import('./CommerceApp'); render(<CommerceApp />)
  await user.click(await screen.findByRole('button', { name: '待确认操作' })); await user.click(screen.getByRole('button', { name: '订单发货' }))
  const order = (await screen.findByRole('heading', { name: data.standalone.order.order_no })).closest('article')!
  await user.click(within(order).getByRole('button', { name: '确认发货方案' })); await user.click(within(screen.getByRole('dialog', { name: '确认订单发货' })).getByRole('button', { name: '已核对，确认登记整单发货' }))
  await screen.findByRole('button', { name: '查询并恢复原操作' })
  await user.click(within(screen.getByRole('dialog', { name: '确认订单发货' })).getByRole('button', { name: '暂不执行' }))
  await user.click(screen.getByRole('button', { name: '关闭待确认操作' }))
  await user.type(screen.getByRole('textbox', { name: '消息' }), '准备新的批次'); await user.click(screen.getByRole('button', { name: '发送消息' }))
  const original = await screen.findByRole('region', { name: 'Agent 订单发货提案' })
  expect(await within(original).findByRole('heading', { name: data.standalone.order.order_no })).toBeVisible()
  expect(within(original).queryByRole('heading', { name: data.a1.order.order_no })).not.toBeInTheDocument()
  expect(screen.queryByRole('region', { name: '批量发货方案核对' })).not.toBeInTheDocument()
  const before = data.gets.length; data.resolve()
  await user.click(within(original).getByRole('button', { name: '查询并恢复原操作' }))
  await within(original).findByText('本次执行结果')
  expect(data.gets.slice(before)).toContain(`/commerce/dispatch-proposals/${data.standalone.proposal_id}`)
  expect(data.writes.filter(write => write.path.endsWith('/confirm'))).toHaveLength(1)
  expect(data.writes.filter(write => write.path.endsWith('/confirm-batch'))).toHaveLength(0)
}, 15000)

it('returns and focuses the explicitly clicked resumed run when identical current proposal refs arrive from a delayed older root summary', async () => {
  const data = navigationFixtures(false, { restore: true, sharedRefs: true, delayRoot: true }), user = userEvent.setup(), { CommerceApp } = await import('./CommerceApp'); render(<CommerceApp />)
  const resumed = (await screen.findByText('已准备第 2 个批次')).closest('article')!
  await within(resumed).findAllByRole('button', { name: '查看详情' })
  await act(async () => data.releaseRoot())
  const root = screen.getByText('已准备第 1 个批次').closest('article')!
  await within(root).findAllByRole('button', { name: '查看详情' })
  await user.click(within(resumed).getAllByRole('button', { name: '查看详情' })[0])
  const dialog = await screen.findByRole('dialog', { name: '待确认操作' })
  await user.click(await within(dialog).findByRole('button', { name: /^确认发货（\d+笔）$/ }))
  const receipt = await screen.findByRole('region', { name: '批量发货结果' }, { timeout: 4000 })
  expect(receipt.closest('article')).toHaveAttribute('data-business-run-id', data.runId(2))
  await waitFor(() => expect(receipt.closest('article')).toHaveFocus())
  expect(data.writes.filter(value => value.path.endsWith('/confirm-batch'))).toHaveLength(1)
}, 15000)

it('keeps the saved unresolved resumed-run source ahead of a newly clicked root entry with shared proposal refs', async () => {
  const data = navigationFixtures(true, { restore: true, sharedRefs: true }), user = userEvent.setup(), { CommerceApp } = await import('./CommerceApp'); render(<CommerceApp />)
  const resumed = (await screen.findByText('已准备第 2 个批次')).closest('article')!
  await user.click((await within(resumed).findAllByRole('button', { name: '查看详情' }))[0])
  const dialog = await screen.findByRole('dialog', { name: '待确认操作' })
  await user.click(await within(dialog).findByRole('button', { name: /^确认发货（\d+笔）$/ }))
  await screen.findByRole('button', { name: '查询并恢复原批次' }); await user.click(screen.getByRole('button', { name: '关闭待确认操作' }))
  const root = screen.getByText('已准备第 1 个批次').closest('article')!
  await user.click((await within(root).findAllByRole('button', { name: '查看详情' }))[0])
  data.resolve(); await user.click(await screen.findByRole('button', { name: '查询并恢复原批次' }))
  const receipt = await screen.findByRole('region', { name: '批量发货结果' }, { timeout: 4000 })
  expect(receipt.closest('article')).toHaveAttribute('data-business-run-id', data.runId(2))
  expect(data.writes.filter(value => value.path.endsWith('/confirm-batch'))).toHaveLength(1)
}, 15000)

it.each(['focus', 'other-chat', 'role-change', 'unmount'])('hands off dispatch receipt focus across a real source-session switch and delayed history: %s', async outcome => {
  const data = navigationFixtures(false, { restore: true, sharedRefs: true }), fetchBase = globalThis.fetch
  const otherSession = '10000000-0000-4000-8000-000000000201', otherRun = '10000000-0000-4000-8000-000000000202'
  let holdSource = false, role = 'catalog_manager'
  const deferred: (() => void)[] = [], date = pending.created_at
  const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } })
  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async (input, init) => {
    const path = new URL(String(input), window.location.origin).pathname
    if (path === '/commerce/access') return json({ role })
    if (path === '/agent/sessions') {
      const page = await (await fetchBase(input, init)).json()
      return json({ ...page, sessions: [...page.sessions, { session_id: otherSession, status: 'active', created_at: date, updated_at: date, last_activity_at: date, version: 1, title: '另一个独立会话' }] })
    }
    if (path === `/agent/sessions/${otherSession}/turns`) return json({ turns: [{ run_id: otherRun, completed_at: date, messages: [{ role: 'user', content: '另一轮查询' }, { role: 'assistant', content: '另一个会话的独立回答' }] }], has_more: false, next_cursor: null })
    if (path === `/agent/sessions/${otherSession}/runs`) return json({ runs: [], has_more: false, next_offset: null })
    if (path === `/agent/sessions/${data.sessionId}/turns` && holdSource) return new Promise<Response>(resolve => deferred.push(() => { void fetchBase(input, init).then(resolve) }))
    return fetchBase(input, init)
  }))
  const scroll = vi.fn(), previousScroll = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'scrollIntoView')
  Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', { configurable: true, value: scroll })
  try {
    const { CommerceApp } = await import('./CommerceApp'), user = userEvent.setup(), view = render(<CommerceApp />)
    const resumed = (await screen.findByText('已准备第 2 个批次')).closest('article')!
    await user.click((await within(resumed).findAllByRole('button', { name: '查看详情' }))[0])
    await screen.findByRole('dialog', { name: '待确认操作' }); await user.click(screen.getByRole('button', { name: '关闭待确认操作' }))
    await user.click(screen.getByRole('button', { name: `打开会话 ${otherSession}` })); await screen.findByText('另一个会话的独立回答')
    holdSource = true
    await user.click(screen.getByRole('button', { name: '待确认操作' }))
    const dialog = await screen.findByRole('dialog', { name: '待确认操作' })
    await user.click(await within(dialog).findByRole('button', { name: /^确认发货（\d+笔）$/ }))
    await waitFor(() => expect(deferred.length).toBeGreaterThan(0), { timeout: 4000 })
    expect(new URLSearchParams(window.location.search).get('session')).toBe(data.sessionId)
    expect(screen.queryByRole('region', { name: '批量发货结果' })).not.toBeInTheDocument()
    if (outcome === 'other-chat') await user.click(screen.getByRole('button', { name: `打开会话 ${otherSession}` }))
    if (outcome === 'role-change') { role = 'catalog_editor'; fireEvent(window, new Event('focus')); await waitFor(() => expect(screen.queryByRole('button', { name: '发货与履约' })).not.toBeInTheDocument()) }
    if (outcome === 'unmount') view.unmount()
    holdSource = false
    await act(async () => { for (const done of deferred) done() })
    if (outcome === 'focus') {
      const receipt = await screen.findByRole('region', { name: '批量发货结果' })
      expect(receipt.closest('article')).toHaveAttribute('data-business-run-id', data.runId(2))
      await waitFor(() => expect(receipt.closest('article')).toHaveFocus())
      expect(scroll.mock.calls.filter(([options]) => options?.block === 'end')).toHaveLength(1)
    } else {
      if (outcome === 'other-chat') {
        await screen.findByText('另一个会话的独立回答')
        await user.click(screen.getByRole('button', { name: `打开会话 ${data.sessionId}` }))
        const receipt = await screen.findByRole('region', { name: '批量发货结果' })
        expect(receipt.closest('article')).not.toHaveFocus()
      } else expect(screen.queryByRole('region', { name: '批量发货结果' })).not.toBeInTheDocument()
      expect(scroll.mock.calls.filter(([options]) => options?.block === 'end')).toHaveLength(0)
    }
  } finally {
    if (previousScroll) Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', previousScroll)
    else Reflect.deleteProperty(HTMLElement.prototype, 'scrollIntoView')
  }
}, 15000)
