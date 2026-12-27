import { describe, expect, it } from 'vitest'
import type { TaskOutcome } from '../api/taskOutcome'
import type { Presentation } from '../api/presentation'
import type { WorkflowPlan } from '../api/interaction'
import { appliedDispatchFixture as applied } from './dispatchProposalFixtures'
import { canProjectDispatchTurn, dispatchTaskReply, pureDispatchTask, readDispatchTask } from './dispatchPresentation'

export const dispatchTaskFixture = (orders = [applied]): TaskOutcome => ({
  task_mode: 'merchant_ops', outcome: 'needs_confirmation', constraints: {}, constraint_origin: 'model_interpretation', free_text_support: 'unverified',
  issues: [], subtasks: [], summary: '原始长编号说明，等待独立确认。',
  facts: orders.flatMap((p, i) => Object.entries({ 'order.order_no': p.order.order_no, 'input.carrier': p.input.carrier, 'input.tracking_number': p.input.tracking_number, status: 'pending' }).map(([path, value]) => ({ tool_call_id: 'batch-call', tool_name: 'propose_order_dispatch_batch', path: `items.${i}.proposal.${path}`, value, subject: p.order.order_no, observed_at: null }))),
})
const presentation = (data: TaskOutcome) => ({ blocks: [{ kind: 'agent_task', data }], truncated: false }) as Presentation

describe('verified dispatch presentation', () => {
  it('groups the actual batch facts in numeric order and starts the reply with the factual carrier', () => {
    const data = dispatchTaskFixture(), saved = structuredClone(data)
    const rows = readDispatchTask(data)!
    expect(rows).toEqual([{ orderNo: applied.order.order_no, carrier: applied.input.carrier, trackingNumber: applied.input.tracking_number, status: 'pending' }])
    expect(dispatchTaskReply(rows)).toBe(`承运商：${applied.input.carrier}。已准备1笔发货提案，请核对下方订单后确认。`)
    expect(data).toEqual(saved)
  })
  it.each(['missing', 'tool', 'subject', 'call', 'duplicate', 'issues', 'unrelated', 'applied', 'constraints', 'recommendation'])('retains original presentation when facts are %s', mode => {
    const data = dispatchTaskFixture()
    if (mode === 'missing') data.facts.pop()
    if (mode === 'tool') data.facts[0].tool_name = 'search_orders'
    if (mode === 'subject') data.facts[0].subject = 'another-order'
    if (mode === 'call') data.facts[0].tool_call_id = 'another-call'
    if (mode === 'duplicate') data.facts.push({ ...data.facts[0] })
    if (mode === 'issues') data.issues.push('另一笔发货失败')
    if (mode === 'unrelated') data.facts.push({ ...data.facts[0], path: 'product.name' })
    if (mode === 'applied') data.facts[3].value = 'applied'
    if (mode === 'constraints') data.constraints = { max_price_minor: 20000 }
    if (mode === 'recommendation') data.recommended_product_id = 'another-product'
    expect(readDispatchTask(data)).toBeNull()
  })
  it('requires full matching validated receipts before replacing the original task and workflow', () => {
    const data = dispatchTaskFixture(), view = presentation(data)
    expect(canProjectDispatchTurn([applied], view)).toBe(true)
    expect(canProjectDispatchTurn([{ ...applied, result: null }], view)).toBe(false)
    expect(canProjectDispatchTurn([{ ...applied, input: { ...applied.input, tracking_number: 'OTHER' } }], view)).toBe(false)
    expect(canProjectDispatchTurn([], view)).toBe(false)
    expect(canProjectDispatchTurn([applied], { ...view, truncated: true })).toBe(false)
    expect(canProjectDispatchTurn([applied], { ...view, blocks: [...view.blocks, { kind: 'agent_task', data: { ...data, task_mode: 'shopping' } }] })).toBe(false)
  })
  it('retains mixed workflows and requires every original proposal/order reference to match', () => {
    const data = dispatchTaskFixture(), view = presentation(data)
    const workflow: WorkflowPlan = { version: 1, id: 'workflow', title: '发货', status: 'needs_confirmation', choices: [], steps: [{ id: 'dispatch', kind: 'dispatch', title: '发货', status: 'needs_confirmation', missing_fields: [], proposal: { kind: 'dispatch', proposal_id: applied.proposal_id }, target: { kind: 'order', id: applied.order.order_id } }] }
    expect(canProjectDispatchTurn([applied], view, workflow)).toBe(true)
    for (const steps of [[{ ...workflow.steps[0], kind: 'catalog_change' as const }], [{ ...workflow.steps[0], target: { kind: 'order' as const, id: 'another-order' } }], [{ ...workflow.steps[0], proposal: { kind: 'dispatch' as const, proposal_id: 'another-proposal' } }], [...workflow.steps, workflow.steps[0]]]) {
      expect(canProjectDispatchTurn([applied], view, { ...workflow, steps })).toBe(false)
    }
    expect(pureDispatchTask(view, { ...workflow, steps: [{ ...workflow.steps[0], kind: 'catalog_change' }] })).toBeNull()
    expect(pureDispatchTask(view, { ...workflow, steps: [...workflow.steps, workflow.steps[0]] })).toBeNull()
  })
})
