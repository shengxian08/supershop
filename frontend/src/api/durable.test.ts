import { afterEach, describe, expect, it, vi } from 'vitest'
import { createApiClient } from './client'
import { ApiError } from './errors'
import { parseRequestInput } from './contracts'

const SESSION = '10000000-0000-4000-8000-000000000001'
const RUN = '20000000-0000-4000-8000-000000000001'
const REQUEST = '40000000-0000-4000-8000-000000000001'
const body = { message: '查询商品', client_request_id: REQUEST }
const run = { run_id: RUN, session_id: SESSION, trace_id: RUN, client_request_id: REQUEST,
  status: 'running', stage: 'queued', started_at: '2026-09-12T00:00:00Z', completed_at: null,
  model_step_count: 0, tool_call_count: 0, failure_category: null, progress_sequence: 0,
  cancel_requested: false, tool_name: null, usage: null }
const success = { status: 'success', session_id: SESSION, run_id: RUN, trace_id: RUN,
  answer: '完成', model_steps: 1, tool_calls: 0, replayed: true }
const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), {
  status, headers: { 'Content-Type': 'application/json' },
})
afterEach(() => vi.useRealTimers())

describe('durable query transport', () => {
  it('preserves a new durable effort and never upgrades old restored requests to the UI default', async () => {
    const original = { ...body, reasoning_effort: 'medium' as const }
    const fetcher = vi.fn<typeof fetch>().mockResolvedValueOnce(json({ ...run, status: 'succeeded', stage: 'succeeded' }, 202)).mockResolvedValueOnce(json(success))
    await createApiClient({ fetcher }).query(original)
    expect(JSON.parse(String(fetcher.mock.calls[0][1]?.body))).toEqual(original)
    expect(parseRequestInput({ ...body, session_id: SESSION })).not.toHaveProperty('reasoning_effort')
    expect(parseRequestInput({ ...body, session_id: SESSION, reasoning_effort: null })).not.toHaveProperty('reasoning_effort')
    expect(parseRequestInput({ ...original, session_id: SESSION })).toMatchObject({ reasoning_effort: 'medium' })
    expect(() => parseRequestInput({ ...body, session_id: SESSION, reasoning_effort: 'max' })).toThrow(ApiError)
  })
  it('restores only supported answer modes with the original user text', () => {
    expect(parseRequestInput({ ...body, session_id: SESSION, response_mode: 'concise' }))
      .toEqual({ ...body, session_id: SESSION, response_mode: 'concise' })
    expect(() => parseRequestInput({ ...body, session_id: SESSION, response_mode: 'admin' })).toThrow(ApiError)
  })
  it('submits once, reports stages and reads the committed result', async () => {
    vi.useFakeTimers()
    const fetcher = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(json(run, 202))
      .mockResolvedValueOnce(json({ ...run, stage: 'model', progress_sequence: 1 }))
      .mockResolvedValueOnce(json({ ...run, status: 'succeeded', stage: 'succeeded', progress_sequence: 2 }))
      .mockResolvedValueOnce(json(success))
    const receive = vi.fn()
    const promise = createApiClient({ fetcher }).query(body, undefined, receive)
    await vi.advanceTimersByTimeAsync(500)
    expect(await promise).toEqual(success)
    expect(fetcher.mock.calls.map(([url]) => url)).toEqual(['/agent/requests',
      `/agent/requests/${REQUEST}`, `/agent/requests/${REQUEST}`, `/agent/requests/${REQUEST}/result`])
    expect(receive.mock.calls.map(([value]) => value.stage)).toEqual(['queued', 'model', 'succeeded'])
    expect(fetcher.mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(1)
    expect(vi.getTimerCount()).toBe(0)
  })

  it('closing the browser observation never sends cancellation or resubmits', async () => {
    vi.useFakeTimers()
    const fetcher = vi.fn<typeof fetch>().mockImplementation(async (_url, init) =>
      json(run, init?.method === 'POST' ? 202 : 200))
    const controller = new AbortController()
    const result = createApiClient({ fetcher }).query(body, controller.signal).catch((error: unknown) => error)
    await vi.advanceTimersByTimeAsync(1)
    controller.abort()
    expect(await result).toBeInstanceOf(ApiError)
    expect(fetcher.mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(1)
    expect(fetcher.mock.calls.some(([url]) => String(url).includes('/cancel'))).toBe(false)
    expect(vi.getTimerCount()).toBe(0)
  })

  it('rejects mismatched admission IDs before showing progress or reading a result', async () => {
    const fetcher = vi.fn<typeof fetch>().mockResolvedValue(json({ ...run, client_request_id: SESSION }, 202))
    await expect(createApiClient({ fetcher }).query(body)).rejects.toBeInstanceOf(ApiError)
    expect(fetcher).toHaveBeenCalledTimes(1)
  })

  it('restores only validated owner-scoped input and discards unrelated fields', async () => {
    const raw = { ...body, session_id: SESSION, tool_arguments: 'private', token: 'private' }
    expect(parseRequestInput(raw)).toEqual({ ...body, session_id: SESSION })
    expect(() => parseRequestInput({ ...raw, message: '😀'.repeat(8001) })).toThrow(ApiError)
    const fetcher = vi.fn<typeof fetch>().mockResolvedValue(json(raw))
    expect(await createApiClient({ fetcher }).requestInput(REQUEST)).toEqual({ ...body, session_id: SESSION })
    expect(fetcher.mock.calls[0][1]?.cache).toBe('no-store')
  })
})
