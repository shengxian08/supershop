import type { Product, Proposal, ProposalContent } from './api'
import type { CatalogPublicationFact } from './catalogPublication'
import type { Presentation } from '../api/presentation'
import type { WorkflowPlan } from '../api/interaction'

export interface CatalogConfirmationFact {
  proposalId: string; digest: string; productId: string; draftRevision: number
  name: string; sku: string; confirmedAt: string; needsPublication: boolean
}
export interface CatalogRunCompletion extends CatalogConfirmationFact { publication: CatalogPublicationFact | null }
export const catalogRunKey = (sessionId: string, runId: string) => `${sessionId}:${runId}`

export const sameCatalogContent = (a: ProposalContent, b: ProposalContent) => a.name === b.name && a.description === b.description
  && a.price_minor === b.price_minor && a.currency === b.currency && (a.category === undefined || b.category === undefined || a.category === b.category)
  && JSON.stringify(a.images) === JSON.stringify(b.images)

/** The authenticated proposal detail/receipt must prove this exact saved update. */
export function readCatalogConfirmation(proposal: Proposal): CatalogConfirmationFact | null {
  const { before, result, input } = proposal
  if (proposal.status !== 'applied' || input.operation !== 'update' || !before || !result || !input.content || !proposal.finished_at
    || !/^[a-f0-9]{64}$/.test(proposal.digest) || !Number.isFinite(Date.parse(proposal.finished_at))
    || input.product_id !== before.product_id || input.product_id !== result.product_id || before.version !== input.expected_version
    || result.version <= before.version || result.draft_revision < before.draft_revision || result.sku !== before.sku || result.published_revision !== before.published_revision
    || !sameCatalogContent(input.content, result)) return null
  return { proposalId: proposal.proposal_id, digest: proposal.digest, productId: result.product_id, draftRevision: result.draft_revision,
    name: result.name, sku: result.sku, confirmedAt: proposal.finished_at, needsPublication: result.has_unpublished_changes }
}

export function sameCatalogProductContent(a: Product, b: Product) {
  return a.sku === b.sku && sameCatalogContent(a, b)
}

/** A current catalog receipt may supersede only the same single-purpose turn. */
export function canProjectCatalogTurn(completion: CatalogRunCompletion, presentation?: Presentation | null, workflow?: WorkflowPlan | null) {
  const tasks = presentation?.blocks.filter(block => block.kind === 'agent_task') ?? []
  if (tasks.some(block => block.data.task_mode !== 'merchant_ops' || block.data.outcome === 'unknown' || block.data.outcome === 'failed' || block.data.outcome === 'needs_input'
    || block.data.outcome !== 'needs_confirmation' && block.data.issues.length > 0)) return false
  if (!workflow) return true
  return workflow.status !== 'failed' && workflow.status !== 'cancelled' && workflow.steps.length > 0
    && workflow.steps.every(step => step.kind === 'catalog_change' && step.status !== 'failed' && step.status !== 'cancelled'
      && step.proposal?.kind === 'catalog' && step.proposal.proposal_id === completion.proposalId
      && (!step.target || step.target.kind === 'product' && step.target.id === completion.productId))
}
