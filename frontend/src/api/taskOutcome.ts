export type TurnIntent = 'browse_catalog' | 'recommend' | 'explain_recommendation' | 'revise_recommendation' | 'product_detail' | 'compare' | 'quote' | 'order_lookup' | 'tracking' | 'aftersale_request'
export type TaskMode = 'shopping' | 'merchant_ops' | 'aftersales'
export type TaskFact = { tool_call_id: string; tool_name: string; path: string; value: string | number | boolean;
  observed_at: string | null; label?: string | null; display_value?: string | null; subject?: string | null }
export type TaskRecommendation = { product_id: string; reason: string; fact_refs: { tool_call_id: string; path: string }[] }
export type TaskOutcome = { task_mode: TaskMode; outcome: 'verified' | 'needs_input' | 'needs_confirmation' | 'unknown' | 'failed';
  facts: TaskFact[]; constraints: Record<string, unknown>; constraint_origin: 'model_interpretation'; free_text_support: 'unverified';
  recommendation_count_mode?: 'default' | 'specified' | 'unlimited' | null; requested_recommendation_count?: number | null;
  issues: string[]; subtasks: string[]; draft?: string | null; summary?: string | null; clarification_fields?: string[]; intent?: TurnIntent | null; recommended_product_id?: string | null; selected_product_id?: string | null; recommendation_reasons?: string[]; recommendations?: TaskRecommendation[]; recommendation_source_run_id?: string | null; assumptions?: Record<string, string>; next_question?: string | null; preference_fields?: string[]; answer_origin?: string }
export function parseTaskOutcome(v: unknown): TaskOutcome {
  const fail = (): never => { throw new Error('Invalid task outcome') }
  if (!v || typeof v !== 'object' || Array.isArray(v)) return fail()
  const d = v as Record<string, unknown>
  const text = (value: unknown, max: number): string => typeof value === 'string' && value.length <= max ? value : fail()
  const optionalText = (value: unknown, max: number): string | null => value === undefined || value === null ? null : text(value, max)
  if (d.task_mode !== 'shopping' && d.task_mode !== 'merchant_ops' && d.task_mode !== 'aftersales') return fail()
  if (d.outcome !== 'verified' && d.outcome !== 'needs_input' && d.outcome !== 'needs_confirmation' && d.outcome !== 'unknown' && d.outcome !== 'failed') return fail()
  if (d.constraint_origin !== 'model_interpretation' || d.free_text_support !== 'unverified' || !d.constraints || typeof d.constraints !== 'object' || Array.isArray(d.constraints) || JSON.stringify(d.constraints).length > 4000) return fail()
  if (!Array.isArray(d.facts) || d.facts.length > 40 || !Array.isArray(d.issues) || d.issues.length > 20 || !Array.isArray(d.subtasks) || d.subtasks.length > 4) return fail()
  const facts = d.facts.map(value => {
    if (!value || typeof value !== 'object' || Array.isArray(value)) return fail()
    const f = value as Record<string, unknown>
    if (typeof f.value !== 'string' && typeof f.value !== 'boolean' && (typeof f.value !== 'number' || !Number.isSafeInteger(f.value))) return fail()
    if (typeof f.value === 'string' && f.value.length > 1000) return fail()
    const at = optionalText(f.observed_at, 40)
    if (at && !Number.isFinite(Date.parse(at))) return fail()
    return { tool_call_id: text(f.tool_call_id, 128), tool_name: text(f.tool_name, 64), path: text(f.path, 160), value: f.value as string | number | boolean, observed_at: at,
      ...('label' in f ? { label: optionalText(f.label, 100) } : {}),
      ...('display_value' in f ? { display_value: optionalText(f.display_value, 1200) } : {}),
      ...('subject' in f ? { subject: optionalText(f.subject, 200) } : {}) }
  })
  if (d.outcome === 'verified' && !facts.length) return fail()
  const draft = d.draft === undefined || d.draft === null ? null : text(d.draft, 4000)
  const summary = optionalText(d.summary, 1000)
  const clarifications = d.clarification_fields ?? []
  if (!Array.isArray(clarifications) || clarifications.length > 8) return fail()
  if (draft !== null && d.task_mode !== 'merchant_ops') return fail()
  const intents = ['browse_catalog', 'recommend', 'explain_recommendation', 'revise_recommendation', 'product_detail', 'compare', 'quote', 'order_lookup', 'tracking', 'aftersale_request']
  const intent = d.intent == null ? null : typeof d.intent === 'string' && intents.includes(d.intent) ? d.intent as TurnIntent : fail()
  const recommended = optionalText(d.recommended_product_id, 36)
  if (recommended && !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(recommended)) return fail()
  const reasons = d.recommendation_reasons ?? []
  if (!Array.isArray(reasons) || reasons.length > 8) return fail()
  const rawRecommendations = d.recommendations ?? []
  if (!Array.isArray(rawRecommendations) || rawRecommendations.length > 20) return fail()
  const recommendations = rawRecommendations.map(value => {
    if (!value || typeof value !== 'object' || Array.isArray(value)) return fail()
    const item = value as Record<string, unknown>
    const productId = text(item.product_id, 36)
    if (!/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(productId) || !Array.isArray(item.fact_refs) || item.fact_refs.length > 40) return fail()
    return { product_id: productId, reason: text(item.reason, 1200), fact_refs: item.fact_refs.map(value => {
      if (!value || typeof value !== 'object' || Array.isArray(value)) return fail()
      const ref = value as Record<string, unknown>
      return { tool_call_id: text(ref.tool_call_id, 128), path: text(ref.path, 160) }
    }) }
  })
  const sourceRun = optionalText(d.recommendation_source_run_id, 36)
  if (sourceRun && !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(sourceRun)) return fail()
  const assumptions = d.assumptions ?? {}
  if (!assumptions || typeof assumptions !== 'object' || Array.isArray(assumptions) || Object.keys(assumptions).length > 4) return fail()
  const parsedAssumptions = Object.fromEntries(Object.entries(assumptions).map(([k, v]) => [text(k, 50), text(v, 100)]))
  const countMode = d.recommendation_count_mode, requestedCount = d.requested_recommendation_count
  const countFields: Pick<TaskOutcome, 'recommendation_count_mode' | 'requested_recommendation_count'> = {}
  if (countMode === 'specified' && typeof requestedCount === 'number' && Number.isInteger(requestedCount) && requestedCount >= 1 && requestedCount <= 20) {
    countFields.recommendation_count_mode = countMode
    countFields.requested_recommendation_count = requestedCount
  } else if ((countMode === 'default' || countMode === 'unlimited') && requestedCount == null) {
    countFields.recommendation_count_mode = countMode
    if (requestedCount === null) countFields.requested_recommendation_count = null
  }
  return { ...countFields, intent, recommended_product_id: recommended, recommendation_reasons: reasons.map(v => text(v, 1200)), recommendations, recommendation_source_run_id: sourceRun, assumptions: parsedAssumptions,
    next_question: optionalText(d.next_question, 50), preference_fields: Array.isArray(d.preference_fields) && d.preference_fields.every(v => v === 'use_case') ? d.preference_fields : [], answer_origin: optionalText(d.answer_origin, 30) ?? 'legacy', task_mode: d.task_mode, outcome: d.outcome, constraints: d.constraints as Record<string, unknown>, constraint_origin: 'model_interpretation', free_text_support: 'unverified', facts, issues: d.issues.map(v => text(v, 1000)), subtasks: d.subtasks.map(v => text(v, 3100)), draft, summary, clarification_fields: clarifications.map(v => text(v, 160)) }
}
