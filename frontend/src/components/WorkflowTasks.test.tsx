import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import { ConversationWorkflow, WorkflowCard, WorkflowTasks } from './WorkflowTasks'
import type { ApiClient } from '../api/client'
import type { WorkflowPlan } from '../api/interaction'
import { ApiError } from '../api/errors'

const ID = '10000000-0000-4000-8000-000000000001'
const plan: WorkflowPlan = { version: 1, id: ID, title: '比较商品并准备购物车', status: 'needs_input', choices: [{ kind: 'product', id: ID, label: '耳机' }], clarification: '请选择要比较的商品',
  steps: [{ id: 'search', title: '查找候选商品', kind: 'search', status: 'completed', missing_fields: [] }, { id: 'compare', title: '比较候选', kind: 'compare', status: 'needs_input', missing_fields: ['商品'], action: { kind: 'resume', target: 'workflow' } }] }

it('shows real step states and continues the same task with explicit candidate selection', async () => {
  const onAction = vi.fn(), user = userEvent.setup()
  render(<WorkflowCard plan={plan} onAction={onAction} />)
  expect(screen.getByRole('region', { name: '任务结果与下一步' })).toBeVisible()
  expect(screen.getByText('已完成')).toBeVisible()
  expect(screen.getByText('请选择要比较的商品')).toBeVisible()
  await user.click(screen.getByRole('checkbox', { name: '耳机' }))
  await user.click(screen.getByRole('button', { name: '继续处理' }))
  expect(onAction).toHaveBeenCalledWith(plan, { kind: 'resume', target: 'workflow' }, plan.choices)
  expect(screen.queryByRole('button', { name: /撤销交易/ })).not.toBeInTheDocument()
})

it('opens the original proposal and routes refund recovery to the business page', async () => {
  const onAction = vi.fn(), user = userEvent.setup()
  const value: WorkflowPlan = { ...plan, status: 'needs_confirmation', choices: [], steps: [
    { id: 'proposal', title: '购物车修改', kind: 'cart_change', status: 'needs_confirmation', missing_fields: [], proposal: { kind: 'cart', proposal_id: ID } },
    { id: 'refund', title: '退款核查', kind: 'refund_recovery', status: 'needs_input', missing_fields: [], action: { kind: 'aftersale', target: 'merchant-aftersales', entity_id: ID } },
  ] }
  render(<WorkflowCard plan={value} onAction={onAction} />)
  await user.click(screen.getByRole('button', { name: '查看原提案' }))
  expect(onAction).toHaveBeenLastCalledWith(value, { kind: 'proposal', target: 'cart', entity_id: ID }, [])
  await user.click(screen.getByRole('button', { name: '查看售后详情' }))
  expect(onAction).toHaveBeenLastCalledWith(value, value.steps[1].action, [])
})

it.each(['unrecognized_internal_key', 'constructor', 'toString'])('shows readable Chinese missing information and safely handles unknown field %s', unknown => {
  const fields = ['carrier', 'tracking_number', 'reason', 'quantity', 'product_id', 'order_id', 'budget', unknown]
  render(<WorkflowCard plan={{ ...plan, steps: [{ id: 'details', title: '补充申请信息', kind: 'aftersale_request', status: 'needs_input', missing_fields: fields }] }} />)
  expect(screen.getByText('待补充：快递公司、运单号、申请原因、数量、具体商品、具体订单、预算、补充信息')).toBeVisible()
  for (const field of fields) expect(screen.queryByText(new RegExp(field))).not.toBeInTheDocument()
})

it('loads identity-scoped tasks and opens the fresh detail before continuing', async () => {
  const user = userEvent.setup(), onAction = vi.fn()
  const workflows = vi.fn().mockResolvedValue({ items: [plan], has_more: false, next_cursor: null })
  const workflow = vi.fn().mockResolvedValue({ ...plan, status: 'completed', summary: '已核对全部结果', choices: [] })
  const api = { workflows, workflow } as unknown as ApiClient
  render(<WorkflowTasks api={api} onAction={onAction} refresh={0} />)
  const card = await screen.findByRole('article', { name: plan.title })
  await user.click(within(card).getByRole('button', { name: '更新任务状态' }))
  await screen.findByText('已核对全部结果')
  await waitFor(() => expect(workflow).toHaveBeenCalledWith(ID, expect.any(AbortSignal)))
  expect(workflows).toHaveBeenCalledOnce()
})

it.each([403, 404])('removes an inaccessible workflow after detail refresh returns %s', async status => {
  const user = userEvent.setup(), onAction = vi.fn()
  const api = { workflows: vi.fn().mockResolvedValue({ items: [plan], has_more: false, next_cursor: null }), workflow: vi.fn().mockRejectedValue(new ApiError(status)) } as unknown as ApiClient
  render(<WorkflowTasks api={api} onAction={onAction} refresh={0} />)
  const card = await screen.findByRole('article', { name: plan.title })
  await user.click(within(card).getByRole('button', { name: '更新任务状态' }))
  await screen.findByRole('alert')
  expect(screen.queryByRole('article', { name: plan.title })).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '继续处理' })).not.toBeInTheDocument()
})

it('clears retained task data when a list refresh loses access', async () => {
  const user = userEvent.setup()
  const api = { workflows: vi.fn().mockResolvedValueOnce({ items: [plan], has_more: false, next_cursor: null }).mockRejectedValue(new ApiError(403)), workflow: vi.fn() } as unknown as ApiClient
  render(<WorkflowTasks api={api} onAction={vi.fn()} refresh={0} />)
  await screen.findByRole('article', { name: plan.title })
  await user.click(screen.getByRole('button', { name: '刷新任务' }))
  await screen.findByRole('alert')
  expect(screen.queryByRole('article', { name: plan.title })).not.toBeInTheDocument()
})

it.each([401, 403, 404])('keeps denied conversation task data hidden after a later network failure (%s)', async status => {
  const workflow = vi.fn().mockResolvedValueOnce(plan)
    .mockRejectedValueOnce(new ApiError(status)).mockRejectedValueOnce(new ApiError(503))
    .mockResolvedValueOnce({ ...plan, title: '任务访问已恢复' })
  const api = { workflow } as unknown as ApiClient
  const props = { api, plan, disabled: false, onAction: vi.fn() }
  const { rerender } = render(<ConversationWorkflow {...props} refresh={0} />)
  await waitFor(() => expect(screen.getByRole('button', { name: '更新任务状态' })).toBeEnabled())
  rerender(<ConversationWorkflow {...props} refresh={1} />)
  await screen.findByRole('alert')
  expect(screen.queryByRole('article', { name: plan.title })).not.toBeInTheDocument()
  rerender(<ConversationWorkflow {...props} refresh={2} />)
  await waitFor(() => expect(workflow).toHaveBeenCalledTimes(3))
  await screen.findByRole('alert')
  expect(screen.queryByRole('article', { name: plan.title })).not.toBeInTheDocument()
  rerender(<ConversationWorkflow {...props} refresh={3} />)
  expect(await screen.findByRole('article', { name: '任务访问已恢复' })).toBeVisible()
})

it.each([401, 403, 404])('does not restore an inaccessible task from an older in-flight list (%s)', async status => {
  let resolveList!: (value: { items: WorkflowPlan[]; has_more: boolean; next_cursor: null }) => void
  const delayed = new Promise<{ items: WorkflowPlan[]; has_more: boolean; next_cursor: null }>(resolve => { resolveList = resolve })
  const workflows = vi.fn().mockResolvedValueOnce({ items: [plan], has_more: false, next_cursor: null }).mockReturnValueOnce(delayed)
  const api = { workflows, workflow: vi.fn().mockRejectedValue(new ApiError(status)) } as unknown as ApiClient
  const user = userEvent.setup()
  render(<WorkflowTasks api={api} onAction={vi.fn()} refresh={0} />)
  const card = await screen.findByRole('article', { name: plan.title })
  await user.click(screen.getByRole('button', { name: '刷新任务' }))
  await user.click(within(card).getByRole('button', { name: '更新任务状态' }))
  await screen.findByRole('alert')
  expect(screen.queryByRole('article', { name: plan.title })).not.toBeInTheDocument()
  await act(async () => { resolveList({ items: [plan], has_more: false, next_cursor: null }); await delayed })
  expect(screen.queryByRole('article', { name: plan.title })).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: '刷新任务' })).toBeEnabled()
})

it('clears all previously loaded task facts after a forbidden detail response', async () => {
  const other = { ...plan, id: '10000000-0000-4000-8000-000000000002', title: '另一个商家任务' }
  const api = { workflows: vi.fn().mockResolvedValue({ items: [plan, other], has_more: false, next_cursor: null }), workflow: vi.fn().mockRejectedValue(new ApiError(403)) } as unknown as ApiClient
  const user = userEvent.setup()
  render(<WorkflowTasks api={api} onAction={vi.fn()} refresh={0} />)
  const card = await screen.findByRole('article', { name: plan.title })
  await user.click(within(card).getByRole('button', { name: '更新任务状态' }))
  await screen.findByRole('alert')
  expect(screen.queryByRole('article')).not.toBeInTheDocument()
})
