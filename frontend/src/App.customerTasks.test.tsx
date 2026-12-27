import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { App } from './App'
import type { ApiClient } from './api/client'
import { ApiError } from './api/client'
import type { ChatSuccess, Turn } from './api/contracts'
import { parsePresentation } from './api/presentation'
import type { TaskMode } from './api/taskOutcome'
import { customerTaskData, observedAt, taskSnapshot } from './test/customerTaskFixtures'

const sessionId = '10000000-0000-4000-8000-000000000001'
const otherSessionId = '10000000-0000-4000-8000-000000000002'
const runId = '20000000-0000-4000-8000-000000000001'
const olderRunId = '20000000-0000-4000-8000-000000000002'
const traceId = '30000000-0000-4000-8000-000000000001'
const presentation = (taskMode: TaskMode) => parsePresentation(taskSnapshot('agent_task', { ...customerTaskData, task_mode: taskMode }))
const success = (taskMode: TaskMode): ChatSuccess => ({ status: 'success', session_id: sessionId, run_id: runId,
  trace_id: traceId, answer: '已完成当前查询。', model_steps: 1, tool_calls: 1, replayed: false, presentation: presentation(taskMode) })
const turn = (taskMode: TaskMode, completedAt = observedAt, id = runId): Turn => ({ run_id: id, completed_at: completedAt,
  messages: [{ role: 'user', content: `${taskMode} 的历史问题` }, { role: 'assistant', content: `${taskMode} 的历史回答` }], presentation: presentation(taskMode) })

function mockApi() {
  const chat = vi.fn<ApiClient['chat']>().mockResolvedValue(success('shopping'))
  return {
    config: vi.fn<ApiClient['config']>().mockResolvedValue({ environment: 'demo', provider: 'deterministic', deterministic: true, notice: '演示数据' }),
    health: vi.fn<ApiClient['health']>().mockResolvedValue(true),
    sessions: vi.fn<ApiClient['sessions']>().mockResolvedValue({ sessions: [], has_more: false, next_cursor: null }),
    workflows: vi.fn<ApiClient['workflows']>(), workflow: vi.fn<ApiClient['workflow']>(),
    deleteSession: vi.fn<ApiClient['deleteSession']>().mockResolvedValue(undefined),
    turns: vi.fn<ApiClient['turns']>().mockResolvedValue({ turns: [], has_more: false, next_cursor: null }),
    runs: vi.fn<ApiClient['runs']>().mockResolvedValue({ runs: [], has_more: false, next_offset: null }),
    chat, query: vi.fn<ApiClient['query']>().mockImplementation((body, signal) => chat(body, signal)),
    requestStatus: vi.fn<ApiClient['requestStatus']>().mockRejectedValue(new ApiError(404)),
    requestInput: vi.fn<ApiClient['requestInput']>().mockRejectedValue(new ApiError(404)),
    result: vi.fn<ApiClient['result']>().mockResolvedValue(success('shopping')),
    cancel: vi.fn<ApiClient['cancel']>().mockRejectedValue(new ApiError(404)),
    purchaseOutcome: vi.fn<ApiClient['purchaseOutcome']>().mockResolvedValue({ order_id: null }),
  }
}
beforeEach(() => { window.history.replaceState(null, '', '/'); window.localStorage.clear(); window.innerWidth = 1440 })

describe('automatic customer task direction', () => {
  it('defaults to automatic recognition and reports the actual server direction without overriding the next request', async () => {
    const api = mockApi(), user = userEvent.setup()
    render(<App api={api} embedded portfolio persona="customer" />)
    const mode = screen.getByRole('combobox', { name: '任务方向' })
    expect(screen.getByRole('option', { name: '自动识别' })).toBeVisible()
    expect(mode).toHaveValue('')
    await user.type(screen.getByRole('textbox', { name: '消息' }), '帮我选通勤耳机{Enter}')
    await waitFor(() => expect(api.chat).toHaveBeenCalledOnce())
    expect(api.chat.mock.calls[0][0]).not.toHaveProperty('task_mode')
    expect(await screen.findByLabelText('当前任务方向')).toHaveTextContent('当前方向：选购')
    expect(screen.queryByRole('region', { name: '本轮结果与下一步' })).not.toBeInTheDocument()
    expect(mode).toHaveValue('')
    api.chat.mockResolvedValue({ ...success('aftersales'), run_id: olderRunId })
    await user.type(screen.getByRole('textbox', { name: '消息' }), '帮我退货{Enter}')
    await waitFor(() => expect(api.chat).toHaveBeenCalledTimes(2))
    expect(api.chat.mock.calls[1][0]).not.toHaveProperty('task_mode')
    expect(await screen.findByLabelText('当前任务方向')).toHaveTextContent('当前方向：售后')
    expect(mode).toHaveValue('')
  })

  it('restores the latest history direction on refresh while keeping recognition automatic', async () => {
    window.history.replaceState(null, '', `/?session=${sessionId}`)
    const api = mockApi(), user = userEvent.setup()
    api.turns.mockResolvedValue({ turns: [turn('aftersales'), turn('shopping', '2026-10-09T02:00:00Z', olderRunId)], has_more: false, next_cursor: null })
    const view = render(<App api={api} embedded persona="customer" />)
    expect(await screen.findByLabelText('当前任务方向')).toHaveTextContent('当前方向：售后')
    await user.selectOptions(screen.getByRole('combobox', { name: '任务方向' }), 'shopping')
    view.unmount()
    render(<App api={api} embedded persona="customer" />)
    expect(await screen.findByLabelText('当前任务方向')).toHaveTextContent('当前方向：售后')
    expect(screen.getByRole('combobox', { name: '任务方向' })).toHaveValue('')
    await user.type(screen.getByRole('textbox', { name: '消息' }), '继续处理这个订单{Enter}')
    await waitFor(() => expect(api.chat).toHaveBeenCalledOnce())
    expect(api.chat.mock.calls[0][0]).not.toHaveProperty('task_mode')
  })

  it('preserves an explicit choice when the first sent message creates its session ID', async () => {
    const api = mockApi(), user = userEvent.setup()
    api.chat.mockResolvedValue(success('aftersales'))
    render(<App api={api} embedded persona="customer" />)
    await user.selectOptions(screen.getByRole('combobox', { name: '任务方向' }), 'aftersales')
    await user.type(screen.getByRole('textbox', { name: '消息' }), '帮我核对订单{Enter}')
    await screen.findByText('已完成当前查询。')
    expect(api.chat.mock.calls[0][0].task_mode).toBe('aftersales')
    expect(window.location.search).toContain(`session=${sessionId}`)
    expect(screen.getByRole('combobox', { name: '任务方向' })).toHaveValue('aftersales')
    await user.type(screen.getByRole('textbox', { name: '消息' }), '继续查询{Enter}')
    await waitFor(() => expect(api.chat).toHaveBeenCalledTimes(2))
    expect(api.chat.mock.calls[1][0].task_mode).toBe('aftersales')
  })

  it.each([false, true])('starts a new conversation with automatic task direction (workbench=%s)', async workbench => {
    const api = mockApi(), user = userEvent.setup()
    render(<App api={api} embedded portfolio persona="customer" workbench={workbench ? { accountName: '顾客', storeName: '测试店铺', onTasks: vi.fn(), onSwitchIdentity: vi.fn() } : undefined} />)
    if (!workbench) await user.selectOptions(screen.getByRole('combobox', { name: '任务方向' }), 'aftersales')
    await user.click(screen.getByRole('button', { name: '新建会话' }))
    if (workbench) expect(screen.queryByRole('button', { name: /^任务方向：/ })).not.toBeInTheDocument()
    else expect(screen.getByRole('combobox', { name: '任务方向' })).toHaveValue('')
    expect(screen.queryByLabelText('当前任务方向')).not.toBeInTheDocument()
    await user.type(screen.getByRole('textbox', { name: '消息' }), '搜索耳机{Enter}')
    await waitFor(() => expect(api.chat).toHaveBeenCalledOnce())
    expect(api.chat.mock.calls[0][0]).not.toHaveProperty('task_mode')
  })

  it('clears a manual choice on session selection and shows that conversation direction', async () => {
    const api = mockApi(), user = userEvent.setup()
    api.sessions.mockResolvedValue({ sessions: [{ session_id: otherSessionId, title: '售后会话', status: 'active', created_at: observedAt,
      updated_at: observedAt, last_activity_at: observedAt, version: 1 }], has_more: false, next_cursor: null })
    api.turns.mockResolvedValue({ turns: [turn('aftersales')], has_more: false, next_cursor: null })
    render(<App api={api} embedded persona="customer" />)
    await user.selectOptions(screen.getByRole('combobox', { name: '任务方向' }), 'shopping')
    await user.click(await screen.findByRole('button', { name: `打开会话 ${otherSessionId}` }))
    expect(await screen.findByLabelText('当前任务方向')).toHaveTextContent('当前方向：售后')
    expect(screen.getByRole('combobox', { name: '任务方向' })).toHaveValue('')
    await user.type(screen.getByRole('textbox', { name: '消息' }), '补充原因：商品损坏{Enter}')
    await waitFor(() => expect(api.chat).toHaveBeenCalledOnce())
    expect(api.chat.mock.calls[0][0]).toMatchObject({ session_id: otherSessionId })
    expect(api.chat.mock.calls[0][0]).not.toHaveProperty('task_mode')
  })

  it('resets explicit direction when browser navigation changes the selected conversation', async () => {
    window.history.replaceState(null, '', `/?session=${sessionId}`)
    const api = mockApi(), user = userEvent.setup()
    api.turns.mockImplementation(async id => ({ turns: [turn(id === sessionId ? 'shopping' : 'aftersales')], has_more: false, next_cursor: null }))
    render(<App api={api} embedded persona="customer" />)
    expect(await screen.findByLabelText('当前任务方向')).toHaveTextContent('当前方向：选购')
    await user.selectOptions(screen.getByRole('combobox', { name: '任务方向' }), 'shopping')
    window.history.replaceState(null, '', `/?session=${otherSessionId}`)
    fireEvent.popState(window)
    expect(await screen.findByLabelText('当前任务方向')).toHaveTextContent('当前方向：售后')
    expect(screen.getByRole('combobox', { name: '任务方向' })).toHaveValue('')
  })

  it('does not let paging older task history replace the current direction', async () => {
    window.history.replaceState(null, '', `/?session=${sessionId}`)
    const api = mockApi(), user = userEvent.setup()
    api.turns.mockImplementation(async (_id, cursor) => cursor
      ? { turns: [turn('aftersales', '2026-10-09T02:00:00Z', olderRunId)], has_more: false, next_cursor: null }
      : { turns: [turn('shopping')], has_more: true, next_cursor: 'older' })
    render(<App api={api} embedded persona="customer" />)
    expect(await screen.findByLabelText('当前任务方向')).toHaveTextContent('当前方向：选购')
    await user.click(screen.getByRole('button', { name: '加载更多历史' }))
    await screen.findByText('aftersales 的历史回答')
    expect(screen.getByLabelText('当前任务方向')).toHaveTextContent('当前方向：选购')
  })
})
