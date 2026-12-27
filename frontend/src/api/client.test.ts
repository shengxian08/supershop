import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiError, createApiClient } from './client'
import type { ChatRequest } from './contracts'

const SESSION = '10000000-0000-4000-8000-000000000001'
const RUN = '20000000-0000-4000-8000-000000000001'
const TRACE = '30000000-0000-4000-8000-000000000001'
const REQUEST = '40000000-0000-4000-8000-000000000001'
const success = {
  status: 'success', session_id: SESSION, run_id: RUN, trace_id: TRACE,
  answer: '这是完成的回答。', model_steps: 5, tool_calls: 4, replayed: false,
}

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status, headers: { 'Content-Type': 'application/json' },
  })
}

afterEach(() => { vi.useRealTimers() })

describe('same-origin API client', () => {
  it.each(['low', 'medium', 'high', 'xhigh'] as const)('transports and restores %s effort separately from the exact message and response mode', async effort => {
    const input = { message: '只查看耳机价格', client_request_id: REQUEST, response_mode: 'detailed' as const, reasoning_effort: effort }
    const fetcher = vi.fn<typeof fetch>().mockResolvedValueOnce(jsonResponse(success))
      .mockResolvedValueOnce(jsonResponse({ ...input, session_id: SESSION }))
    const client = createApiClient({ fetcher })
    await client.chat(input)
    expect(JSON.parse(String(fetcher.mock.calls[0][1]?.body))).toEqual(input)
    expect(await client.requestInput(REQUEST)).toEqual({ ...input, session_id: SESSION })
  })
  it.each([null, true, 1, '', 'max', 'none', 'HIGH'])('rejects unsupported reasoning effort %s before HTTP', effort => {
    const fetcher = vi.fn<typeof fetch>(), client = createApiClient({ fetcher })
    const input = { message: '查询商品', client_request_id: REQUEST, reasoning_effort: effort } as unknown as ChatRequest
    expect(() => client.chat(input)).toThrow(ApiError)
    expect(fetcher).not.toHaveBeenCalled()
  })
  it('rejects an unsupported answer mode before sending any request', () => {
    const fetcher = vi.fn<typeof fetch>(), client = createApiClient({ fetcher })
    const input = { message: '买耳机', client_request_id: REQUEST, response_mode: 'admin' } as unknown as ChatRequest
    expect(() => client.chat(input)).toThrow(ApiError)
    expect(fetcher).not.toHaveBeenCalled()
  })
  it('transports answer mode separately and preserves it when restoring a request', async () => {
    const message = '我想买一件青岚降噪耳机。'
    const fetcher = vi.fn<typeof fetch>().mockResolvedValueOnce(jsonResponse(success))
      .mockResolvedValueOnce(jsonResponse({ message, response_mode: 'detailed', session_id: SESSION, client_request_id: REQUEST }))
    const client = createApiClient({ fetcher })
    await client.chat({ message, response_mode: 'detailed', client_request_id: REQUEST })
    expect(JSON.parse(String(fetcher.mock.calls[0][1]?.body))).toEqual({ message, response_mode: 'detailed', client_request_id: REQUEST })
    expect(await client.requestInput(REQUEST)).toMatchObject({ message, response_mode: 'detailed' })
  })
  it('deletes only a validated session ID with the same-origin CSRF token', async () => {
    const fetcher = vi.fn<typeof fetch>().mockResolvedValue(new Response(null, { status: 204 }))
    const client = createApiClient({ fetcher, csrfToken: 'session-csrf' })
    await expect(client.deleteSession(SESSION)).resolves.toBeUndefined()
    expect(fetcher).toHaveBeenCalledOnce()
    const [url, init] = fetcher.mock.calls[0]
    expect(url).toBe(`/agent/sessions/${SESSION}`)
    expect(init?.method).toBe('DELETE')
    expect(init?.body).toBeUndefined()
    expect(new Headers(init?.headers).get('X-CSRF-Token')).toBe('session-csrf')
    expect(new Headers(init?.headers).get('Authorization')).toBeNull()
    expect(() => client.deleteSession('not-a-uuid')).toThrow(ApiError)
    expect(fetcher).toHaveBeenCalledOnce()
  })

  it.each([null, 'SESSION_EXPIRED', 'AUTHENTICATION_REQUIRED'])('only a trusted 401 %s expires the shared workspace', async code => {
    const onExpired = vi.fn(), client = createApiClient({ onExpired, fetcher: vi.fn<typeof fetch>().mockResolvedValue(code ? jsonResponse({ error: { code } }, 401) : new Response('<html>proxy</html>', { status: 401 })) })
    await expect(client.sessions()).rejects.toMatchObject({ status: 401 })
    expect(onExpired).toHaveBeenCalledTimes(code ? 1 : 0)
  })
  it('bounds authentication error bodies and ignores a late aborted identity result', async () => {
    const onExpired = vi.fn(), client = createApiClient({ onExpired, fetcher: vi.fn<typeof fetch>().mockResolvedValue(new Response(' '.repeat(32769) + JSON.stringify({ error: { code: 'SESSION_EXPIRED' } }), { status: 401 })) })
    await expect(client.sessions()).rejects.toMatchObject({ status: 401 })
    expect(onExpired).not.toHaveBeenCalled()
    const controller = new AbortController(), late = createApiClient({ onExpired, fetcher: vi.fn<typeof fetch>().mockImplementation(async () => { controller.abort(); return jsonResponse({ error: { code: 'SESSION_EXPIRED' } }, 401) }) })
    await expect(late.sessions(undefined, controller.signal)).rejects.toBeInstanceOf(ApiError)
    expect(onExpired).not.toHaveBeenCalled()
  })
  it('only sends chat fields and preserves the original body and ID on retry', async () => {
    const fetcher = vi.fn<typeof fetch>().mockImplementation(async () => jsonResponse(success))
    const client = createApiClient({ fetcher })
    const input = {
      message: '查看我的订单', client_request_id: REQUEST,
      tenant_id: 'forged', customer_id: 'forged', subject: 'forged', role: 'admin',
      openai_api_key: 'key-must-never-leave-server',
    }
    await client.chat(input)
    await client.chat(input)
    expect(fetcher).toHaveBeenCalledTimes(2)
    for (const [url, init] of fetcher.mock.calls) {
      expect(url).toBe('/agent/chat')
      expect(init?.method).toBe('POST')
      expect(JSON.parse(String(init?.body))).toEqual({
        message: input.message, client_request_id: REQUEST,
      })
      expect(new Headers(init?.headers).get('Authorization')).toBeNull()
      expect(init?.cache).toBe('no-store')
      expect(init?.signal).toBeInstanceOf(AbortSignal)
    }
  })

  it('includes the selected session but discards unknown response fields', async () => {
    const fetcher = vi.fn<typeof fetch>().mockImplementation(async () => jsonResponse({
      ...success, reasoning: 'hidden-secret', continuation: 'opaque-secret',
      tool_arguments: { secret: true }, observation: 'raw-secret',
    }))
    const result = await createApiClient({ fetcher }).chat({
      message: '继续查询', client_request_id: REQUEST, session_id: SESSION,
    })
    expect(result).toEqual(success)
    expect(JSON.parse(String(fetcher.mock.calls[0][1]?.body)).session_id).toBe(SESSION)
    expect(JSON.stringify(result)).not.toMatch(/hidden-secret|opaque-secret|raw-secret/)
  })

  it.each([401, 403, 404, 409, 422, 429, 502, 503, 504])(
    'maps HTTP %s to a fixed safe error without reflecting server fields', async (status) => {
      const fetcher = vi.fn<typeof fetch>().mockImplementation(async () => jsonResponse({
        error: { code: 'UNKNOWN_PRIVATE', message: 'postgresql://secret/internal-stack' },
        token: 'private-jwt', prompt: 'private-prompt',
      }, status))
      const error = await createApiClient({ fetcher }).chat({
        message: 'test', client_request_id: REQUEST,
      }).catch((value: unknown) => value)
      expect(error).toBeInstanceOf(ApiError)
      expect(error).toMatchObject({ status })
      expect(String(error)).not.toMatch(/postgresql|internal-stack|private|UNKNOWN_PRIVATE/)
      expect(String(error)).toMatch(/[\u4e00-\u9fff]/)
    },
  )

  it('does not render or log a network exception', async () => {
    const consoleError = vi.spyOn(console, 'error')
    const consoleLog = vi.spyOn(console, 'log')
    const consoleWarn = vi.spyOn(console, 'warn')
    const fetcher = vi.fn<typeof fetch>().mockRejectedValue(new Error('private-key-and-prompt'))
    const client = createApiClient({ fetcher })
    const error = await client.sessions().catch((value: unknown) => value)
    expect(error).toBeInstanceOf(ApiError)
    expect(String(error)).not.toContain('private-key-and-prompt')
    expect(consoleError).not.toHaveBeenCalled()
    expect(consoleLog).not.toHaveBeenCalled()
    expect(consoleWarn).not.toHaveBeenCalled()
    expect(fetcher).toHaveBeenCalledTimes(1)
  })

  it('aborts a timed-out request once without automatically retrying', async () => {
    vi.useFakeTimers()
    let signal: AbortSignal | null | undefined
    const fetcher = vi.fn<typeof fetch>().mockImplementation((_url, init) => {
      signal = init?.signal
      return new Promise((_resolve, reject) => {
        signal?.addEventListener('abort', () => reject(new DOMException('raw-abort', 'AbortError')))
      })
    })
    const promise = createApiClient({ fetcher, requestTimeoutMs: 100 }).sessions()
      .catch((value: unknown) => value)
    await vi.advanceTimersByTimeAsync(101)
    expect(signal?.aborted).toBe(true)
    expect(await promise).toBeInstanceOf(ApiError)
    expect(fetcher).toHaveBeenCalledTimes(1)
  })

  it('forwards caller abort and does not create another request', async () => {
    const owner = new AbortController()
    const fetcher = vi.fn<typeof fetch>().mockImplementation((_url, init) => new Promise(
      (_resolve, reject) => init?.signal?.addEventListener('abort', () => {
        reject(new DOMException('secret-unmount-reason', 'AbortError'))
      }),
    ))
    const promise = createApiClient({ fetcher }).sessions(undefined, owner.signal)
      .catch((value: unknown) => value)
    owner.abort()
    const error = await promise
    expect(error).toBeInstanceOf(ApiError)
    expect(String(error)).not.toContain('secret-unmount-reason')
    expect(fetcher.mock.calls[0][1]?.signal?.aborted).toBe(true)
    expect(fetcher).toHaveBeenCalledTimes(1)
  })

  it('rejects malformed success payloads with a safe error', async () => {
    const fetcher = vi.fn<typeof fetch>().mockImplementation(async () => jsonResponse({
      ...success, run_id: '<script>private-hidden</script>', model_steps: -1,
    }))
    const error = await createApiClient({ fetcher }).chat({
      message: 'test', client_request_id: REQUEST,
    }).catch((value: unknown) => value)
    expect(error).toBeInstanceOf(ApiError)
    expect(String(error)).not.toMatch(/script|private-hidden/)
  })

  it('uses bounded cursor and run pages with URL-encoded parameters', async () => {
    const fetcher = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(jsonResponse({ sessions: [], has_more: false, next_cursor: null }))
      .mockResolvedValueOnce(jsonResponse({ turns: [], has_more: false, next_cursor: null }))
      .mockResolvedValueOnce(jsonResponse({ runs: [], has_more: false, next_offset: null }))
    const client = createApiClient({ fetcher })
    await client.sessions('cursor-a')
    await client.turns(SESSION, 'cursor-b')
    await client.runs(SESSION, 20)
    const urls = fetcher.mock.calls.map(([url]) => new URL(String(url), 'http://localhost'))
    expect(urls[0].pathname).toBe('/agent/sessions')
    expect(urls[0].searchParams.get('cursor')).toBe('cursor-a')
    expect(urls[1].pathname).toBe(`/agent/sessions/${SESSION}/turns`)
    expect(urls[1].searchParams.get('cursor')).toBe('cursor-b')
    expect(urls[2].searchParams.get('offset')).toBe('20')
    for (const url of urls) {
      expect(Number(url.searchParams.get('limit'))).toBeGreaterThanOrEqual(1)
      expect(Number(url.searchParams.get('limit'))).toBeLessThanOrEqual(50)
    }
  })

  it('rejects an inconsistent page cursor, malformed whole pair, or invalid Run category safely', async () => {
    const fetcher = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(jsonResponse({ sessions: [], has_more: true, next_cursor: null }))
      .mockResolvedValueOnce(jsonResponse({ turns: [{ run_id: RUN, completed_at: '2026-09-04T00:00:00Z',
        messages: [{ role: 'user', content: 'private-half-turn' }] }], has_more: false, next_cursor: null }))
      .mockResolvedValueOnce(jsonResponse({ runs: [{ run_id: RUN, session_id: SESSION, trace_id: TRACE,
        client_request_id: REQUEST,
        status: 'failed', started_at: '2026-09-04T00:00:00Z', completed_at: null,
        model_step_count: 1, tool_call_count: 0, failure_category: 'PRIVATE_STACK' }], has_more: false, next_offset: null }))
    const api = createApiClient({ fetcher })
    for (const operation of [() => api.sessions(), () => api.turns(SESSION), () => api.runs(SESSION)]) {
      const error = await operation().catch((value: unknown) => value)
      expect(error).toBeInstanceOf(ApiError)
      expect(String(error)).not.toMatch(/PRIVATE|private-half-turn/)
    }
  })

  it('keeps only safe Run metadata and validates the client request identifier used to associate retries', async () => {
    const raw = { run_id: RUN, session_id: SESSION, trace_id: TRACE, client_request_id: REQUEST,
      status: 'failed', started_at: '2026-09-04T00:00:00Z', completed_at: '2026-09-04T00:00:01Z',
      model_step_count: 1, tool_call_count: 0, failure_category: 'RUN_TIMEOUT' }
    const fetcher = vi.fn<typeof fetch>().mockResolvedValue(jsonResponse({ runs: [{ ...raw,
      reasoning: 'PRIVATE_REASONING', arguments: { key: 'PRIVATE_ARGUMENT' }, retryable: true,
      created_at: '2026-09-04T00:00:00Z', updated_at: '2026-09-04T00:00:01Z' }],
    has_more: false, next_offset: null }))
    expect((await createApiClient({ fetcher }).runs(SESSION)).runs).toEqual([raw])
  })

  it.each([5000, 8000])('restores %i non-BMP user characters accepted by the backend', async count => {
    const turn = { run_id: RUN, completed_at: '2026-09-04T00:00:00Z', messages: [
      { role: 'user', content: '😀'.repeat(count) },
      { role: 'assistant', content: '😀'.repeat(8192) },
    ] }
    const fetcher = vi.fn<typeof fetch>().mockResolvedValue(jsonResponse({
      turns: [turn], has_more: false, next_cursor: null,
    }))
    expect((await createApiClient({ fetcher }).turns(SESSION)).turns).toEqual([turn])
  })

  it.each([
    ['user', 'a'.repeat(8001)],
    ['user', '😀'.repeat(8001)],
    ['assistant', '汉'.repeat(10923)],
  ])('rejects a %s history message beyond the persistence boundary', async (role, content) => {
    const fetcher = vi.fn<typeof fetch>().mockResolvedValue(jsonResponse({
      turns: [{ run_id: RUN, completed_at: '2026-09-04T00:00:00Z', messages: [
        { role: 'user', content: role === 'user' ? content : 'question' },
        { role: 'assistant', content: role === 'assistant' ? content : 'answer' },
      ] }], has_more: false, next_cursor: null,
    }))
    await expect(createApiClient({ fetcher }).turns(SESSION)).rejects.toBeInstanceOf(ApiError)
  })

  it('rejects an answer over its UTF-8 byte bound before it becomes visible', async () => {
    const fetcher = vi.fn<typeof fetch>().mockResolvedValue(jsonResponse({
      ...success, answer: '汉'.repeat(10923),
    }))
    await expect(createApiClient({ fetcher }).chat({
      message: 'test', client_request_id: REQUEST,
    })).rejects.toBeInstanceOf(ApiError)
  })

  it('still rejects a whole history page beyond 128 KiB after Unicode counting', async () => {
    const turn = { run_id: RUN, completed_at: '2026-09-04T00:00:00Z', messages: [
      { role: 'user', content: '😀'.repeat(8000) },
      { role: 'assistant', content: '😀'.repeat(8192) },
    ] }
    const fetcher = vi.fn<typeof fetch>().mockResolvedValue(jsonResponse({
      turns: [turn, turn, turn], has_more: false, next_cursor: null,
    }))
    await expect(createApiClient({ fetcher }).turns(SESSION)).rejects.toBeInstanceOf(ApiError)
  })
})
