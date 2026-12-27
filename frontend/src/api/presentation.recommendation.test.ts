import { describe, expect, it } from 'vitest'
import { parsePresentation } from './presentation'
import { parseTaskOutcome } from './taskOutcome'

const productId = 'd3000000-0000-4000-8000-000000000001'
const snapshot = (fields: Record<string, unknown>) => ({ version: 1, truncated: false, blocks: [
  { kind: 'product_search', data: { items: [], has_more: false, next_offset: null, ...fields } },
] })

describe('recommendation presentation boundary', () => {
  it('defaults old snapshots to search and retains the explicit recommendation mode', () => {
    expect(parsePresentation(snapshot({}))?.blocks[0].data).toMatchObject({ display_mode: 'search' })
    expect(parsePresentation(snapshot({ display_mode: 'recommendation' }))?.blocks[0].data).toMatchObject({ display_mode: 'recommendation' })
  })
  it.each(['unknown', '', null, 1, true, {}])('rejects invalid explicit display mode %s', display_mode => {
    expect(parsePresentation(snapshot({ display_mode }))).toBeNull()
  })
  it.each(['explain_recommendation', 'revise_recommendation'])('preserves %s metadata and the recommendation source run', intent => {
    const recommendations = [{ product_id: productId, reason: '更适合通勤', fact_refs: [{ tool_call_id: 'search-1', path: 'items[0].specifications.use_cases' }] }]
    expect(parseTaskOutcome({ task_mode: 'shopping', outcome: 'unknown', constraints: {},
      constraint_origin: 'model_interpretation', free_text_support: 'unverified', facts: [], issues: [], subtasks: [],
      intent, recommendations, recommendation_source_run_id: productId,
    })).toMatchObject({ intent, recommendations, recommendation_source_run_id: productId })
  })
})
