import { expect, it, vi } from 'vitest'
import { readCatalogPublication } from './catalogPublication'
import type { Audit, Product, Proposal } from './api'

const id = '10000000-0000-4000-8000-000000000001', pid = '20000000-0000-4000-8000-000000000001'
const product: Product = { product_id:id, name:'青岚降噪耳机', sku:'QL-ANC-01', description:'原始商品', price_minor:32900, currency:'CNY', category:'digital', images:[], status:'active', version:8, draft_revision:5, published_revision:4, has_unpublished_changes:true, created_at:'2026-10-22T01:00:00Z', updated_at:'2026-10-22T02:00:00Z', archived_at:null }
const proposal: Proposal = { proposal_id:pid, client_request_id:pid, digest:'a'.repeat(64), input:{operation:'update',product_id:id,expected_version:7,sku:null,content:{name:product.name,description:product.description,price_minor:32900,currency:'CNY',category:'digital',images:[]}}, before:{...product,version:7,draft_revision:4,has_unpublished_changes:false}, published_before:null, result:product, status:'applied', created_at:product.created_at, expires_at:'2026-10-22T01:15:00Z', finished_at:product.updated_at }
const published = { ...product, version:9,published_revision:5,has_unpublished_changes:false }
const event: Audit = { event_id:pid,product_id:id,operation:'publish',actor_subject:'merchant',client_request_id:pid,trace_id:pid,version:9,before:product,after:published,occurred_at:'2026-10-22T03:00:00Z' }

it('binds publication to the applied proposal product, exact draft revision and later audited publish', async () => {
  const api={audit:vi.fn().mockResolvedValue({items:[event],has_more:false,next_cursor:null})}
  expect(await readCatalogPublication(proposal,api)).toEqual({proposalId:pid,productId:id,name:product.name,version:9,draftRevision:5,publishedAt:event.occurred_at,priceMinor:32900,currency:'CNY',sku:product.sku,priorPublished:null})
  expect(api.audit).toHaveBeenCalledExactlyOnceWith(id,null,undefined)
})

it.each(['pending','rejected','expired','stale'] as const)('does not infer publication for an unexecuted %s proposal', async status => {
  const api={audit:vi.fn()}
  expect(await readCatalogPublication({...proposal,status,result:null},api)).toBeNull()
  expect(api.audit).not.toHaveBeenCalled()
})

it.each([
  { ...event,after:{...published,published_revision:6,draft_revision:6} },
  { ...event,version:8,after:{...published,version:8} },
  { ...event,operation:'update' as const },
  { ...event,after:{...published,price_minor:49900} },
])('does not claim success for another revision, old result or another operation', async wrong => {
  const api={audit:vi.fn().mockResolvedValue({items:[wrong],has_more:false,next_cursor:null})}
  expect(await readCatalogPublication(proposal,api)).toBeNull()
})

it('rejects an audit belonging to a different product', async () => {
  const api={audit:vi.fn().mockResolvedValue({items:[{...event,product_id:pid,after:{...published,product_id:pid}}],has_more:false,next_cursor:null})}
  await expect(readCatalogPublication(proposal,api)).rejects.toThrow()
})

it('restores historical publication after a later draft or publication on the same product', async () => {
  const later={...event,event_id:'30000000-0000-4000-8000-000000000001',version:12,after:{...published,version:12,draft_revision:7,published_revision:7}}
  const api={audit:vi.fn().mockResolvedValueOnce({items:[later],has_more:true,next_cursor:'older'}).mockResolvedValueOnce({items:[event],has_more:false,next_cursor:null})}
  expect(await readCatalogPublication(proposal,api)).toMatchObject({proposalId:pid,version:9})
  expect(api.audit).toHaveBeenNthCalledWith(2,id,'older',undefined)
})

it('keeps missing or failed audit reads unverified, without any mutation', async () => {
  const api={audit:vi.fn().mockRejectedValue(new Error('network'))}
  await expect(readCatalogPublication(proposal,api)).rejects.toThrow('network')
})

it('uses the prior published snapshot even when the working draft already had a different price', async () => {
  const prior = { name: product.name, description: product.description, price_minor: 49900, currency: 'CNY', category: product.category, images: [] }
  const working = { ...proposal, before: { ...proposal.before!, price_minor: 39900, draft_revision: 4, published_revision: 3, has_unpublished_changes: true },
    published_before: prior, result: { ...product, published_revision: 3 } }
  const publish = { ...event, before: working.result }
  const api = { audit: vi.fn().mockResolvedValue({ items: [publish], has_more: false, next_cursor: null }) }
  expect(await readCatalogPublication(working, api)).toMatchObject({ sku: product.sku, priorPublished: { priceMinor: 49900, currency: 'CNY', revision: 3 } })
})

it('does not attach a prior price when an intervening published revision superseded the proposal snapshot', async () => {
  const prior = { name: product.name, description: product.description, price_minor: 49900, currency: 'CNY', category: product.category, images: [] }
  const changedPrior = { ...event, before: { ...product, published_revision: 2 } }
  const api = { audit: vi.fn().mockResolvedValue({ items: [changedPrior], has_more: false, next_cursor: null }) }
  expect(await readCatalogPublication({ ...proposal, published_before: prior }, api)).toMatchObject({ priorPublished: null })
})

it('does not use a published snapshot that contradicts a proposal with an unchanged published draft', async () => {
  const prior = { name: product.name, description: product.description, price_minor: 49900, currency: 'CNY', category: product.category, images: [] }
  const api = { audit: vi.fn().mockResolvedValue({ items: [event], has_more: false, next_cursor: null }) }
  expect(await readCatalogPublication({ ...proposal, published_before: prior }, api)).toMatchObject({ priorPublished: null })
})
