import { afterEach, describe, expect, it, vi } from 'vitest'
import { progressText, watchRequest } from './requestProgress'
import type { ApiClient } from '../api/client'
import { ApiError } from '../api/errors'
import type { Run } from '../api/contracts'

afterEach(() => vi.useRealTimers())
it('keeps a readable progress message for tools without a dedicated label', () => {
  const run: Run = { session_id: 'session', run_id: 'run', trace_id: 'trace', client_request_id: 'request',
    status: 'running', started_at: '2026-10-08T00:00:00Z', completed_at: null, model_step_count: 1,
    tool_call_count: 1, failure_category: null, stage: 'tool', tool_name: null }
  expect(progressText(run, false)).toBe('正在执行查询…')
  expect(progressText({ ...run, tool_name: 'get_cart' }, false)).toBe('正在读取购物车…')
})
it.each([
  ['search_products_filtered', '正在按条件筛选商品…'], ['compare_products', '正在比较商品…'],
  ['quote_purchase_plan', '正在核对购买方案的价格和库存…'], ['list_customer_orders', '正在查询你的订单…'],
  ['search_policy', '正在查询适用政策…'], ['get_aftersales_context', '正在核对订单与售后条件…'],
  ['prepare_aftersales_request', '正在准备待确认的售后申请…'], ['get_merchant_overview', '正在读取店铺经营概况…'],
] as const)('describes %s in terms the customer can follow', (toolName, label) => {
  const run = { session_id: 'session', run_id: 'run', trace_id: 'trace', client_request_id: 'request', status: 'running',
    started_at: '2026-10-08T00:00:00Z', completed_at: null, model_step_count: 1, tool_call_count: 1,
    failure_category: null, stage: 'tool', tool_name: toolName } as Run
  expect(progressText(run, false)).toBe(label)
})
describe('bounded progress polling', () => {
  it('ends missing-request recovery after a finite number of attempts', async () => {
    vi.useFakeTimers()
    const requestStatus = vi.fn().mockRejectedValue(new ApiError(404))
    const unavailable = vi.fn()
    const task = watchRequest({ requestStatus } as unknown as ApiClient, 'request',
      new AbortController().signal, vi.fn(), unavailable)
    await vi.advanceTimersByTimeAsync(5000)
    await task
    expect(requestStatus).toHaveBeenCalledTimes(10)
    expect(unavailable).toHaveBeenCalledOnce()
    expect(vi.getTimerCount()).toBe(0)
  })

  it('stops on permanent authentication failures and cleans up on abort', async () => {
    const unavailable = vi.fn()
    await watchRequest({ requestStatus: vi.fn().mockRejectedValue(new ApiError(401)) } as unknown as ApiClient,
      'request', new AbortController().signal, vi.fn(), unavailable)
    expect(unavailable).toHaveBeenCalledOnce()
    const controller = new AbortController()
    controller.abort()
    const requestStatus = vi.fn()
    await watchRequest({ requestStatus } as unknown as ApiClient, 'request', controller.signal, vi.fn())
    expect(requestStatus).not.toHaveBeenCalled()
  })

  it('tolerates an admission 404 then delivers a terminal run only once', async () => {
    vi.useFakeTimers()
    const requestStatus = vi.fn().mockRejectedValueOnce(new ApiError(404)).mockResolvedValue({
      client_request_id: 'request', status: 'succeeded', progress_sequence: 2,
    } as Run)
    const receive = vi.fn()
    const task = watchRequest({ requestStatus } as unknown as ApiClient, 'request',
      new AbortController().signal, receive)
    await vi.advanceTimersByTimeAsync(500)
    await task
    expect(receive).toHaveBeenCalledOnce()
    expect(vi.getTimerCount()).toBe(0)
  })
})
