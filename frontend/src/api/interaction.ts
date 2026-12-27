import { ApiError } from './errors'
import type { TaskMode } from './taskOutcome'

export const contextPages = ['agent', 'shop', 'merchant', 'purchases', 'fulfillment', 'payment-reviews', 'aftersales', 'merchant-aftersales', 'refund-reviews', 'marketing', 'reconciliations', 'reconciliation-reviews'] as const
export type ContextPage = typeof contextPages[number]
export type UiEntityKind = 'product' | 'order' | 'aftersale' | 'refund'
export interface UiEntity { kind: UiEntityKind; id: string; label?: string | null }
export interface DispatchInput { candidate_snapshot_id?: string; carrier?: string; operation?: 'prepare' | 'refresh_candidates' | 'next_page' }
export interface DispatchContext {
  version: 1; revision: number; carrier: string | null; tracking_mode: 'synthetic_auto' | 'manual'
  candidate_snapshot_id: string; candidates: { order_id: string; order_no: string; ordinal: number }[]
  has_more: boolean; next_cursor: string | null; selected_order_ids: string[]
}
export interface UiContext {
  version: 1; page: ContextPage; selection: UiEntity[]; candidates: UiEntity[]
  truncated: boolean; filters: Record<string, string>; workflow_id?: string | null
  candidates_prefix?: boolean
  dispatch_input?: DispatchInput
}
export const workflowStatuses = ['pending', 'needs_input', 'needs_confirmation', 'running', 'completed', 'failed', 'cancelled'] as const
export type WorkflowStatus = typeof workflowStatuses[number]
export const workflowKinds = ['search', 'product_detail', 'compare', 'quote', 'order_lookup', 'tracking', 'cart_change', 'catalog_change', 'dispatch', 'image_task', 'aftersale_request', 'refund_lookup', 'refund_recovery'] as const
export type WorkflowKind = typeof workflowKinds[number]
export const proposalKinds = ['catalog', 'cart', 'dispatch', 'image', 'aftersale'] as const
export interface WorkflowProposal { kind: typeof proposalKinds[number]; proposal_id: string }
export interface WorkflowAction { kind: 'proposal' | 'resume' | 'aftersale' | 'navigate'; target: string; entity_id?: string | null }
export interface WorkflowStep {
  id: string; kind: WorkflowKind; title: string; status: WorkflowStatus; target?: UiEntity | null
  operation?: string | null; detail?: string | null; missing_fields: string[]
  proposal?: WorkflowProposal | null; action?: WorkflowAction | null
}
export interface WorkflowPlan {
  version: 1; id: string; title: string; status: WorkflowStatus; task_mode?: TaskMode | null
  steps: WorkflowStep[]; summary?: string | null; clarification?: string | null; choices: UiEntity[]
  dispatch_context?: DispatchContext
}
export interface WorkflowPage { items: WorkflowPlan[]; has_more: boolean; next_cursor: string | null }

const invalid = (): never => { throw new ApiError(0, 'invalid') }
const uuid = (value: unknown): string => typeof value === 'string' && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(value) ? value : invalid()
const object = (value: unknown, keys: string[]): Record<string, unknown> => {
  if (!value || typeof value !== 'object' || Array.isArray(value) || Object.keys(value).some(key => !keys.includes(key))) return invalid()
  return value as Record<string, unknown>
}
const str = (value: unknown, max: number, empty = false): string => typeof value === 'string' && (empty || value.length > 0) && Array.from(value).length <= max ? value : invalid()
const oneOf = <T extends string>(value: unknown, values: readonly T[]): T => typeof value === 'string' && values.includes(value as T) ? value as T : invalid()
const array = (value: unknown, max: number): unknown[] => Array.isArray(value) && value.length <= max ? value : invalid()
const noControls = (value: string) => !/\p{C}/u.test(value)
const bytes = (value: unknown) => new TextEncoder().encode(JSON.stringify(value)).length
const nullable = <T,>(value: unknown, parse: (value: unknown) => T) => value === null ? null : parse(value)

export function parseUiEntity(value: unknown): UiEntity {
  const obj = object(value, ['kind', 'id', 'label'])
  const label = 'label' in obj ? nullable(obj.label, value => str(value, 200, true)) : undefined
  if (label && !noControls(label)) return invalid()
  return { kind: oneOf(obj.kind, ['product', 'order', 'aftersale', 'refund']), id: uuid(obj.id), ...('label' in obj ? { label } : {}) }
}
function entities(value: unknown, max: number) {
  const result = array(value, max).map(parseUiEntity)
  if (new Set(result.map(item => `${item.kind}:${item.id.toLowerCase()}`)).size !== result.length) return invalid()
  return result
}
export function parseUiContext(value: unknown): UiContext {
  const obj = object(value, ['version', 'page', 'selection', 'candidates', 'truncated', 'filters', 'workflow_id', 'candidates_prefix', 'dispatch_input'])
  if (obj.version !== undefined && obj.version !== 1 || obj.truncated !== undefined && typeof obj.truncated !== 'boolean') return invalid()
  if ('candidates_prefix' in obj && typeof obj.candidates_prefix !== 'boolean') return invalid()
  const rawFilters = object(obj.filters === undefined ? {} : obj.filters, ['query', 'category', 'status', 'currency', 'min_price', 'max_price'])
  const filters: Record<string, string> = {}
  for (const [key, raw] of Object.entries(rawFilters)) {
    const value = str(raw, 128, true)
    if (!noControls(value)) return invalid()
    filters[key] = value
  }
  const result: UiContext = { version: 1, page: oneOf(obj.page, contextPages), selection: entities(obj.selection === undefined ? [] : obj.selection, 8), candidates: entities(obj.candidates === undefined ? [] : obj.candidates, 20), truncated: (obj.truncated === undefined ? false : obj.truncated) as boolean, filters,
    ...('workflow_id' in obj ? { workflow_id: nullable(obj.workflow_id, uuid) } : {}),
    ...('candidates_prefix' in obj ? { candidates_prefix: obj.candidates_prefix as boolean } : {}),
    ...('dispatch_input' in obj ? { dispatch_input: parseDispatchInput(obj.dispatch_input) } : {}) }
  if (bytes({ ...result, selection: result.selection.map(item => ({ ...item, label: item.label ?? null })), candidates: result.candidates.map(item => ({ ...item, label: item.label ?? null })), workflow_id: result.workflow_id ?? null }) > 8192) return invalid()
  return result
}
export function parseDispatchInput(value: unknown): DispatchInput {
  const obj = object(value, ['candidate_snapshot_id', 'carrier', 'operation'])
  const carrier = 'carrier' in obj ? str(obj.carrier, 100) : undefined
  if (carrier !== undefined && (!carrier.trim() || !noControls(carrier))) return invalid()
  return { ...('candidate_snapshot_id' in obj ? { candidate_snapshot_id: uuid(obj.candidate_snapshot_id) } : {}),
    ...(carrier !== undefined ? { carrier } : {}), ...('operation' in obj ? { operation: oneOf(obj.operation, ['prepare', 'refresh_candidates', 'next_page'] as const) } : {}) }
}
export function parseDispatchContext(value: unknown): DispatchContext {
  const obj = object(value, ['version', 'revision', 'carrier', 'tracking_mode', 'candidate_snapshot_id', 'candidates', 'has_more', 'next_cursor', 'selected_order_ids'])
  if (obj.version !== 1 || typeof obj.revision !== 'number' || !Number.isSafeInteger(obj.revision) || obj.revision < 1 || typeof obj.has_more !== 'boolean') return invalid()
  const carrier = nullable(obj.carrier, value => str(value, 100))
  if (carrier !== null && (!carrier.trim() || !noControls(carrier))) return invalid()
  const candidates = array(obj.candidates, 20).map((value, index) => {
    const row = object(value, ['order_id', 'order_no', 'ordinal']), order_no = str(row.order_no, 80)
    if (row.ordinal !== index + 1 || !noControls(order_no)) return invalid()
    return { order_id: uuid(row.order_id), order_no, ordinal: index + 1 }
  })
  const selected_order_ids = array(obj.selected_order_ids, 8).map(uuid)
  const next_cursor = nullable(obj.next_cursor, value => str(value, 200))
  if (obj.has_more !== (next_cursor !== null) || next_cursor !== null && !noControls(next_cursor) || new Set(candidates.map(row => row.order_id.toLowerCase())).size !== candidates.length || new Set(candidates.map(row => row.order_no)).size !== candidates.length || new Set(selected_order_ids.map(id => id.toLowerCase())).size !== selected_order_ids.length) return invalid()
  return { version: 1, revision: obj.revision, carrier, tracking_mode: oneOf(obj.tracking_mode, ['synthetic_auto', 'manual'] as const), candidate_snapshot_id: uuid(obj.candidate_snapshot_id), candidates, has_more: obj.has_more, next_cursor, selected_order_ids }
}
function parseAction(value: unknown): WorkflowAction {
  const obj = object(value, ['kind', 'target', 'entity_id'])
  return { kind: oneOf(obj.kind, ['proposal', 'resume', 'aftersale', 'navigate']), target: str(obj.target, 64, true), ...('entity_id' in obj ? { entity_id: nullable(obj.entity_id, uuid) } : {}) }
}
function parseProposal(value: unknown): WorkflowProposal {
  const obj = object(value, ['kind', 'proposal_id'])
  return { kind: oneOf(obj.kind, proposalKinds), proposal_id: uuid(obj.proposal_id) }
}
function parseStep(value: unknown): WorkflowStep {
  const obj = object(value, ['id', 'kind', 'title', 'status', 'target', 'operation', 'detail', 'missing_fields', 'proposal', 'action'])
  return { id: str(obj.id, 80), kind: oneOf(obj.kind, workflowKinds), title: str(obj.title, 100), status: oneOf(obj.status ?? 'pending', workflowStatuses), missing_fields: array(obj.missing_fields ?? [], 8).map(value => str(value, 300, true)),
    ...('target' in obj ? { target: nullable(obj.target, parseUiEntity) } : {}),
    ...('operation' in obj ? { operation: nullable(obj.operation, value => str(value, 40, true)) } : {}),
    ...('detail' in obj ? { detail: nullable(obj.detail, value => str(value, 300, true)) } : {}),
    ...('proposal' in obj ? { proposal: nullable(obj.proposal, parseProposal) } : {}),
    ...('action' in obj ? { action: nullable(obj.action, parseAction) } : {}) }
}
export function parseWorkflow(value: unknown): WorkflowPlan {
  const obj = object(value, ['version', 'id', 'title', 'status', 'task_mode', 'steps', 'summary', 'clarification', 'choices', 'dispatch_context'])
  if (obj.version !== undefined && obj.version !== 1 || bytes(value) > 32768) return invalid()
  const steps = array(obj.steps, 12).map(parseStep)
  if (!steps.length || new Set(steps.map(step => step.id)).size !== steps.length) return invalid()
  return { version: 1, id: uuid(obj.id), title: str(obj.title, 160), status: oneOf(obj.status ?? 'pending', workflowStatuses), steps, choices: array(obj.choices ?? [], 8).map(parseUiEntity),
    ...('task_mode' in obj ? { task_mode: nullable(obj.task_mode, value => oneOf(value, ['shopping', 'merchant_ops', 'aftersales'] as const)) } : {}),
    ...('summary' in obj ? { summary: nullable(obj.summary, value => str(value, 400, true)) } : {}),
    ...('clarification' in obj ? { clarification: nullable(obj.clarification, value => str(value, 300, true)) } : {}),
    ...('dispatch_context' in obj ? { dispatch_context: parseDispatchContext(obj.dispatch_context) } : {}) }
}
export function parseWorkflows(value: unknown): WorkflowPage {
  const obj = object(value, ['items', 'has_more', 'next_cursor'])
  const items = array(obj.items, 20).map(parseWorkflow)
  if (typeof obj.has_more !== 'boolean') return invalid()
  const next_cursor = obj.next_cursor === null ? null : uuid(obj.next_cursor)
  if (obj.has_more !== (next_cursor !== null) || new Set(items.map(item => item.id)).size !== items.length) return invalid()
  return { items, has_more: obj.has_more, next_cursor }
}
