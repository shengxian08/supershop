import { expect, it, vi } from 'vitest'
import { createCommerceApi } from './api'
import { createDispatchProposalApi, parseDispatchBatch, parseDispatchProposal, parseDispatchProposalList } from './dispatchProposalApi'
import { appliedDispatchFixture as applied, dispatchProposalFixture as pending } from './dispatchProposalFixtures'

it('binds batch receipts to the ordered exact ids/digests and verifies every count', async () => {
  const items = [{ proposal_id: pending.proposal_id, digest: pending.digest }]
  const result = { items: [{ proposal_id: pending.proposal_id, status: 'applied', proposal: applied, error_code: null }], applied_count: 1, failed_count: 0, unknown_count: 0 }
  expect(parseDispatchBatch(result, items)).toEqual(result)
  for (const value of [{ ...result, unknown_count: 1 }, { ...result, applied_count: 0 }, { ...result, items: [] }, { ...result, items: [{ ...result.items[0], proposal_id: pending.order.order_id }] }, { ...result, items: [{ ...result.items[0], proposal: { ...applied, digest: 'a'.repeat(64) } }] }, { ...result, items: [{ ...result.items[0], proposal: pending }] }]) expect(() => parseDispatchBatch(value, items)).toThrow()
  const request = vi.fn().mockResolvedValue(result), api = createDispatchProposalApi({ request })
  await api.confirmBatch(items)
  expect(request).toHaveBeenCalledWith('/commerce/dispatch-proposals/confirm-batch', expect.any(Function), undefined, 'POST', { items }, undefined, 30000)
  await expect(api.confirmBatch(Array(9).fill(items[0]))).rejects.toThrow()
})

it('parses the original paid snapshot and immutable dispatch result', () => {
  expect(parseDispatchProposal(pending)).toEqual(pending)
  expect(parseDispatchProposal(applied)).toEqual(applied)
  expect(parseDispatchProposalList({ items: [pending] })).toEqual([pending])
})
it('accepts actual serialized empty or validated product images while preserving legacy lines and rejecting unknown/malformed fields', () => {
  const images = [{ asset_id: '10000000-0000-4000-8000-000000000099', alt: '订单商品图' }]
  for (const base of [pending, applied]) {
    for (const photos of [[], images]) {
      const dto = { ...base, order: { ...base.order, items: base.order.items.map(line => ({ ...line, images: photos })) } }
      expect(parseDispatchProposal(dto).order.items[0].images).toEqual(photos)
    }
    expect(parseDispatchProposal(base)).toEqual(base)
    for (const extra of [{ images: null }, { images: [{ asset_id: 'bad', alt: '图' }] }, { images: [{ ...images[0], url: 'https://invalid.example/image.png' }] }, { images: Array(9).fill(images[0]) }, { images: [], shipping: {} }]) {
      const dto = { ...base, order: { ...base.order, items: base.order.items.map(line => ({ ...line, ...extra })) } }
      expect(() => parseDispatchProposal(dto)).toThrow()
    }
  }
})
it.each([
  { ...pending, shipping: {} }, { ...pending, order: { ...pending.order, shipping: {} } },
  { ...pending, input: { ...pending.input, order_id: applied.client_request_id } },
  { ...pending, order: { ...pending.order, total_amount_minor: 0 } },
  { ...pending, order: { ...pending.order, items: [] } },
  { ...pending, digest: 'not-a-digest' }, { ...pending, status: 'shipped' },
  { ...pending, result: applied.result }, { ...applied, result: null }, { ...applied, finished_at: null },
  { ...applied, result: { ...applied.result, order_id: pending.proposal_id } },
  { ...applied, result: { ...applied.result, shipment: { ...applied.result.shipment, tracking_number: 'OTHER' } } },
  { ...pending, expires_at: pending.created_at },
  { ...pending, expires_at: new Date(Date.parse(pending.expires_at) + 1).toISOString() },
  { ...pending, order: { ...pending.order, items: [pending.order.items[0], pending.order.items[0]] } },
])('rejects inconsistent, private or untrusted snapshots %#', value => expect(() => parseDispatchProposal(value)).toThrow())
it('bounds list count, duplicate IDs and serialized snapshot bytes', () => {
  expect(() => parseDispatchProposalList({ items: Array(21).fill(pending) })).toThrow()
  expect(() => parseDispatchProposalList({ items: [pending, pending] })).toThrow()
  expect(() => parseDispatchProposal({ ...pending, padding: 'a'.repeat(65536) })).toThrow()
})
it('uses real CSRF transport and binds confirm to the requested proposal and digest', async () => {
  const fetcher = vi.fn().mockImplementation(async () => new Response(JSON.stringify(applied), { status: 200, headers: { 'Content-Type': 'application/json' } }))
  const api = createDispatchProposalApi(createCommerceApi({ fetcher, csrf: 'c'.repeat(43) }))
  await api.confirm(pending.proposal_id, pending.digest)
  const [path, options] = fetcher.mock.calls[0] as unknown as [string, RequestInit]
  expect(path).toBe(`/commerce/dispatch-proposals/${pending.proposal_id}/confirm`)
  expect(new Headers(options.headers).get('x-csrf-token')).toBe('c'.repeat(43)); expect(options.body).toBe(JSON.stringify({ digest: pending.digest }))
  await expect(api.confirm(pending.proposal_id, 'a'.repeat(64))).rejects.toThrow()
  await expect(api.get(pending.client_request_id)).rejects.toThrow()
})
