import { CommerceError } from './api'
import type { CommerceApi, Proposal } from './api'
import { readCatalogConfirmation, sameCatalogContent, sameCatalogProductContent } from './catalogCompletion'

export interface CatalogPublicationFact {
  proposalId: string; productId: string; name: string; version: number; draftRevision: number
  publishedAt: string; priceMinor: number; currency: string; sku: string
  priorPublished: { priceMinor: number; currency: string; revision: number } | null
}

/** Read the existing owned proposal/audit records; never publishes or calls a model. */
export async function readCatalogPublication(proposal: Proposal, api: Pick<CommerceApi, 'audit'>, signal?: AbortSignal): Promise<CatalogPublicationFact | null> {
  const result = proposal.result
  if (proposal.status !== 'applied' || proposal.input.operation !== 'update' || !result) return null
  if (result.product_id !== proposal.input.product_id) throw new CommerceError(0, 'invalid')
  if (!readCatalogConfirmation(proposal)) return null
  let cursor: string | null = null
  const visited = new Set<string>()
  for (let pageIndex = 0; pageIndex < 10; pageIndex++) {
    if (signal?.aborted) throw new DOMException('Aborted', 'AbortError')
    const page = await api.audit(result.product_id, cursor, signal)
    if (signal?.aborted) throw new DOMException('Aborted', 'AbortError')
    for (const event of page.items) {
      if (event.product_id !== result.product_id || event.after.product_id !== result.product_id || event.version !== event.after.version) throw new CommerceError(0, 'invalid')
      if (event.operation === 'publish' && event.version > result.version && event.after.status === 'active'
        && event.after.published_revision === result.draft_revision && event.after.draft_revision === result.draft_revision
        && !event.after.has_unpublished_changes && sameCatalogProductContent(event.after, result)) {
        const priorRevision = result.published_revision, prior = proposal.published_before
        // Audit.before is the current working draft, so its price is never an
        // original storefront price. Only the saved published snapshot is used,
        // with its prior revision unchanged from confirmation to publication.
        const verifiedPrior = prior && priorRevision !== null && proposal.before?.published_revision === priorRevision
          && (proposal.before.has_unpublished_changes || sameCatalogContent(prior, proposal.before))
          && event.before?.product_id === result.product_id && event.before.published_revision === priorRevision
          && event.before.draft_revision === result.draft_revision && sameCatalogProductContent(event.before, result)
          ? { priceMinor: prior.price_minor, currency: prior.currency, revision: priorRevision } : null
        return { proposalId: proposal.proposal_id, productId: result.product_id, name: result.name, version: event.version,
          draftRevision: result.draft_revision, publishedAt: event.occurred_at, priceMinor: result.price_minor, currency: result.currency, sku: result.sku, priorPublished: verifiedPrior }
      }
    }
    if (!page.has_more) return null
    if (!page.next_cursor || visited.has(page.next_cursor)) throw new CommerceError(0, 'invalid')
    visited.add(page.next_cursor); cursor = page.next_cursor
  }
  // Incomplete history is unverified; it is never converted into a success.
  throw new CommerceError(0, 'invalid')
}
