import { contextPages, proposalKinds } from '../api/interaction'
import type { ContextPage, WorkflowAction, WorkflowPlan, WorkflowStep } from '../api/interaction'
import type { OrderState, Presentation, Product, ResultBlock, ShipmentState } from '../api/presentation'
import type { TaskOutcome } from '../api/taskOutcome'
import { displayProductName, money, orderLabels } from './resultFormatting'
import './turn-guidance.css'

export type Guidance = { result: string; next: string; action?: WorkflowAction; actionLabel?: string }

const uuid = (value: string | null | undefined): value is string => typeof value === 'string' && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(value)
const missingLabels = new Map(Object.entries({
  carrier: '快递公司', tracking_number: '运单号', reason: '申请原因', quantity: '数量',
  product_id: '具体商品', product: '具体商品', 商品: '具体商品', order_id: '具体订单', order_no: '订单号', order: '具体订单', 订单: '具体订单',
  budget: '预算', budget_minor: '预算', max_price_minor: '预算', min_price_minor: '价格下限', price_minor: '商品价格',
  currency: '币种', wearing_style: '佩戴方式', use_case: '使用场景', constraints: '可以调整的筛选条件',
  selection: '要继续处理的对象', expected_version: '最新信息', query: '搜索需求', category: '商品分类',
}))
const shipmentLabels: Record<ShipmentState, string> = { label_created: '已创建运单', in_transit: '运输中', out_for_delivery: '派送中', delivered: '已送达', exception: '物流异常' }

function missingInformation(fields: string[]): string {
  return [...new Set(fields.map(field => missingLabels.get(field) ?? '补充信息'))].join('、') || '相关信息'
}

function destination(target: 'shop' | 'purchases', id?: string): WorkflowAction {
  return { kind: 'navigate', target, ...(uuid(id) ? { entity_id: id } : {}) }
}

function productAction(product: Product | undefined): Pick<Guidance, 'action' | 'actionLabel'> {
  return product && uuid(product.product_id) ? { action: destination('shop', product.product_id), actionLabel: '查看商品详情' } : {}
}

function productNames(items: Product[]): string {
  return `${items.slice(0, 3).map(item => displayProductName(item.name)).join('、')}${items.length > 3 ? '等' : ''}`
}

function productsGuidance(items: Product[], hasMore: boolean, comparison = false): Guidance {
  if (!items.length) return { result: comparison ? '本轮没有可对比的商品。' : '本轮未找到匹配商品。', next: '可以调整商品名称、预算或筛选条件后继续查询。' }
  return {
    result: `本轮展示 ${items.length} 款商品${comparison ? '的对比资料' : ''}：${productNames(items)}。${hasMore ? '还有更多结果。' : ''}`,
    next: comparison ? '核对下方价格、规格和库存后，再选择要继续了解的商品。' : '核对商品详情、价格和库存，再决定是否购买。',
    ...(items.length === 1 ? productAction(items[0]) : {}),
  }
}

function orderSummary(order: { order_no: string; status: OrderState; total_amount_minor?: number | null; currency?: string | null }): string {
  const amount = order.total_amount_minor != null && order.currency != null ? `，金额 ${money(order.total_amount_minor, order.currency)}` : ''
  return `订单 ${order.order_no}，查询时状态为${orderLabels[order.status]}${amount}`
}

function taskGuidance(task: TaskOutcome): Guidance | undefined {
  switch (task.outcome) {
    case 'needs_input': return { result: '本轮需要补充信息才能继续。', next: `请补充${missingInformation(task.clarification_fields ?? [])}，再继续处理。` }
    case 'unknown': return { result: '本轮处理结果尚未确认。', next: '先核对原请求的进度与业务记录，确认当前状态后再决定下一步。' }
    case 'failed': return { result: '本轮任务未完成。', next: '先核对原请求与已记录的处理步骤，确认当前业务状态后再决定下一步。' }
    case 'needs_confirmation': return { result: '本轮已生成待核对方案。', next: '请打开原方案，核对当前执行状态，再决定下一步。' }
    case 'verified': return undefined
  }
}

function blockGuidance(block: Exclude<ResultBlock, { kind: 'agent_task' }>): Guidance {
  switch (block.kind) {
    case 'product_search': return productsGuidance(block.data.items, block.data.has_more)
    case 'product_comparison': return productsGuidance(block.data.items, block.data.has_more, true)
    case 'product_detail': return {
      result: `本轮查到商品「${displayProductName(block.data.name)}」，售价 ${money(block.data.price_minor, block.data.currency)}。`,
      next: '核对商品规格、价格和库存，再决定是否购买。', ...productAction(block.data),
    }
    case 'purchase_quote': {
      const data = block.data
      if (!data.lines.length) return { result: '本轮没有可估算的商品。', next: '先选择商品和数量，再查询购买估算。' }
      return {
        result: `本轮生成 ${data.lines.length} 款商品的购买估算，商品小计 ${money(data.subtotal_minor, data.currency)}。${data.stock_sufficient ? '' : '部分商品库存不足。'}`,
        next: '核对商品、数量和库存，结算时确认最终金额后再创建订单。',
        ...(data.lines.length === 1 ? productAction(data.lines[0].product) : {}),
      }
    }
    case 'customer_orders': {
      const { items, has_more } = block.data
      if (!items.length) return { result: '本轮未找到匹配订单。', next: '请核对订单号或查询条件，也可以在订单列表查看已有订单。', action: destination('purchases'), actionLabel: '查看订单列表' }
      if (items.length === 1) return {
        result: `${orderSummary(items[0])}。${has_more ? '还有更多订单结果。' : ''}`,
        next: '打开订单详情，核对最新状态和后续进度。',
        action: destination('purchases', items[0].order_id), actionLabel: '查看订单详情',
      }
      return { result: `本轮展示 ${items.length} 笔订单。${has_more ? '还有更多订单结果。' : ''}`, next: '打开订单列表，选择具体订单核对状态与金额。', action: destination('purchases'), actionLabel: '查看订单列表' }
    }
    case 'order_detail': return { result: `${orderSummary(block.data)}。`, next: '在订单列表中打开这笔订单，核对最新状态与后续进度。', action: destination('purchases'), actionLabel: '查看订单列表' }
    case 'order_status': return {
      result: `${orderSummary(block.data)}；${block.data.shipment ? `物流${shipmentLabels[block.data.shipment.status]}` : '暂无物流记录'}。`,
      next: '在订单列表中打开这笔订单，核对最新物流和订单进度。', action: destination('purchases'), actionLabel: '查看订单列表',
    }
    case 'portfolio_purchase': return {
      result: `本轮已创建模拟购买订单 ${block.data.order_no}，查询时状态为${orderLabels[block.data.status]}，金额 ${money(block.data.total_amount_minor, block.data.currency)}。`,
      next: '打开订单详情，核对最新付款状态和后续进度。', action: destination('purchases', block.data.order_id), actionLabel: '查看订单详情',
    }
    case 'cart': {
      const { item_count, items, total_amount_minor, currency } = block.data
      const amount = total_amount_minor != null && currency != null ? `，估算合计 ${money(total_amount_minor, currency)}` : '，合计金额需在购物车核对'
      return {
        result: item_count === 0 ? '查询时购物车为空。' : `查询时购物车有 ${item_count} 种商品${amount}。${items.length ? '' : '当前页没有商品。'}`,
        next: item_count === 0 ? '可以先选择商品加入购物车，再核对结算。' : '前往购物车核对商品、数量和库存，再结算创建订单。',
        action: destination('purchases'), actionLabel: '查看购物车',
      }
    }
  }
}

/** A summary of this recorded turn; it never infers present execution state from model text. */
export function turnGuidance(presentation?: Presentation | null): Guidance {
  const tasks = presentation?.blocks.filter((block): block is Extract<ResultBlock, { kind: 'agent_task' }> => block.kind === 'agent_task') ?? []
  for (const outcome of ['failed', 'unknown', 'needs_input', 'needs_confirmation'] as const) {
    const task = tasks.find(block => block.data.outcome === outcome)
    if (task) return taskGuidance(task.data)!
  }
  const blocks = presentation?.blocks.filter((block): block is Exclude<ResultBlock, { kind: 'agent_task' }> => block.kind !== 'agent_task') ?? []
  const guidance = blocks.length === 1 ? blockGuidance(blocks[0]) : blocks.length > 1
    ? { result: `本轮返回 ${blocks.length} 组结果，请逐项核对下方记录。`, next: '查看各项结果后，选择要继续了解的商品、订单或任务。' }
    : { result: '答复已生成。', next: '可以继续提问，或补充需要进一步查询的商品、订单与条件。' }
  return presentation?.truncated ? { ...guidance, result: `${guidance.result}当前仅展示部分结果。` } : guidance
}

function recordedDestination(action?: WorkflowAction | null): WorkflowAction | undefined {
  if (action?.kind === 'navigate' && contextPages.includes(action.target as ContextPage) && (action.entity_id == null || uuid(action.entity_id))) return action
  if (action?.kind === 'aftersale' && ['aftersales', 'merchant-aftersales'].includes(action.target) && uuid(action.entity_id)) return action
  return undefined
}

function destinationLabel(action: WorkflowAction): string {
  return action.kind === 'aftersale' ? '查看售后详情' : action.target === 'shop' ? '查看商品详情' : action.target === 'purchases' ? '查看订单详情' : '查看业务详情'
}

function readOnlyAction(step: WorkflowStep): WorkflowAction | undefined {
  if (step.status !== 'completed') return undefined
  const action = recordedDestination(step.action)
  if (action) return action
  if (step.target && uuid(step.target.id)) {
    if (step.target.kind === 'product') return destination('shop', step.target.id)
    if (step.target.kind === 'order') return destination('purchases', step.target.id)
  }
  return undefined
}

function proposalAction(step: WorkflowStep): WorkflowAction | undefined {
  if (step.status !== 'needs_confirmation') return undefined
  if (step.proposal && proposalKinds.includes(step.proposal.kind) && uuid(step.proposal.proposal_id)) return { kind: 'proposal', target: step.proposal.kind, entity_id: step.proposal.proposal_id }
  const action = step.action
  return action?.kind === 'proposal' && proposalKinds.includes(action.target as typeof proposalKinds[number]) && uuid(action.entity_id) ? action : undefined
}

/** Uses the caller's latest persisted plan; dispatch and refresh belong to the owning view. */
export function workflowGuidance(plan: WorkflowPlan): Guidance {
  switch (plan.status) {
    case 'needs_input': {
      const current = plan.steps.filter(step => step.status === 'needs_input')
      const resume = current.find(step => step.action?.kind === 'resume' && step.action.target === 'workflow')?.action
      const action = resume ?? (uuid(plan.id) ? { kind: 'resume' as const, target: 'workflow' } : undefined)
      return { result: '当前任务需要补充信息。', next: `请补充${missingInformation(current.flatMap(step => step.missing_fields))}，核对后继续原任务。`, ...(action ? { action, actionLabel: '补充后继续' } : {}) }
    }
    case 'needs_confirmation': {
      const action = plan.steps.map(proposalAction).find(Boolean)
      if (action) return { result: '当前任务有待核对的方案。', next: '打开原方案核对内容与当前执行状态，再决定是否确认。', action, actionLabel: '查看原方案' }
      const record = plan.steps.filter(step => step.status === 'needs_confirmation').map(step => recordedDestination(step.action)).find(Boolean)
      return { result: '当前任务需要核对业务状态。', next: record ? '打开原业务记录，核对当前状态后再决定下一步。' : '更新任务状态，找到原方案或业务记录后核对当前执行状态。', ...(record ? { action: record, actionLabel: destinationLabel(record) } : {}) }
    }
    case 'pending': return { result: '当前任务待处理。', next: '请等待当前步骤推进，再更新任务状态查看结果。' }
    case 'running': return { result: '当前任务正在处理。', next: '请等待当前步骤结束，再更新任务状态查看结果。' }
    case 'completed': {
      const action = plan.steps.map(readOnlyAction).find(Boolean)
      return { result: '当前任务步骤已完成。', next: '查看业务记录，核对订单、售后或退款的实际状态。', ...(action ? { action, actionLabel: destinationLabel(action) } : {}) }
    }
    case 'failed': return { result: '当前任务未完成。', next: '先核对原请求与已记录的步骤，确认当前业务状态后再决定下一步。' }
    case 'cancelled': return { result: '当前任务已取消。', next: '可以查看已记录的步骤，核对取消前的处理情况。' }
    default: return { result: '当前任务状态待核对。', next: '请核对原请求进度与业务记录，确认状态后再决定下一步。' }
  }
}

export function ResultGuidance({ value, onAction, disabled = false, label = '本轮结果与下一步' }: {
  value: Guidance; onAction?: (action: WorkflowAction) => void; disabled?: boolean; label?: string
}) {
  const action = value.action
  return <section className="turn-guidance" aria-label={label}>
    <dl><div><dt>当前结果</dt><dd>{value.result}</dd></div><div><dt>下一步</dt><dd>{value.next}</dd></div></dl>
    {action && onAction ? <button type="button" className="turn-guidance-action" disabled={disabled} onClick={() => onAction(action)}>{value.actionLabel ?? '查看下一步'}</button> : null}
  </section>
}
export function TurnGuidance({ presentation, onAction, disabled }: { presentation?: Presentation | null; onAction?: (action: WorkflowAction) => void; disabled?: boolean }) {
  return <ResultGuidance value={turnGuidance(presentation)} onAction={onAction} disabled={disabled} />
}
