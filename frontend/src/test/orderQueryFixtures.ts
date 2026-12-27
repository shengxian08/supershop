import type { Presentation, CustomerOrders } from '../api/presentation'
import type { WorkflowPlan } from '../api/interaction'
import type { TaskFact, TaskOutcome } from '../api/taskOutcome'

export const queryAt = '2026-10-24T02:00:00Z'
export const headphoneOrders: CustomerOrders['items'] = [
  { order_id: 'e4000000-0000-4000-8000-000000000081', order_no: 'EC-HEAD-81', status: 'paid', currency: 'CNY', total_amount_minor: 29900, created_at: queryAt, item_names: ['轻盈耳机'] },
  { order_id: 'e4000000-0000-4000-8000-000000000082', order_no: 'EC-HEAD-82', status: 'shipped', currency: 'CNY', total_amount_minor: 39900, created_at: queryAt, item_names: ['降噪耳机'] },
]
export const cupOrder: CustomerOrders['items'][number] = {
  ...headphoneOrders[0], order_id: 'e4000000-0000-4000-8000-000000000083', order_no: 'EC-CUP-83', item_names: ['保温杯'],
}
export const orderQueryFacts: TaskFact[] = headphoneOrders.map((order, index) => ({
  tool_name: 'list_customer_orders', tool_call_id: 'owned-list-call', path: `items.${index + 1}.status`,
  value: order.status, subject: order.order_no, observed_at: queryAt,
}))
export const orderQueryTask: TaskOutcome = {
  task_mode: 'aftersales', intent: 'tracking', outcome: 'verified', facts: orderQueryFacts,
  constraints: {}, constraint_origin: 'model_interpretation', free_text_support: 'unverified', issues: [], subtasks: [],
}
export const orderQueryPresentation = (): Presentation => ({ version: 1, truncated: false, blocks: [
  { kind: 'customer_orders', data: { intent: 'tracking', items: [headphoneOrders[0], cupOrder, headphoneOrders[1]], has_more: false, next_cursor: null, observed_at: queryAt } },
  { kind: 'agent_task', data: orderQueryTask },
  { kind: 'order_detail', data: { order_no: headphoneOrders[1].order_no, status: 'shipped', currency: 'CNY', total_amount_minor: 39900, created_at: queryAt, items_has_more: false,
    items: [{ line_no: 1, sku_snapshot: 'HEAD-82', product_name_snapshot: '降噪耳机', quantity: 1, unit_price_minor: 39900 }] } },
  { kind: 'order_status', data: { order_no: headphoneOrders[0].order_no, status: 'paid', shipment: null } },
  { kind: 'order_status', data: { order_no: headphoneOrders[1].order_no, status: 'shipped', shipment: { carrier: '示例快递', tracking_number: 'SYNTH-82', status: 'in_transit',
    latest_event: { description: '已到达分拨中心', location: '上海', occurred_at: queryAt }, estimated_delivery_at: null } } },
] })
export const orderQueryWorkflow = (): WorkflowPlan => ({
  version: 1, id: 'f4000000-0000-4000-8000-000000000081', title: '查询耳机订单及物流', status: 'needs_input',
  task_mode: 'aftersales', clarification: '选择一笔订单继续查询。', choices: headphoneOrders.map(order => ({ kind: 'order', id: order.order_id, label: order.order_no })),
  steps: [
    { id: 'orders', kind: 'order_lookup', title: '查找你的订单', status: 'completed', missing_fields: [] },
    { id: 'tracking', kind: 'tracking', title: '查询订单物流', status: 'needs_input', missing_fields: ['order_id'], action: { kind: 'resume', target: 'workflow' } },
  ],
})
