import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { createApiClient } from '../api/client'
import { parseChat, parseRequestRun, uuid } from '../api/contracts'
import type { ChatRequest, ChatSuccess } from '../api/contracts'
import { CommerceError, createCommerceApi } from '../commerce/api'
import type { SignedIn } from '../commerce/api'
import { parseLiveEvent, parseLiveState } from './liveContracts'
import type { LiveEvent, LiveState } from './liveContracts'

function initialRequest() {
  try { const value = new URLSearchParams(window.location.search).get('request'); return value ? uuid(value) : null }
  catch { return null }
}

export function useLiveRun() {
  const [session, setSession] = useState<SignedIn | null>(null)
  const [authLoading, setAuthLoading] = useState(true)
  const [authVersion, setAuthVersion] = useState(0)
  const [requestId, setRequestId] = useState<string | null>(initialRequest)
  const [activeRequest, setActiveRequest] = useState<string | null>(initialRequest)
  const [events, setEvents] = useState<LiveEvent[]>([])
  const [state, setState] = useState<LiveState | null>(null)
  const [conversationId, setConversationId] = useState<string | null>(null)
  const [result, setResult] = useState<ChatSuccess | null>(null)
  const [sentMessage, setSentMessage] = useState('')
  const [message, setMessage] = useState('搜索耳机。')
  const [sending, setSending] = useState(false)
  const [uncertain, setUncertain] = useState(false)
  const [error, setError] = useState('')
  const [observing, setObserving] = useState(true)
  const [connection, setConnection] = useState('尚未发送')
  const [streamVersion, setStreamVersion] = useState(0)
  const [provider, setProvider] = useState('正在读取')
  const lastSequence = useRef(0)
  const submission = useRef(false)
  const pendingBody = useRef<ChatRequest | null>(null)
  const expired = useCallback(() => {
    setSession(null); setEvents([]); setResult(null); setState(null); setConversationId(null); setActiveRequest(null)
    setError('会话已过期。重新登录后可以继续观察原请求。')
  }, [])
  const commerce = useMemo(() => createCommerceApi({ csrf: session?.csrf_token, onExpired: expired }), [session?.csrf_token, expired])
  const api = useMemo(() => createApiClient({ csrfToken: session?.csrf_token, onExpired: expired }), [session?.csrf_token, expired])
  const running = sending || state?.status === 'running' || Boolean(activeRequest && !state)

  useEffect(() => {
    const controller = new AbortController()
    setAuthLoading(true)
    void commerce.session(controller.signal).then(value => {
      if (!controller.signal.aborted) setSession(value.authenticated ? value : null)
    }).catch(() => { if (!controller.signal.aborted) setError('暂时无法连接 Agent 服务，请确认完整运行服务已启动。') })
      .finally(() => { if (!controller.signal.aborted) setAuthLoading(false) })
    void fetch('/demo/meta', { signal: controller.signal, credentials: 'same-origin', cache: 'no-store' }).then(response => response.json() as Promise<unknown>).then(value => {
      if (controller.signal.aborted || !value || typeof value !== 'object') return
      setProvider('model_provider' in value && value.model_provider === 'deepseek' ? 'DeepSeek Flash · 真实 API' : '本地演示模型 · 无外部调用')
    }).catch(() => {})
    return () => controller.abort()
  }, [authVersion, commerce])

  useEffect(() => {
    const url = new URL(window.location.href)
    url.searchParams.set('mode', 'live')
    if (requestId) url.searchParams.set('request', requestId)
    else url.searchParams.delete('request')
    window.history.replaceState(null, '', url)
  }, [requestId])

  useEffect(() => {
    if (!session || !activeRequest || !observing) return
    const controller = new AbortController()
    const source = new EventSource(`/demo/code-atlas/requests/${activeRequest}/events?after=${lastSequence.current}`)
    let probing = false, complete = false, resultRead = false, retryTimer: ReturnType<typeof setTimeout> | undefined
    setConnection('连接事件流')
    const readTerminalResult = async () => {
      if (resultRead || controller.signal.aborted) return
      resultRead = true
      try {
        const value = await commerce.request(`/agent/requests/${activeRequest}/result`, parseChat, controller.signal)
        if (!controller.signal.aborted) { setResult(value); setError('') }
      } catch {
        if (!controller.signal.aborted) {
          try {
            const current = await api.requestStatus(activeRequest, controller.signal)
            if (!controller.signal.aborted) setError(current.status === 'interrupted' ? '本次 Agent 执行已中断。已采集的事件保留。' : '本次 Agent 未成功完成，或结果读取暂时不可用。可以继续读取原请求。')
          } catch { if (!controller.signal.aborted) setError('结果读取暂时不可用，请恢复观察原请求。') }
        }
      }
    }
    source.addEventListener('state', event => {
      try {
        const value = parseLiveState(JSON.parse((event as MessageEvent<string>).data), activeRequest)
        setState(value); setConversationId(value.session_id); setUncertain(false); setConnection(value.status === 'running' ? '实时接收中' : value.trace_complete ? '调用记录已闭合' : '正在核对最终调用记录')
        if (value.status !== 'running') void readTerminalResult()
      }
      catch { setError('服务端事件格式不匹配，已暂停观察。'); source.close() }
    })
    source.addEventListener('trace', event => {
      try {
        const value = parseLiveEvent(JSON.parse((event as MessageEvent<string>).data))
        if (value.sequence <= lastSequence.current) return
        if (value.sequence !== lastSequence.current + 1) { setError('事件序号出现缺口，请重新连接恢复原记录。'); source.close(); return }
        lastSequence.current = value.sequence
        setEvents(current => [...current, value])
      } catch { setError('执行事件校验失败，已暂停观察。'); source.close() }
    })
    source.addEventListener('complete', () => {
      if (complete || controller.signal.aborted) return
      complete = true; source.close(); setConnection('本次观察完成'); void readTerminalResult()
    })
    source.addEventListener('reconnect', () => { source.close(); retryTimer = setTimeout(() => setStreamVersion(value => value + 1), 250) })
    source.addEventListener('unavailable', () => { source.close(); setConnection('观察已断开'); setError('会话权限或存储暂时不可用，请重新登录或恢复观察。') })
    source.onopen = () => { if (!complete) setConnection('实时接收中') }
    source.onerror = () => {
      if (complete || controller.signal.aborted) return
      setConnection('连接中断，正在重连')
      if (probing) return
      probing = true
      void commerce.request(`/demo/code-atlas/requests/${activeRequest}`, value => value, controller.signal).catch(cause => {
        if (controller.signal.aborted) return
        if (cause instanceof CommerceError && [401, 403, 404].includes(cause.status)) {
          source.close(); setActiveRequest(null); setConnection('无法读取此请求'); setError('原请求不存在、当前身份无权读取，或登录已过期。')
        }
      }).finally(() => { probing = false })
    }
    void api.requestInput(activeRequest, controller.signal).then(value => {
      if (!controller.signal.aborted) setSentMessage(value.message)
    }).catch(() => {})
    return () => { controller.abort(); source.close(); clearTimeout(retryTimer) }
  }, [activeRequest, session, observing, streamVersion, commerce, api])

  async function login() {
    if (submission.current) return
    submission.current = true; setAuthLoading(true); setError('')
    try {
      const response = await fetch('/demo/login/customer', { method: 'POST', credentials: 'same-origin',
        body: new URLSearchParams({ username: 'linxiao', password: 'demo2026' }) })
      if (!response.ok) throw new Error('login failed')
      setAuthVersion(value => value + 1)
    } catch { setError('演示账号登录失败，请检查 Agent 服务或使用原登录页。'); setAuthLoading(false) }
    finally { submission.current = false }
  }

  async function send(original?: ChatRequest) {
    const text = original?.message ?? message.trim()
    if (!session || !text || submission.current || running || !original && uncertain) return
    const body: ChatRequest = original ?? { message: text, client_request_id: crypto.randomUUID(),
      ...(conversationId ? { session_id: conversationId } : {}), response_mode: 'concise' }
    const id = body.client_request_id
    pendingBody.current = body
    submission.current = true; setSending(true); setError(''); setResult(null); setEvents([]); setState(null)
    setActiveRequest(null); lastSequence.current = 0; setRequestId(id); setSentMessage(text); setConnection('正在提交真实请求')
    try {
      const admitted = await commerce.request('/agent/requests', parseRequestRun, undefined, 'POST', body)
      if (admitted.client_request_id !== id) throw new Error('request mismatch')
      setMessage(''); setConversationId(admitted.session_id); setUncertain(false); pendingBody.current = null; setObserving(true); setActiveRequest(id)
    } catch (cause) {
      if (cause instanceof CommerceError && [400, 401, 403, 404, 409, 413, 422, 429].includes(cause.status)) {
        setUncertain(false); pendingBody.current = null; setRequestId(null)
        setError(`请求被服务端拒绝（HTTP ${cause.status}）。请核对输入、身份或当前会话状态。`)
        setConnection('请求未受理')
      } else {
        setUncertain(true)
        setError('提交结果尚未确认，已保留原请求号。先恢复观察；必要时只用原请求号重试，避免重复执行。')
        setConnection('提交结果未知')
      }
    } finally { submission.current = false; setSending(false) }
  }

  function resume() { setError(''); setObserving(true); setActiveRequest(requestId); setStreamVersion(value => value + 1) }
  function clear() {
    if (running || uncertain) return
    setActiveRequest(null); setRequestId(null); setEvents([]); setState(null); setConversationId(null); setResult(null); setSentMessage(''); setError(''); lastSequence.current = 0; setConnection('尚未发送')
  }
  async function cancel() {
    if (!requestId || state?.status !== 'running') return
    try { await api.cancel(requestId); setError('已向服务端提交取消请求，正在等待真实终态。') }
    catch { setError('取消结果未确认，请保留原请求号继续观察。') }
  }
  return { session, authLoading, login, provider, requestId, events, state, result, sentMessage, message, setMessage, send, running, uncertain,
    retryOriginal: () => { if (pendingBody.current) void send(pendingBody.current) },
    sending, error, connection, observing, resume, stop: () => { setObserving(false); setConnection('已停止观察，Agent 继续执行') }, clear, cancel, commerce }
}
