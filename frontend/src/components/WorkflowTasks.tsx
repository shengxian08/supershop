import { useCallback, useEffect, useRef, useState } from 'react'
import type { ApiClient } from '../api/client'
import { ApiError, safeError } from '../api/errors'
import type { DispatchInput, UiEntity, WorkflowAction, WorkflowPage, WorkflowPlan, WorkflowStatus } from '../api/interaction'
import { DispatchWorkflowControls } from './DispatchWorkflowControls'
import './workflow-tasks.css'
import { ResultGuidance, workflowGuidance } from './TurnGuidance'
import { canCompactOrderWorkflow } from './orderQueryPresentation'
import type { OrderQueryTableData } from './orderQueryPresentation'

export type WorkflowActionHandler = (plan: WorkflowPlan, action: WorkflowAction, selection: UiEntity[], reply?: string, dispatchInput?: DispatchInput) => void
export const workflowLabels: Record<WorkflowStatus, string> = { pending: '待处理', needs_input: '待补充', needs_confirmation: '待确认', running: '执行中', completed: '已完成', failed: '未完成', cancelled: '已取消' }
const labels = { proposal: '查看原提案', resume: '继续处理', aftersale: '查看售后详情', navigate: '查看业务详情' }
const missingFieldLabels = new Map<string, string>(Object.entries({
  carrier: '快递公司', tracking_number: '运单号', reason: '申请原因', quantity: '数量',
  product_id: '具体商品', product: '具体商品', 商品: '具体商品', order_id: '具体订单', order_no: '具体订单', order: '具体订单', 订单: '具体订单',
  budget: '预算', max_price_minor: '预算', price_minor: '商品价格', expected_version: '最新信息',
}))
const empty: WorkflowPage = { items: [], has_more: false, next_cursor: null }

export function ConversationWorkflow({ api, plan, refresh, disabled, onAction, orderQuery, onCurrent }: {
  api: ApiClient; plan: WorkflowPlan; refresh: number; disabled: boolean; onAction: WorkflowActionHandler; orderQuery?: OrderQueryTableData | null; onCurrent?: (plan: WorkflowPlan) => void
}) {
  const [current, setCurrent] = useState(plan), [error, setError] = useState(''), [denied, setDenied] = useState(false), [loading, setLoading] = useState(true), [retry, setRetry] = useState(0)
  const id = plan.id
  useEffect(() => {
    const controller = new AbortController(); setLoading(true); setError('')
    void api.workflow(id, controller.signal).then(value => { if (!controller.signal.aborted) { setCurrent(value); setDenied(false); onCurrent?.(value) } })
      .catch(cause => { if (!controller.signal.aborted) { setError(safeError(cause)); if (cause instanceof ApiError && [401, 403, 404].includes(cause.status)) setDenied(true) } })
      .finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [api, id, refresh, retry, onCurrent])
  return <>{error && <p className="safe-error" role="alert">任务状态暂时无法更新：{error}</p>}{!denied && !canCompactOrderWorkflow(current, orderQuery ?? null) && <WorkflowCard plan={current} onAction={onAction} disabled={disabled || loading || !!error} statusUnavailable={!!error} showGuidance={false} refreshing={loading} refresh={() => setRetry(value => value + 1)} />}</>
}

export function WorkflowCard({ plan, onAction, disabled = false, refresh, refreshing = false, recover, statusUnavailable = false, showGuidance = true }: {
  plan: WorkflowPlan; onAction?: WorkflowActionHandler; disabled?: boolean; refresh?: () => void; refreshing?: boolean; recover?: () => void; statusUnavailable?: boolean; showGuidance?: boolean
}) {
  const [selected, setSelected] = useState<string[]>([])
  const [reply, setReply] = useState('')
  const choices = plan.choices.filter(entity => selected.includes(`${entity.kind}:${entity.id}`))
  const finished = plan.status === 'completed' || plan.status === 'cancelled'
  const dispatch = plan.dispatch_context?.tracking_mode === 'synthetic_auto' && plan.steps.some(step => step.kind === 'dispatch')
  const missingFields = (fields: string[]) => fields.filter(field => !(dispatch && (field === 'tracking_number' && plan.dispatch_context?.tracking_mode === 'synthetic_auto' || field === 'carrier' && plan.dispatch_context?.carrier)))
  const resume = !finished && plan.steps.find(step => step.action?.kind === 'resume')?.action
  const entityFields = new Set(['product_id', 'product', '商品', 'order_id', 'order_no', 'order', '订单', 'selection'])
  const requiresReply = plan.status === 'needs_input' && (plan.choices.length === 0 || plan.steps.some(step => step.status === 'needs_input' && step.missing_fields.some(field => !entityFields.has(field))))
  const missingReply = plan.status === 'needs_input' && (requiresReply ? !reply.trim() : !reply.trim() && !choices.length)
  const invoke = (action: WorkflowAction) => {
    if (action.kind === 'resume' && reply.trim()) onAction?.(plan, action, choices, reply.trim())
    else onAction?.(plan, action, choices)
  }
  return <article className="workflow-card" aria-label={plan.title}>
    <div className="workflow-card-heading"><h3>{plan.title}</h3><span className={`workflow-status workflow-${plan.status}`}>{workflowLabels[plan.status]}</span></div>
    {showGuidance && <ResultGuidance label="任务结果与下一步" value={refreshing ? { result: '正在核对任务当前状态。', next: '读取完成后，按最新状态继续。' } : statusUnavailable ? { result: '暂时无法确认任务当前状态。', next: '先更新原任务状态，再决定下一步。' } : workflowGuidance(plan)} />}
    {plan.summary && (!dispatch || finished) && <p className="workflow-summary">{plan.summary}</p>}
    <ol className="workflow-steps">{plan.steps.map(step => <li key={step.id} className={`workflow-step workflow-${step.status}`}>
      <div><strong>{step.title}</strong><span>{workflowLabels[step.status]}</span></div>
      {step.target && <small>{step.target.label || `${{ product: '商品', order: '订单', aftersale: '售后申请', refund: '退款' }[step.target.kind]} ${step.target.id.slice(0, 8)}`}</small>}
      {step.detail && !(dispatch && step.status === 'needs_input') && <p>{step.detail}</p>}
      {missingFields(step.missing_fields).length > 0 && <p className="workflow-missing">待补充：{[...new Set(missingFields(step.missing_fields).map(field => missingFieldLabels.get(field) ?? '补充信息'))].join('、')}</p>}
      {onAction && (step.proposal || step.action && step.action.kind !== 'resume') && <button type="button" className="subtle" disabled={disabled} onClick={() => invoke(step.proposal ? { kind: 'proposal', target: step.proposal.kind, entity_id: step.proposal.proposal_id } : step.action!)}>
        {step.proposal ? '查看原提案' : labels[step.action!.kind]}</button>}
    </li>)}</ol>
    {plan.clarification && !finished && !dispatch && <p className="workflow-clarification">{plan.clarification}</p>}
    {dispatch && !finished && onAction && <DispatchWorkflowControls key={`${plan.dispatch_context!.candidate_snapshot_id}:${plan.dispatch_context!.revision}`} plan={plan} onAction={onAction} disabled={disabled} />}
    {plan.choices.length > 0 && !finished && !dispatch && <fieldset className="workflow-choices" disabled={disabled}><legend>补充讨论对象</legend>{plan.choices.map(entity => {
      const key = `${entity.kind}:${entity.id}`
      return <label key={key}><input type="checkbox" checked={selected.includes(key)} onChange={event => setSelected(previous => event.target.checked ? [...previous, key] : previous.filter(id => id !== key))} />{entity.label || entity.id.slice(0, 8)}</label>
    })}</fieldset>}
    {resume && onAction && !dispatch && plan.status === 'needs_input' && <label className="workflow-reply">补充任务信息<textarea maxLength={2000} value={reply} disabled={disabled} onChange={event => setReply(event.target.value)} placeholder={requiresReply ? '填写本任务缺少的信息，继续时会带入原任务。' : '可以选择上方对象，或在这里补充说明。'} /></label>}
    <div className="workflow-actions">{resume && onAction && !dispatch && <button type="button" disabled={disabled || missingReply} onClick={() => invoke(resume)}>继续处理</button>}
      {recover && <button type="button" disabled={disabled} onClick={recover}>查看原请求进度</button>}
      {refresh && <button type="button" className="subtle" disabled={refreshing} onClick={refresh}>{refreshing ? '正在更新…' : '更新任务状态'}</button>}</div>
  </article>
}

/** Shares only the server's persisted view; proposal execution stays in its existing flow. */
export function WorkflowTasks({ api, onAction, refresh, disabled = false }: { api: ApiClient; onAction: WorkflowActionHandler; refresh: number; disabled?: boolean }) {
  const [page, setPage] = useState(empty), [loading, setLoading] = useState(false), [error, setError] = useState(''), [refreshing, setRefreshing] = useState<string | null>(null)
  const reader = useRef<AbortController | null>(null), detailReader = useRef<AbortController | null>(null)
  const load = useCallback(async (cursor?: string) => {
    reader.current?.abort(); const controller = new AbortController(); reader.current = controller
    setLoading(true); setError('')
    try {
      const next = await api.workflows(cursor, controller.signal)
      if (!controller.signal.aborted) setPage(old => ({ ...next, items: cursor ? [...new Map([...old.items, ...next.items].map(plan => [plan.id, plan])).values()] : next.items }))
    } catch (cause) { if (!controller.signal.aborted) {
      setError(safeError(cause))
      if (cause instanceof ApiError && [401, 403].includes(cause.status)) { detailReader.current?.abort(); setRefreshing(null); setPage(empty) }
    } }
    finally { if (!controller.signal.aborted) setLoading(false) }
  }, [api])
  useEffect(() => { void load(); return () => { reader.current?.abort(); detailReader.current?.abort() } }, [load, refresh])
  async function update(id: string) {
    detailReader.current?.abort(); const controller = new AbortController(); detailReader.current = controller
    setRefreshing(id); setError('')
    try { const next = await api.workflow(id, controller.signal); if (!controller.signal.aborted) setPage(old => ({ ...old, items: old.items.map(plan => plan.id === id ? next : plan) })) }
    catch (cause) { if (!controller.signal.aborted) {
      setError(safeError(cause))
      if (cause instanceof ApiError && [401, 403, 404].includes(cause.status)) {
        reader.current?.abort(); setLoading(false)
        if (cause.status === 404) setPage(old => ({ ...old, items: old.items.filter(plan => plan.id !== id) }))
        else setPage(empty)
      }
    } }
    finally { if (!controller.signal.aborted) setRefreshing(null) }
  }
  return <section className="workflow-tasks" aria-label="我的任务列表" aria-busy={loading}>
    <div className="workflow-list-heading"><p>跨会话查看目标、进度与待处理步骤。</p><button className="subtle" disabled={loading} onClick={() => void load()}>刷新任务</button></div>
    {error && <p role="alert" className="safe-error">{error}</p>}
    {!loading && !error && !page.items.length && <p className="empty-note">还没有分步任务。直接查询商品、价格和订单也可以从助手开始。</p>}
    {loading && !page.items.length && <p role="status">正在读取我的任务…</p>}
    {page.items.map(plan => <WorkflowCard key={plan.id} plan={plan} onAction={onAction} disabled={disabled || !!error} statusUnavailable={!!error} refresh={() => void update(plan.id)} refreshing={refreshing === plan.id} />)}
    {page.has_more && <button className="subtle" disabled={loading} onClick={() => void load(page.next_cursor!)}>加载更多任务</button>}
  </section>
}
