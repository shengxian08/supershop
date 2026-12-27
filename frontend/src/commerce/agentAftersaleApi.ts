import { CommerceError, type CommerceApi } from './api'

export type AgentAftersaleProposal = { proposal_id: string; digest: string; content_version: 1; status: 'pending' | 'confirmed' | 'rejected' | 'expired'; input: { order_id: string; reason: string; policy_ids: string[] }; snapshot: { order_no: string; status: string; currency: string; total_amount_minor: number; observed_at: string }; expires_at: string; requires_explicit_confirmation: boolean; result: { case_id: string } | null }
const invalid = (): never => { throw new CommerceError(0, 'invalid') }
const object = (value: unknown): Record<string, unknown> => value !== null && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : invalid()
const uuid = (value: unknown): string => typeof value === 'string' && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(value) ? value : invalid()
const text = (value: unknown, max: number): string => typeof value === 'string' && value.length <= max ? value : invalid()
const time = (value: unknown): string => { const result = text(value, 40); return Number.isFinite(Date.parse(result)) ? result : invalid() }
export function parseAgentAftersale(value: unknown): AgentAftersaleProposal {
  const p = object(value), input = object(p.input), snapshot = object(p.snapshot)
  if (p.content_version !== 1 || !['pending', 'confirmed', 'rejected', 'expired'].includes(String(p.status)) || typeof p.digest !== 'string' || !/^[0-9a-f]{64}$/.test(p.digest) || typeof p.requires_explicit_confirmation !== 'boolean' || p.requires_explicit_confirmation !== (p.status === 'pending')) return invalid()
  if (!Array.isArray(input.policy_ids) || input.policy_ids.length > 10 || typeof snapshot.total_amount_minor !== 'number' || !Number.isSafeInteger(snapshot.total_amount_minor) || snapshot.total_amount_minor < 0 || snapshot.total_amount_minor > 9_000_000_000_000 || typeof snapshot.currency !== 'string' || !/^[A-Z]{3}$/.test(snapshot.currency)) return invalid()
  const result = p.result === null ? null : { case_id: uuid(object(p.result).case_id) }
  if ((p.status === 'confirmed') !== (result !== null)) return invalid()
  return { proposal_id: uuid(p.proposal_id), digest: p.digest, content_version: 1, status: p.status as AgentAftersaleProposal['status'], input: { order_id: uuid(input.order_id), reason: text(input.reason, 500), policy_ids: input.policy_ids.map(uuid) }, snapshot: { order_no: text(snapshot.order_no, 64), status: text(snapshot.status, 32), currency: snapshot.currency, total_amount_minor: snapshot.total_amount_minor, observed_at: time(snapshot.observed_at) }, expires_at: time(p.expires_at), requires_explicit_confirmation: p.requires_explicit_confirmation, result }
}
export function createAgentAftersaleApi(api: Pick<CommerceApi, 'request'>) {
  const root = '/commerce/agent/aftersale-proposals/'
  const result = (id: string, digest?: string) => (value: unknown) => { const p = parseAgentAftersale(value); return p.proposal_id === id && (!digest || digest === p.digest) ? p : invalid() }
  return {
    get: (id: string, signal?: AbortSignal) => api.request(root + uuid(id), result(id), signal),
    confirm: (id: string, digest: string, signal?: AbortSignal) => api.request(root + uuid(id) + '/confirm', result(id, digest), signal, 'POST', { digest, expected_version: 1 }),
    reject: (id: string, signal?: AbortSignal) => api.request(root + uuid(id) + '/reject', result(id), signal, 'POST', {}),
    policy: (id: string, signal?: AbortSignal) => api.request('/commerce/agent/policies/' + uuid(id), value => {
      const p = object(value)
      if (uuid(p.id) !== id || typeof p.version !== 'number' || !Number.isSafeInteger(p.version) || p.version < 1 || p.published !== true) return invalid()
      return { id, title: text(p.title, 200), source: text(p.source, 500), version: p.version, text: text(p.text, 10000) }
    }, signal),
  }
}
export type AgentAftersaleApi = ReturnType<typeof createAgentAftersaleApi>
