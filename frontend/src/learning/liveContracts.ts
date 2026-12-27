import { uuid } from '../api/contracts'
import type { NodeId } from './catalog'
import type { SourceDocument } from './SourceInspector'

export type TracePhase = 'enter' | 'exit' | 'error' | 'cancelled'
export interface LiveEvent {
  sequence: number; span_id: string; parent_id: string | null; node: NodeId; title: string; phase: TracePhase
  occurred_at: string; duration_ms: number | null; data: Record<string, string | number | boolean | null>
  source: { path: string; line: number; function: string; sha256: string; position_kind: 'function' }
}
export interface LiveState {
  version: 1; client_request_id: string; run_id: string; session_id: string
  status: 'running' | 'succeeded' | 'failed' | 'interrupted'; last_sequence: number
  truncated: boolean; recording_error: boolean; trace_complete: boolean
}
function object(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('invalid trace contract')
  return value as Record<string, unknown>
}
function integer(value: unknown, min: number, max: number): number {
  if (!Number.isSafeInteger(value) || (value as number) < min || (value as number) > max) throw new Error('invalid trace integer')
  return value as number
}
function text(value: unknown, max: number): string {
  if (typeof value !== 'string' || value.length > max) throw new Error('invalid trace string')
  return value
}
export function parseLiveEvent(value: unknown): LiveEvent {
  const event = object(value), source = object(event.source), data = object(event.data)
  const node = text(event.node, 20)
  if (!['api', 'sessions', 'worker', 'runtime', 'model', 'tools', 'business', 'db', 'payment'].includes(node)
    || !['enter', 'exit', 'error', 'cancelled'].includes(String(event.phase))
    || !Number.isFinite(Date.parse(String(event.occurred_at))) || source.position_kind !== 'function'
    || !/^src\/ecommerce_agent\/[\w/.-]+\.py$/.test(String(source.path)) || String(source.path).split('/').includes('..')
    || !/^[a-f0-9]{64}$/.test(String(source.sha256)) || Object.keys(data).length > 12) throw new Error('invalid trace event')
  for (const [key, value] of Object.entries(data)) {
    if (key.length > 64 || value !== null && typeof value !== 'boolean' && typeof value !== 'string' && !Number.isSafeInteger(value)
      || typeof value === 'string' && value.length > 2000) throw new Error('invalid trace data')
  }
  return { sequence: integer(event.sequence, 1, 512), span_id: uuid(event.span_id), parent_id: event.parent_id === null ? null : uuid(event.parent_id), node: node as NodeId,
    title: text(event.title, 100), phase: event.phase as TracePhase, occurred_at: text(event.occurred_at, 50),
    duration_ms: event.duration_ms === null ? null : integer(event.duration_ms, 0, 86400000),
    data: data as LiveEvent['data'], source: { path: text(source.path, 300), line: integer(source.line, 1, 100000),
      function: text(source.function, 200), sha256: text(source.sha256, 64), position_kind: 'function' } }
}
export function parseLiveState(value: unknown, requestId: string): LiveState {
  const state = object(value)
  if (state.version !== 1 || state.client_request_id !== uuid(requestId)
    || !['running', 'succeeded', 'failed', 'interrupted'].includes(String(state.status))
    || typeof state.truncated !== 'boolean' || typeof state.recording_error !== 'boolean' || typeof state.trace_complete !== 'boolean') throw new Error('invalid trace state')
  return { version: 1, client_request_id: uuid(state.client_request_id), run_id: uuid(state.run_id), session_id: uuid(state.session_id),
    status: state.status as LiveState['status'], last_sequence: integer(state.last_sequence, 0, 512), truncated: state.truncated, recording_error: state.recording_error, trace_complete: state.trace_complete }
}
export function parseSourceDocument(value: unknown, event: LiveEvent): SourceDocument {
  const doc = object(value), reference = object(doc.reference), file = object(doc.file)
  const content = text(file.content, 524288)
  if (reference.path !== event.source.path || reference.focusStart !== event.source.line || file.hash !== event.source.sha256
    || file.language !== 'python' || file.lines !== content.split('\n').length) throw new Error('source version mismatch')
  const lines = integer(file.lines, 1, 100000)
  const start = integer(reference.start, 1, lines), end = integer(reference.end, start, lines)
  const focusStart = integer(reference.focusStart, start, end), focusEnd = integer(reference.focusEnd, focusStart, end)
  return { reference: { id: 'live', path: event.source.path, start, end, focusStart, focusEnd }, file: { content, hash: event.source.sha256, language: 'python', lines } }
}

export interface LiveSpan { entry: LiveEvent; terminal?: LiveEvent }
export function projectSpans(events: LiveEvent[]): LiveSpan[] {
  const spans: LiveSpan[] = [], byId = new Map<string, LiveSpan>()
  for (const event of events) {
    if (event.phase === 'enter' && !byId.has(event.span_id)) {
      const span = { entry: event }; spans.push(span); byId.set(event.span_id, span)
    } else if (event.phase !== 'enter') {
      const span = byId.get(event.span_id)
      if (span) span.terminal = event
    }
  }
  return spans
}
