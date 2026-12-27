import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import { WorkflowCard } from './WorkflowTasks'
import type { WorkflowActionHandler } from './WorkflowTasks'
import type { WorkflowPlan } from '../api/interaction'
import { createApiClient } from '../api/client'
import { MerchantOrderPhotosProvider } from './MerchantOrderPhotos'

const id = (value: number) => `10000000-0000-4000-8000-${String(value).padStart(12, '0')}`
const plan: WorkflowPlan = { version: 1, id: id(90), title: '准备订单发货', status: 'needs_input', task_mode: 'merchant_ops', choices: [],
  steps: [{ id: 'dispatch', kind: 'dispatch', title: '准备发货', status: 'needs_input', missing_fields: ['order_id', 'carrier', 'tracking_number'], action: { kind: 'resume', target: 'workflow' } }],
  clarification: '请提供承运商和运单号', dispatch_context: { version: 1, revision: 1, carrier: '模拟承运商', tracking_mode: 'synthetic_auto', candidate_snapshot_id: id(99), candidates: Array.from({ length: 10 }, (_, index) => ({ order_id: id(index + 1), order_no: `ORDER-${index + 1}`, ordinal: index + 1 })), has_more: true, next_cursor: `0:${id(10)}`, selected_order_ids: [] } }

it('binds checkbox selection to fixed ids and snapshot, retains carrier, and never requires synthetic tracking', async () => {
  const onAction = vi.fn(), user = userEvent.setup(); render(<WorkflowCard plan={plan} onAction={onAction} />)
  expect(screen.queryByText('请提供承运商和运单号')).not.toBeInTheDocument()
  expect(screen.queryByText(/待补充：.*运单号/)).not.toBeInTheDocument()
  expect(screen.getByLabelText('模拟运单号')).toHaveAttribute('readonly')
  await user.click(screen.getByRole('checkbox', { name: '选择订单 4 ORDER-4' }))
  await user.click(screen.getByRole('button', { name: '准备发货提案' }))
  expect(onAction).toHaveBeenLastCalledWith(plan, { kind: 'resume', target: 'workflow' }, [{ kind: 'order', id: id(4), label: 'ORDER-4' }], expect.any(String), { candidate_snapshot_id: id(99), operation: 'prepare' })
  await user.clear(screen.getByLabelText('发货承运商')); await user.type(screen.getByLabelText('发货承运商'), '新的承运商')
  await user.click(screen.getByRole('button', { name: '下一页待发货订单' }))
  expect(onAction.mock.lastCall?.[4]).toEqual({ candidate_snapshot_id: id(99), carrier: '新的承运商', operation: 'next_page' })
  expect(onAction.mock.lastCall?.[4]).not.toHaveProperty('cursor')
})

it('caps explicit selection at eight without silently truncating and sends ordinal text to server snapshot parser', async () => {
  const onAction = vi.fn(), user = userEvent.setup(); render(<WorkflowCard plan={plan} onAction={onAction} />)
  expect(screen.queryByLabelText('选择本页全部订单')).not.toBeInTheDocument()
  const checks = screen.getAllByRole('checkbox')
  for (const check of checks.slice(0, 8)) await user.click(check)
  expect(checks[8]).toBeDisabled(); expect(checks[9]).toBeDisabled()
  await user.click(checks[0]); expect(checks[8]).toBeEnabled()
  const reply = screen.getByLabelText('补充任务信息'); await user.type(reply, '1、3、4；6-8')
  await user.click(screen.getByRole('button', { name: '准备发货提案' }))
  expect(onAction.mock.lastCall?.[2]).toHaveLength(7)
  expect(onAction.mock.lastCall?.[3]).toContain('1、3、4；6-8')
})

it('uses verified queue product summaries only when both order number and id match', async () => {
  const orders = vi.fn().mockResolvedValue({ items: [{ order_id: id(4), order_no: 'ORDER-4', status: 'paid', currency: 'CNY', total_amount_minor: 1400, items: [{ product_id: id(40), name: '测试商品', quantity: 2, images: [] }] }, { order_id: id(500), order_no: 'ORDER-5', status: 'paid', currency: 'CNY', total_amount_minor: 100, items: [{ product_id: id(50), name: '错误映射商品', quantity: 1, images: [] }] }], has_more: false, next_cursor: null })
  render(<MerchantOrderPhotosProvider api={{ orders }} enabled><WorkflowCard plan={plan} onAction={vi.fn()} /></MerchantOrderPhotosProvider>)
  expect(await screen.findByText('测试商品 × 2')).toBeVisible()
  expect(screen.queryByText('错误映射商品 × 1')).not.toBeInTheDocument()
  expect(within(screen.getByRole('region', { name: '待发货订单选择表，可横向滚动' })).getAllByRole('row')).toHaveLength(11)
})

it('keeps a restored manual context in the established manual tracking flow until server capability changes it', () => {
  render(<WorkflowCard plan={{ ...plan, dispatch_context: { ...plan.dispatch_context!, tracking_mode: 'manual' } }} onAction={vi.fn()} />)
  expect(screen.queryByLabelText('模拟运单号')).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '准备发货提案' })).not.toBeInTheDocument()
  expect(screen.getByText('请提供承运商和运单号')).toBeVisible()
  expect(screen.getByText(/待补充：.*运单号/)).toBeVisible()
  expect(screen.getByRole('button', { name: '继续处理' })).toBeDisabled()
})

it('preserves a negative raw amendment without appending a generated positive preparation clause', async () => {
  const onAction = vi.fn(), user = userEvent.setup(); render(<WorkflowCard plan={plan} onAction={onAction} />)
  await user.click(screen.getByRole('checkbox', { name: '选择订单 4 ORDER-4' }))
  await user.type(screen.getByLabelText('补充任务信息'), '不要准备发货提案，先核对订单')
  await user.click(screen.getByRole('button', { name: '准备发货提案' }))
  expect(onAction.mock.lastCall?.[3]).toBe('不要准备发货提案，先核对订单')
  expect(onAction.mock.lastCall?.[2]).toEqual([{ kind: 'order', id: id(4), label: 'ORDER-4' }])
  expect(onAction.mock.lastCall?.[4]).toEqual({ candidate_snapshot_id: id(99), operation: 'prepare' })
})

it('serializes retained order four plus current-page order five through the strict durable client without an undefined optional label', async () => {
  const context = { ...plan.dispatch_context!, candidate_snapshot_id: id(98), candidates: [5, 6, 7, 8].map((value, index) => ({ order_id: id(value), order_no: `ORDER-${value}`, ordinal: index + 1 })), selected_order_ids: [id(4)], has_more: false, next_cursor: null }
  const requestId = id(87), sessionId = id(88), runId = id(89), traceId = id(86)
  const success = { status: 'success', session_id: sessionId, run_id: runId, trace_id: traceId, answer: '已准备订单 4 和 5 的发货提案', model_steps: 1, tool_calls: 1, replayed: false }
  const run = { session_id: sessionId, run_id: runId, trace_id: traceId, client_request_id: requestId, status: 'succeeded', started_at: '2026-10-25T00:00:00Z', completed_at: '2026-10-25T00:00:00Z', model_step_count: 1, tool_call_count: 1, failure_category: null, stage: 'succeeded', progress_sequence: 1, tool_name: null, cancel_requested: false, usage: null }
  const fetcher = vi.fn<typeof fetch>().mockImplementation(async input => new Response(JSON.stringify(String(input).endsWith('/result') ? success : run), { headers: { 'Content-Type': 'application/json' } }))
  const api = createApiClient({ fetcher }), user = userEvent.setup()
  let submitted: Promise<unknown> | undefined
  const onAction = vi.fn<WorkflowActionHandler>((workflow, _action, selection, reply, dispatchInput) => {
    submitted = api.query({ message: reply ?? '准备发货提案', client_request_id: requestId, ui_context: { version: 1, page: 'agent', workflow_id: workflow.id, selection, candidates: context.candidates.map(row => ({ kind: 'order', id: row.order_id, label: row.order_no })), filters: {}, truncated: false, dispatch_input: dispatchInput } }).catch(error => error)
  })
  render(<WorkflowCard plan={{ ...plan, dispatch_context: context }} onAction={onAction} />)
  await user.click(screen.getByRole('checkbox', { name: '选择订单 1 ORDER-5' }))
  await user.click(screen.getByRole('button', { name: '准备发货提案' }))
  expect(await submitted).toEqual(success)
  expect(fetcher).toHaveBeenCalledTimes(2)
  expect(fetcher.mock.calls[0][0]).toBe('/agent/requests')
  const body = JSON.parse(String(fetcher.mock.calls[0][1]?.body))
  expect(body.ui_context.selection).toEqual([{ kind: 'order', id: id(4) }, { kind: 'order', id: id(5), label: 'ORDER-5' }])
  expect(onAction.mock.lastCall?.[2][0]).not.toHaveProperty('label')
  expect(body.ui_context.dispatch_input).toEqual({ candidate_snapshot_id: id(98), operation: 'prepare' })
})
