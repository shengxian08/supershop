import type { TaskMode } from '../api/taskOutcome'
import { useCallback, useEffect, useRef, useState } from 'react'
import type { Dispatch, SetStateAction } from 'react'
import type { ApiClient } from '../api/client'
import { isUuid } from '../api/contracts'
import type { ChatRequest, ChatSuccess, ReasoningEffort, Run, RunPage, SessionPage, TurnPage } from '../api/contracts'
import { ApiError, safeError } from '../api/errors'
import { watchRequest } from './requestProgress'
import { visibleRequestMessage } from './requestMessage'
import { useUiContext } from '../context/UiContext'

const emptySessions: SessionPage = { sessions: [], has_more: false, next_cursor: null }
const emptyTurns: TurnPage = { turns: [], has_more: false, next_cursor: null }
const emptyRuns: RunPage = { runs: [], has_more: false, next_offset: null }
function urlSession() {
  const value = new URLSearchParams(window.location.search).get('session')
  return isUuid(value) ? value : null
}
function writeUrl(sessionId: string | null, requestId?: string, preservePurchase = true) {
  const query = new URLSearchParams()
  if (sessionId) query.set('session', sessionId)
  if (requestId) query.set('request', requestId)
  const purchase = new URLSearchParams(window.location.search).get('purchase')
  if (preservePurchase && isUuid(purchase) && (!requestId || requestId === purchase)) query.set('purchase', purchase)
  const path = window.location.pathname
  window.history.replaceState(null, '', `${path}${query.size ? `?${query}` : ''}${window.location.hash}`)
}
const unique = <T,>(rows: T[], key: (row: T) => string): T[] => [...new Map(rows.map(row => [key(row), row])).values()]

export function useWorkspace(api: ApiClient) {
  const { snapshot: snapshotContext, clear: clearContext } = useUiContext()
  const [selected, setSelectedValue] = useState<string | null>(urlSession)
  const selectedRef = useRef(selected)
  const setSelected = useCallback((value: string | null) => {
    selectedRef.current = value
    setSelectedValue(value)
  }, [])
  const [selectionVersion, setSelectionVersion] = useState(0)
  const [sessions, setSessions] = useState(emptySessions)
  const [deletingSessionId, setDeletingSessionId] = useState<string | null>(null)
  const [turns, setTurns] = useState(emptyTurns)
  const [runs, setRuns] = useState(emptyRuns)
  const [message, setMessageValue] = useState('')
  const submittedDraft = useRef<{ requestId: string; value: string } | null>(null)
  const setMessage = useCallback<Dispatch<SetStateAction<string>>>(value => {
    // Editing starts a new draft, even when the user enters the same text again.
    submittedDraft.current = null
    setMessageValue(value)
  }, [])
  const clearSubmittedDraft = useCallback((requestId: string) => {
    const draft = submittedDraft.current
    if (draft?.requestId !== requestId) return
    submittedDraft.current = null
    setMessageValue(current => current === draft.value ? '' : current)
  }, [])
  const [busy, setBusy] = useState(false)
  const [progress, setProgress] = useState<Run | null>(null)
  const [cancelling, setCancelling] = useState(false)
  const [cancelled, setCancelled] = useState(false)
  const progressController = useRef<AbortController | null>(null)
  const progressRef = useRef<Run | null>(null)
  const activeRequest = useRef<ChatRequest | null>(null)
  const localRequest = useRef<string | null>(null)
  const completedRequest = useRef<string | null>(null)
  const currentProgress = () => progressRef.current
  const recoveryRequest = useRef(new URLSearchParams(window.location.search).get('request') ?? new URLSearchParams(window.location.search).get('purchase'))
  const [recoverId, setRecoverId] = useState<string | null>(() =>
    isUuid(recoveryRequest.current) ? recoveryRequest.current : null)
  const [recoverVersion, setRecoverVersion] = useState(0)
  const [historyLoading, setHistoryLoading] = useState(false)
  const [listLoading, setListLoading] = useState(false)
  const [moreLoading, setMoreLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [listError, setListError] = useState<string | null>(null)
  const [readError, setReadError] = useState<string | null>(null)
  const [retry, setRetry] = useState<ChatRequest | null>(null)
  const [pending, setPending] = useState<ChatRequest | null>(null)
  const [latest, setLatest] = useState<{ body: ChatRequest; result: ChatSuccess } | null>(null)
  const [inspection, setInspection] = useState<{ requestId: string; runId?: string } | null>(null)
  const [readVersion, setReadVersion] = useState(0)
  const chatController = useRef<AbortController | null>(null)
  const listController = useRef<AbortController | null>(null)
  const deleteController = useRef<AbortController | null>(null)
  const viewController = useRef<AbortController | null>(null)
  const busyLock = useRef(false)
  const pageLock = useRef(false)
  const inspectedRunId = inspection?.runId
  const inspectedRequestId = inspection?.requestId

  const loadSessions = useCallback(async (cursor?: string) => {
    listController.current?.abort()
    const request = new AbortController()
    listController.current = request
    setListLoading(true); setListError(null)
    try {
      const page = await api.sessions(cursor, request.signal)
      if (request.signal.aborted) return
      setSessions(old => ({ ...page, sessions: cursor
        ? unique([...old.sessions, ...page.sessions], item => item.session_id) : page.sessions }))
    } catch (cause) {
      if (!request.signal.aborted) setListError(safeError(cause))
    } finally { if (!request.signal.aborted) setListLoading(false) }
  }, [api])

  const choose = useCallback((sessionId: string | null) => {
    if (sessionId === null) clearContext()
    setSelectionVersion(version => version + 1)
    progressController.current?.abort()
    progressRef.current = null; activeRequest.current = null
    localRequest.current = null
    completedRequest.current = null
    setProgress(null); setCancelling(false); setCancelled(false)
    setRecoverId(null)
    chatController.current?.abort()
    viewController.current?.abort()
    busyLock.current = false; pageLock.current = false
    setBusy(false); setMoreLoading(false); setLatest(null); setInspection(null); setRetry(null); setPending(null); setError(null)
    setReadError(null); setTurns(emptyTurns); setRuns(emptyRuns); setMessage('')
    setSelected(sessionId); writeUrl(sessionId, undefined, false)
    // Selecting the same session is an explicit refresh too.
    setReadVersion(value => value + 1)
  }, [setMessage, clearContext, setSelected])

  async function removeSession(sessionId: string) {
    if (deleteController.current) return
    const controller = new AbortController()
    deleteController.current = controller
    setDeletingSessionId(sessionId); setListError(null)
    try {
      await api.deleteSession(sessionId, controller.signal)
      if (controller.signal.aborted) return
      listController.current?.abort()
      setSessions(old => ({ ...old, sessions: old.sessions.filter(item => item.session_id !== sessionId) }))
      if (selectedRef.current === sessionId) choose(null)
      void loadSessions()
    } catch (cause) {
      if (!controller.signal.aborted) setListError(cause instanceof ApiError && cause.status === 409
        ? '会话正在执行，请完成或取消后再删除。' : safeError(cause))
    } finally {
      if (deleteController.current === controller) deleteController.current = null
      if (!controller.signal.aborted) setDeletingSessionId(null)
    }
  }

  useEffect(() => {
    void loadSessions()
    const onPop = () => choose(urlSession())
    window.addEventListener('popstate', onPop)
    return () => {
      window.removeEventListener('popstate', onPop)
      listController.current?.abort(); chatController.current?.abort()
      deleteController.current?.abort()
      progressController.current?.abort()
    }
  }, [choose, loadSessions])

  const receiveProgress = useCallback((snapshot: Run) => {
    const previous = progressRef.current
    if (previous?.client_request_id === snapshot.client_request_id
      && ((previous.progress_sequence ?? 0) > (snapshot.progress_sequence ?? 0)
        || (previous.status !== 'running' && snapshot.status === 'running'))) return
    progressRef.current = snapshot; setProgress(snapshot)
    if (previous?.client_request_id !== snapshot.client_request_id) void loadSessions()
    setRuns(old => ({ ...old, runs: unique([...old.runs, snapshot], run => run.run_id) }))
    setSelected(snapshot.session_id)
    setInspection({ requestId: snapshot.client_request_id, runId: snapshot.run_id })
    writeUrl(snapshot.session_id, snapshot.status !== 'succeeded' ? snapshot.client_request_id : undefined)
    if (snapshot.status === 'interrupted' && snapshot.cancel_requested) {
      progressController.current?.abort(); chatController.current?.abort()
      busyLock.current = false; setBusy(false); setCancelling(false); setCancelled(true); setError(null)
      const original = activeRequest.current
      if (original) setRetry({ ...original, session_id: snapshot.session_id,
        client_request_id: crypto.randomUUID() })
      setReadVersion(value => value + 1)
    }
  }, [loadSessions, setSelected])

  useEffect(() => {
    const requestId = recoverId
    if (!isUuid(requestId)) return
    const controller = new AbortController()
    progressController.current = controller
    busyLock.current = true; setBusy(true)
    async function recover() {
      let original: ChatRequest | null = null
      try {
        original = await api.requestInput(requestId!, controller.signal)
        if (controller.signal.aborted) return
        if (original.client_request_id !== requestId) throw new ApiError(0, 'invalid')
        activeRequest.current = original; setPending(original)
      } catch (cause) {
        if (controller.signal.aborted) return
        // Old synchronous runs have no durable input record, but can still be observed.
        if (!(cause instanceof ApiError && cause.status === 404)) {
          setError(safeError(cause))
        }
      }
      try {
        const terminal = await watchRequest(api, requestId!, controller.signal, receiveProgress)
        if (controller.signal.aborted) return
        if (!terminal) throw new ApiError()
        if (terminal.status === 'succeeded') {
          if (original) {
            const result = await api.result(requestId!, controller.signal)
            if (controller.signal.aborted) return
            if (result.run_id !== terminal.run_id || result.session_id !== terminal.session_id) throw new ApiError(0, 'invalid')
            setLatest({ body: original, result }); setPending(null); setRetry(null); setError(null)
            clearSubmittedDraft(requestId!)
          }
        } else {
          if (original) setRetry({ ...original, client_request_id: crypto.randomUUID() })
          setError(terminal.status === 'interrupted'
            ? '本次执行已中断，可以重试原请求。' : '本次查询未能完成，可以重试原请求。')
        }
        setReadVersion(value => value + 1); void loadSessions()
      } catch {
        if (!controller.signal.aborted) {
          if (completedRequest.current === requestId) { setRetry(null); setError(null) }
          else {
            if (original) setRetry(original)
            setError('暂时无法确认这次请求的状态。查询可能仍在后台执行，请继续查看或刷新历史。')
          }
        }
      } finally {
        if (!controller.signal.aborted) { busyLock.current = false; setBusy(false); setCancelling(false) }
      }
    }
    void recover()
    return () => controller.abort()
  }, [api, recoverId, recoverVersion, receiveProgress, loadSessions, clearSubmittedDraft])

  useEffect(() => {
    const request = new AbortController()
    viewController.current = request
    pageLock.current = false; setMoreLoading(false)
    setTurns(emptyTurns); setRuns(emptyRuns); setReadError(null)
    if (!selected) { setHistoryLoading(false); return () => request.abort() }
    setHistoryLoading(true)
    async function loadRuns(sessionId: string): Promise<RunPage> {
      let page = await api.runs(sessionId, 0, request.signal)
      let rows = page.runs
      let offset = 0
      // The existing Run endpoint is ascending. Scan bounded pages to find the
      // active request when reopening, or the requested result after a send.
      while (page.has_more && (!inspectedRequestId || !rows.some(run => run.client_request_id === inspectedRequestId
        || run.run_id === inspectedRunId))) {
        const next = page.next_offset
        if (request.signal.aborted) return emptyRuns
        if (next === null || next <= offset || next > 1000) throw new ApiError(0, 'invalid')
        offset = next
        page = await api.runs(sessionId, offset, request.signal)
        rows = unique([...rows, ...page.runs], run => run.run_id)
      }
      return { ...page, runs: rows }
    }
    void Promise.all([api.turns(selected, undefined, request.signal), loadRuns(selected)])
      .then(([nextTurns, nextRuns]) => {
        if (request.signal.aborted) return
        setTurns(nextTurns); setRuns(nextRuns)
        const active = nextRuns.runs.find(run => run.status === 'running')
        if (active && !busyLock.current) setRecoverId(active.client_request_id)
      }).catch(cause => { if (!request.signal.aborted) setReadError(safeError(cause)) })
      .finally(() => { if (!request.signal.aborted) setHistoryLoading(false) })
    return () => request.abort()
  }, [api, selected, readVersion, inspectedRequestId, inspectedRunId])

  const pendingRecovered = pending !== null && runs.runs.some(run => run.client_request_id === pending.client_request_id
    && run.status === 'succeeded' && turns.turns.some(turn => turn.run_id === run.run_id))
  useEffect(() => {
    // A response can be lost after commit. Wait for a succeeded run AND its full
    // persisted turn, including turns discovered by subsequent history paging.
    if (!pendingRecovered || !pending) return
    completedRequest.current = pending.client_request_id
    setPending(null); setRetry(null); setError(null)
    clearSubmittedDraft(pending.client_request_id)
  }, [pendingRecovered, pending, clearSubmittedDraft])

  async function more(kind: 'turns' | 'runs') {
    const controller = viewController.current
    if (!selected || !controller || controller.signal.aborted || pageLock.current) return
    pageLock.current = true; setMoreLoading(true); setReadError(null)
    try {
      if (kind === 'turns' && turns.next_cursor) {
        const page = await api.turns(selected, turns.next_cursor, controller.signal)
        if (!controller.signal.aborted) setTurns(old => ({ ...page,
          turns: unique([...old.turns, ...page.turns], item => item.run_id) }))
      } else if (kind === 'runs' && runs.next_offset !== null) {
        const page = await api.runs(selected, runs.next_offset, controller.signal)
        if (!controller.signal.aborted) setRuns(old => ({ ...page,
          runs: unique([...old.runs, ...page.runs], item => item.run_id) }))
      }
    } catch (cause) { if (!controller.signal.aborted) setReadError(safeError(cause)) }
    finally {
      if (!controller.signal.aborted) { pageLock.current = false; setMoreLoading(false) }
    }
  }

  async function send(original?: ChatRequest, options?: { detailed: boolean; taskMode?: TaskMode; reasoningEffort?: ReasoningEffort }) {
    if (busyLock.current || (!original && !message.trim())) return
    const context = original ? undefined : snapshotContext()
    const body: ChatRequest = original ?? { message, ...(options?.taskMode ? { task_mode: options.taskMode } : {}), ...(options ? { response_mode: options.detailed ? 'detailed' as const : 'concise' as const } : {}), client_request_id: crypto.randomUUID(),
      ...(options?.reasoningEffort ? { reasoning_effort: options.reasoningEffort } : {}),
      ...(context ? { ui_context: context } : {}),
      ...(selected ? { session_id: selected } : {}) }
    const usesDraft = !original || Boolean(message) && (message === body.message || message === visibleRequestMessage(body.message))
    submittedDraft.current = usesDraft ? { requestId: body.client_request_id, value: message } : null
    if (usesDraft) setMessageValue('')
    busyLock.current = true; setBusy(true); setError(null); setRetry(null); setPending(body)
    // The frozen request owns this selection now. Retries keep their original
    // snapshot and must not consume a newer selection from the composer.
    if (!original) clearContext()
    setCancelled(false); setCancelling(false); setProgress(null); progressRef.current = null
    activeRequest.current = body
    localRequest.current = body.client_request_id
    completedRequest.current = null
    const controller = new AbortController()
    chatController.current = controller
    const monitor = new AbortController()
    progressController.current?.abort(); progressController.current = monitor
    // Store identifiers only, so refresh can recover status without storing message content.
    writeUrl(selected, body.client_request_id)
    try {
      const result = await api.query(body, controller.signal, receiveProgress)
      if (controller.signal.aborted) return
      setLatest({ body, result }); setPending(null); setSelected(result.session_id); writeUrl(result.session_id)
      setInspection({ requestId: body.client_request_id, runId: result.run_id })
      clearSubmittedDraft(body.client_request_id)
      setReadVersion(value => value + 1)
      void loadSessions()
    } catch (cause) {
      if (!controller.signal.aborted) {
        if (completedRequest.current === body.client_request_id) return
        try {
          const confirmed = await api.requestStatus(body.client_request_id, monitor.signal)
          if (!controller.signal.aborted && confirmed.client_request_id === body.client_request_id) receiveProgress(confirmed)
        } catch { /* Unknown outcome retains the original idempotency key. */ }
        if (controller.signal.aborted) return
        if (completedRequest.current === body.client_request_id) return
        const snapshot = currentProgress()
        setError(snapshot?.status === 'running'
          ? '暂时无法确认这次请求的状态。查询可能仍在后台执行，请继续查看或刷新历史。'
          : snapshot?.status === 'interrupted' ? '本次执行已中断，可以重试原请求。' : safeError(cause))
        setRetry(snapshot && ['failed', 'interrupted'].includes(snapshot.status)
          ? { ...body, session_id: snapshot.session_id, client_request_id: crypto.randomUUID() } : body)
        const draft = submittedDraft.current
        if (draft?.requestId === body.client_request_id) setMessageValue(current => current || draft.value)
        setReadVersion(value => value + 1); void loadSessions()
        setInspection({ requestId: body.client_request_id })
      }
    } finally {
      monitor.abort()
      if (!controller.signal.aborted) { busyLock.current = false; setBusy(false) }
    }
  }

  async function cancel() {
    const snapshot = progressRef.current
    const requestId = snapshot?.client_request_id ?? activeRequest.current?.client_request_id
    if (!requestId || !busyLock.current || cancelling) return
    const monitor = progressController.current
    setCancelling(true)
    try {
      const result = await api.cancel(requestId, monitor?.signal)
      if (monitor?.signal.aborted) return
      receiveProgress(result)
      if (result.status !== 'running') setCancelling(false)
    } catch (cause) {
      if (!monitor?.signal.aborted) { setCancelling(false); setError(safeError(cause)) }
    }
  }

  function continueRequest() {
    const requestId = progressRef.current?.client_request_id ?? retry?.client_request_id
    if (busyLock.current || !requestId) return
    setError(null); setRecoverId(requestId); setRecoverVersion(value => value + 1)
  }

  const markPurchaseRecovered = useCallback((requestId: string) => {
    if ((activeRequest.current?.client_request_id ?? progressRef.current?.client_request_id) !== requestId) return
    completedRequest.current = requestId
    setPending(null); setRetry(null); setError(null); clearSubmittedDraft(requestId)
  }, [clearSubmittedDraft])

  return { selected, selectionVersion, sessions, turns, runs, message, setMessage, busy, historyLoading, listLoading,
    deletingSessionId, removeSession,
    moreLoading, error: pendingRecovered ? null : error, listError, readError,
    retry: pendingRecovered ? null : retry, pending: pendingRecovered ? null : pending,
    latest, inspection, choose, send, more, loadSessions, progress, cancelling, cancelled, cancel, continueRequest, localRequestId: localRequest.current,
    markPurchaseRecovered,
    refreshHistory: () => {
      setReadVersion(value => value + 1)
      if (progressRef.current?.status === 'running') continueRequest()
    } }
}
