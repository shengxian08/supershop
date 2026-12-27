import { act, renderHook, waitFor } from '@testing-library/react'
import { createElement } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { ApiClient } from '../api/client'
import type { ChatRequest, ChatSuccess, Run } from '../api/contracts'
import { ApiError } from '../api/errors'
import { useWorkspace } from './useWorkspace'
import { UiContextProvider, useUiContext } from '../context/UiContext'

const SESSION = '10000000-0000-4000-8000-000000000001'
const OTHER = '10000000-0000-4000-8000-000000000002'
const REQUEST = '40000000-0000-4000-8000-000000000001'
const success: ChatSuccess = { status: 'success', session_id: SESSION,
  run_id: '20000000-0000-4000-8000-000000000001', trace_id: '30000000-0000-4000-8000-000000000001',
  answer: '商品查询完成。', model_steps: 1, tool_calls: 1, replayed: false }
const run: Run = { session_id: SESSION, run_id: success.run_id, trace_id: success.trace_id,
  client_request_id: REQUEST, status: 'running', started_at: '2026-10-13T00:00:00Z', completed_at: null,
  model_step_count: 1, tool_call_count: 0, failure_category: null }

function deferred<T>() {
  let resolve!: (value: T) => void, reject!: (cause: unknown) => void
  const promise = new Promise<T>((accept, fail) => { resolve = accept; reject = fail })
  return { promise, resolve, reject }
}

function mockApi() {
  return {
    workflows: vi.fn<ApiClient['workflows']>(), workflow: vi.fn<ApiClient['workflow']>(),
    config: vi.fn<ApiClient['config']>(), health: vi.fn<ApiClient['health']>(),
    sessions: vi.fn<ApiClient['sessions']>().mockResolvedValue({ sessions: [], has_more: false, next_cursor: null }),
    deleteSession: vi.fn<ApiClient['deleteSession']>(),
    turns: vi.fn<ApiClient['turns']>().mockResolvedValue({ turns: [], has_more: false, next_cursor: null }),
    runs: vi.fn<ApiClient['runs']>().mockResolvedValue({ runs: [], has_more: false, next_offset: null }),
    chat: vi.fn<ApiClient['chat']>(), query: vi.fn<ApiClient['query']>(),
    requestStatus: vi.fn<ApiClient['requestStatus']>().mockRejectedValue(new ApiError(404)),
    requestInput: vi.fn<ApiClient['requestInput']>().mockRejectedValue(new ApiError(404)),
    purchaseOutcome: vi.fn<ApiClient['purchaseOutcome']>(),
    cancel: vi.fn<ApiClient['cancel']>(), result: vi.fn<ApiClient['result']>(),
  }
}

beforeEach(() => { window.history.replaceState(null, '', '/') })

describe('session deletion boundaries', () => {
  it('preserves a new conversation draft when deleting the previous conversation finishes late', async () => {
    window.history.replaceState(null, '', `/?session=${SESSION}`)
    const api = mockApi(), deletion = deferred<undefined>()
    api.deleteSession.mockReturnValue(deletion.promise)
    const { result } = renderHook(() => useWorkspace(api))
    let removing!: Promise<void>
    act(() => { removing = result.current.removeSession(SESSION) })
    act(() => { result.current.choose(null); result.current.setMessage('新的问题，保留这份草稿') })
    await act(async () => { deletion.resolve(undefined); await removing })
    expect(result.current.message).toBe('新的问题，保留这份草稿')
    expect(result.current.selected).toBeNull()
    expect(result.current.selectionVersion).toBe(1)
  })

  it('aborts a pending session deletion on unmount and ignores its late completion', async () => {
    window.history.replaceState(null, '', `/?session=${SESSION}`)
    const api = mockApi(), deletion = deferred<undefined>()
    api.deleteSession.mockReturnValue(deletion.promise)
    const { result, unmount } = renderHook(() => useWorkspace(api))
    let removing!: Promise<void>
    act(() => { removing = result.current.removeSession(SESSION) })
    const signal = api.deleteSession.mock.calls[0][1]
    unmount()
    window.history.replaceState(null, '', '/signed-out')
    await act(async () => { deletion.resolve(undefined); await removing })
    expect(signal?.aborted).toBe(true)
    expect(window.location.pathname).toBe('/signed-out')
    expect(api.sessions).toHaveBeenCalledTimes(1)
  })
})

it('marks only a locally sent request as fresh and clears the handoff marker on conversation selection', async () => {
  const api=mockApi(); api.query.mockResolvedValue(success)
  const {result}=renderHook(()=>useWorkspace(api))
  act(()=>result.current.setMessage('准备商品修改提案'))
  await act(async()=>{await result.current.send()})
  expect(result.current.localRequestId).toBe(api.query.mock.calls[0][0].client_request_id)
  act(()=>result.current.choose(OTHER))
  expect(result.current.localRequestId).toBeNull()
})

describe('submitted composer drafts', () => {
  it.each([SESSION, null])('starts a new conversation without selections from any previous page (session: %s)', async selected => {
    if (selected) window.history.replaceState(null, '', `/?session=${selected}`)
    const api = mockApi()
    api.query.mockResolvedValue(success)
    const { result } = renderHook(() => ({ state: useWorkspace(api), ui: useUiContext() }), {
      wrapper: ({ children }) => createElement(UiContextProvider, { initialPage: 'shop', children }),
    })
    const product = { kind: 'product' as const, id: OTHER, label: '耳机' }
    const order = { kind: 'order' as const, id: REQUEST, label: '我的订单' }
    act(() => result.current.ui.publish('shop', { selection: [product] }))
    act(() => { result.current.ui.activate('purchases'); result.current.ui.publish('purchases', { selection: [order] }) })
    const oldSnapshot = result.current.ui.snapshot()
    act(() => { result.current.ui.activate('agent'); result.current.state.choose(null) })
    expect(result.current.ui.snapshot()).toBeUndefined()
    expect(result.current.state.selected).toBeNull()
    for (const [page, entity] of [['shop', product], ['purchases', order]] as const) {
      act(() => { result.current.ui.activate(page); result.current.ui.publish(page, { selection: [entity] }) })
      expect(result.current.ui.snapshot()).toBeUndefined()
    }
    act(() => result.current.state.setMessage('你好，开始一个新问题'))
    await act(async () => { await result.current.state.send() })
    expect(api.query.mock.calls[0][0]).not.toHaveProperty('ui_context')
    expect(api.query.mock.calls[0][0]).not.toHaveProperty('session_id')
    expect(oldSnapshot?.selection).toEqual([order])
    act(() => result.current.ui.bind('shop', product))
    expect(result.current.ui.snapshot()?.selection).toEqual([product])
  })
  it('captures the selected effort for a new request and keeps it when retry options change', async () => {
    const api = mockApi(), response = deferred<ChatSuccess>(), retryResponse = deferred<ChatSuccess>()
    api.query.mockReturnValueOnce(response.promise).mockReturnValueOnce(retryResponse.promise)
    const { result } = renderHook(() => useWorkspace(api))
    act(() => result.current.setMessage('只查看耳机价格'))
    let sending!: Promise<void>
    act(() => { sending = result.current.send(undefined, { detailed: true, reasoningEffort: 'low' }) })
    const original = api.query.mock.calls[0][0]
    expect(original).toMatchObject({ message: '只查看耳机价格', response_mode: 'detailed', reasoning_effort: 'low' })
    await act(async () => { response.reject(new ApiError()); await sending })
    let retrying!: Promise<void>
    act(() => { retrying = result.current.send(result.current.retry!, { detailed: false, reasoningEffort: 'xhigh' }) })
    expect(api.query.mock.calls[1][0]).toEqual(original)
    await act(async () => { retryResponse.resolve(success); await retrying })
  })
  it('does not add the current effort to an explicit old request body', async () => {
    const api = mockApi(), response = deferred<ChatSuccess>()
    api.query.mockReturnValue(response.promise)
    const { result } = renderHook(() => useWorkspace(api))
    const original: ChatRequest = { message: '原查询', client_request_id: REQUEST }
    let sending!: Promise<void>
    act(() => { sending = result.current.send(original, { detailed: true, reasoningEffort: 'high' }) })
    expect(api.query.mock.calls[0][0]).toEqual(original)
    expect(api.query.mock.calls[0][0]).not.toHaveProperty('reasoning_effort')
    await act(async () => { response.resolve(success); await sending })
  })
  it('consumes business context before the response and retries its snapshot without clearing a newer selection', async () => {
    const api = mockApi(), response = deferred<ChatSuccess>(), retryResponse = deferred<ChatSuccess>()
    api.query.mockReturnValueOnce(response.promise).mockReturnValueOnce(retryResponse.promise)
    const { result } = renderHook(() => ({ state: useWorkspace(api), ui: useUiContext() }), {
      wrapper: ({ children }) => createElement(UiContextProvider, { initialPage: 'shop', children }),
    })
    const entity = { kind: 'product' as const, id: OTHER, label: '耳机' }
    act(() => { result.current.ui.publish('shop', { selection: [entity], candidates: [entity] }); result.current.state.setMessage('比较这个') })
    let sending!: Promise<void>
    act(() => { sending = result.current.state.send() })
    const original = api.query.mock.calls[0][0]
    expect(original.ui_context?.selection).toEqual([entity])
    expect(result.current.ui.context).toBeNull()
    expect(result.current.state.pending?.ui_context).toBe(original.ui_context)
    act(() => result.current.ui.publish('shop', { selection: [entity] }))
    expect(result.current.ui.snapshot()).toBeUndefined()
    act(() => { result.current.ui.activate('purchases'); result.current.ui.publish('purchases', { selection: [{ kind: 'order', id: REQUEST }] }) })
    await act(async () => { response.reject(new ApiError()); await sending })
    expect(result.current.ui.context?.selection).toEqual([{ kind: 'order', id: REQUEST }])
    let retrying!: Promise<void>
    act(() => { retrying = result.current.state.send(result.current.state.retry!) })
    expect(api.query.mock.calls[1][0]).toEqual(original)
    expect(api.query.mock.calls[1][0].ui_context?.page).toBe('shop')
    await act(async () => { retryResponse.resolve(success); await retrying })
    expect(result.current.ui.context?.selection).toEqual([{ kind: 'order', id: REQUEST }])
  })
  it('preserves selection on an empty or blocked send and consumes it only for the submitted message', async () => {
    const api = mockApi(), response = deferred<ChatSuccess>()
    api.query.mockReturnValue(response.promise)
    const { result } = renderHook(() => ({ state: useWorkspace(api), ui: useUiContext() }), {
      wrapper: ({ children }) => createElement(UiContextProvider, { initialPage: 'shop', children }),
    })
    const entity = { kind: 'product' as const, id: OTHER, label: '耳机' }
    act(() => result.current.ui.bind('shop', entity))
    await act(async () => { await result.current.state.send() })
    expect(api.query).not.toHaveBeenCalled()
    expect(result.current.ui.context?.selection).toEqual([entity])
    act(() => result.current.state.setMessage('查看这个商品'))
    let sending!: Promise<void>
    act(() => { sending = result.current.state.send() })
    expect(result.current.ui.context).toBeNull()
    act(() => result.current.ui.bind('shop', entity))
    await act(async () => { await result.current.state.send() })
    expect(api.query).toHaveBeenCalledOnce()
    expect(result.current.ui.context?.selection).toEqual([entity])
    await act(async () => { response.resolve(success); await sending })
    expect(result.current.ui.context?.selection).toEqual([entity])
  })
  it('clears a sent draft immediately while retaining the pending user message', async () => {
    const api = mockApi(), response = deferred<ChatSuccess>()
    api.query.mockReturnValue(response.promise)
    const { result } = renderHook(() => useWorkspace(api))
    act(() => result.current.setMessage('查看耳机详情'))
    let sending!: Promise<void>
    act(() => { sending = result.current.send(undefined, { detailed: true, taskMode: 'shopping' }) })
    expect(result.current.message).toBe('')
    expect(result.current.busy).toBe(true)
    expect(result.current.pending?.message).toBe('查看耳机详情')
    expect(api.query.mock.calls[0][0]).toMatchObject({ message: '查看耳机详情', response_mode: 'detailed', task_mode: 'shopping' })
    await act(async () => { response.resolve(success); await sending })
    expect(result.current.message).toBe('')
    expect(result.current.latest?.body.message).toBe('查看耳机详情')
  })

  it('restores a failed draft and retries an unknown outcome with the original request ID', async () => {
    const api = mockApi(), response = deferred<ChatSuccess>(), retryResponse = deferred<ChatSuccess>()
    api.query.mockReturnValueOnce(response.promise).mockReturnValueOnce(retryResponse.promise)
    const { result } = renderHook(() => useWorkspace(api))
    act(() => result.current.setMessage('帮我购买一件耳机'))
    let sending!: Promise<void>
    act(() => { sending = result.current.send() })
    expect(result.current.message).toBe('')
    const original = api.query.mock.calls[0][0]
    await act(async () => { response.reject(new ApiError()); await sending })
    expect(result.current.message).toBe(original.message)
    expect(result.current.retry).toEqual(original)
    let retrying!: Promise<void>
    act(() => { retrying = result.current.send(result.current.retry!) })
    expect(result.current.message).toBe('')
    expect(api.query.mock.calls[1][0]).toEqual(original)
    await act(async () => { retryResponse.resolve(success); await retrying })
  })

  it.each(['success', 'failure'] as const)('preserves a newer draft when the previous response ends in %s', async outcome => {
    const api = mockApi(), response = deferred<ChatSuccess>()
    api.query.mockReturnValue(response.promise)
    const { result } = renderHook(() => useWorkspace(api))
    act(() => result.current.setMessage('原始问题'))
    let sending!: Promise<void>
    act(() => { sending = result.current.send() })
    expect(result.current.message).toBe('')
    // Re-entering the same text is still a new draft owned by the user.
    act(() => result.current.setMessage(outcome === 'success' ? '原始问题' : '另一个问题'))
    await act(async () => {
      if (outcome === 'success') response.resolve(success)
      else response.reject(new ApiError())
      await sending
    })
    expect(result.current.message).toBe(outcome === 'success' ? '原始问题' : '另一个问题')
  })

  it('preserves an unrelated draft when a product action sends its own request', async () => {
    const api = mockApi(), response = deferred<ChatSuccess>()
    api.query.mockReturnValue(response.promise)
    const { result } = renderHook(() => useWorkspace(api))
    act(() => result.current.setMessage('还没有发送的问题'))
    const purchase: ChatRequest = { message: '购买 SKU-01 1 件', client_request_id: REQUEST }
    let sending!: Promise<void>
    act(() => { sending = result.current.send(purchase) })
    expect(result.current.message).toBe('还没有发送的问题')
    expect(result.current.pending).toEqual(purchase)
    await act(async () => { response.reject(new ApiError()); await sending })
    expect(result.current.message).toBe('还没有发送的问题')
    expect(result.current.retry).toEqual(purchase)
  })

  it('never puts a product action into an empty composer after an unknown outcome or retry', async () => {
    const api = mockApi(), response = deferred<ChatSuccess>(), retryResponse = deferred<ChatSuccess>()
    api.query.mockReturnValueOnce(response.promise).mockReturnValueOnce(retryResponse.promise)
    const { result } = renderHook(() => useWorkspace(api))
    const purchase: ChatRequest = { message: '购买 SKU-01 1 件', client_request_id: REQUEST }
    let sending!: Promise<void>
    act(() => { sending = result.current.send(purchase) })
    await act(async () => { response.reject(new ApiError()); await sending })
    expect(result.current.message).toBe('')
    expect(result.current.retry).toEqual(purchase)
    let retrying!: Promise<void>
    act(() => { retrying = result.current.send(result.current.retry!) })
    expect(api.query.mock.calls[1][0]).toEqual(purchase)
    await act(async () => { retryResponse.reject(new ApiError()); await retrying })
    expect(result.current.message).toBe('')
    expect(result.current.retry).toEqual(purchase)
  })

  it('does not restore a cancelled message or use its request ID for a fresh retry', async () => {
    const api = mockApi(), response = deferred<ChatSuccess>()
    api.query.mockImplementation((body, _signal, receive) => {
      receive?.({ ...run, client_request_id: body.client_request_id })
      return response.promise
    })
    api.cancel.mockImplementation(async requestId => ({ ...run, client_request_id: requestId,
      status: 'interrupted', cancel_requested: true, progress_sequence: 2 }))
    const { result } = renderHook(() => useWorkspace(api))
    act(() => result.current.setMessage('取消这次查询'))
    let sending!: Promise<void>
    act(() => { sending = result.current.send() })
    expect(result.current.message).toBe('')
    await act(async () => { await result.current.cancel() })
    expect(result.current.cancelled).toBe(true)
    expect(result.current.message).toBe('')
    expect(result.current.retry?.message).toBe('取消这次查询')
    expect(result.current.retry?.client_request_id).not.toBe(api.query.mock.calls[0][0].client_request_id)
    await act(async () => { response.reject(new ApiError()); await sending })
    expect(result.current.message).toBe('')
  })

  it('does not restore a previous conversation draft after changing sessions', async () => {
    const api = mockApi(), response = deferred<ChatSuccess>()
    api.query.mockReturnValue(response.promise)
    const { result } = renderHook(() => useWorkspace(api))
    act(() => result.current.setMessage('上一段对话的消息'))
    let sending!: Promise<void>
    act(() => { sending = result.current.send() })
    expect(result.current.message).toBe('')
    act(() => result.current.choose(OTHER))
    act(() => result.current.setMessage('新的对话草稿'))
    await act(async () => { response.reject(new ApiError()); await sending })
    expect(result.current.selected).toBe(OTHER)
    expect(result.current.message).toBe('新的对话草稿')
    expect(result.current.retry).toBeNull()
  })

  it('keeps a newer draft when purchase recovery clears a previously failed request', async () => {
    const api = mockApi(), response = deferred<ChatSuccess>()
    api.query.mockImplementation((body, _signal, receive) => {
      receive?.({ ...run, client_request_id: body.client_request_id, status: 'failed' })
      return response.promise
    })
    const { result } = renderHook(() => useWorkspace(api))
    act(() => result.current.setMessage('购买耳机一件'))
    let sending!: Promise<void>
    act(() => { sending = result.current.send() })
    await act(async () => { response.reject(new ApiError()); await sending })
    await waitFor(() => expect(result.current.busy).toBe(false))
    act(() => result.current.setMessage('查询订单物流'))
    act(() => result.current.markPurchaseRecovered(api.query.mock.calls[0][0].client_request_id))
    expect(result.current.message).toBe('查询订单物流')
    expect(result.current.retry).toBeNull()
  })
})
