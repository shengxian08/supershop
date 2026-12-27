import type { Run } from './contracts'

import { ApiError } from './errors'

function pause(signal: AbortSignal): Promise<void> {
  return new Promise(resolve => {
    const finish = () => { clearTimeout(timer); signal.removeEventListener('abort', finish); resolve() }
    const timer = setTimeout(finish, 500)
    signal.addEventListener('abort', finish, { once: true })
    if (signal.aborted) finish()
  })
}

export async function watchRequest(api: { requestStatus: (id: string, signal?: AbortSignal) => Promise<Run> }, requestId: string, signal: AbortSignal,
  receive: (run: Run) => void, unavailable: () => void = () => {}) {
  const request = new AbortController()
  const abort = () => request.abort()
  signal.addEventListener('abort', abort, { once: true })
  if (signal.aborted) abort()
  const deadline = setTimeout(() => { if (!request.signal.aborted) unavailable(); request.abort() }, 60000)
  let sequence = -1
  let failures = 0
  try { while (!request.signal.aborted) {
    try {
      const run = await api.requestStatus(requestId, request.signal)
      if (request.signal.aborted) return
      failures = 0
      if (run.client_request_id === requestId && (run.progress_sequence ?? 0) >= sequence) {
        sequence = run.progress_sequence ?? 0
        receive(run)
        if (run.status !== 'running') return run
      }
    } catch (cause) {
      if (request.signal.aborted) return
      failures += 1
      // Permit transient pre-admission 404; expired IDs and permanent auth failures must release UI.
      if (failures >= 10 || (cause instanceof ApiError && [401, 403].includes(cause.status))) {
        unavailable(); return
      }
    }
    await pause(request.signal)
  } } finally { clearTimeout(deadline); signal.removeEventListener('abort', abort); request.abort() }
}
