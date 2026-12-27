import { describe, expect, it } from 'vitest'
import { parseRequestRun, parseRun, parseUsage } from './contracts'

const run = { session_id: '10000000-0000-4000-8000-000000000001',
  run_id: '20000000-0000-4000-8000-000000000001', trace_id: '30000000-0000-4000-8000-000000000001',
  client_request_id: '40000000-0000-4000-8000-000000000001', status: 'running',
  started_at: '2026-09-12T00:00:00Z', completed_at: null, model_step_count: 1, tool_call_count: 0,
  failure_category: null, stage: 'model', progress_sequence: 1, cancel_requested: false,
  tool_name: null, usage: null }

describe('run progress contract', () => {
  it('preserves the terminal access-denied state when permission changes after admission', () => {
    expect(parseRequestRun({ ...run, status: 'failed', stage: 'failed', completed_at: '2026-10-14T00:00:00Z', failure_category: 'TASK_ACCESS_DENIED' }).failure_category).toBe('TASK_ACCESS_DENIED')
  })
  it('rejects false and inconsistent token counts, preserving unknown cache usage', () => {
    expect(parseUsage({ input_tokens: 4, output_tokens: 2, cached_input_tokens: null,
      model_calls: 1, reported_calls: 1, complete: true })).toMatchObject({ cached_input_tokens: null })
    expect(() => parseUsage({ input_tokens: false, output_tokens: 2, cached_input_tokens: 0,
      model_calls: 1, reported_calls: 1, complete: true })).toThrow()
    expect(() => parseUsage({ input_tokens: 4, output_tokens: 2, cached_input_tokens: 5,
      model_calls: 1, reported_calls: 1, complete: true })).toThrow()
    expect(() => parseUsage({ input_tokens: null, output_tokens: null, cached_input_tokens: null,
      model_calls: 1, reported_calls: 0, complete: true })).toThrow()
  })

  it('rejects untrusted progress stages and tool names', () => {
    expect(parseRequestRun(run).stage).toBe('model')
    expect(() => parseRun({ ...run, stage: 'raw-provider-error-secret' })).toThrow()
    expect(() => parseRun({ ...run, tool_name: 'raw-provider-error-secret' })).toThrow()
    const legacy: Record<string, unknown> = { ...run }
    delete legacy.stage
    expect(() => parseRequestRun(legacy)).toThrow()
  })
  it('accepts the owned-order lookup tool while continuing to reject arbitrary names', () => {
    expect(parseRequestRun({ ...run, stage: 'tool', tool_name: 'list_customer_orders' }).tool_name).toBe('list_customer_orders')
    expect(() => parseRequestRun({ ...run, stage: 'tool', tool_name: 'list_all_customer_orders' })).toThrow()
  })
})
