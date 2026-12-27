import { ApiError } from './errors'
import { parsePresentation, presentationBytes } from './presentation'
import type { Presentation } from './presentation'

import type { TaskMode } from './taskOutcome'
import { parseUiContext, parseWorkflow } from './interaction'
import type { UiContext, WorkflowPlan } from './interaction'
export type ResponseMode = 'detailed' | 'concise'
export const reasoningEfforts = ['low', 'medium', 'high', 'xhigh'] as const
export type ReasoningEffort = typeof reasoningEfforts[number]
export interface ChatRequest { message: string; client_request_id: string; session_id?: string; response_mode?: ResponseMode; reasoning_effort?: ReasoningEffort; task_mode?: TaskMode; ui_context?: UiContext | null }
export interface PortfolioPurchaseOutcome { order_id: string | null }
export interface ChatSuccess {
  status: 'success'; session_id: string; run_id: string; trace_id: string; answer: string
  model_steps: number; tool_calls: number; replayed: boolean
  presentation?: Presentation | null
}
export interface SessionSummary {
  session_id: string; status: 'active' | 'closed'; created_at: string
  updated_at: string; last_activity_at: string; version: number
  title?: string | null
}
export interface Turn {
  run_id: string; completed_at: string
  presentation?: Presentation | null
  messages: [{ role: 'user'; content: string }, { role: 'assistant'; content: string }]
}
export interface Run {
  workflow?: WorkflowPlan | null
  session_id: string; run_id: string; trace_id: string; client_request_id: string
  status: 'running' | 'succeeded' | 'failed' | 'interrupted'
  started_at: string; completed_at: string | null
  model_step_count: number; tool_call_count: number; failure_category: string | null
  stage?: 'queued' | 'model' | 'tool' | 'finalizing' | 'cancelling' | 'succeeded' | 'failed' | 'interrupted'
  progress_sequence?: number
  tool_name?: 'search_products' | 'get_product_detail' | 'get_order' | 'get_order_status' | 'get_cart' | 'propose_order_dispatch_batch'
    | 'search_products_filtered' | 'compare_products' | 'quote_purchase_plan' | 'search_policy'
    | 'get_aftersales_context' | 'prepare_aftersales_request' | 'get_merchant_overview' | 'list_customer_orders' | null
  cancel_requested?: boolean
  usage?: RunUsage | null
}
export interface RunUsage {
  input_tokens: number | null; output_tokens: number | null; cached_input_tokens: number | null
  model_calls: number; reported_calls: number; complete: boolean
}
export interface SessionPage { sessions: SessionSummary[]; has_more: boolean; next_cursor: string | null }
export interface TurnPage { turns: Turn[]; has_more: boolean; next_cursor: string | null }
export interface RunPage { runs: Run[]; has_more: boolean; next_offset: number | null }
export interface DemoConfig {
  environment: 'development' | 'demo'; provider: 'deterministic' | 'openai'
  deterministic: boolean; notice: string
}

const invalid = (): never => { throw new ApiError(0, 'invalid') }
export const isUuid = (value: unknown): value is string => typeof value === 'string'
  && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(value)
export const uuid = (value: unknown): string => isUuid(value) ? value : invalid()
export const parsePortfolioPurchaseOutcome = (value: unknown): PortfolioPurchaseOutcome => {
  const orderId = record(value).order_id
  return { order_id: orderId === null ? null : uuid(orderId) }
}
const record = (value: unknown): Record<string, unknown> =>
  value !== null && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, unknown> : invalid()
const text = (value: unknown, max: number): string =>
  typeof value === 'string' && value.length > 0 && value.length <= max ? value : invalid()
const conversationText = (value: unknown, maxCharacters: number, maxBytes: number): string => {
  // Python/Pydantic count Unicode code points, not JavaScript UTF-16 units.
  if (typeof value !== 'string' || value.length === 0 || value.length > maxCharacters * 2
    || Array.from(value).length > maxCharacters
    || new TextEncoder().encode(value).length > maxBytes) return invalid()
  return value
}
const integer = (value: unknown, max = Number.MAX_SAFE_INTEGER): number =>
  typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 && value <= max ? value : invalid()
const bool = (value: unknown): boolean => typeof value === 'boolean' ? value : invalid()
const date = (value: unknown): string => {
  const result = text(value, 40)
  return /^\d{4}-\d{2}-\d{2}T/.test(result) && Number.isFinite(Date.parse(result)) ? result : invalid()
}
const enumValue = <T extends string>(value: unknown, options: readonly T[]): T =>
  typeof value === 'string' && options.includes(value as T) ? value as T : invalid()
const array = (value: unknown): unknown[] => Array.isArray(value) && value.length <= 50 ? value : invalid()
const cursor = (value: unknown): string | null => value === null ? null : text(value, 256)

export function parseChat(value: unknown): ChatSuccess {
  const obj = record(value)
  if (obj.status !== 'success') return invalid()
  const steps = integer(obj.model_steps)
  if (steps < 1) return invalid()
  return { status: 'success', session_id: uuid(obj.session_id), run_id: uuid(obj.run_id),
    trace_id: uuid(obj.trace_id), answer: conversationText(obj.answer, 32768, 32768), model_steps: steps,
    tool_calls: integer(obj.tool_calls), replayed: bool(obj.replayed),
    ...('presentation' in obj ? { presentation: parsePresentation(obj.presentation) } : {}) }
}

export function parseRequestInput(value: unknown): ChatRequest {
  const obj = record(value)
  const message = conversationText(obj.message, 8000, 32000)
  if (!message.trim()) return invalid()
  return { message, session_id: uuid(obj.session_id), client_request_id: uuid(obj.client_request_id),
    ...(obj.reasoning_effort != null ? { reasoning_effort: enumValue(obj.reasoning_effort, reasoningEfforts) } : {}),
    ...('ui_context' in obj ? { ui_context: obj.ui_context === null ? null : parseUiContext(obj.ui_context) } : {}),
    ...('task_mode' in obj ? { task_mode: enumValue(obj.task_mode, ['shopping', 'merchant_ops', 'aftersales'] as const) } : {}),
    ...('response_mode' in obj ? { response_mode: enumValue(obj.response_mode, ['detailed', 'concise'] as const) } : {}) }
}

function parseSession(value: unknown): SessionSummary {
  const obj = record(value)
  return { session_id: uuid(obj.session_id), status: enumValue(obj.status, ['active', 'closed']),
    created_at: date(obj.created_at), updated_at: date(obj.updated_at),
    last_activity_at: date(obj.last_activity_at), version: integer(obj.version, 1000),
    ...('title' in obj ? { title: obj.title === null ? null : conversationText(obj.title, 41, 164) } : {}) }
}
function parseTurn(value: unknown): Turn {
  const obj = record(value)
  const messages = array(obj.messages)
  if (messages.length !== 2) return invalid()
  const user = record(messages[0]), assistant = record(messages[1])
  if (user.role !== 'user' || assistant.role !== 'assistant') return invalid()
  return { run_id: uuid(obj.run_id), completed_at: date(obj.completed_at), messages: [
    { role: 'user', content: conversationText(user.content, 8000, 32000) },
    { role: 'assistant', content: conversationText(assistant.content, 32768, 32768) },
  ], ...('presentation' in obj ? { presentation: parsePresentation(obj.presentation) } : {}) }
}
const failureCategories = ['RUN_TIMEOUT', 'MODEL_TIMEOUT', 'MODEL_PROVIDER_FAILED',
  'MAX_STEPS_EXCEEDED', 'MAX_TOOL_CALLS_EXCEEDED', 'DUPLICATE_TOOL_CALL_ID',
  'DUPLICATE_TOOL_CALL', 'INVALID_MODEL_RESPONSE', 'MODEL_ANSWER_TOO_LARGE',
  'TASK_ACCESS_DENIED', 'INTERNAL_ERROR', 'INTERRUPTED'] as const
export function parseUsage(value: unknown): RunUsage | null {
  if (value === null) return null
  const obj = record(value)
  const count = (v: unknown) => v === null ? null : integer(v)
  const usage = { input_tokens: count(obj.input_tokens), output_tokens: count(obj.output_tokens),
    cached_input_tokens: count(obj.cached_input_tokens), model_calls: integer(obj.model_calls),
    reported_calls: integer(obj.reported_calls), complete: bool(obj.complete) }
  if (usage.reported_calls > usage.model_calls
    || (usage.complete && (usage.reported_calls === 0 || usage.reported_calls !== usage.model_calls))
    || (usage.reported_calls > 0 && (usage.input_tokens === null || usage.output_tokens === null))
    || (usage.reported_calls === 0 && (usage.input_tokens !== null || usage.output_tokens !== null))
    || (usage.cached_input_tokens !== null && (usage.input_tokens === null
      || usage.cached_input_tokens > usage.input_tokens))) return invalid()
  return usage
}
export function parseRun(value: unknown): Run {
  const obj = record(value)
  return { session_id: uuid(obj.session_id), run_id: uuid(obj.run_id), trace_id: uuid(obj.trace_id),
    ...('workflow' in obj ? { workflow: obj.workflow === null ? null : parseWorkflow(obj.workflow) } : {}),
    client_request_id: uuid(obj.client_request_id),
    status: enumValue(obj.status, ['running', 'succeeded', 'failed', 'interrupted']),
    started_at: date(obj.started_at), completed_at: obj.completed_at === null ? null : date(obj.completed_at),
    model_step_count: integer(obj.model_step_count), tool_call_count: integer(obj.tool_call_count),
    failure_category: obj.failure_category === null ? null : enumValue(obj.failure_category, failureCategories),
    ...('stage' in obj ? { stage: enumValue(obj.stage, ['queued', 'model', 'tool', 'finalizing',
      'cancelling', 'succeeded', 'failed', 'interrupted'] as const) } : {}),
    ...('progress_sequence' in obj ? { progress_sequence: integer(obj.progress_sequence) } : {}),
    ...('tool_name' in obj ? { tool_name: obj.tool_name === null ? null : enumValue(obj.tool_name,
      ['search_products', 'get_product_detail', 'get_order', 'get_order_status', 'get_cart',
        'search_products_filtered', 'compare_products', 'quote_purchase_plan', 'search_policy',
        'get_aftersales_context', 'prepare_aftersales_request', 'get_merchant_overview', 'list_customer_orders', 'propose_order_dispatch_batch'] as const) } : {}),
    ...('cancel_requested' in obj ? { cancel_requested: bool(obj.cancel_requested) } : {}),
    ...('usage' in obj ? { usage: parseUsage(obj.usage) } : {}) }
}
export function parseRequestRun(value: unknown): Run {
  const obj = record(value)
  for (const key of ['stage', 'progress_sequence', 'tool_name', 'cancel_requested', 'usage']) {
    if (!(key in obj)) return invalid()
  }
  return parseRun(obj)
}
function pageInfo(obj: Record<string, unknown>) {
  const has_more = bool(obj.has_more), next_cursor = cursor(obj.next_cursor)
  if (has_more !== (next_cursor !== null)) return invalid()
  return { has_more, next_cursor }
}
export function parseSessions(value: unknown): SessionPage {
  const obj = record(value)
  return { sessions: array(obj.sessions).map(parseSession), ...pageInfo(obj) }
}
export function parseTurns(value: unknown): TurnPage {
  const obj = record(value)
  const turns = array(obj.turns).map(parseTurn)
  const bytes = turns.reduce((sum, turn) => sum + turn.messages.reduce((total, message) =>
    total + new TextEncoder().encode(message.content).length, 0)
      + (turn.presentation ? presentationBytes(turn.presentation) : 0), 0)
  if (bytes > 131072) return invalid()
  return { turns, ...pageInfo(obj) }
}
export function parseRuns(value: unknown): RunPage {
  const obj = record(value)
  const has_more = bool(obj.has_more)
  const next_offset = obj.next_offset === null ? null : integer(obj.next_offset)
  if (has_more !== (next_offset !== null)) return invalid()
  return { runs: array(obj.runs).map(parseRun), has_more, next_offset }
}
export function parseConfig(value: unknown): DemoConfig {
  const obj = record(value)
  const provider = enumValue(obj.provider, ['deterministic', 'openai'])
  const deterministic = bool(obj.deterministic)
  if (deterministic !== (provider === 'deterministic')) return invalid()
  return { environment: enumValue(obj.environment, ['development', 'demo']), provider, deterministic,
    // Browser copy is fixed; a future server notice cannot become an exception/config echo.
    notice: deterministic ? '离线确定性演示，不代表真实模型效果'
      : '真实 OpenAI 演示，可能产生费用。静态演示身份仅供本地使用。' }
}
export function parseHealth(value: unknown): boolean { return record(value).status === 'ok' }
