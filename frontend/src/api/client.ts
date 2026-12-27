import { ApiError, readBoundedErrorCode, trustedAuthenticationFailure } from './errors'
import { parseChat, parseConfig, parseHealth, parsePortfolioPurchaseOutcome, parseRequestInput, parseRequestRun, parseRuns, parseSessions, parseTurns, reasoningEfforts, uuid } from './contracts'
import type { ChatRequest, Run } from './contracts'
import { watchRequest } from './requestProgress'
import { parseUiContext, parseWorkflow, parseWorkflows } from './interaction'
export { ApiError } from './errors'

interface Options { fetcher?: typeof fetch; requestTimeoutMs?: number; csrfToken?: string; onExpired?: () => void }

export function createApiClient({ fetcher = globalThis.fetch.bind(globalThis), requestTimeoutMs = 45000, csrfToken, onExpired }: Options = {}) {
  if (!Number.isFinite(requestTimeoutMs) || requestTimeoutMs <= 0 || requestTimeoutMs > 120000) throw new ApiError(422)
  async function request<T>(path: string, parse: (value: unknown) => T, signal?: AbortSignal, body?: ChatRequest, method?: 'POST' | 'DELETE'): Promise<T> {
    const controller = new AbortController()
    let timedOut = false
    const abort = () => controller.abort()
    signal?.addEventListener('abort', abort, { once: true })
    const timer = setTimeout(() => { timedOut = true; controller.abort() }, requestTimeoutMs)
    const verb = method ?? (body ? 'POST' : 'GET')
    try {
      if (signal?.aborted) throw new ApiError()
      const response = await fetcher(path, {
        method: verb, cache: 'no-store', credentials: 'same-origin',
        redirect: 'error', signal: controller.signal,
        headers: { Accept: 'application/json', ...(body ? { 'Content-Type': 'application/json' } : {}),
          ...(verb !== 'GET' && csrfToken ? { 'X-CSRF-Token': csrfToken } : {}) },
        ...(body ? { body: JSON.stringify(body) } : {}),
      })
      if (!response.ok) {
        if (response.status === 401 && trustedAuthenticationFailure(response.status, await readBoundedErrorCode(response, controller.signal)) && !controller.signal.aborted) onExpired?.()
        throw new ApiError(response.status)
      }
      if (verb === 'DELETE' && response.status === 204) return undefined as T
      if (!response.headers.get('Content-Type')?.toLowerCase().includes('application/json')) throw new ApiError(0, 'invalid')
      return parse(await response.json() as unknown)
    } catch (error) {
      if (timedOut) throw new ApiError(504, 'timeout')
      if (error instanceof ApiError) throw error
      throw new ApiError()
    } finally {
      clearTimeout(timer)
      signal?.removeEventListener('abort', abort)
    }
  }
  function pageQuery(cursor?: string) {
    if (cursor !== undefined && (!cursor.length || cursor.length > 256)) throw new ApiError(422)
    const params = new URLSearchParams({ limit: '20' })
    if (cursor !== undefined) params.set('cursor', cursor)
    return params.toString()
  }
  function chatBody(input: ChatRequest): ChatRequest {
    if (typeof input.message !== 'string' || !input.message.trim() || Array.from(input.message).length > 8000
      || new TextEncoder().encode(input.message).length > 32000) throw new ApiError(422)
    if (input.response_mode !== undefined && input.response_mode !== 'detailed' && input.response_mode !== 'concise') throw new ApiError(422)
    if (input.reasoning_effort !== undefined && !reasoningEfforts.includes(input.reasoning_effort)) throw new ApiError(422)
    if (input.task_mode !== undefined && !['shopping', 'merchant_ops', 'aftersales'].includes(input.task_mode)) throw new ApiError(422)
    return { message: input.message, client_request_id: uuid(input.client_request_id),
      ...(input.ui_context !== undefined ? { ui_context: input.ui_context === null ? null : parseUiContext(input.ui_context) } : {}),
      ...(input.task_mode !== undefined ? { task_mode: input.task_mode } : {}),
      ...(input.response_mode !== undefined ? { response_mode: input.response_mode } : {}),
      ...(input.reasoning_effort !== undefined ? { reasoning_effort: input.reasoning_effort } : {}),
      ...(input.session_id !== undefined ? { session_id: uuid(input.session_id) } : {}) }
  }
  const requestStatus = (requestId: string, signal?: AbortSignal) =>
    request(`/agent/requests/${uuid(requestId)}`, parseRequestRun, signal)
  const result = (requestId: string, signal?: AbortSignal) =>
    request(`/agent/requests/${uuid(requestId)}/result`, parseChat, signal)
  return {
    workflows: (cursor?: string, signal?: AbortSignal) => request(`/agent/workflows${cursor === undefined ? '' : `?cursor=${uuid(cursor)}`}`, parseWorkflows, signal),
    workflow: (id: string, signal?: AbortSignal) => request(`/agent/workflows/${uuid(id)}`, value => {
      const workflow = parseWorkflow(value)
      if (workflow.id !== id) throw new ApiError(0, 'invalid')
      return workflow
    }, signal),
    requestStatus,
    purchaseOutcome: (requestId: string, signal?: AbortSignal) =>
      request(`/agent/requests/${uuid(requestId)}/purchase-outcome`, parsePortfolioPurchaseOutcome, signal),
    result,
    requestInput: (requestId: string, signal?: AbortSignal) =>
      request(`/agent/requests/${uuid(requestId)}/input`, parseRequestInput, signal),
    query: async (input: ChatRequest, signal?: AbortSignal, receive: (run: Run) => void = () => {}) => {
      const body = chatBody(input)
      const admitted = await request('/agent/requests', parseRequestRun, signal, body)
      if (signal?.aborted) throw new ApiError()
      if (admitted.client_request_id !== body.client_request_id
        || (body.session_id && admitted.session_id !== body.session_id)) throw new ApiError(0, 'invalid')
      receive(admitted)
      if (admitted.status === 'running') {
        const terminal = await watchRequest({ requestStatus }, body.client_request_id,
          signal ?? new AbortController().signal, receive)
        if (!terminal || signal?.aborted) throw new ApiError()
      }
      const completed = await result(body.client_request_id, signal)
      if (completed.run_id !== admitted.run_id || completed.session_id !== admitted.session_id) throw new ApiError(0, 'invalid')
      return completed
    },
    cancel: (requestId: string, signal?: AbortSignal) =>
      request(`/agent/requests/${uuid(requestId)}/cancel`, parseRequestRun, signal, undefined, 'POST'),
    config: (signal?: AbortSignal) => request('/demo/config', parseConfig, signal),
    health: (kind: 'live' | 'ready', signal?: AbortSignal) => request(`/health/${kind}`, parseHealth, signal),
    sessions: (cursor?: string, signal?: AbortSignal) => request(`/agent/sessions?${pageQuery(cursor)}`, parseSessions, signal),
    deleteSession: (sessionId: string, signal?: AbortSignal) =>
      request(`/agent/sessions/${uuid(sessionId)}`, () => undefined, signal, undefined, 'DELETE'),
    turns: (sessionId: string, cursor?: string, signal?: AbortSignal) =>
      request(`/agent/sessions/${uuid(sessionId)}/turns?${pageQuery(cursor)}`, parseTurns, signal),
    runs: (sessionId: string, offset = 0, signal?: AbortSignal) => {
      if (!Number.isSafeInteger(offset) || offset < 0 || offset > 1000) throw new ApiError(422)
      return request(`/agent/sessions/${uuid(sessionId)}/runs?limit=20&offset=${offset}`, parseRuns, signal)
    },
    chat: (input: ChatRequest, signal?: AbortSignal) => {
      return request('/agent/chat', parseChat, signal, chatBody(input))
    },
  }
}

export type ApiClient = ReturnType<typeof createApiClient>
