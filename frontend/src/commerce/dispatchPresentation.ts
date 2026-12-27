import type { TaskOutcome } from '../api/taskOutcome'
import type { Presentation } from '../api/presentation'
import type { WorkflowPlan } from '../api/interaction'
import { parseDispatchProposal } from './dispatchProposalApi'
import type { DispatchProposal } from './dispatchProposalApi'
import { validDispatch } from './fulfillmentApi'

export interface DispatchTaskRow { orderNo: string; carrier: string; trackingNumber: string; status: 'pending' }
const fields = ['order.order_no', 'input.carrier', 'input.tracking_number', 'status']

/** Only the runtime's complete, single-purpose batch observations replace free text. */
export function readDispatchTask(data: TaskOutcome): DispatchTaskRow[] | null {
  if (data.task_mode !== 'merchant_ops' || data.outcome !== 'needs_confirmation' || data.issues.length || data.draft
    || Object.keys(data.constraints).length || data.recommended_product_id || data.recommendations?.length
    || !data.facts.length || data.facts.length > 32 || data.clarification_fields?.length) return null
  const groups = new Map<number, Map<string, string>>()
  const call = data.facts[0].tool_call_id
  if (!call) return null
  for (const fact of data.facts) {
    const match = /^items\.(\d+)\.proposal\.(order\.order_no|input\.carrier|input\.tracking_number|status)$/.exec(fact.path)
    if (fact.tool_name !== 'propose_order_dispatch_batch' || fact.tool_call_id !== call || !match
      || typeof fact.value !== 'string' || !fact.value.trim() || /\p{C}/u.test(fact.value)) return null
    const index = Number(match[1]), field = match[2], group = groups.get(index) ?? new Map<string, string>()
    if (index > 7 || group.has(field)) return null
    group.set(field, fact.value); groups.set(index, group)
  }
  const rows: DispatchTaskRow[] = []
  for (const [index, group] of [...groups].sort(([a], [b]) => a - b)) {
    if (index !== rows.length || fields.some(field => !group.has(field))) return null
    const orderNo = group.get('order.order_no')!, carrier = group.get('input.carrier')!, trackingNumber = group.get('input.tracking_number')!
    if (orderNo.length > 80 || !validDispatch(carrier, trackingNumber) || group.get('status') !== 'pending'
      || data.facts.some(fact => fact.path.startsWith(`items.${index}.`) && fact.subject !== orderNo)) return null
    rows.push({ orderNo, carrier, trackingNumber, status: 'pending' })
  }
  return new Set(rows.map(row => row.orderNo)).size === rows.length && new Set(rows.map(row => row.trackingNumber)).size === rows.length ? rows : null
}

export function dispatchTaskReply(rows: DispatchTaskRow[]) {
  return `承运商：${[...new Set(rows.map(row => row.carrier))].join('、')}。已准备${rows.length}笔发货提案，请核对下方订单后确认。`
}

export function readDispatchReceipts(receipts: DispatchProposal[], proposalIds?: string[]): DispatchProposal[] | null {
  try {
    const checked = receipts.map(parseDispatchProposal)
    if (!checked.length || checked.length > 8 || checked.some(p => p.status !== 'applied')
      || new Set(checked.map(p => p.proposal_id)).size !== checked.length || new Set(checked.map(p => p.order.order_id)).size !== checked.length
      || new Set(checked.map(p => p.order.order_no)).size !== checked.length
      || proposalIds && (proposalIds.length !== checked.length || new Set(proposalIds).size !== proposalIds.length || checked.some(p => !proposalIds.includes(p.proposal_id)))) return null
    return checked
  } catch { return null }
}

export function completedDispatchTask(data: TaskOutcome, receipts: DispatchProposal[]) {
  const rows = readDispatchTask(data), checked = readDispatchReceipts(receipts)
  return !!rows && !!checked && rows.length === checked.length && rows.every(row => checked.some(p => p.order.order_no === row.orderNo && p.input.carrier === row.carrier && p.input.tracking_number === row.trackingNumber))
}

export function pureDispatchTask(presentation?: Presentation | null, workflow?: WorkflowPlan | null) {
  if (!presentation || presentation.truncated || presentation.blocks.length !== 1) return null
  if (workflow && (['failed', 'cancelled'].includes(workflow.status) || !workflow.steps.length
    || workflow.steps.some(step => step.kind !== 'dispatch' || ['failed', 'cancelled'].includes(step.status)))) return null
  const block = presentation.blocks[0]
  if (block.kind !== 'agent_task') return null
  const rows = readDispatchTask(block.data)
  return rows && (!workflow || workflow.steps.length === rows.length) ? block.data : null
}

/** Receipts supersede the matching original run only when every visible task is covered. */
export function canProjectDispatchTurn(receipts: DispatchProposal[], presentation?: Presentation | null, workflow?: WorkflowPlan | null) {
  const data = pureDispatchTask(presentation, workflow)
  if (!data || !completedDispatchTask(data, receipts)) return false
  if (!workflow) return true
  return !['failed', 'cancelled'].includes(workflow.status) && workflow.steps.length === receipts.length
    && new Set(workflow.steps.map(step => step.proposal?.proposal_id)).size === receipts.length
    && workflow.steps.every(step => step.kind === 'dispatch' && !['failed', 'cancelled'].includes(step.status)
      && step.proposal?.kind === 'dispatch' && receipts.some(p => p.proposal_id === step.proposal!.proposal_id && (!step.target || step.target.kind === 'order' && step.target.id === p.order.order_id)))
}
