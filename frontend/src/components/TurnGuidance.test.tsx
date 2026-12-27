import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import type { WorkflowAction, WorkflowPlan, WorkflowStatus, WorkflowStep } from '../api/interaction'
import type { Presentation, Product, ResultBlock } from '../api/presentation'
import type { TaskOutcome } from '../api/taskOutcome'
import { ResultGuidance, TurnGuidance, turnGuidance, workflowGuidance } from './TurnGuidance'

const productId = '10000000-0000-4000-8000-000000000001'
const otherId = '10000000-0000-4000-8000-000000000002'
const orderId = '20000000-0000-4000-8000-000000000001'
const proposalId = '30000000-0000-4000-8000-000000000001'
const at = '2026-10-21T00:00:00Z'
const product: Product = { product_id: productId, sku: 'HEAD-1', name: '轻量耳机（合成商品）', price_minor: 29900, currency: 'CNY' }
const order = { order_id: orderId, order_no: 'ORDER-20261021-8', status: 'pending_payment' as const,
  currency: 'CNY', total_amount_minor: 29900, created_at: at, item_names: ['轻量耳机'] }
const task = (outcome: TaskOutcome['outcome'], fields: Partial<TaskOutcome> = {}): ResultBlock => ({ kind: 'agent_task', data: {
  task_mode: 'shopping', outcome, facts: [], constraints: {}, constraint_origin: 'model_interpretation',
  free_text_support: 'unverified', issues: [], subtasks: [], ...fields,
} })
const presentation = (...blocks: ResultBlock[]): Presentation => ({ version: 1, blocks, truncated: false })
const search = (items: Product[], has_more = false): ResultBlock => ({ kind: 'product_search', data: { items, has_more, next_offset: has_more ? items.length : null } })
const orders = (items = [order], has_more = false): ResultBlock => ({ kind: 'customer_orders', data: { items, has_more, next_cursor: has_more ? 'next' : null, observed_at: at } })
const step = (fields: Partial<WorkflowStep> = {}): WorkflowStep => ({ id: 'first', kind: 'search', title: '查询记录', status: 'completed', missing_fields: [], ...fields })
const plan = (status: WorkflowStatus, steps = [step()]): WorkflowPlan => ({ version: 1, id: proposalId, title: '核对订单与售后', status, steps, choices: [] })

describe('turn guidance from recorded results', () => {
  it.each([undefined, null, presentation()])('offers an ordinary follow-up without inventing verification for %j', value => {
    const guidance = turnGuidance(value)
    expect(guidance.result).toMatch(/答复已生成/)
    expect(guidance.next).toMatch(/继续提问/)
    expect(guidance.result).not.toMatch(/已核实|已核查|已完成/)
    expect(guidance.action).toBeUndefined()
  })

  it('names the actual single product and opens its structured UUID', () => {
    const guidance = turnGuidance(presentation(search([product])))
    expect(guidance.result).toMatch(/1 款商品.*轻量耳机/)
    expect(guidance.result).not.toContain('合成商品')
    expect(guidance.action).toEqual({ kind: 'navigate', target: 'shop', entity_id: productId })
    expect(guidance.actionLabel).toMatch(/商品详情/)
  })

  it('reports the displayed product count and names without treating a page as the complete catalog', () => {
    const guidance = turnGuidance(presentation(search([product, { ...product, product_id: otherId, name: '长续航耳机' }], true)))
    expect(guidance.result).toMatch(/2 款商品/)
    expect(guidance.result).toContain('轻量耳机')
    expect(guidance.result).toContain('长续航耳机')
    expect(`${guidance.result}${guidance.next}`).toMatch(/更多|部分/)
    expect(guidance.result).not.toMatch(/全部|共找到/)
  })

  it('uses recorded detail prices and provides a product detail destination', () => {
    const guidance = turnGuidance(presentation({ kind: 'product_detail', data: { ...product, description: '方便携带' } }))
    expect(guidance.result).toContain('轻量耳机')
    expect(guidance.result).toMatch(/CNY\s*299.00/)
    expect(guidance.action?.entity_id).toBe(productId)
  })

  it('counts comparison items rather than claiming a purchase was made', () => {
    const guidance = turnGuidance(presentation({ kind: 'product_comparison', data: { items: [product, { ...product, product_id: otherId, name: '长续航耳机' }], has_more: false, observed_at: at } }))
    expect(guidance.result).toMatch(/2 款商品.*对比|对比.*2 款商品/)
    expect(guidance.result).toContain('长续航耳机')
    expect(guidance.result).not.toMatch(/已购买|已下单|已付款/)
  })

  it.each([
    search([]),
    { kind: 'product_comparison', data: { items: [], has_more: false, observed_at: at } } as ResultBlock,
  ])('keeps an empty product result visibly empty (%s)', block => {
    const guidance = turnGuidance(presentation(block))
    expect(guidance.result).toMatch(/没有|未找到/)
    expect(guidance.result).not.toMatch(/成功|已完成/)
    expect(guidance.action).toBeUndefined()
  })

  it('presents a quote as an estimate with a stock shortage and no created order', () => {
    const guidance = turnGuidance(presentation({ kind: 'purchase_quote', data: {
      lines: [{ product, quantity: 2, subtotal_minor: 59800, stock_sufficient: false }], currency: 'CNY', subtotal_minor: 59800,
      stock_sufficient: false, observed_at: at, shipping_minor: null, discount_minor: null, total_minor: null,
      reserved: false, requires_revalidation: true,
    } }))
    expect(guidance.result).toMatch(/估算/)
    expect(guidance.result).toMatch(/CNY\s*598.00/)
    expect(`${guidance.result}${guidance.next}`).toMatch(/库存不足/)
    expect(guidance.result).not.toMatch(/已创建|已下单|已付款/)
  })

  it('uses order number, recorded payment state, currency and amount for a single order', () => {
    const guidance = turnGuidance(presentation(orders()))
    expect(guidance.result).toContain(order.order_no)
    expect(guidance.result).toContain('待付款')
    expect(guidance.result).toMatch(/CNY\s*299.00/)
    expect(guidance.result).not.toContain('已付款')
    expect(guidance.action).toEqual({ kind: 'navigate', target: 'purchases', entity_id: orderId })
  })

  it('sends a multi-order page to the list without selecting a guessed order', () => {
    const guidance = turnGuidance(presentation(orders([order, { ...order, order_id: otherId, order_no: 'ORDER-9' }], true)))
    expect(guidance.result).toMatch(/2 笔订单/)
    expect(`${guidance.result}${guidance.next}`).toMatch(/更多|部分/)
    expect(guidance.action).toEqual({ kind: 'navigate', target: 'purchases' })
  })

  it('does not describe an empty order search as successful fulfillment', () => {
    const guidance = turnGuidance(presentation(orders([])))
    expect(guidance.result).toMatch(/未找到|没有/)
    expect(guidance.result).not.toMatch(/成功|已完成|已付款/)
    expect(guidance.action?.entity_id).toBeUndefined()
  })

  it('keeps a number-only order detail at the list even if its number looks like a UUID', () => {
    const guidance = turnGuidance(presentation({ kind: 'order_detail', data: { order_no: orderId, status: 'paid', created_at: at,
      currency: 'CNY', total_amount_minor: 29900, items: [], items_has_more: false } }))
    expect(guidance.result).toContain(orderId)
    expect(guidance.result).toContain('已付款')
    expect(guidance.result).toMatch(/CNY\s*299.00/)
    expect(guidance.action).toEqual({ kind: 'navigate', target: 'purchases' })
  })

  it('distinguishes an order payment state from the recorded shipment state', () => {
    const guidance = turnGuidance(presentation({ kind: 'order_status', data: { order_no: order.order_no, status: 'shipped', shipment: {
      carrier: '示例快递', tracking_number: 'TRACK-8', status: 'in_transit', latest_event: null, estimated_delivery_at: null,
    } } }))
    expect(guidance.result).toContain(order.order_no)
    expect(guidance.result).toContain('已发货')
    expect(guidance.result).toContain('运输中')
    expect(guidance.action).toEqual({ kind: 'navigate', target: 'purchases' })
  })

  it.each([['pending_payment', '待付款'], ['paid', '已付款']] as const)('shows simulated purchase state %s without predicting payment', (status, label) => {
    const guidance = turnGuidance(presentation({ kind: 'portfolio_purchase', data: {
      order_id: orderId, order_no: order.order_no, status, product_id: productId, quantity: 1, total_amount_minor: 29900, currency: 'CNY',
    } }))
    expect(guidance.result).toContain('模拟购买')
    expect(guidance.result).toContain('已创建')
    expect(guidance.result).toContain(label)
    expect(guidance.result).toMatch(/CNY\s*299.00/)
    if (status === 'pending_payment') expect(guidance.result).not.toContain('已付款')
    expect(guidance.action).toEqual({ kind: 'navigate', target: 'purchases', entity_id: orderId })
  })

  it.each([
    [2, [product], /2 种商品/],
    [0, [], /购物车.*空/],
    [2, [], /当前页没有商品/],
  ] as const)('keeps a cart snapshot separate from order creation (%s items)', (itemCount, items, message) => {
    const guidance = turnGuidance(presentation({ kind: 'cart', data: { cart_version: 1, item_count: itemCount,
      items: items.map(item => ({ product_id: item.product_id, sku: item.sku, name: item.name, quantity: 1, unit_price_minor: 29900,
        currency: 'CNY', line_total_minor: 29900, available_quantity: 1, purchasable: true })), currency: 'CNY', total_amount_minor: 59800,
      has_more: false, next_offset: null } }))
    expect(guidance.result).toMatch(message)
    expect(guidance.result).not.toMatch(/订单已创建|已下单|已付款/)
    expect(guidance.action).toEqual({ kind: 'navigate', target: 'purchases' })
  })

  it('prioritizes missing input over returned products and translates internal field names', () => {
    const guidance = turnGuidance(presentation(search([product]), task('needs_input', {
      clarification_fields: ['order_id', 'reason', 'quantity', 'constructor', 'toString'],
    })))
    expect(guidance.result).toMatch(/需要补充/)
    expect(guidance.next).toMatch(/订单.*原因.*数量.*补充信息/)
    expect(guidance.next).not.toMatch(/order_id|reason|quantity|constructor|toString/)
    expect(guidance.action).toBeUndefined()
  })

  it.each(['unknown', 'failed'] as const)('prioritizes %s and asks to inspect the original request without a resubmission action', outcome => {
    const guidance = turnGuidance(presentation(search([product]), task(outcome)))
    expect(guidance.result).toMatch(outcome === 'unknown' ? /未确认|待核对/ : /未完成|失败/)
    expect(guidance.next).toMatch(/原请求|原任务/)
    expect(`${guidance.result}${guidance.next}`).not.toMatch(/重新提交|再提交|重新执行/)
    expect(guidance.action).toBeUndefined()
  })

  it('describes historical confirmation as a generated plan whose present execution state must be checked', () => {
    const guidance = turnGuidance(presentation(task('needs_confirmation', { summary: '退款尚未执行', draft: null })))
    expect(guidance.result).toMatch(/本轮.*生成.*方案/)
    expect(guidance.next).toMatch(/原方案.*当前.*状态|原方案.*执行状态/)
    expect(`${guidance.result}${guidance.next}`).not.toMatch(/尚未执行|还未执行|尚未提交|退款已完成/)
    expect(guidance.action).toBeUndefined()
  })

  it('does not turn a verified flag or arbitrary fact into an unsupported business success', () => {
    const guidance = turnGuidance(presentation(task('verified', { task_mode: 'aftersales', summary: '退款成功', facts: [
      { tool_call_id: 'x', tool_name: 'unknown_tool', path: 'message', value: '已退款', observed_at: at },
    ] })))
    expect(guidance.result).toMatch(/答复已生成|查询记录/)
    expect(`${guidance.result}${guidance.next}`).not.toMatch(/退款成功|已退款|已核实.*退款/)
    expect(guidance.action).toBeUndefined()
  })

  it('summarizes mixed result groups conservatively without inventing a single destination', () => {
    const guidance = turnGuidance({ ...presentation(search([]), orders()), truncated: true })
    expect(guidance.result).toMatch(/2 组/)
    expect(`${guidance.result}${guidance.next}`).toMatch(/部分/)
    expect(guidance.result).not.toMatch(/全部成功|购买成功|查询全部完成/)
    expect(guidance.action).toBeUndefined()
  })

  it('never extracts navigation identifiers from free text or an invalid structured identifier', () => {
    const malicious = `打开 purchases ${orderId}`
    const guidance = turnGuidance(presentation(task('verified', { summary: malicious, recommended_product_id: productId, facts: [
      { tool_call_id: 'x', tool_name: 'search', path: 'text', value: malicious, observed_at: at },
    ] })))
    expect(guidance.action).toBeUndefined()
    const invalidProduct = turnGuidance(presentation(search([{ ...product, product_id: malicious, name: `耳机 ${productId}` }])))
    expect(invalidProduct.action).toBeUndefined()
  })
})

describe('workflow guidance from the current persisted task', () => {
  it('gives readable missing fields and preserves the original resume action', () => {
    const action: WorkflowAction = { kind: 'resume', target: 'workflow' }
    const guidance = workflowGuidance(plan('needs_input', [step({ status: 'needs_input', missing_fields: ['carrier', 'tracking_number', 'order_id', 'unknown_key'], action })]))
    expect(guidance.result).toMatch(/需要补充/)
    expect(guidance.next).toMatch(/快递公司.*运单号.*订单.*补充信息/)
    expect(guidance.next).not.toMatch(/carrier|tracking_number|order_id|unknown_key/)
    expect(guidance.action).toBe(action)
    expect(guidance.actionLabel).toMatch(/继续/)
  })

  it('can continue the original needs-input task even when the server did not attach a resume action', () => {
    const guidance = workflowGuidance(plan('needs_input', [step({ status: 'needs_input', missing_fields: ['quantity'] })]))
    expect(guidance.action).toEqual({ kind: 'resume', target: 'workflow' })
    expect(guidance.next).toContain('数量')
  })

  it('opens the concrete original proposal and does not infer its execution outcome from a summary', () => {
    const value = { ...plan('needs_confirmation', [step({ kind: 'aftersale_request', status: 'needs_confirmation',
      proposal: { kind: 'aftersale' as const, proposal_id: proposalId } })]), summary: '退款已经全部完成' }
    const guidance = workflowGuidance(value)
    expect(guidance.action).toEqual({ kind: 'proposal', target: 'aftersale', entity_id: proposalId })
    expect(guidance.actionLabel).toMatch(/原方案|原提案/)
    expect(guidance.next).toMatch(/核对|查看/)
    expect(guidance.result).not.toContain('退款已经全部完成')
  })

  it('does not manufacture a proposal link from detail text', () => {
    const guidance = workflowGuidance(plan('needs_confirmation', [step({ status: 'needs_confirmation', detail: `proposal_id: ${proposalId}` })]))
    expect(guidance.action).toBeUndefined()
    expect(guidance.next).toMatch(/任务状态|原方案/)
  })

  it.each([
    { kind: 'aftersale', target: 'merchant-aftersales', entity_id: otherId },
    { kind: 'navigate', target: 'purchases', entity_id: orderId },
  ] as WorkflowAction[])('opens the original business record for manual review without inventing a proposal (%s)', action => {
    const guidance = workflowGuidance(plan('needs_confirmation', [step({ kind: 'refund_recovery', status: 'needs_confirmation', action })]))
    expect(guidance.result).toMatch(/核对业务状态/)
    expect(guidance.result).not.toContain('方案')
    expect(guidance.action).toBe(action)
    expect(guidance.next).toMatch(/原业务记录/)
    expect(guidance.actionLabel).toMatch(/售后详情|订单详情/)
  })

  it.each(['pending', 'running'] as const)('asks to wait and refresh a %s task without offering execution', status => {
    const guidance = workflowGuidance(plan(status, [step({ status, action: { kind: 'resume', target: 'workflow' } })]))
    expect(guidance.next).toMatch(/等待/)
    expect(guidance.next).toMatch(/更新.*状态|刷新/)
    expect(guidance.action).toBeUndefined()
  })

  it('treats completed as completion of task steps and retains only a read-only business destination', () => {
    const action: WorkflowAction = { kind: 'aftersale', target: 'aftersales', entity_id: otherId }
    const value = { ...plan('completed', [step({ kind: 'refund_recovery', status: 'completed', action })]), summary: '退款已经到账' }
    const guidance = workflowGuidance(value)
    expect(guidance.result).toMatch(/任务.*步骤.*完成/)
    expect(`${guidance.result}${guidance.next}`).not.toMatch(/退款已经到账|退款已完成|已退款/)
    expect(guidance.next).toMatch(/实际状态|业务.*状态/)
    expect(guidance.action).toBe(action)
  })

  it('uses current completion rather than an obsolete missing-input step or resume action', () => {
    const guidance = workflowGuidance(plan('completed', [step({ status: 'needs_input', missing_fields: ['order_id'], action: { kind: 'resume', target: 'workflow' } })]))
    expect(guidance.result).toMatch(/完成/)
    expect(guidance.action).toBeUndefined()
  })

  it('can navigate a completed product target by its UUID without reading titles for identifiers', () => {
    const guidance = workflowGuidance(plan('completed', [step({ target: { kind: 'product', id: productId, label: `订单 ${orderId}` } })]))
    expect(guidance.action).toEqual({ kind: 'navigate', target: 'shop', entity_id: productId })
  })

  it.each(['failed', 'cancelled'] as const)('does not turn %s into a repeat execution prompt', status => {
    const guidance = workflowGuidance(plan(status, [step({ status, action: { kind: 'resume', target: 'workflow' }, proposal: { kind: 'cart', proposal_id: proposalId } })]))
    expect(guidance.action).toBeUndefined()
    expect(`${guidance.result}${guidance.next}`).not.toMatch(/重新提交|再次提交|重新执行/)
    expect(guidance.next).toMatch(/核对|记录/)
  })

  it('keeps an unknown future workflow state conservative', () => {
    const guidance = workflowGuidance({ ...plan('running'), status: 'unknown' as WorkflowStatus })
    expect(guidance.result).toMatch(/核对|未确认/)
    expect(guidance.action).toBeUndefined()
  })

  it('rejects invalid identifiers and unknown business action targets', () => {
    expect(workflowGuidance(plan('needs_confirmation', [step({ status: 'needs_confirmation', proposal: { kind: 'cart', proposal_id: 'untrusted' } })])).action).toBeUndefined()
    expect(workflowGuidance(plan('completed', [step({ action: { kind: 'navigate', target: `purchases ${orderId}`, entity_id: productId } })])).action).toBeUndefined()
  })
})

describe('guidance presentation and explicit actions', () => {
  it('renders two labeled lines, does not call actions on render, and passes the exact action object on click', async () => {
    const action: WorkflowAction = { kind: 'navigate', target: 'purchases', entity_id: orderId }
    const onAction = vi.fn(), user = userEvent.setup()
    render(<ResultGuidance value={{ result: '订单已创建，待付款。', next: '请查看订单状态。', action, actionLabel: '查看订单详情' }} onAction={onAction} />)
    const region = screen.getByRole('region', { name: '本轮结果与下一步' })
    expect(within(region).getByText('当前结果')).toBeVisible()
    expect(within(region).getByText('下一步')).toBeVisible()
    expect(onAction).not.toHaveBeenCalled()
    await user.click(within(region).getByRole('button', { name: '查看订单详情' }))
    expect(onAction).toHaveBeenCalledOnce()
    expect(onAction.mock.calls[0][0]).toBe(action)
  })

  it('honors disabled actions and a custom accessible label', async () => {
    const onAction = vi.fn(), user = userEvent.setup()
    render(<ResultGuidance label="任务结果与下一步" disabled onAction={onAction} value={{ result: '待补充', next: '补充数量', action: { kind: 'resume', target: 'workflow' }, actionLabel: '补充后继续' }} />)
    const button = within(screen.getByRole('region', { name: '任务结果与下一步' })).getByRole('button', { name: '补充后继续' })
    expect(button).toBeDisabled()
    await user.click(button)
    expect(onAction).not.toHaveBeenCalled()
  })

  it('keeps the guidance readable without presenting an unavailable callback as an action', () => {
    render(<ResultGuidance value={{ result: '已查到订单', next: '查看订单详情', action: { kind: 'navigate', target: 'purchases' }, actionLabel: '查看订单' }} />)
    expect(screen.getByText('已查到订单')).toBeVisible()
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
  })

  it('updates its derived text and destination when the current presentation changes', async () => {
    const onAction = vi.fn(), user = userEvent.setup()
    const { rerender } = render(<TurnGuidance presentation={presentation(search([product]))} onAction={onAction} />)
    expect(screen.getByText(/1 款商品/)).toBeVisible()
    rerender(<TurnGuidance presentation={presentation(orders())} onAction={onAction} />)
    expect(screen.queryByText(/1 款商品/)).not.toBeInTheDocument()
    expect(screen.getByText(new RegExp(order.order_no))).toBeVisible()
    await user.click(screen.getByRole('button', { name: /订单详情/ }))
    expect(onAction).toHaveBeenCalledWith({ kind: 'navigate', target: 'purchases', entity_id: orderId })
  })
})
