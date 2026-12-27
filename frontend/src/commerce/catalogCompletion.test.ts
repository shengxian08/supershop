import { expect, it } from 'vitest'
import { canProjectCatalogTurn, readCatalogConfirmation } from './catalogCompletion'
import { catalogApplied, catalogProductId, catalogProposalId } from './catalogProposalFixtures'
import type { WorkflowPlan } from '../api/interaction'

const fact = { ...readCatalogConfirmation(catalogApplied)!, publication: null }
const workflow: WorkflowPlan = { version: 1, id: 'workflow', title: '确认原商品提案', status: 'needs_confirmation', task_mode: 'merchant_ops', choices: [],
  summary: '是否需要确认：是', clarification: '请确认原提案', steps: [{ id: 'step', kind: 'catalog_change', title: '保存草稿', status: 'needs_confirmation', missing_fields: [], target: { kind: 'product', id: catalogProductId }, proposal: { kind: 'catalog', proposal_id: catalogProposalId } }] }

it('does not mistake an update receipt that changed the published revision for a saved draft confirmation', () => {
  expect(readCatalogConfirmation({ ...catalogApplied, result: { ...catalogApplied.result!, published_revision: 5 } })).toBeNull()
})

it('can supersede the stale workflow only when every step belongs to the confirmed proposal and product', () => {
  expect(canProjectCatalogTurn(fact, undefined, workflow)).toBe(true)
  expect(workflow.status).toBe('needs_confirmation')
})

it.each(['other-proposal', 'other-product', 'mixed-step', 'failed-step', 'failed-task', 'unknown-task'] as const)('preserves the %s evidence instead of completing the whole turn', mode => {
  const changed = mode === 'other-proposal' ? { ...workflow, steps: [{ ...workflow.steps[0], proposal: { kind: 'catalog' as const, proposal_id: catalogProductId } }] }
    : mode === 'other-product' ? { ...workflow, steps: [{ ...workflow.steps[0], target: { kind: 'product' as const, id: catalogProposalId } }] }
      : mode === 'mixed-step' ? { ...workflow, steps: [...workflow.steps, { ...workflow.steps[0], id: 'dispatch', kind: 'dispatch' as const }] }
        : mode === 'failed-step' ? { ...workflow, steps: [{ ...workflow.steps[0], status: 'failed' as const }] } : workflow
  const presentation = mode === 'failed-task' || mode === 'unknown-task' ? { version: 1 as const, truncated: false, blocks: [{ kind: 'agent_task' as const, data: { task_mode: 'merchant_ops' as const, outcome: mode === 'failed-task' ? 'failed' as const : 'unknown' as const,
    facts: [], constraints: {}, constraint_origin: 'model_interpretation' as const, free_text_support: 'unverified' as const, issues: [], subtasks: [] } }] } : undefined
  expect(canProjectCatalogTurn(fact, presentation, changed)).toBe(false)
})
