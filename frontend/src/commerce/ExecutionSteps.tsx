import type { WorkflowAction } from '../api/interaction'
import { useEffect, useRef, useState } from 'react'
import { CommerceError, confirmedAccessDenied, type Role } from './api'
import { ResultCards, money } from '../components/ResultCards'
import { fieldLabels, toolLabels, type ExecutionApi, type ExecutionStep, type StepField, type StepLink, type StepPage } from './executionApi'

type Props = { api: ExecutionApi; runId: string; role: Role; open: (link: StepLink) => void; fill: (message: string) => void; onAccessChanged: () => void; onBusinessAction?: (action: WorkflowAction) => void }
const states = { running: '执行中', succeeded: '完成', failed: '失败', interrupted: '结果未完整记录' }
const errors = { timeout: '执行超时', invalid_input: '业务输入未通过校验', forbidden: '当前权限不足', not_found: '未找到可访问的业务记录', conflict: '业务状态或请求冲突', capacity: '达到执行限额', unavailable: '服务暂不可用', invalid_result: '返回内容未通过校验', unknown_tool: '请求的工具未提供', failed: '本步执行失败', interrupted: '本步结果记录不完整，请核实业务记录' }

export function ExecutionSteps(props: Props) {
  return <Timeline key={`${props.runId}:${props.role ?? 'customer'}`} {...props} />
}
function Timeline({ api, runId, role, open, fill, onAccessChanged, onBusinessAction }: Props) {
  const [page, setPage] = useState<StepPage | null>(null), [busy, setBusy] = useState(true), [error, setError] = useState(''), [stopped, setStopped] = useState(false)
  const [request, setRequest] = useState<{ after: number; mode: 'reset' | 'more' | 'tail'; tick: number }>({ after: 0, mode: 'reset', tick: 0 })
  const latest = useRef<StepPage | null>(null), locked = useRef(false)
  useEffect(() => {
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout> | undefined
    setBusy(true)
    void api.read(runId, request.after, controller.signal).then(result => {
      if (controller.signal.aborted) return
      if (result.access_role !== role) { latest.current = null; setPage(null); setStopped(true); onAccessChanged(); return }
      const items = request.mode === 'reset' ? result.items : [...(latest.current?.items ?? []).filter(old => !result.items.some(item => item.sequence === old.sequence)), ...result.items].sort((a, b) => a.sequence - b.sequence)
      const next = { ...result, items }; latest.current = next; setPage(next); setError('')
      if (result.run_status === 'running' && !result.has_more) {
        const last = items.at(-1), after = last ? last.sequence - Number(last.status === 'running') : 0
        timer = setTimeout(() => setRequest(current => ({ after, mode: 'tail', tick: current.tick + 1 })), 2000)
      }
    }).catch(cause => {
      if (controller.signal.aborted) return
      setError(cause instanceof CommerceError ? cause.message : '暂时无法读取执行步骤，请刷新核实最新状态。')
      if (confirmedAccessDenied(cause)) { latest.current = null; setPage(null); setStopped(true); onAccessChanged() }
    }).finally(() => { if (!controller.signal.aborted) { locked.current = false; setBusy(false) } })
    return () => { controller.abort(); clearTimeout(timer) }
  }, [api, runId, role, request, onAccessChanged])
  function load(more: boolean) {
    if (locked.current || stopped) return
    locked.current = true; setBusy(true); setError('')
    if (!more) { latest.current = null; setPage(null) }
    setRequest(current => ({ after: more ? page?.next_after ?? 0 : 0, mode: more ? 'more' : 'reset', tick: current.tick + 1 }))
  }
  return <section className="execution-steps" aria-label="执行步骤">
    <div className="execution-heading"><h3>执行步骤</h3><button type="button" disabled={busy || stopped} onClick={() => load(false)}>刷新步骤</button></div>
    <p className="muted">展开核对本步业务输入与结果。运行中自动更新已加载的末尾记录。</p>
    {error && <p className="safe-error" role="alert">{error}</p>}
    {busy && !page && <p role="status">正在读取执行步骤…</p>}
    {!busy && !error && !stopped && !page?.items.length && <p className="muted">当前权限下暂无步骤记录。较早运行未保存步骤。</p>}
    <ol>{page?.items.map(item => <Step key={item.sequence} item={item} open={open} fill={fill} onBusinessAction={onBusinessAction} disabled={stopped} />)}</ol>
    {page?.has_more && <button type="button" disabled={busy || stopped} onClick={() => load(true)}>加载更多步骤</button>}
    {page?.run_status === 'running' && !page.has_more && <p role="status" className="muted">等待本次运行的新进展…</p>}
  </section>
}

function Fields({ values }: { values: StepField[] }) {
  const texts: Record<string, string> = { answer: '最终答复', tool_request: '请求调用工具', first: '第一页', continuation: '继续分页', create: '创建草稿', update: '更新草稿', publish: '发布商品', unpublish: '下架商品', archive: '归档商品', generate: '生成图片', edit: '编辑图片' }
  return <dl className="execution-fields">{values.map(field => {
    const amount = field.key === 'price_minor' || field.key === 'total_amount_minor'
    const value = amount ? money(typeof field.value === 'number' ? field.value : null, field.currency) : field.value === null ? '暂无记录' : typeof field.value === 'boolean' ? field.value ? '是' : '否' : field.value === '' ? '无' : (['response_type', 'page', 'operation'].includes(field.key) && typeof field.value === 'string' ? texts[field.value] ?? field.value : String(field.value))
    return <div key={field.key}><dt>{fieldLabels[field.key]}</dt><dd>{value}</dd></div>
  })}</dl>
}
function Step({ item, open, fill, disabled, onBusinessAction }: { item: ExecutionStep; open: Props['open']; fill: Props['fill']; disabled: boolean; onBusinessAction?: Props['onBusinessAction'] }) {
  const d = item.display
  return <li><details className="execution-step">
    <summary><strong>{item.sequence} · {item.kind === 'model' ? `模型调用 ${item.model_step}` : toolLabels[item.tool_name!]}</strong><span className={`execution-status is-${item.status}`}>{states[item.status]}</span></summary>
    <p className="execution-timing">{new Date(item.started_at).toLocaleString('zh-CN')} · {item.duration_ms === null ? '耗时尚未确认' : `${(item.duration_ms / 1000).toLocaleString('zh-CN', { maximumFractionDigits: 3 })} 秒`}</p>
    {item.error && <p className="safe-error">{errors[item.error]}</p>}
    <h4>业务输入</h4>{d.input.length ? <Fields values={d.input} /> : <p className="muted">没有可展示的已校验输入。</p>}
    <h4>本步结果</h4>
    {d.output.map((record, index) => <div className="execution-record" key={index}><Fields values={record.fields} /></div>)}
    {d.presentation && <ResultCards presentation={d.presentation} fill={fill} onBusinessAction={onBusinessAction} disabled={disabled} />}
    {d.proposal && <button type="button" className="primary" disabled={disabled} onClick={() => open(d.proposal!)}>查看当前提案并核对</button>}
    {!d.output.length && !d.presentation && !d.proposal && <p className="muted">{item.status === 'running' ? '等待工具或模型返回。' : '没有可展示的业务返回内容。'}</p>}
    {d.truncated && <p className="catalog-notice">展示内容达到上限，部分字段或结果已截断。提案请打开当前记录核对完整方案。</p>}
    {(item.status === 'failed' || item.status === 'interrupted') && <p className="muted">失败或中断不表示业务已回滚，请核实关联提案及结果。</p>}
  </details></li>
}
