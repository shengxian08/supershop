import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import { aftersaleDetail } from './aftersalesFixtures'

const sessionId = '21000000-0000-4000-8000-000000000001', runId = '31000000-0000-4000-8000-000000000001'
const at = '2026-10-21T00:00:00Z'
it.each(['chat', 'task-list'])('opens %s aftersale actions above the same page without a model or business write', async source => {
  const writes: string[] = [], plan = { version: 1, id: sessionId, title: '查询原售后', status: 'completed', choices: [], summary: '已找到申请记录', steps: [
    { id: 'lookup', title: '查找申请', kind: 'order_lookup', status: 'completed', missing_fields: [] },
    { id: 'detail', title: '查看售后进度', kind: 'refund_lookup', status: 'completed', missing_fields: [], action: { kind: 'aftersale', target: 'aftersales', entity_id: aftersaleDetail.case.case_id } },
  ] }
  const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } })
  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async (input, init) => {
    const path = new URL(String(input), window.location.origin).pathname
    if (init?.method && init.method !== 'GET') writes.push(path)
    if (path === '/auth/session') return json({ authenticated: true, login_available: true, tenant_id: sessionId, customer_id: sessionId, subject: 'action-customer', csrf_token: 'c'.repeat(43), expires_at: new Date(Date.now() + 3600000).toISOString() })
    if (path === '/commerce/access') return json({ role: null })
    if (path === '/agent/sessions') return json({ sessions: [], has_more: false, next_cursor: null })
    if (path === `/agent/sessions/${sessionId}/turns`) return json({ turns: [{ run_id: runId, completed_at: at, messages: [{ role: 'user', content: '看一下这笔售后' }, { role: 'assistant', content: '已找到原申请，可以查看处理进度。' }] }], has_more: false, next_cursor: null })
    if (path === `/agent/sessions/${sessionId}/runs`) return json({ runs: [{ session_id: sessionId, run_id: runId, trace_id: runId, client_request_id: runId, status: 'succeeded', started_at: at, completed_at: at, model_step_count: 1, tool_call_count: 1, failure_category: null, workflow: plan }], has_more: false, next_offset: null })
    if (path === '/agent/workflows') return json({ items: [plan], has_more: false, next_cursor: null })
    if (path === `/agent/workflows/${plan.id}`) return json(plan)
    if (path === `/commerce/aftersales/${aftersaleDetail.case.case_id}`) return json(aftersaleDetail)
    if (path.endsWith('/proposals')) return json({ version: 1, run_id: path.split('/').at(-2), access_role: null, items: [], has_more: false, next_cursor: null })
    if (path === '/commerce/cart-proposals') return json({ items: [] })
    return json({ items: [], has_more: false, next_cursor: null })
  }))
  Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1440 })
  window.history.replaceState(null, '', `/app?session=${sessionId}#agent`)
  try {
    vi.resetModules(); const { CommerceApp } = await import('./CommerceApp'), user = userEvent.setup()
    render(<CommerceApp />)
    if (source === 'task-list') await user.click(await screen.findByRole('button', { name: '我的任务' }))
    const scope = source === 'task-list' ? within((await screen.findByRole('heading', { name: '我的任务' })).closest('.panel-content') as HTMLElement) : screen
    const action = await scope.findByRole('button', { name: '查看售后详情' }, { timeout: 5000 })
    const before = window.location.href
    await user.click(action)
    const dialog = await screen.findByRole('dialog', { name: '售后详情' })
    expect(window.location.href).toBe(before)
    expect(await within(dialog).findByText(aftersaleDetail.case.reason)).toBeVisible()
    await user.click(within(dialog).getByRole('button', { name: '关闭售后详情' }))
    expect(window.location.href).toBe(before)
    expect(action).toBeVisible()
    expect(writes).toEqual([])
  } finally { vi.unstubAllGlobals(); window.history.replaceState(null, '', '/app') }
}, 15000)
