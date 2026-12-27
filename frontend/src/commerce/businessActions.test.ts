import { expect, it } from 'vitest'
import { businessDestination } from './businessActions'
const id = '61000000-0000-4000-8000-000000000001'
it('resolves the same case for explicit and page actions without navigating', () => {
  for (const kind of ['aftersale', 'navigate'] as const) expect(businessDestination({ kind, target: 'aftersales', entity_id: id }, null)).toEqual({ kind: 'aftersale', id, merchant: false })
})
it('opens product IDs read-only and retains order IDs for the corresponding page', () => {
  expect(businessDestination({ kind: 'navigate', target: 'shop', entity_id: id }, null)).toEqual({ kind: 'product', id })
  expect(businessDestination({ kind: 'navigate', target: 'purchases', entity_id: id }, null)).toEqual({ kind: 'page', page: 'purchases', id })
})
it('rejects malformed identities, unknown pages, resume and unauthorized merchant routes', () => {
  for (const target of ['merchant-aftersales', 'refund-reviews', 'fulfillment', 'payment-reviews']) {
    expect(businessDestination({ kind: 'navigate', target, entity_id: id }, null)).toBeNull()
    expect(businessDestination({ kind: 'navigate', target, entity_id: id }, 'catalog_editor')).toBeNull()
    expect(businessDestination({ kind: 'navigate', target, entity_id: id }, 'catalog_manager')).not.toBeNull()
  }
  expect(businessDestination({ kind: 'aftersale', target: 'merchant-aftersales', entity_id: id }, null)).toBeNull()
  expect(businessDestination({ kind: 'navigate', target: 'constructor', entity_id: id }, null)).toBeNull()
  expect(businessDestination({ kind: 'navigate', target: 'purchases', entity_id: 'ORDER-NO' }, null)).toBeNull()
  expect(businessDestination({ kind: 'resume', target: 'workflow', entity_id: id }, null)).toBeNull()
})
it('keeps proposal permissions without adding a confirmation route', () => {
  expect(businessDestination({ kind: 'proposal', target: 'cart', entity_id: id }, null)?.kind).toBe('proposal')
  expect(businessDestination({ kind: 'proposal', target: 'aftersale', entity_id: id }, null)?.kind).toBe('proposal')
  expect(businessDestination({ kind: 'proposal', target: 'catalog', entity_id: id }, null)).toBeNull()
  expect(businessDestination({ kind: 'proposal', target: 'dispatch', entity_id: id }, 'catalog_editor')).toBeNull()
  expect(businessDestination({ kind: 'proposal', target: 'confirm', entity_id: id }, 'catalog_manager')).toBeNull()
})
