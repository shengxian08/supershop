import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, expect, it, vi } from 'vitest'
import { createRef } from 'react'
import { App, type ChatHandle } from './App'
import { ApiError, type ApiClient } from './api/client'
import type { ChatSuccess } from './api/contracts'
import { parsePresentation } from './api/presentation'
import { customerProduct, observedAt, taskSnapshot } from './test/customerTaskFixtures'

const sessionId = '10000000-0000-4000-8000-000000000001'
const runId = '20000000-0000-4000-8000-000000000001'
const orderId = '30000000-0000-4000-8000-000000000001'
const purchase: ChatSuccess = { status: 'success', session_id: sessionId, run_id: runId,
  trace_id: orderId, answer: '订单已创建，模拟付款处理中。', model_steps: 2, tool_calls: 2, replayed: false,
  presentation: parsePresentation(taskSnapshot('portfolio_purchase', { order_id: orderId,
    order_no: 'EC-TEST', status: 'pending_payment', product_id: customerProduct.product_id,
    quantity: 1, total_amount_minor: customerProduct.price_minor, currency: 'CNY' })) }

function mockApi(): ApiClient {
  return {
    config: vi.fn<ApiClient['config']>().mockResolvedValue({ environment: 'demo', provider: 'deterministic', deterministic: true, notice: '演示数据' }),
    health: vi.fn<ApiClient['health']>().mockResolvedValue(true),
    sessions: vi.fn<ApiClient['sessions']>().mockResolvedValue({ sessions: [], has_more: false, next_cursor: null }),
    workflows: vi.fn<ApiClient['workflows']>(), workflow: vi.fn<ApiClient['workflow']>(),
    turns: vi.fn<ApiClient['turns']>().mockResolvedValue({ turns: [{ run_id: runId, completed_at: observedAt,
      messages: [{ role: 'user', content: '搜索耳机。' }, { role: 'assistant', content: '找到这些耳机。' }],
      presentation: parsePresentation(taskSnapshot('product_search', { items: [customerProduct], has_more: false, next_offset: null })),
    }], has_more: false, next_cursor: null }),
    runs: vi.fn<ApiClient['runs']>().mockResolvedValue({ runs: [], has_more: false, next_offset: null }),
    query: vi.fn<ApiClient['query']>().mockResolvedValue(purchase),
    chat: vi.fn<ApiClient['chat']>().mockResolvedValue(purchase),
    requestStatus: vi.fn<ApiClient['requestStatus']>().mockRejectedValue(new ApiError(404)),
    requestInput: vi.fn<ApiClient['requestInput']>().mockRejectedValue(new ApiError(404)),
    result: vi.fn<ApiClient['result']>().mockResolvedValue(purchase),
    cancel: vi.fn<ApiClient['cancel']>().mockRejectedValue(new ApiError(404)),
    deleteSession: vi.fn<ApiClient['deleteSession']>().mockResolvedValue(undefined),
    purchaseOutcome: vi.fn<ApiClient['purchaseOutcome']>().mockResolvedValue({ order_id: null }),
  }
}

beforeEach(() => { window.history.replaceState(null, '', `/demo/app?session=${sessionId}#agent`); window.localStorage.clear() })

it('keeps a newer conversation receipt when restoring an older purchase URL', async () => {
  const api = mockApi(), open = vi.fn(), user = userEvent.setup()
  const requestId = '90000000-0000-4000-8000-000000000009'
  const newerOrderId = '30000000-0000-4000-8000-000000000008'
  const olderAt = '2026-10-22T09:00:00Z'
  window.history.replaceState(null, '', `/demo/app?session=${sessionId}&request=${requestId}#agent`)
  vi.mocked(api.requestInput).mockResolvedValue({ client_request_id: requestId, session_id: sessionId, message: '购买耳机 1 件' })
  vi.mocked(api.requestStatus).mockResolvedValue({ client_request_id: requestId, session_id: sessionId, run_id: runId,
    trace_id: orderId, status: 'succeeded', started_at: olderAt, completed_at: olderAt,
    failure_category: null, model_step_count: 2, tool_call_count: 2 })
  vi.mocked(api.turns).mockResolvedValue({ turns: [
    { run_id: '20000000-0000-4000-8000-000000000003', completed_at: '2026-10-22T08:00:00Z', messages: [{ role: 'user', content: '查看商品' }, { role: 'assistant', content: '商品详情' }], presentation: parsePresentation(taskSnapshot('product_detail', { ...customerProduct, description: '公开商品信息' })) },
    { run_id: runId, completed_at: olderAt, messages: [{ role: 'user', content: '先前购买' }, { role: 'assistant', content: '旧购买结果' }], presentation: purchase.presentation },
    { run_id: '20000000-0000-4000-8000-000000000008', completed_at: '2026-10-22T10:00:00Z', messages: [{ role: 'user', content: '后来购买' }, { role: 'assistant', content: '新购买结果' }], presentation: parsePresentation(taskSnapshot('portfolio_purchase', { order_id: newerOrderId, order_no: 'EC-NEWER', status: 'paid', product_id: customerProduct.product_id, quantity: 1, total_amount_minor: customerProduct.price_minor, currency: 'CNY' })) },
  ], has_more: false, next_cursor: null })
  const facts = { status: 'paid' as const, product_ids: [customerProduct.product_id] }
  render(<App api={api} embedded portfolio persona="customer" purchaseShortcut onOpenPurchaseOrder={open} verifiedOrders={{ [orderId]: { ...facts, order_id: orderId, order_no: 'EC-TEST' }, [newerOrderId]: { ...facts, order_id: newerOrderId, order_no: 'EC-NEWER' } }} />)
  await waitFor(() => expect(api.result).toHaveBeenCalled())
  const detail = await screen.findByRole('region', { name: '商品详情结果' })
  await user.click(within(detail).getByRole('button', { name: '查看本次订单' }))
  expect(open).toHaveBeenCalledExactlyOnceWith(newerOrderId)
  expect(api.query).not.toHaveBeenCalled()
})

it('links the newest purchase for the product after older history has been appended', async () => {
  const api = mockApi(), open = vi.fn(), user = userEvent.setup()
  const olderId = '30000000-0000-4000-8000-000000000009'
  const receipt = (id: string) => parsePresentation(taskSnapshot('portfolio_purchase', { order_id: id, order_no: id === orderId ? 'EC-NEW' : 'EC-OLD', status: 'paid', product_id: customerProduct.product_id, quantity: 1, total_amount_minor: customerProduct.price_minor, currency: 'CNY' }))
  vi.mocked(api.turns).mockResolvedValue({ turns: [
    { run_id: '20000000-0000-4000-8000-000000000003', completed_at: '2026-10-22T08:00:00Z', messages: [{ role: 'user', content: '查看商品' }, { role: 'assistant', content: '商品详情' }], presentation: parsePresentation(taskSnapshot('product_detail', { ...customerProduct, description: '公开商品信息' })) },
    { run_id: runId, completed_at: '2026-10-22T10:00:00Z', messages: [{ role: 'user', content: '本次购买' }, { role: 'assistant', content: '已创建新订单' }], presentation: receipt(orderId) },
    { run_id: '20000000-0000-4000-8000-000000000009', completed_at: '2026-10-22T09:00:00Z', messages: [{ role: 'user', content: '更早的购买' }, { role: 'assistant', content: '更早的订单' }], presentation: receipt(olderId) },
  ], has_more: false, next_cursor: null })
  const facts = { status: 'paid' as const, product_ids: [customerProduct.product_id] }
  render(<App api={api} embedded portfolio persona="customer" purchaseShortcut onOpenPurchaseOrder={open} verifiedOrders={{ [orderId]: { ...facts, order_id: orderId, order_no: 'EC-NEW' }, [olderId]: { ...facts, order_id: olderId, order_no: 'EC-OLD' } }} />)
  const detail = await screen.findByRole('region', { name: '商品详情结果' })
  await user.click(within(detail).getByRole('button', { name: '查看本次订单' }))
  expect(open).toHaveBeenCalledExactlyOnceWith(orderId)
})

it('prefills the clicked product and buys it only after sending, without inheriting the shopping task selector', async () => {
  const api = mockApi(), user = userEvent.setup(), onPurchase = vi.fn()
  let finish: (value: ChatSuccess) => void = () => {}
  vi.mocked(api.query).mockImplementation(() => new Promise(resolve => { finish = resolve }))
  render(<App api={api} embedded portfolio persona="customer" purchaseShortcut onPurchase={onPurchase} />)
  const card = await screen.findByRole('region', { name: '商品搜索结果' })
  expect(api.query).not.toHaveBeenCalled()
  await user.selectOptions(screen.getByRole('combobox', { name: '任务方向' }), 'shopping')
  await user.type(screen.getByRole('textbox', { name: '消息' }), '另外还想问一下保修')
  const buy = within(card).getByRole('button', { name: '一键购买' })
  fireEvent.click(buy); fireEvent.click(buy)
  expect(api.query).not.toHaveBeenCalled()
  expect(screen.getByRole('textbox', { name: '消息' })).toHaveValue(`购买 ${customerProduct.sku} 1 件`)
  fireEvent.submit(screen.getByRole('form', { name: '发送消息' }))
  fireEvent.submit(screen.getByRole('form', { name: '发送消息' }))
  expect(api.query).toHaveBeenCalledTimes(1)
  const body = vi.mocked(api.query).mock.calls[0][0]
  expect(body).toMatchObject({ message: `购买 ${customerProduct.sku} 1 件`, session_id: sessionId })
  expect(body).not.toHaveProperty('task_mode')
  expect(buy).toBeDisabled()
  expect(screen.getByRole('textbox', { name: '消息' })).toHaveValue('')
  await act(async () => { finish(purchase) })
  await waitFor(() => expect(onPurchase).toHaveBeenCalledExactlyOnceWith(orderId))
})

it.each([['customer', false], ['merchant', true]] as const)('does not offer product purchases for %s without its customer capability', async (persona, enabled) => {
  render(<App api={mockApi()} embedded portfolio persona={persona} purchaseShortcut={enabled} />)
  const card = await screen.findByRole('region', { name: '商品搜索结果' })
  expect(within(card).queryByRole('button', { name: '一键购买' })).not.toBeInTheDocument()
})

it('blocks another card purchase while the first request outcome is unresolved', async () => {
  const api = mockApi(), user = userEvent.setup()
  vi.mocked(api.query).mockRejectedValue(new ApiError(503))
  render(<App api={api} embedded portfolio persona="customer" purchaseShortcut />)
  const card = await screen.findByRole('region', { name: '商品搜索结果' })
  const buy = within(card).getByRole('button', { name: '一键购买' })
  await user.click(buy)
  await user.click(screen.getByRole('button', { name: '发送消息' }))
  await screen.findByRole('alert')
  expect(buy).toBeDisabled()
  fireEvent.click(buy)
  expect(api.query).toHaveBeenCalledTimes(1)
  const original = vi.mocked(api.query).mock.calls[0][0]
  const input = screen.getByRole('textbox', { name: '消息' })
  fireEvent.change(input, { target: { value: original.message } })
  expect(screen.getByRole('button', { name: '发送消息' })).toBeDisabled()
  fireEvent.keyDown(input, { key: 'Enter', code: 'Enter' })
  expect(api.query).toHaveBeenCalledTimes(1)
  await user.click(screen.getByRole('button', { name: '重试原请求' }))
  await waitFor(() => expect(api.query).toHaveBeenCalledTimes(2))
  expect(vi.mocked(api.query).mock.calls[1][0]).toEqual(original)
})

it('announces a card purchase immediately, then reports the server-created order', async () => {
  const api = mockApi(), activity = vi.fn(), onPurchase = vi.fn()
  let finish!: (value: ChatSuccess) => void
  vi.mocked(api.query).mockImplementation(() => new Promise(resolve => { finish = resolve }))
  render(<App api={api} embedded portfolio persona="customer" purchaseShortcut onPurchase={onPurchase} onPurchaseActivity={activity} />)
  const card = await screen.findByRole('region', { name: '商品搜索结果' })
  fireEvent.click(within(card).getByRole('button', { name: '一键购买' }))
  expect(activity).not.toHaveBeenCalled()
  fireEvent.submit(screen.getByRole('form', { name: '发送消息' }))
  const requestId = vi.mocked(api.query).mock.calls[0][0].client_request_id
  expect(activity).toHaveBeenCalledWith({ requestId, phase: 'buying' })
  expect(onPurchase).not.toHaveBeenCalled()
  expect(new URLSearchParams(window.location.search).get('purchase')).toBe(requestId)
  await act(async () => finish(purchase))
  await waitFor(() => expect(activity).toHaveBeenLastCalledWith({ requestId, phase: 'created', orderId }))
})

it('announces a directly typed purchase on send and waits for the server order receipt', async () => {
  const api = mockApi(), activity = vi.fn(), onPurchase = vi.fn()
  let finish!: (value: ChatSuccess) => void
  vi.mocked(api.query).mockImplementation(() => new Promise(resolve => { finish = resolve }))
  render(<App api={api} embedded portfolio persona="customer" purchaseShortcut onPurchase={onPurchase} onPurchaseActivity={activity} />)
  fireEvent.change(screen.getByRole('textbox', { name: '消息' }), { target: { value: '我想买一件青岚降噪耳机。' } })
  expect(activity).not.toHaveBeenCalled()
  fireEvent.submit(screen.getByRole('form', { name: '发送消息' }))
  fireEvent.submit(screen.getByRole('form', { name: '发送消息' }))
  expect(api.query).toHaveBeenCalledOnce()
  const body = vi.mocked(api.query).mock.calls[0][0]
  expect(body.message).toBe('我想买一件青岚降噪耳机。')
  expect(activity).toHaveBeenCalledWith({ requestId: body.client_request_id, phase: 'buying' })
  expect(onPurchase).not.toHaveBeenCalled()
  expect(new URLSearchParams(window.location.search).get('purchase')).toBe(body.client_request_id)
  await act(async () => finish(purchase))
  await waitFor(() => expect(activity).toHaveBeenLastCalledWith({ requestId: body.client_request_id, phase: 'created', orderId }))
  expect(onPurchase).toHaveBeenCalledExactlyOnceWith(orderId)
})

it('does not report an order from purchase wording or an assistant success sentence', async () => {
  const api = mockApi(), activity = vi.fn(), onPurchase = vi.fn()
  vi.mocked(api.query).mockResolvedValue({ ...purchase, answer: '付款成功。', presentation: null })
  render(<App api={api} embedded portfolio persona="customer" purchaseShortcut onPurchase={onPurchase} onPurchaseActivity={activity} />)
  fireEvent.change(screen.getByRole('textbox', { name: '消息' }), { target: { value: '我想买一件青岚降噪耳机。' } })
  fireEvent.submit(screen.getByRole('form', { name: '发送消息' }))
  await waitFor(() => expect(activity).toHaveBeenLastCalledWith({ requestId: expect.any(String), phase: 'needs_input', detail: '付款成功。' }))
  expect(onPurchase).not.toHaveBeenCalled()
  expect(activity.mock.calls.every(([value]) => value === null || !value.orderId)).toBe(true)
})

it('hides only the automatic-order boilerplate in a plain-text purchase reply without a receipt block', async () => {
  const api = mockApi(), onPurchase = vi.fn()
  const footer = '说明：该订单为 Demo 环境的合成单商品订单，系统已安排模拟自动支付，但这不代表真实扣款；目前已查到的状态仍是“待支付”，支付结果以后续服务端回执为准。'
  const answer = `订单号 EC-SYNTH-TEXT，当前状态：待支付。\n\n${footer}`
  vi.mocked(api.query).mockResolvedValue({ ...purchase, answer, presentation: null })
  render(<App api={api} embedded portfolio persona="customer" purchaseShortcut onPurchase={onPurchase} />)
  fireEvent.change(screen.getByRole('textbox', { name: '消息' }), { target: { value: '我想买一件青岚降噪耳机。' } })
  fireEvent.submit(screen.getByRole('form', { name: '发送消息' }))
  await screen.findByText('订单号 EC-SYNTH-TEXT，当前状态：待支付。')
  expect(screen.queryByText(/系统已安排模拟自动支付/)).not.toBeInTheDocument()
  expect(onPurchase).not.toHaveBeenCalled()
  expect(api.query).toHaveBeenCalledOnce()
})

it.each([
  '我不想买青岚降噪耳机。',
  '先不要买，只查一下价格。',
  '我想买耳机，先比较一下青岚和其他款。',
  '我想买青岚降噪耳机需要多少钱？',
  '买之前先看一下青岚降噪耳机。',
  '帮我推荐适合办公的耳机。',
])('keeps a question or tentative purchase in the ordinary conversation: %s', async message => {
  const api = mockApi(), activity = vi.fn(), onPurchase = vi.fn()
  vi.mocked(api.query).mockResolvedValue({ ...purchase, answer: '先核对商品信息。', presentation: null })
  render(<App api={api} embedded portfolio persona="customer" purchaseShortcut onPurchase={onPurchase} onPurchaseActivity={activity} />)
  fireEvent.change(screen.getByRole('textbox', { name: '消息' }), { target: { value: message } })
  fireEvent.submit(screen.getByRole('form', { name: '发送消息' }))
  await screen.findByText('先核对商品信息。')
  expect(vi.mocked(api.query).mock.calls[0][0].message).toBe(message)
  expect(activity).not.toHaveBeenCalled()
  expect(onPurchase).not.toHaveBeenCalled()
  expect(new URLSearchParams(window.location.search).has('purchase')).toBe(false)
})

it('prefills the one-click shortcut without side effects and starts it once only on send', async () => {
  const api = mockApi(), activity = vi.fn()
  vi.mocked(api.query).mockImplementation(() => new Promise(() => {}))
  render(<App api={api} embedded portfolio persona="customer" purchaseShortcut onPurchaseActivity={activity} />)
  const shortcuts = screen.getByRole('region', { name: '快捷查询' })
  const shortcut = within(shortcuts).getByRole('button', { name: '一键购买' })
  await act(async () => { fireEvent.click(shortcut); fireEvent.click(shortcut) })
  expect(api.query).not.toHaveBeenCalled()
  expect(activity).not.toHaveBeenCalled()
  expect(new URLSearchParams(window.location.search).has('purchase')).toBe(false)
  expect(screen.getByRole('textbox', { name: '消息' })).toHaveValue('我想买一件青岚降噪耳机。')
  await act(async () => { fireEvent.submit(screen.getByRole('form', { name: '发送消息' })); fireEvent.submit(screen.getByRole('form', { name: '发送消息' })) })
  expect(api.query).toHaveBeenCalledTimes(1)
  expect(vi.mocked(api.query).mock.calls[0][0]).toMatchObject({ message: '我想买一件青岚降噪耳机。' })
  expect(activity).toHaveBeenCalledWith({ requestId: expect.any(String), phase: 'buying' })
  expect(screen.getByRole('region', { name: '本次购买进度' })).toHaveTextContent('正在购买中')
})

it('sends the edited composer message instead of executing the originally filled purchase', async () => {
  const api = mockApi(), user = userEvent.setup(), activity = vi.fn()
  vi.mocked(api.query).mockResolvedValue({ ...purchase, presentation: null, answer: '商品价格供你核对。' })
  render(<App api={api} embedded portfolio persona="customer" purchaseShortcut onPurchaseActivity={activity} />)
  await user.click(within(screen.getByRole('region', { name: '快捷查询' })).getByRole('button', { name: '一键购买' }))
  const input = screen.getByRole('textbox', { name: '消息' })
  await user.clear(input); await user.type(input, '先不要买，只查一下价格{Enter}')
  await waitFor(() => expect(api.query).toHaveBeenCalledOnce())
  expect(vi.mocked(api.query).mock.calls[0][0].message).toBe('先不要买，只查一下价格')
  expect(activity).not.toHaveBeenCalled()
  expect(new URLSearchParams(window.location.search).has('purchase')).toBe(false)
})

it('shows an edited purchase recovered after a failed run in the current conversation without resubmitting', async () => {
  const api = mockApi(), user = userEvent.setup(), activity = vi.fn(), onPurchase = vi.fn()
  vi.mocked(api.query).mockImplementation(async (body, _signal, receive) => {
    receive?.({ client_request_id: body.client_request_id, session_id: sessionId, run_id: runId,
      trace_id: orderId, status: 'failed', started_at: observedAt, completed_at: observedAt,
      failure_category: 'INTERNAL_ERROR', model_step_count: 2, tool_call_count: 2 })
    throw new ApiError(500)
  })
  vi.mocked(api.purchaseOutcome).mockResolvedValue({ order_id: orderId })
  render(<App api={api} embedded portfolio persona="customer" purchaseShortcut onPurchase={onPurchase} onPurchaseActivity={activity} />)
  await user.click(within(screen.getByRole('region', { name: '快捷查询' })).getByRole('button', { name: '一键购买' }))
  const input = screen.getByRole('textbox', { name: '消息' })
  await user.clear(input); await user.type(input, '我想买两件青岚降噪耳机。{Enter}')
  await waitFor(() => expect(onPurchase).toHaveBeenCalledWith(orderId))
  const requestId = vi.mocked(api.query).mock.calls[0][0].client_request_id
  expect(activity).toHaveBeenLastCalledWith({ requestId, phase: 'created', orderId })
  expect(screen.getByRole('region', { name: '本次购买进度' })).toHaveTextContent('订单已创建')
  expect(new URLSearchParams(window.location.search).get('purchase')).toBe(requestId)
  expect(api.query).toHaveBeenCalledOnce()
})

it('discards an unsent purchase draft on new conversation without submitting any purchase', async () => {
  const api = mockApi(), user = userEvent.setup(), activity = vi.fn()
  render(<App api={api} embedded portfolio persona="customer" purchaseShortcut onPurchaseActivity={activity} />)
  await user.click(within(screen.getByRole('region', { name: '快捷查询' })).getByRole('button', { name: '一键购买' }))
  await user.click(screen.getByRole('button', { name: '新建会话' }))
  expect(screen.getByRole('textbox', { name: '消息' })).toHaveValue('')
  expect(api.query).not.toHaveBeenCalled()
  expect(screen.queryByRole('region', { name: '本次购买进度' })).not.toBeInTheDocument()
  expect(new URLSearchParams(window.location.search).has('purchase')).toBe(false)
})

it.each(['purchase', 'request'])('restores a completed purchase from its %s URL without submitting it again', async parameter => {
  const requestId = '90000000-0000-4000-8000-000000000001'
  window.history.replaceState(null, '', `/demo/app?session=${sessionId}&${parameter}=${requestId}#purchases`)
  const api = mockApi(), activity = vi.fn(), onPurchase = vi.fn()
  vi.mocked(api.requestInput).mockResolvedValue({ client_request_id: requestId, session_id: sessionId, message: '购买 HEADPHONE-1 1 件' })
  vi.mocked(api.requestStatus).mockResolvedValue({ client_request_id: requestId, session_id: sessionId, run_id: runId,
    trace_id: orderId, status: 'succeeded', started_at: observedAt, completed_at: observedAt,
    failure_category: null, model_step_count: 2, tool_call_count: 2 })
  render(<App api={api} embedded portfolio persona="customer" purchaseShortcut onPurchase={onPurchase} onPurchaseActivity={activity} />)
  await waitFor(() => expect(activity).toHaveBeenLastCalledWith({ requestId, phase: 'created', orderId, restored: true }))
  expect(onPurchase).toHaveBeenCalledWith(orderId)
  expect(api.query).not.toHaveBeenCalled()
  expect(api.chat).not.toHaveBeenCalled()
})

it('reports a terminal failure only after checking that no order was committed', async () => {
  const api = mockApi(), activity = vi.fn()
  vi.mocked(api.query).mockImplementation(async (body, _signal, receive) => {
    receive?.({ client_request_id: body.client_request_id, session_id: sessionId, run_id: runId,
      trace_id: orderId, status: 'failed', started_at: observedAt, completed_at: observedAt,
      failure_category: 'INTERNAL_ERROR', model_step_count: 2, tool_call_count: 2 })
    throw new ApiError(500)
  })
  render(<App api={api} embedded portfolio persona="customer" purchaseShortcut onPurchase={vi.fn()} onPurchaseActivity={activity} />)
  await act(async () => fireEvent.click(within(screen.getByRole('region', { name: '快捷查询' })).getByRole('button', { name: '一键购买' })))
  await act(async () => fireEvent.submit(screen.getByRole('form', { name: '发送消息' })))
  await waitFor(() => expect(activity).toHaveBeenLastCalledWith({ requestId: expect.any(String), phase: 'failed' }))
  expect(api.purchaseOutcome).toHaveBeenCalledOnce()
  expect(api.query).toHaveBeenCalledOnce()
})

it('clears completed purchase activity when the user chooses a new conversation', async () => {
  const api = mockApi(), activity = vi.fn(), user = userEvent.setup()
  render(<App api={api} embedded portfolio persona="customer" purchaseShortcut onPurchaseActivity={activity} />)
  await user.click(within(screen.getByRole('region', { name: '快捷查询' })).getByRole('button', { name: '一键购买' }))
  await user.click(screen.getByRole('button', { name: '发送消息' }))
  await waitFor(() => expect(activity).toHaveBeenLastCalledWith({ requestId: expect.any(String), phase: 'created', orderId }))
  await user.click(screen.getByRole('button', { name: '新建会话' }))
  await waitFor(() => expect(activity).toHaveBeenLastCalledWith(null))
  expect(new URLSearchParams(window.location.search).has('purchase')).toBe(false)
})

it('can safely retry an unadmitted purchase with the exact original key and payload', async () => {
  const api = mockApi(), activity = vi.fn(), ref = createRef<ChatHandle>()
  vi.mocked(api.query).mockRejectedValueOnce(new ApiError(503)).mockResolvedValueOnce(purchase)
  vi.mocked(api.purchaseOutcome).mockRejectedValue(new ApiError(404))
  render(<App ref={ref} api={api} embedded portfolio persona="customer" purchaseShortcut onPurchaseActivity={activity} />)
  await act(async () => fireEvent.click(within(screen.getByRole('region', { name: '快捷查询' })).getByRole('button', { name: '一键购买' })))
  await act(async () => fireEvent.submit(screen.getByRole('form', { name: '发送消息' })))
  await waitFor(() => expect(activity).toHaveBeenLastCalledWith({ requestId: expect.any(String), phase: 'unknown' }))
  const original = vi.mocked(api.query).mock.calls[0][0]
  await act(async () => { ref.current!.continuePurchase(); ref.current!.continuePurchase() })
  await waitFor(() => expect(activity).toHaveBeenLastCalledWith({ requestId: original.client_request_id, phase: 'created', orderId }))
  expect(api.query).toHaveBeenCalledTimes(2)
  expect(vi.mocked(api.query).mock.calls[1][0]).toEqual(original)
})

it('opens a purchase recovered from history even while latest still contains the previous search', async () => {
  const api = mockApi(), activity = vi.fn(), onPurchase = vi.fn(), user = userEvent.setup()
  const recoveredRunId = '20000000-0000-4000-8000-000000000002'
  const search = { ...purchase, answer: '耳机搜索结果', presentation: parsePresentation(taskSnapshot('product_search', { items: [customerProduct], has_more: false, next_offset: null })) }
  vi.mocked(api.query).mockResolvedValueOnce(search).mockImplementationOnce(async body => {
    const recoveredRun = { client_request_id: body.client_request_id, session_id: sessionId, run_id: recoveredRunId,
      trace_id: orderId, status: 'succeeded' as const, started_at: observedAt, completed_at: observedAt,
      failure_category: null, model_step_count: 2, tool_call_count: 2 }
    vi.mocked(api.requestStatus).mockResolvedValue(recoveredRun)
    vi.mocked(api.runs).mockResolvedValue({ runs: [recoveredRun], has_more: false, next_offset: null })
    vi.mocked(api.turns).mockResolvedValue({ turns: [{ run_id: recoveredRunId, completed_at: observedAt,
      messages: [{ role: 'user', content: body.message }, { role: 'assistant', content: purchase.answer }], presentation: purchase.presentation }], has_more: false, next_cursor: null })
    throw new ApiError(503)
  })
  render(<App api={api} embedded portfolio persona="customer" purchaseShortcut onPurchase={onPurchase} onPurchaseActivity={activity} />)
  await user.type(screen.getByRole('textbox', { name: '消息' }), '找一款耳机{Enter}')
  await screen.findByText('耳机搜索结果')
  fireEvent.click(within(screen.getByRole('region', { name: '商品搜索结果' })).getByRole('button', { name: '一键购买' }))
  fireEvent.submit(screen.getByRole('form', { name: '发送消息' }))
  await waitFor(() => expect(onPurchase).toHaveBeenCalledWith(orderId))
  expect(api.query).toHaveBeenCalledTimes(2)
  expect(activity).toHaveBeenLastCalledWith({ requestId: expect.any(String), phase: 'created', orderId })
})
