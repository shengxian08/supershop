import { describe, expect, it, vi } from 'vitest'
import { createApiClient } from './client'
import { parseRequestInput, parseRun } from './contracts'
import { parseUiContext, parseWorkflow, parseWorkflows } from './interaction'

const ID = '10000000-0000-4000-8000-000000000001'
const OTHER = '10000000-0000-4000-8000-000000000002'
const entity = { kind: 'product', id: ID, label: '耳机' }
const context = { version: 1, page: 'shop', selection: [entity], candidates: [entity], truncated: false, filters: { category: 'digital' } }
const plan = { version: 1, id: ID, title: '比较后准备购物车', status: 'needs_input', task_mode: 'shopping',
  steps: [{ id: 'compare', kind: 'compare', title: '比较商品', status: 'needs_input', target: null, operation: null, detail: null, missing_fields: ['商品'], proposal: null, action: { kind: 'resume', target: 'workflow', entity_id: null } }], summary: null, clarification: '请选择商品', choices: [entity] }
const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } })
const dispatch = { version: 1, revision: 2, carrier: '模拟承运商', tracking_mode: 'synthetic_auto', candidate_snapshot_id: OTHER, candidates: [{ order_id: ID, order_no: 'ORDER-1', ordinal: 1 }], has_more: false, next_cursor: null, selected_order_ids: [ID] }

it('keeps dispatch snapshot identity, retained slots and bounded explicit amendments', () => {
  expect(parseWorkflow({ ...plan, dispatch_context: dispatch }).dispatch_context).toEqual(dispatch)
  const dispatch_input = { candidate_snapshot_id: OTHER, carrier: '新的承运商', operation: 'next_page' }
  expect(parseUiContext({ ...context, dispatch_input }).dispatch_input).toEqual(dispatch_input)
  expect(parseWorkflow(plan)).not.toHaveProperty('dispatch_context')
  for (const amendment of [{ carrier: '' }, { carrier: 'a'.repeat(101) }, { carrier: 'a\u200b' }, { operation: 'confirm' }, { candidate_snapshot_id: 'bad' }, { tracking_mode: 'synthetic_auto' }]) expect(() => parseUiContext({ ...context, dispatch_input: amendment })).toThrow()
  for (const value of [{ ...dispatch, revision: 0 }, { ...dispatch, candidates: [{ ...dispatch.candidates[0], ordinal: 2 }] }, { ...dispatch, selected_order_ids: Array(9).fill(ID) }, { ...dispatch, candidates: Array(21).fill(dispatch.candidates[0]) }, { ...dispatch, has_more: true }, { ...dispatch, candidates: [...dispatch.candidates, { ...dispatch.candidates[0], ordinal: 2 }] }]) expect(() => parseWorkflow({ ...plan, dispatch_context: value })).toThrow()
})

describe('page context and workflow contracts', () => {
  it('only accepts an explicit boolean prefix marker and keeps legacy snapshots unchanged', () => {
    expect(parseUiContext({ ...context, truncated: true })).not.toHaveProperty('candidates_prefix')
    expect(parseUiContext({ ...context, truncated: true, candidates_prefix: true }).candidates_prefix).toBe(true)
    expect(parseUiContext({ ...context, candidates_prefix: false }).candidates_prefix).toBe(false)
    for (const marker of [null, 1, 'true']) expect(() => parseUiContext({ ...context, candidates_prefix: marker })).toThrow()
    const original = { message: '原请求', session_id: ID, client_request_id: OTHER, ui_context: { ...context, truncated: true } }
    expect(parseRequestInput(original)).toEqual(original)
  })
  it('preserves ordered candidates and the exact context when recovering a request', () => {
    const input = { message: '比较这几个', session_id: ID, client_request_id: OTHER, ui_context: { ...context, candidates: [{ ...entity, id: OTHER }, entity] } }
    expect(parseRequestInput(input)).toEqual(input)
    expect(parseUiContext(input.ui_context).candidates.map(item => item.id)).toEqual([OTHER, ID])
  })
  it.each([
    { ...context, selection: Array(9).fill(entity) },
    { ...context, candidates: Array(21).fill(entity) },
    { ...context, selection: [entity, entity] },
    { ...context, filters: { role: 'admin' } },
    { ...context, selection: [{ ...entity, id: 'not-a-uuid' }] },
    { ...context, selection: [{ ...entity, label: '隐藏\u200b字符' }] },
    { ...context, filters: { query: 'x'.repeat(129) } },
    { ...context, truncated: 'false' },
    { ...context, truncated: null },
    { ...context, selection: null },
    { ...context, filters: null },
  ])('rejects invalid bounded UI hints %#', value => expect(() => parseUiContext(value)).toThrow())
  it('reads bounded workflows and validates page cursors and duplicated steps', () => {
    expect(parseWorkflow(plan)).toEqual(plan)
    expect(parseWorkflows({ items: [plan], has_more: false, next_cursor: null }).items).toEqual([plan])
    expect(() => parseWorkflow({ ...plan, steps: [...plan.steps, ...plan.steps] })).toThrow()
    expect(() => parseWorkflows({ items: [plan], has_more: true, next_cursor: 'invalid' })).toThrow()
    expect(() => parseWorkflow({ ...plan, steps: [{ ...plan.steps[0], status: 'pretend_complete' }] })).toThrow()
  })
  it('sends context, reads tasks and keeps optional workflow progress', async () => {
    const fetcher = vi.fn<typeof fetch>().mockResolvedValueOnce(json({ status: 'success', session_id: ID, run_id: ID, trace_id: ID, answer: '待补充', model_steps: 1, tool_calls: 0, replayed: false }))
      .mockResolvedValueOnce(json({ items: [plan], has_more: false, next_cursor: null })).mockResolvedValueOnce(json(plan))
    const api = createApiClient({ fetcher })
    await api.chat({ message: '比较它们', client_request_id: ID, ui_context: parseUiContext(context) })
    expect(JSON.parse(String(fetcher.mock.calls[0][1]?.body)).ui_context).toEqual(context)
    expect((await api.workflows()).items[0]).toEqual(plan)
    expect(await api.workflow(ID)).toEqual(plan)
    expect(fetcher.mock.calls.map(([url]) => url)).toEqual(['/agent/chat', '/agent/workflows', `/agent/workflows/${ID}`])
    expect(parseRun({ session_id: ID, run_id: ID, trace_id: ID, client_request_id: ID, status: 'running', started_at: '2026-10-14T00:00:00Z', completed_at: null, model_step_count: 1, tool_call_count: 0, failure_category: null, workflow: plan }).workflow).toEqual(plan)
  })
})
