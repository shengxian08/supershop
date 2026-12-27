import { CommerceError, type CommerceApi, type Role } from './api'

export type ProposalKind = 'catalog' | 'image' | 'dispatch' | 'cart' | 'aftersale'
export type RunProposal = { kind: ProposalKind; proposal_id: string; status: 'pending' | 'applied' | 'accepted' | 'rejected' | 'expired' | 'stale' | 'confirmed'; created_at: string; expires_at: string }
export type RunProposalPage = { version: 1; run_id: string; access_role: Role; items: RunProposal[]; has_more: boolean; next_cursor: string | null }
const invalid = (): never => { throw new CommerceError(0, 'invalid') }
const uuid = (v: unknown): v is string => typeof v === 'string' && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(v)
const timestamp = (v: unknown): v is string => typeof v === 'string' && v.length <= 40 && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})$/.test(v) && Number.isFinite(Date.parse(v))
function object(v: unknown, keys: string[]): Record<string, unknown> {
  if (!v || typeof v !== 'object' || Array.isArray(v) || Object.keys(v).length !== keys.length || keys.some(k => !Object.hasOwn(v, k))) return invalid()
  return v as Record<string, unknown>
}
export function parseRunProposals(value: unknown, runId: string, cursor?: string | null): RunProposalPage {
  const p = object(value, ['version', 'run_id', 'access_role', 'items', 'has_more', 'next_cursor'])
  if (p.access_role !== null && p.access_role !== 'catalog_editor' && p.access_role !== 'catalog_manager') return invalid()
  if (!uuid(runId) || p.version !== 1 || p.run_id !== runId || !Array.isArray(p.items) || p.items.length > 20 || typeof p.has_more !== 'boolean') return invalid()
  const items = p.items.map((value): RunProposal => {
    const i = object(value, ['kind', 'proposal_id', 'status', 'created_at', 'expires_at'])
    if (i.kind !== 'catalog' && i.kind !== 'image' && i.kind !== 'dispatch' && i.kind !== 'cart' && i.kind !== 'aftersale' || !uuid(i.proposal_id) || !timestamp(i.created_at) || !timestamp(i.expires_at) || Date.parse(i.expires_at) <= Date.parse(i.created_at)) return invalid()
    if (i.status !== 'pending' && i.status !== 'applied' && i.status !== 'accepted' && i.status !== 'rejected' && i.status !== 'expired' && i.status !== 'stale' && i.status !== 'confirmed') return invalid()
    if (i.status === 'confirmed' && i.kind !== 'aftersale') return invalid()
    if (i.kind === 'aftersale' && (i.status === 'applied' || i.status === 'accepted' || i.status === 'stale')) return invalid()
    if (i.kind === 'image' ? i.status === 'applied' : i.status === 'accepted') return invalid()
    return { kind: i.kind, proposal_id: i.proposal_id, status: i.status, created_at: i.created_at, expires_at: i.expires_at }
  })
  const keys = items.map(i => `${i.kind}:${i.proposal_id}`)
  if (new Set(keys).size !== items.length || cursor && keys.includes(cursor)) return invalid()
  if (p.has_more ? items.length !== 20 || p.next_cursor !== keys.at(-1) : p.next_cursor !== null) return invalid()
  if (items.some(i => i.kind !== 'cart' && i.kind !== 'aftersale' && p.access_role === null || i.kind === 'dispatch' && p.access_role !== 'catalog_manager')) return invalid()
  return { version: 1, run_id: runId, access_role: p.access_role, items, has_more: p.has_more, next_cursor: p.next_cursor as string | null }
}
export function createRunProposalApi(api: Pick<CommerceApi, 'request'>) {
  return { read: (id: string, cursor?: string | null, signal?: AbortSignal) => {
    if (!uuid(id) || cursor && !/^(catalog|image|dispatch|cart|aftersale):[0-9a-f-]{36}$/.test(cursor)) return Promise.reject(new CommerceError(0, 'invalid'))
    return api.request(`/commerce/agent-runs/${id}/proposals${cursor ? `?${new URLSearchParams({ cursor })}` : ''}`, value => parseRunProposals(value, id, cursor), signal)
  } }
}
export type RunProposalApi = ReturnType<typeof createRunProposalApi>
