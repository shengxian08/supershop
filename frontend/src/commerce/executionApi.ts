import { CommerceError, type CommerceApi, type Role } from './api'
import { parsePresentation, type Presentation } from '../api/presentation'
import type { ProposalKind } from './runProposalApi'

export const fieldLabels = {
  intent: '本轮动作', query_reused: '复用本轮查询', wearing_style: '佩戴方式', max_price_minor: '预算上限（最小货币单位）', min_price_minor: '价格下限（最小货币单位）', max_weight_g: '重量上限', min_battery_hours: '最低续航', noise_cancelling: '要求降噪', available_only: '仅现货', currency: '币种',
  quantity: '目标总数量',
  shipment_status: '最新物流状态', unit_price_minor: '商品单价（最小货币单位）', line_total_minor: '商品行金额（最小货币单位）',
  refund_id: '退款标识', case_id: '售后申请标识', state: '退款状态', submitted: '原退款已提交', recovery_available: '原售后恢复入口可用', requires_confirmation: '恢复需要人工确认', order_status: '当前订单状态', case_status: '当前售后状态', amount_minor: '退款金额',
  kind: '待处理队列', count: '观察时数量', capped: '已达到统计上限',
  subtotal_minor: '已知商品小计（最小货币单位）', stock_sufficient: '查询时库存充足', source: '出处', title: '标题', text: '原文', observed_at: '观察时间', reason: '申请原因',
  user_message: '本次用户输入', history_messages: '上下文消息数', available_tools: '可用工具数', response_type: '模型返回类型',
  query: '搜索内容', limit: '每页数量', offset: '起始位置', page: '查询页', product_id: '商品标识', order_id: '订单标识', order_no: '订单号',
  sku: 'SKU', name: '商品名称', description: '商品描述', price_minor: '当前或拟定售价', total_amount_minor: '订单成交总额', status: '业务状态',
  version: '商品版本', expected_version: '要求的版本', has_unpublished_changes: '有待发布修改', operation: '拟执行操作', images: '商品图片标识',
  prompt: '图片要求', input_asset_ids: '参考图片标识', size: '图片尺寸', quality: '图片质量', output_format: '图片格式', background: '图片背景',
  carrier: '承运商', tracking_number: '运单号', model: '图片模型', requires_explicit_confirmation: '需要人工确认', has_more: '还有更多记录', returned_count: '本次返回数量', created_at: '创建时间',
} as const
export const toolLabels = { get_managed_order: '查询商家精确订单', get_managed_refund: '核查原退款事实', list_customer_orders: '查询本人订单', search_products_filtered: '按条件筛选商品', compare_products: '比较当前商品', quote_purchase_plan: '核算商品小计', search_policy: '读取政策出处', get_aftersales_context: '查询当前售后上下文', prepare_aftersales_request: '准备售后申请提案', get_merchant_overview: '查询商家待处理数量', propose_cart_change: '准备购物车修改提案', get_cart: '查询购物车', search_products: '搜索商品', get_product_detail: '查询商品详情', get_order: '查询订单', get_order_status: '查询物流', list_managed_products: '查找商家商品', get_managed_product: '读取商品草稿', propose_catalog_change: '准备商品操作提案', propose_image_task: '准备图片任务提案', list_managed_orders: '查找待履约订单', propose_order_dispatch_batch: '准备批量发货提案', propose_order_dispatch: '准备整单发货提案', unknown: '未提供的工具' } as const
type StepTool = keyof typeof toolLabels
export type StepField = { key: keyof typeof fieldLabels; value: string | number | boolean | null; currency: string | null }
export type StepLink = { kind: ProposalKind; proposal_id: string }
export type StepDisplay = { input: StepField[]; output: { fields: StepField[] }[]; presentation: Presentation | null; proposal: StepLink | null; truncated: boolean }
const errorCodes = ['timeout', 'invalid_input', 'forbidden', 'not_found', 'conflict', 'capacity', 'unavailable', 'invalid_result', 'unknown_tool', 'failed', 'interrupted'] as const
export type ExecutionStep = { sequence: number; model_step: number; kind: 'model' | 'tool'; tool_name: StepTool | null; status: 'running' | 'succeeded' | 'failed' | 'interrupted'; started_at: string; completed_at: string | null; duration_ms: number | null; error: typeof errorCodes[number] | null; display: StepDisplay }
export type StepPage = { version: 1; run_id: string; run_status: ExecutionStep['status']; access_role: Role; items: ExecutionStep[]; has_more: boolean; next_after: number | null }
const invalid = (): never => { throw new CommerceError(0, 'invalid') }
const object = (value: unknown, keys: string[]): Record<string, unknown> => {
  if (!value || typeof value !== 'object' || Array.isArray(value) || Object.keys(value).length !== keys.length || keys.some(key => !Object.hasOwn(value, key))) return invalid()
  return value as Record<string, unknown>
}
const integer = (value: unknown, min: number, max: number): number => typeof value === 'number' && Number.isSafeInteger(value) && value >= min && value <= max ? value : invalid()
const uuid = (value: unknown): string => typeof value === 'string' && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(value) ? value : invalid()
const date = (value: unknown): string => typeof value === 'string' && value.length <= 40 && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})$/.test(value) && Number.isFinite(Date.parse(value)) ? value : invalid()
const state = (value: unknown): ExecutionStep['status'] => value === 'running' || value === 'succeeded' || value === 'failed' || value === 'interrupted' ? value : invalid()
const bytes = (value: unknown) => new TextEncoder().encode(JSON.stringify(value)).length
function fields(value: unknown): StepField[] {
  if (!Array.isArray(value) || value.length > 24) return invalid()
  const result = value.map((item): StepField => {
    const f = object(item, ['key', 'value', 'currency'])
    if (typeof f.key !== 'string' || !Object.hasOwn(fieldLabels, f.key)) return invalid()
    if (f.value !== null && typeof f.value !== 'string' && typeof f.value !== 'number' && typeof f.value !== 'boolean') return invalid()
    if (typeof f.value === 'string' && [...f.value].length > 2000 || typeof f.value === 'number' && !Number.isSafeInteger(f.value)) return invalid()
    if (f.currency !== null && (typeof f.currency !== 'string' || !/^[A-Z]{3}$/.test(f.currency) || !['price_minor', 'total_amount_minor', 'amount_minor', 'unit_price_minor', 'line_total_minor'].includes(f.key))) return invalid()
    if (['price_minor', 'total_amount_minor', 'amount_minor', 'unit_price_minor', 'line_total_minor'].includes(f.key) && f.value !== null && typeof f.value !== 'number') return invalid()
    return { key: f.key as StepField['key'], value: f.value, currency: f.currency as string | null }
  })
  if (new Set(result.map(f => f.key)).size !== result.length) return invalid()
  return result
}
function display(value: unknown): StepDisplay {
  const d = object(value, ['input', 'output', 'presentation', 'proposal', 'truncated'])
  if (bytes(d) > 16384 || !Array.isArray(d.output) || d.output.length > 21 || typeof d.truncated !== 'boolean') return invalid()
  const presentation = d.presentation === null ? null : parsePresentation(d.presentation)
  if (d.presentation !== null && presentation === null) return invalid()
  let proposal: StepLink | null = null
  if (d.proposal !== null) {
    const p = object(d.proposal, ['kind', 'proposal_id'])
    if (p.kind !== 'catalog' && p.kind !== 'image' && p.kind !== 'dispatch' && p.kind !== 'cart' && p.kind !== 'aftersale') return invalid()
    proposal = { kind: p.kind, proposal_id: uuid(p.proposal_id) }
  }
  return { input: fields(d.input), output: d.output.map(v => ({ fields: fields(object(v, ['fields']).fields) })), presentation, proposal, truncated: d.truncated }
}
function step(value: unknown): ExecutionStep {
  const s = object(value, ['sequence', 'model_step', 'kind', 'tool_name', 'status', 'started_at', 'completed_at', 'duration_ms', 'error', 'display'])
  const sequence = integer(s.sequence, 1, 2000), modelStep = integer(s.model_step, 1, 1000), status = state(s.status)
  if (s.kind !== 'model' && s.kind !== 'tool' || sequence !== modelStep * 2 - Number(s.kind === 'model')) return invalid()
  if (s.kind === 'model' ? s.tool_name !== null : typeof s.tool_name !== 'string' || !Object.hasOwn(toolLabels, s.tool_name)) return invalid()
  const started = date(s.started_at), completed = s.completed_at === null ? null : date(s.completed_at)
  const duration = s.duration_ms === null ? null : integer(s.duration_ms, 0, 86400000)
  if (status === 'running' ? completed !== null || duration !== null : completed === null || duration === null || Date.parse(completed) < Date.parse(started)) return invalid()
  if (s.error !== null && (typeof s.error !== 'string' || !errorCodes.includes(s.error as typeof errorCodes[number]))) return invalid()
  if ((status === 'failed' || status === 'interrupted') !== (s.error !== null) || status === 'interrupted' && s.error !== 'interrupted') return invalid()
  const view = display(s.display)
  const links = { prepare_aftersales_request: 'aftersale', propose_cart_change: 'cart', propose_catalog_change: 'catalog', propose_image_task: 'image', propose_order_dispatch: 'dispatch' }
  if (view.proposal && (s.kind !== 'tool' || !Object.hasOwn(links, String(s.tool_name)) || links[s.tool_name as keyof typeof links] !== view.proposal.kind)) return invalid()
  return { sequence, model_step: modelStep, kind: s.kind, tool_name: s.tool_name as StepTool | null, status, started_at: started, completed_at: completed, duration_ms: duration, error: s.error as ExecutionStep['error'], display: view }
}
export function parseStepPage(value: unknown, runId: string, after: number): StepPage {
  const p = object(value, ['version', 'run_id', 'run_status', 'access_role', 'items', 'has_more', 'next_after'])
  if (p.version !== 1 || p.run_id !== uuid(runId) || bytes(p) > 65536 || !Array.isArray(p.items) || p.items.length > 20 || typeof p.has_more !== 'boolean') return invalid()
  if (p.access_role !== null && p.access_role !== 'catalog_editor' && p.access_role !== 'catalog_manager') return invalid()
  const items = p.items.map(step)
  if (items.some((item, index) => item.sequence <= (index ? items[index - 1].sequence : after))) return invalid()
  if (p.has_more ? !items.length || p.next_after !== items.at(-1)?.sequence : p.next_after !== null) return invalid()
  return { version: 1, run_id: runId, run_status: state(p.run_status), access_role: p.access_role, items, has_more: p.has_more, next_after: p.next_after as number | null }
}
export function createExecutionApi(api: Pick<CommerceApi, 'request'>) {
  return { read: (id: string, after = 0, signal?: AbortSignal) => api.request(`/commerce/agent-runs/${uuid(id)}/steps?after=${integer(after, 0, 2000)}`, value => parseStepPage(value, id, after), signal) }
}
export type ExecutionApi = ReturnType<typeof createExecutionApi>
