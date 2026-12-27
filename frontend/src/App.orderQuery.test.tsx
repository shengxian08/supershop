import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { App } from './App'
import type { ApiClient } from './api/client'
import { ApiError } from './api/client'
import type { ChatSuccess, Run, Turn } from './api/contracts'
import type { Presentation } from './api/presentation'
import type { WorkflowPlan } from './api/interaction'
import { headphoneOrders, orderQueryPresentation, orderQueryTask, orderQueryWorkflow, queryAt } from './test/orderQueryFixtures'

const sessionId = '10000000-0000-4000-8000-000000000081'
const runId = '20000000-0000-4000-8000-000000000081'
const answer = '耳机查询完成。订单号 EC-HEAD-81，待发货。订单号 EC-HEAD-82，已发货。'
function mockApi(presentation: Presentation, workflow = orderQueryWorkflow(), answerText = answer) {
  const result: ChatSuccess = { status: 'success', session_id: sessionId, run_id: runId, trace_id: runId, answer: answerText,
    model_steps: 2, tool_calls: 3, replayed: false, presentation }
  const turn: Turn = { run_id: runId, completed_at: queryAt, presentation, messages: [
    { role: 'user', content: '查询我的耳机订单和物流到哪里了' }, { role: 'assistant', content: answerText },
  ] }
  const run: Run = { session_id: sessionId, run_id: runId, trace_id: runId, client_request_id: runId, status: 'succeeded',
    started_at: queryAt, completed_at: queryAt, model_step_count: 2, tool_call_count: 3, failure_category: null, workflow }
  const chat = vi.fn<ApiClient['chat']>().mockResolvedValue(result)
  return {
    config: vi.fn<ApiClient['config']>().mockResolvedValue({ environment: 'demo', provider: 'deterministic', deterministic: true, notice: '演示数据' }),
    health: vi.fn<ApiClient['health']>().mockResolvedValue(true),
    sessions: vi.fn<ApiClient['sessions']>().mockResolvedValue({ sessions: [], has_more: false, next_cursor: null }),
    workflows: vi.fn<ApiClient['workflows']>(), workflow: vi.fn<ApiClient['workflow']>().mockResolvedValue(workflow),
    deleteSession: vi.fn<ApiClient['deleteSession']>().mockResolvedValue(undefined),
    turns: vi.fn<ApiClient['turns']>().mockResolvedValue({ turns: [turn], has_more: false, next_cursor: null }),
    runs: vi.fn<ApiClient['runs']>().mockResolvedValue({ runs: [run], has_more: false, next_offset: null }),
    chat, query: vi.fn<ApiClient['query']>().mockImplementation((body, signal) => chat(body, signal)),
    requestStatus: vi.fn<ApiClient['requestStatus']>().mockRejectedValue(new ApiError(404)),
    requestInput: vi.fn<ApiClient['requestInput']>().mockRejectedValue(new ApiError(404)),
    result: vi.fn<ApiClient['result']>().mockResolvedValue(result), cancel: vi.fn<ApiClient['cancel']>().mockRejectedValue(new ApiError(404)),
    purchaseOutcome: vi.fn<ApiClient['purchaseOutcome']>().mockResolvedValue({ order_id: null }),
  }
}
beforeEach(() => { window.history.replaceState(null, '', `/?session=${sessionId}`); window.localStorage.clear(); window.innerWidth = 1440 })

describe('direct order query conversation presentation', () => {
  it('shows a historical query as one scoped table and hides duplicate answer facts and obsolete choose-one progress', async () => {
    const api = mockApi(orderQueryPresentation())
    render(<App api={api} embedded persona="customer" />)
    await screen.findByRole('table', { name: '订单与物流查询结果' })
    await waitFor(() => expect(api.workflow).toHaveBeenCalledOnce())
    expect(screen.getAllByText(headphoneOrders[0].order_no)).toHaveLength(1)
    expect(screen.queryByText(answer)).not.toBeInTheDocument()
    expect(screen.queryByRole('article', { name: '查询耳机订单及物流' })).not.toBeInTheDocument()
    expect(screen.queryByText(/选择一笔订单/)).not.toBeInTheDocument()
    expect(screen.queryByRole('region', { name: '任务核查结果' })).not.toBeInTheDocument()
    expect(api.query).not.toHaveBeenCalled()
  })

  it('uses the same one-table presentation for a fresh response', async () => {
    window.history.replaceState(null, '', '/')
    const api = mockApi(orderQueryPresentation()), user = userEvent.setup()
    api.turns.mockResolvedValue({ turns: [], has_more: false, next_cursor: null })
    render(<App api={api} embedded persona="customer" />)
    await user.type(screen.getByRole('textbox', { name: '消息' }), '查询我的耳机订单和物流到哪里了{Enter}')
    await screen.findByRole('table', { name: '订单与物流查询结果' })
    expect(screen.getAllByRole('table')).toHaveLength(1)
    expect(screen.queryByText(answer)).not.toBeInTheDocument()
    expect(api.chat).toHaveBeenCalledOnce()
  })

  it.each([
    { answer_origin: 'grounded', next_question: null },
    { answer_origin: 'grounded', next_question: 'order' },
    { answer_origin: 'legacy', next_question: null },
    {},
  ])('preserves explicit order ambiguity despite verified candidate facts: %j', async evidence => {
    const question = '请确认想继续查询哪一笔订单的物流。'
    const data = orderQueryPresentation()
    data.blocks[1] = { kind: 'agent_task', data: { ...orderQueryTask, ...evidence, outcome: 'needs_input', clarification_fields: ['order'], summary: question } }
    const api = mockApi(data, orderQueryWorkflow(), `${answer}\n\n${question}`)
    render(<App api={api} embedded persona="customer" />)
    const workflow = await screen.findByRole('article', { name: '查询耳机订单及物流' })
    expect(workflow).toBeVisible()
    expect(screen.getAllByText(question).length).toBeGreaterThan(0)
    expect(screen.getByRole('region', { name: '任务核查结果' })).toHaveTextContent('请补充订单号')
    expect(screen.getAllByRole('checkbox')).toHaveLength(2)
    expect(api.query).not.toHaveBeenCalled()
  })

  it('keeps asynchronous workflow permission errors visible even when its resolved read-only checklist is hidden', async () => {
    const api = mockApi(orderQueryPresentation())
    api.workflow.mockRejectedValue(new ApiError(403))
    render(<App api={api} embedded persona="customer" />)
    expect(await screen.findByRole('alert')).toHaveTextContent('任务状态暂时无法更新')
    expect(screen.getByRole('table')).toBeVisible()
    expect(screen.queryByRole('article', { name: '查询耳机订单及物流' })).not.toBeInTheDocument()
  })

  it.each(['aftersale_request', 'dispatch', 'cart_change'] as const)('preserves %s mixed workflows, their original answer and confirmation actions', async kind => {
    const workflow = orderQueryWorkflow()
    workflow.status = 'needs_confirmation'
    workflow.steps.push({ id: 'write', kind, title: '核对后确认操作', status: 'needs_confirmation', missing_fields: [],
      proposal: { kind: kind === 'aftersale_request' ? 'aftersale' : kind === 'dispatch' ? 'dispatch' : 'cart', proposal_id: runId } })
    const api = mockApi(orderQueryPresentation(), workflow)
    render(<App api={api} embedded persona="customer" />)
    expect(await screen.findByRole('article', { name: workflow.title })).toHaveTextContent('核对后确认操作')
    expect(screen.getByText(answer)).toBeVisible()
    expect(screen.getByRole('button', { name: '查看原提案' })).toBeVisible()
    expect(screen.queryByRole('table')).not.toBeInTheDocument()
  })

  it('retains genuine clarification when its missing evidence cannot be resolved from selected orders', async () => {
    const data = orderQueryPresentation(), workflow = orderQueryWorkflow()
    data.blocks[1] = { kind: 'agent_task', data: { ...orderQueryTask, outcome: 'needs_input', clarification_fields: ['reason'], facts: [] } }
    workflow.steps[1].missing_fields = ['reason']
    const api = mockApi(data, workflow)
    render(<App api={api} embedded persona="customer" />)
    expect(await screen.findByRole('article', { name: workflow.title })).toBeVisible()
    expect(screen.getByText(answer)).toBeVisible()
    expect(screen.getByRole('region', { name: '任务核查结果' })).toHaveTextContent('请补充售后原因')
    expect(screen.queryByRole('table')).not.toBeInTheDocument()
  })

  it('shows a current workflow that changes into an unresolved or write flow during its refresh', async () => {
    const api = mockApi(orderQueryPresentation())
    const current: WorkflowPlan = { ...orderQueryWorkflow(), status: 'failed', steps: [{ id: 'tracking', kind: 'tracking', title: '读取物流失败', status: 'failed', missing_fields: [] }] }
    api.workflow.mockResolvedValue(current)
    render(<App api={api} embedded persona="customer" />)
    await waitFor(() => expect(screen.getByRole('article', { name: current.title })).toHaveTextContent('读取物流失败'))
  })
})
