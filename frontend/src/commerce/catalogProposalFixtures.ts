// Synthetic catalog-flow fixtures. Never imported by application components.
import type { Audit, Product, Proposal } from './api'
export const catalogProductId = '11000000-0000-4000-8000-000000000001'
export const catalogProposalId = '12000000-0000-4000-8000-000000000001'
export const catalogSessionId = '13000000-0000-4000-8000-000000000001'
export const catalogRunId = '14000000-0000-4000-8000-000000000001'
export const catalogTraceId = '15000000-0000-4000-8000-000000000001'
export const catalogDate = '2026-10-22T00:00:00Z'
export const catalogPhoto = { asset_id:'16000000-0000-4000-8000-000000000001',alt:'合成耳机商品图片' }
export const catalogBefore: Product = { product_id:catalogProductId,sku:'CATALOG-FLOW-01',name:'合成提案耳机',description:'提案流程验证商品',price_minor:12900,currency:'CNY',category:'digital',images:[catalogPhoto],status:'active',version:7,draft_revision:4,published_revision:4,has_unpublished_changes:false,created_at:catalogDate,updated_at:catalogDate,archived_at:null }
export const catalogDraft: Product = { ...catalogBefore,price_minor:32900,version:8,draft_revision:5,has_unpublished_changes:true }
export const catalogPublished: Product = { ...catalogDraft,version:9,published_revision:5,has_unpublished_changes:false }
export const catalogPending: Proposal = { proposal_id:catalogProposalId,client_request_id:catalogProposalId,digest:'a'.repeat(64),input:{operation:'update',product_id:catalogProductId,expected_version:7,sku:null,content:{name:catalogDraft.name,description:catalogDraft.description,price_minor:32900,currency:'CNY',category:'digital',images:[catalogPhoto]}},before:catalogBefore,published_before:{name:catalogBefore.name,description:catalogBefore.description,price_minor:12900,currency:'CNY',category:'digital',images:[catalogPhoto]},result:null,status:'pending',created_at:catalogDate,expires_at:'2099-10-22T00:15:00Z',finished_at:null }
export const catalogApplied: Proposal = { ...catalogPending,status:'applied',result:catalogDraft,finished_at:catalogDate }
export const catalogPublishEvent: Audit = { event_id:'17000000-0000-4000-8000-000000000001',product_id:catalogProductId,operation:'publish',actor_subject:'synthetic-merchant',client_request_id:catalogProposalId,trace_id:catalogTraceId,version:9,before:catalogDraft,after:catalogPublished,occurred_at:catalogDate }
