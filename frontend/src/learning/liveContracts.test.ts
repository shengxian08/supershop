import { describe, expect, it } from 'vitest'
import { parseLiveEvent, parseLiveState, parseSourceDocument, projectSpans } from './liveContracts'

const id = 'a1000000-0000-4000-8000-000000000001'
const fixture = { sequence: 1, span_id: id, parent_id: null, node: 'model', title: '调用模型', phase: 'enter',
  occurred_at: '2026-11-06T07:00:00.000Z', duration_ms: null, data: { available_tools: 3 },
  source: { path: 'src/ecommerce_agent/agent/runtime/runtime.py', line: 3, function: 'AgentRuntime._invoke_model', sha256: 'a'.repeat(64), position_kind: 'function' } }

describe('actual trace contracts', () => {
  it('accepts a bounded event and projects its real matching return', () => {
    const entry = parseLiveEvent(fixture)
    const exit = parseLiveEvent({ ...fixture, sequence: 2, phase: 'exit', duration_ms: 25, data: { result_type: 'ModelToolCall' } })
    const projected = projectSpans([entry, exit])
    expect(projected).toHaveLength(1)
    expect(projected[0].terminal?.duration_ms).toBe(25)
    expect(projected[0].entry.data.available_tools).toBe(3)
  })
  it.each([
    { sequence: 0 }, { node: 'invented' }, { span_id: 'not-an-id' }, { phase: 'imagined' },
    { data: { raw: { nested: 'not-allowed' } } }, { data: { text: 'x'.repeat(2001) } },
    { source: { ...fixture.source, path: 'src/ecommerce_agent/../../.env.py' } },
  ])('rejects untrusted event fields %s', patch => { expect(() => parseLiveEvent({ ...fixture, ...patch })).toThrow() })
  it('requires response state to belong to the original request', () => {
    const state = { version: 1, client_request_id: id, run_id: id, session_id: id, status: 'running', last_sequence: 1, truncated: false, recording_error: false, trace_complete: false }
    expect(parseLiveState(state, id).status).toBe('running')
    expect(() => parseLiveState({ ...state, client_request_id: 'a1000000-0000-4000-8000-000000000002' }, id)).toThrow()
  })
  it('refuses a different source hash or source position', () => {
    const event = parseLiveEvent(fixture)
    const doc = { reference: { path: event.source.path, start: 1, end: 4, focusStart: 3, focusEnd: 4 }, file: { content: 'a\nb\nc\nd', hash: event.source.sha256, language: 'python', lines: 4 } }
    expect(parseSourceDocument(doc, event).reference.focusStart).toBe(3)
    expect(() => parseSourceDocument({ ...doc, file: { ...doc.file, hash: 'b'.repeat(64) } }, event)).toThrow()
    expect(() => parseSourceDocument({ ...doc, reference: { ...doc.reference, focusStart: 2 } }, event)).toThrow()
  })
})
