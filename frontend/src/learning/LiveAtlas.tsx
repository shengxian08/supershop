import { useEffect, useMemo, useRef, useState } from 'react'
import { CommerceError } from '../commerce/api'
import type { AtlasStep } from './catalog'
import { parseSourceDocument } from './liveContracts'
import { diagramFocus, diagramId, ReferenceGraph } from './ReferenceGraph'
import type { DiagramNode } from './ReferenceGraph'
import { ReferenceLog, ReferencePage, ReferenceStepper } from './ReferenceLayout'
import { SourceInspector } from './SourceInspector'
import type { SourceDocument } from './SourceInspector'
import { useLiveRun } from './useLiveRun'

function data(value: Record<string, unknown> | undefined): string {
  return value && Object.keys(value).length ? JSON.stringify(Object.fromEntries(Object.entries(value).map(([key, item]) => {
    if (['input', 'validated_arguments'].includes(key) && typeof item === 'string') { try { return [key, JSON.parse(item) as unknown] } catch { /* Keep the bounded summary. */ } }
    return [key, item]
  })), null, 2) : '无额外字段'
}
export default function LiveAtlas() {
  const run = useLiveRun()
  const [selected, setSelected] = useState<{ request: string | null; index: number } | null>(null)
  const [moduleInspection, setModuleInspection] = useState<{ request: string | null; node: DiagramNode } | null>(null)
  const inspectedModule = moduleInspection?.request === run.requestId ? moduleInspection.node : null
  const following = !selected || selected.request !== run.requestId
  const index = following ? Math.max(0, run.events.length - 1) : Math.min(selected.index, Math.max(0, run.events.length - 1))
  const event = run.events[index]
  const entry = event ? run.events.find(item => item.span_id === event.span_id && item.phase === 'enter') : undefined
  const terminal = event ? run.events.find(item => item.span_id === event.span_id && item.phase !== 'enter') : undefined
  const parent = event?.parent_id ? run.events.find(item => item.span_id === event.parent_id) : undefined
  const connection = event && parent ? event.phase === 'enter' ? { from: diagramId(parent.node), to: diagramId(event.node) } : { from: diagramId(event.node), to: diagramId(parent.node) } : undefined
  const sourceKey = `${run.requestId}:${event?.sequence}:${event?.source.sha256}`
  const [source, setSource] = useState<{ key: string; document?: SourceDocument; error?: string }>({ key: '' })
  const cache = useRef(new Map<string, SourceDocument['file']>())
  const eventByNode = useMemo(() => new Map(run.events.map((item, number) => [diagramId(item.node), number])), [run.events])
  useEffect(() => { window.document.title = 'Supershop · 真实请求流转' }, [])
  useEffect(() => {
    if (!event || !run.requestId) return
    const controller = new AbortController(), key = event.source.path + ':' + event.source.sha256
    const cached = cache.current.get(key)
    if (cached) setSource({ key: sourceKey, document: { file: cached, reference: { id: 'live', path: event.source.path, start: Math.max(1, event.source.line - 3), end: Math.min(cached.lines, event.source.line + 35), focusStart: event.source.line, focusEnd: Math.min(cached.lines, event.source.line + 3) } } })
    else void run.commerce.request(`/demo/code-atlas/requests/${run.requestId}/source/${event.sequence}`, value => parseSourceDocument(value, event), controller.signal).then(document => {
      if (!controller.signal.aborted) { cache.current.set(key, document.file); setSource({ key: sourceKey, document }) }
    }).catch(error => { if (!controller.signal.aborted) setSource({ key: sourceKey, error: error instanceof CommerceError && error.status === 409 ? '源码与执行版本不一致，请重新启动服务后查看新请求。' : '对应源码暂时无法读取。' }) })
    return () => controller.abort()
  }, [event, sourceKey, run.requestId, run.commerce])
  const document = source.key === sourceKey ? source.document : undefined
  const step: AtlasStep | null = event ? { title: `${event.title} · ${{ enter: '进入', exit: '返回', error: '异常', cancelled: '中断' }[event.phase]}`, subtitle: event.source.function, node: event.node, source: 'worker',
    description: `${event.source.function}${terminal ? ` 本次调用耗时 ${terminal.duration_ms} ms。${event.phase === 'enter' ? '所选为历史进入事件，该调用已经结束。' : ''}` : run.state?.status === 'running' ? ' 正在执行，等待真实返回。' : ' 尚无返回记录，请结合运行终态核对。'}`, input: data(entry?.data), output: terminal ? data(terminal.data) : '等待实际返回' } : null
  const shownStep: AtlasStep | null = inspectedModule ? { title: `查看模块 ${inspectedModule.title}`, subtitle: inspectedModule.file, node: 'runtime', source: inspectedModule.source,
    description: '这是当前项目的源码快照。该模块尚未出现在本次采集记录中，不代表本次请求执行了此调用。点击下一步继续查看真实事件。', input: '', output: '' } : step
  return <ReferencePage><div className="reference-scenario"><span>场景：真实 Agent 请求</span><nav className="reference-mode-links" aria-label="观察模式"><a href="?mode=tutorial">示例讲解</a><span className="is-current">真实运行</span></nav></div>
    {run.session ? <form className="reference-live-message" aria-label="发送真实请求" onSubmit={event => { event.preventDefault(); setSelected(null); setModuleInspection(null); void run.send() }}><input aria-label="发送给真实 Agent 的消息" value={run.message} onChange={event => run.setMessage(event.target.value)} disabled={run.sending || run.uncertain} placeholder="输入一条消息，观察实际请求流转" /><button disabled={run.running || run.uncertain || !run.message.trim()}>{run.running ? '执行中…' : run.uncertain ? '提交待核对' : '发送'}</button></form> : <div className="reference-live-login"><span>{run.authLoading ? '正在检查会话…' : '使用当前商城会话，或登录本机顾客账号。'}</span><button disabled={run.authLoading} onClick={() => void run.login()}>使用顾客演示账号登录</button></div>}
    <div className="reference-live-actions"><span>{run.provider} · {run.connection}</span>{run.requestId && <><button type="button" onClick={() => { setSelected(null); setModuleInspection(null) }}>{following ? '正在跟随实际事件' : '继续跟随'}</button><button type="button" onClick={run.observing ? run.stop : run.resume}>{run.observing ? '停止观察' : '恢复观察'}</button>{run.state?.status === 'running' && <button onClick={() => void run.cancel()}>取消执行</button>}<button disabled={run.running || run.uncertain} onClick={() => { setModuleInspection(null); setSelected(null); run.clear() }}>新请求</button></>}{inspectedModule && <button onClick={() => setModuleInspection(null)}>返回实际事件</button>}{run.uncertain && <button onClick={run.retryOriginal}>用原请求号重试</button>}</div>
    {run.error && <p className="reference-live-error" role="alert">{run.error}</p>}
    <ReferenceStepper index={index} count={run.events.length} title={shownStep?.title ?? '等待真实请求'} description={shownStep?.description ?? '发送消息后，实际经过的模块、输入输出和对应源码会按事件逐步出现。'} seek={index => { setModuleInspection(null); setSelected({ request: run.requestId, index }) }} />
    <div className="reference-panels" data-run-status={run.state?.status ?? 'idle'} data-event-count={run.events.length}><ReferenceGraph active={inspectedModule?.id ?? (event ? diagramFocus(event.node, 'worker') : '')} connection={inspectedModule ? undefined : connection} select={node => { const number = eventByNode.get(node.id); if (number !== undefined) { setModuleInspection(null); setSelected({ request: run.requestId, index: number }) } else { setModuleInspection({ request: run.requestId, node }); setSelected({ request: run.requestId, index }) } }} /><div className="reference-right">{shownStep && (inspectedModule || document) ? <SourceInspector key={inspectedModule?.id ?? `${run.requestId}:${event?.span_id}`} step={shownStep} document={inspectedModule ? undefined : document} live={!inspectedModule} /> : <section className="reference-source reference-source-empty">{source.key === sourceKey && source.error ? source.error : '等待本次执行的真实源码…'}</section>}<ReferenceLog input={inspectedModule ? undefined : step?.input} output={inspectedModule ? undefined : step?.output}
      dataLabel={inspectedModule ? undefined : '实际数据'}
      summary={!inspectedModule && event ? `${event.source.function}：输入 ${Object.keys(entry?.data ?? {}).join('、') || '无额外字段'}；${terminal ? `结果 ${String(terminal.data.result_type ?? terminal.data.error_type ?? terminal.phase)}${typeof terminal.data.returned_count === 'number' ? `，返回 ${terminal.data.returned_count} 条` : ''}` : '等待真实返回'}` : undefined}
      records={run.events.length ? <details className="reference-execution-record"><summary>执行记录（{run.events.length} 条原始事件）</summary><pre className="reference-log-lines">{run.events.map(item => `${String(item.sequence).padStart(2, '0')}  ${item.title} · ${{ enter: '进入', exit: '返回', error: '异常', cancelled: '中断' }[item.phase]}${item.duration_ms === null ? '' : ` (${item.duration_ms} ms)`}`).join('\n')}</pre></details> : undefined}
      footer={<>实际事件： {run.events.length}{run.state?.truncated ? ' · 已达到采集上限' : ''}{run.state?.recording_error ? ' · 采集可能不完整' : ''}</>}
    >{run.result ? <section className="reference-result"><h3>实际回答</h3><div className="reference-answer">{run.result.answer}</div></section> : undefined}</ReferenceLog></div></div>
    <p className="reference-footnote">这里显示服务端实际采集的函数入口，源码按执行版本核对。上一步 / 下一步只查看原事件，不重新执行请求。</p>
  </ReferencePage>
}
