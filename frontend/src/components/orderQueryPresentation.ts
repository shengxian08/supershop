import type { CustomerOrders, OrderDetail, OrderState, OrderTracking, Presentation } from '../api/presentation'
import type { WorkflowPlan } from '../api/interaction'
import type { TaskFact } from '../api/taskOutcome'
import type { VerifiedOrderFact, VerifiedOrders } from '../commerce/purchaseState'

export interface OrderQueryRow {
  orderNo: string
  orderId?: string
  summary?: CustomerOrders['items'][number]
  detail?: OrderDetail
  tracking?: OrderTracking
  observedStatus?: OrderState
  facts: TaskFact[]
}
export interface OrderQueryTableData {
  rows: OrderQueryRow[]
  intent: 'order_lookup' | 'tracking'
  hasMore: boolean
  scopedByFacts: boolean
}
const readTools = new Set(['list_customer_orders', 'get_order', 'get_order_status'])
const targetFields = new Set(['order', 'order_id', 'order_no', 'selection', '订单'])
const orderStates = new Set<OrderState>(['pending_payment', 'paid', 'processing', 'shipped', 'delivered', 'cancelled', 'refund_pending', 'refunded'])
const normalizedPath = (path: string) => path.replace(/\[(\d+)\]/g, '.$1')
const fieldName = (fact: TaskFact) => normalizedPath(fact.path).split('.').at(-1)
const ownedReadFact = (fact: TaskFact) => readTools.has(fact.tool_name) && !!fact.tool_call_id
const isOrderIntent = (intent: string | null | undefined) => intent === 'order_lookup' || intent === 'tracking'
const rowMatches = (row: OrderQueryRow, value: string) => row.orderNo === value || row.orderId === value

function factReference(fact: TaskFact): string | null {
  return (fieldName(fact) === 'order_no' || fieldName(fact) === 'order_id') && typeof fact.value === 'string' && fact.value
    ? fact.value : null
}

/** Uses verified semantic fact identities, never array offsets or product-name guesses. */
export function getOrderQueryTable(presentation?: Presentation | null): OrderQueryTableData | null {
  if (!presentation?.blocks.length) return null
  const tasks = presentation.blocks.flatMap(block => block.kind === 'agent_task' ? [block.data] : [])
  if (presentation.blocks.some(block => !['agent_task', 'customer_orders', 'order_detail', 'order_status'].includes(block.kind)
    || block.kind === 'customer_orders' && block.data.intent === 'aftersale_request')) return null
  // Candidate facts do not resolve an explicit semantic clarification, regardless of its age or origin.
  if (tasks.some(task => !isOrderIntent(task.intent) || task.issues.length > 0 || task.draft
    || task.outcome !== 'verified'
    || (task.clarification_fields ?? []).some(field => !targetFields.has(field)))) return null

  const facts = tasks.flatMap(task => task.facts.filter(ownedReadFact))
  const rows: OrderQueryRow[] = []
  const byNumber = new Map<string, OrderQueryRow>()
  let hasMore = presentation.truncated
  let intent: OrderQueryTableData['intent'] = tasks.some(task => task.intent === 'tracking') ? 'tracking' : 'order_lookup'
  // The server's list order is authoritative, including when detail/status blocks precede it.
  for (const block of presentation.blocks) if (block.kind === 'customer_orders') {
    if (block.data.intent === 'tracking') intent = 'tracking'
    hasMore ||= block.data.has_more
    for (const summary of block.data.items) {
      const existing = byNumber.get(summary.order_no)
      if (existing && existing.orderId !== summary.order_id) return null
      if (existing) existing.summary = summary
      else {
        const row: OrderQueryRow = { orderNo: summary.order_no, orderId: summary.order_id, summary, facts: [] }
        rows.push(row); byNumber.set(row.orderNo, row)
      }
    }
  }
  for (const block of presentation.blocks) if (block.kind === 'order_detail' || block.kind === 'order_status') {
    let row = byNumber.get(block.data.order_no)
    if (!row) { row = { orderNo: block.data.order_no, facts: [] }; rows.push(row); byNumber.set(row.orderNo, row) }
    if (block.kind === 'order_detail') { row.detail = block.data; hasMore ||= block.data.items_has_more }
    else { row.tracking = block.data; intent = 'tracking' }
  }
  // Facts alone may identify a row only through an explicit order_no scalar.
  for (const fact of facts) if (fieldName(fact) === 'order_no' && typeof fact.value === 'string' && fact.value && !byNumber.has(fact.value)) {
    const row: OrderQueryRow = { orderNo: fact.value, facts: [] }
    rows.push(row); byNumber.set(row.orderNo, row)
  }
  // State follows original observation order; retain each source's specialized fields separately.
  for (const block of presentation.blocks) {
    if (block.kind === 'customer_orders') {
      for (const summary of block.data.items) {
        const row = byNumber.get(summary.order_no)
        if (row?.orderId === summary.order_id) row.observedStatus = summary.status
      }
    } else if (block.kind === 'order_detail' || block.kind === 'order_status') {
      const row = byNumber.get(block.data.order_no)
      if (row) row.observedStatus = block.data.status
    }
  }
  const references = new Set(facts.flatMap(fact => {
    const reference = factReference(fact)
    return [...(reference ? [reference] : []), ...(fact.subject && rows.some(row => rowMatches(row, fact.subject!)) ? [fact.subject] : [])]
  }))
  const scopedByFacts = references.size > 0
  const selected = scopedByFacts ? rows.filter(row => [...references].some(ref => rowMatches(row, ref))) : rows
  if (scopedByFacts && !selected.length) return null
  if (!rows.length && !presentation.blocks.some(block => block.kind === 'customer_orders')) return null
  for (const row of selected) row.facts = facts.filter(fact => fact.subject && rowMatches(row, fact.subject) || !!factReference(fact) && rowMatches(row, factReference(fact)!))
  return { rows: selected, hasMore, intent, scopedByFacts }
}

/** A workflow remains mounted for current permission/errors; only its redundant read checklist may disappear. */
export function canCompactOrderWorkflow(plan: WorkflowPlan | null | undefined, query: OrderQueryTableData | null): boolean {
  if (!query) return false
  if (!plan) return true
  if (!['completed', 'needs_input'].includes(plan.status) || !plan.steps.length
    || plan.choices.some(choice => choice.kind !== 'order')
    || plan.status === 'needs_input' && (!query.scopedByFacts || !query.rows.length)) return false
  return plan.steps.every(step => isOrderIntent(step.kind) && !step.proposal && !step.operation
    && !['failed', 'cancelled', 'running', 'needs_confirmation'].includes(step.status)
    && step.missing_fields.every(field => targetFields.has(field))
    && (!step.target || step.target.kind === 'order' && query.rows.some(row => row.orderId === step.target!.id))
    && (!step.action || step.action.kind === 'resume' || step.action.kind === 'navigate' && step.action.target === 'purchases'))
}

export function matchingQueryOrder(row: OrderQueryRow, orders?: VerifiedOrders): VerifiedOrderFact | undefined {
  if (row.orderId) {
    const order = orders?.[row.orderId]
    return order?.order_id === row.orderId && order.order_no === row.orderNo ? order : undefined
  }
  return Object.entries(orders ?? {}).find(([id, order]) => id === order.order_id && order.order_no === row.orderNo)?.[1]
}

export function queryFactValue(row: OrderQueryRow, field: string): TaskFact['value'] | undefined {
  return row.facts.find(fact => {
    const path = normalizedPath(fact.path), parts = path.split('.')
    return path === field || parts[0] === 'items' && /^\d+$/.test(parts[1] ?? '') && parts.slice(2).join('.') === field
  })?.value
}
export function queryProductNames(row: OrderQueryRow): string[] {
  return [...new Set(row.facts.flatMap(fact => typeof fact.value === 'string'
    && /^(?:items\.\d+\.)?(?:item_names\.\d+|product_name_snapshot)$/.test(normalizedPath(fact.path)) ? [fact.value] : []))]
}
export function queryOrderState(row: OrderQueryRow): OrderState | null {
  const status = row.observedStatus ?? queryFactValue(row, 'status')
  return typeof status === 'string' && orderStates.has(status as OrderState) ? status as OrderState : null
}
