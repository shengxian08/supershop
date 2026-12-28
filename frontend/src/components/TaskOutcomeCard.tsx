import type { TaskFact, TaskOutcome } from '../api/taskOutcome'
import { fieldLabels, readableValue } from './resultFormatting'
import { AssistantAnswer } from './AssistantAnswer'
import type { CatalogRunCompletion } from '../commerce/catalogCompletion'
import type { DispatchProposal } from '../commerce/dispatchProposalApi'
import { completedDispatchTask, readDispatchTask } from '../commerce/dispatchPresentation'
import { DispatchTaskDetails } from './DispatchTaskDetails'

const outcomeLabels: Record<TaskOutcome['outcome'], string> = { verified: '已核查工具事实', needs_input: '需要补充条件', needs_confirmation: '提案等待独立确认', unknown: '结果尚未确认', failed: '任务失败' }
const clarificationLabels: Record<string, string> = { budget: '预算', budget_minor: '预算', currency: '币种', wearing_style: '佩戴方式', order: '订单号', order_id: '订单号', order_no: '订单号', reason: '售后原因', product: '商品', product_id: '商品', quantity: '数量', constraints: '可以放宽的筛选条件', selection: '要继续比较或选择的商品', use_case: '使用场景' }
const normalizePath = (path: string) => path.replace(/\[(\d+)\]/g, '.$1')
const fieldKey = (path: string) => normalizePath(path).split('.').at(-1) ?? ''
const implementationFields = new Set(['product_version', 'published_revision', 'version'])

function resultTitle({ task_mode, intent }: TaskOutcome) {
  if (task_mode === 'shopping') return '选购查询结果'
  if (task_mode === 'merchant_ops') return '商品与经营结果'
  if (intent === 'tracking') return '物流查询结果'
  if (intent === 'order_lookup') return '订单查询结果'
  if (intent === 'policy_query') return '政策查询结果'
  return '售后查询结果'
}

function factCurrency(fact: TaskFact, facts: TaskFact[]): string | null {
  const path = normalizePath(fact.path), prefix = path.includes('.') ? path.slice(0, path.lastIndexOf('.') + 1) : ''
  const currencyFact = facts.find(candidate => candidate.tool_call_id === fact.tool_call_id
    && normalizePath(candidate.path) === `${prefix}currency`)
    ?? facts.find(candidate => candidate.tool_call_id === fact.tool_call_id && normalizePath(candidate.path) === 'currency')
  return currencyFact && typeof currencyFact.value === 'string' && /^[A-Z]{3}$/.test(currencyFact.value) ? currencyFact.value : null
}

export function TaskOutcomeCard({ data, catalogCompletion, dispatchCompletion }: { data: TaskOutcome; catalogCompletion?: CatalogRunCompletion | null; dispatchCompletion?: DispatchProposal[] | null }) {
  const dispatchRows = readDispatchTask(data)
  if (dispatchRows) {
    const completed = !!dispatchCompletion && completedDispatchTask(data, dispatchCompletion)
    return <section className="result-card task-outcome-card dispatch-task-outcome" data-result-kind="agent_task" aria-label="任务核查结果">
      <div className="result-heading"><h3>订单发货结果</h3><span className={`state-pill ${completed ? '' : 'state-warning'}`}>{completed ? '提案确认成功' : '提案等待独立确认'}</span></div>
      {completed ? <p className="task-summary">已发货 {dispatchRows.length} 笔，已核对逐笔发货回执。</p> : <DispatchTaskDetails rows={dispatchRows} />}
      <p className="card-note">{completed ? '已登记发货，明细见本次发货结果。' : '请核对订单、承运商与运单号；明确确认后才登记发货。'}</p>
    </section>
  }
  if (catalogCompletion && data.task_mode === 'merchant_ops' && (data.outcome === 'needs_confirmation' || data.outcome === 'verified' && data.issues.length === 0)) return <section className="result-card task-outcome-card" data-result-kind="agent_task" aria-label="任务核查结果">
    <div className="result-heading"><h3>商品与经营结果</h3><span className="state-pill">提案确认完成</span></div>
    <p className="task-summary">{catalogCompletion.publication ? '本次商品修改已发布。' : catalogCompletion.needsPublication ? '提案确认完成，待前往发布页发布。' : '本次商品草稿已保存。'}</p>
    <p>{catalogCompletion.name} · SKU：{catalogCompletion.sku}</p>
    <p className="card-note">{catalogCompletion.publication ? '已核对本次草稿对应的发布记录。' : '已核对当前提案执行记录，商城内容在发布修改后更新。'}</p>
  </section>
  const constraints = Object.entries(data.constraints).filter(([key, value]) => fieldLabels[key] && value != null)
  const constraintCurrency = typeof data.constraints.currency === 'string' && /^[A-Z]{3}$/.test(data.constraints.currency) ? data.constraints.currency : null
  const countMode = data.recommendation_count_mode, requestedCount = data.requested_recommendation_count
  const countCondition = countMode === 'specified' && typeof requestedCount === 'number' && Number.isInteger(requestedCount) && requestedCount >= 1 && requestedCount <= 20
    ? `指定${requestedCount}款`
    : requestedCount == null && countMode === 'default' ? '默认3款'
      : requestedCount == null && countMode === 'unlimited' ? '数量不限' : null
  const seenFacts = new Set<string>()
  const readableFacts = data.facts.flatMap(fact => {
    const key = fieldKey(fact.path), label = fact.label || fieldLabels[key]
    if (implementationFields.has(key) || !label) return []
    const value = fact.display_value || readableValue(key, fact.value, factCurrency(fact, data.facts))
    const identity = JSON.stringify([fact.subject ?? '', label, value])
    if (seenFacts.has(identity)) return []
    seenFacts.add(identity)
    return [{ fact, label, value }]
  })
  const missingFields = [...new Set((data.clarification_fields ?? []).map(field => clarificationLabels[field] ?? '相关信息'))]
  return <section className="result-card task-outcome-card" data-result-kind="agent_task" aria-label="任务核查结果">
    <div className="result-heading"><h3>{resultTitle(data)}</h3><span className={`state-pill ${data.outcome === 'verified' ? '' : 'state-warning'}`}>{outcomeLabels[data.outcome]}</span></div>
    {data.summary && <div className="task-summary"><AssistantAnswer content={data.summary} /></div>}
    {!!data.recommended_product_id && !!data.recommendation_reasons?.length && <div className="task-recommendation"><h4>推荐依据</h4><ul>{data.recommendation_reasons.map((reason, index) => <li key={index}>{reason}</li>)}</ul></div>}
    {data.assumptions?.use_case && <p className="card-note">暂按{data.assumptions.use_case === 'office' ? '办公' : '游戏'}场景考虑，你可以调整；这不是已确认的需求。</p>}
    {readableFacts.length > 0 && <dl className="task-facts">{readableFacts.map(({ fact, label, value }, index) =>
      <div key={index}><dt>{label}</dt><dd>{fact.subject && <span className="fact-subject">{fact.subject}</span>}{value}</dd></div>
    )}</dl>}
    {constraints.length > 0 || countCondition !== null ? <div className="task-conditions"><h4>本次理解的任务条件（请核对）</h4><dl className="task-facts">
      {countCondition !== null ? <div><dt>推荐款数</dt><dd>{countCondition}</dd></div> : null}
      {constraints.map(([key, value]) => <div key={key}><dt>{fieldLabels[key]}</dt><dd>{readableValue(key, value, constraintCurrency)}</dd></div>)}
    </dl></div> : null}
    {missingFields.length > 0 && <p className="task-next-step">请补充{missingFields.join('和')}，再继续核对。</p>}
    {data.task_mode === 'aftersales' && (!data.intent || data.intent === 'aftersale_request') && <p className="card-note">请核对申请提案，确认后才会提交申请。审核、退货验收及退款仍按业务流程处理。</p>}
    {data.draft && <details open><summary>内容草稿（待人工核对）</summary><p>{data.draft}</p><p className="card-note">这是模型拟定的内容。请逐项核对后，在独立提案面板确认修改。</p></details>}
    {data.issues.length > 0 && <p className="card-note">部分依据待核对，请补充信息后再次查询。</p>}
  </section>
}
