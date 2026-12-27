import { isUuid } from '../api/contracts'
import { contextPages, proposalKinds } from '../api/interaction'
import type { ContextPage, WorkflowAction } from '../api/interaction'
import type { Role } from './api'

export type BusinessDestination =
  | { kind: 'aftersale'; id: string; merchant: boolean }
  | { kind: 'product'; id: string }
  | { kind: 'proposal'; id: string; proposalKind: typeof proposalKinds[number] }
  | { kind: 'page'; page: ContextPage; id?: string }

/** UI routing only. Every destination continues to enforce server ownership and permissions. */
export function businessDestination(action: WorkflowAction, role: Role): BusinessDestination | null {
  const id = action.entity_id ?? undefined
  if (id !== undefined && !isUuid(id)) return null
  if (action.kind === 'aftersale') {
    if (!id || !['aftersales', 'merchant-aftersales'].includes(action.target) || action.target === 'merchant-aftersales' && role !== 'catalog_manager') return null
    return { kind: 'aftersale', id, merchant: action.target === 'merchant-aftersales' }
  }
  if (action.kind === 'proposal') {
    if (!id || !proposalKinds.includes(action.target as typeof proposalKinds[number])) return null
    const kind = action.target as typeof proposalKinds[number]
    if (kind === 'dispatch' ? role !== 'catalog_manager' : !['cart', 'aftersale'].includes(kind) && !role) return null
    return { kind: 'proposal', id, proposalKind: kind }
  }
  if (action.kind !== 'navigate' || !contextPages.includes(action.target as ContextPage)) return null
  const page = action.target as ContextPage
  if (['merchant', 'marketing'].includes(page) && !role || ['fulfillment', 'merchant-aftersales', 'refund-reviews', 'payment-reviews', 'reconciliations', 'reconciliation-reviews'].includes(page) && role !== 'catalog_manager') return null
  if (page === 'shop' && id) return { kind: 'product', id }
  if (['aftersales', 'merchant-aftersales'].includes(page) && id) return { kind: 'aftersale', id, merchant: page === 'merchant-aftersales' }
  return { kind: 'page', page, ...(id ? { id } : {}) }
}
