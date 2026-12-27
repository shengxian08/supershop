import { describe, expect, it, vi } from 'vitest'
import { createCommerceApi } from './api'
import { createPurchasingApi, parseCart, parseInventory, parseOrder } from './purchasingApi'
import { cartFixture, orderFixture } from './purchasingFixtures'

const id = '10000000-0000-4000-8000-000000000001'

describe('purchase contracts', () => {
  it('round trips a priority-phase order cursor while retaining old UUID cursors', async () => {
    const cursor = `0:${id}`
    const fetcher = vi.fn().mockImplementation(async () => new Response(JSON.stringify({ items: [orderFixture], has_more: true, next_cursor: cursor }), { headers: { 'Content-Type': 'application/json' } }))
    const api = createPurchasingApi(createCommerceApi({ fetcher }))
    expect((await api.orders()).next_cursor).toBe(cursor)
    await api.orders(cursor)
    expect(fetcher.mock.calls[1][0]).toBe(`/commerce/orders?cursor=${encodeURIComponent(cursor)}`)
    await api.orders(id)
    expect(fetcher.mock.calls[2][0]).toBe(`/commerce/orders?cursor=${id}`)
    expect(() => api.orders(`3:${id}`)).toThrow()
  })
  it('posts one cancellation request UUID and parses optional cancellation facts without changing historical payment status', async () => {
    const body = { client_request_id: id }
    const aftersale = { case_id: id, status: 'refund_processing', version: 1, created_at: '2026-10-23T00:00:00Z', cancelled_before_dispatch: true }
    const fetcher = vi.fn().mockResolvedValue(new Response(JSON.stringify({ ...orderFixture, status: 'refund_pending', cancellation_requested: true, aftersale }), { headers: { 'Content-Type': 'application/json' } }))
    const api = createPurchasingApi(createCommerceApi({ fetcher }))
    expect(await api.cancelBeforeDispatch(id, body)).toMatchObject({ status: 'refund_pending', cancellation_requested: true, aftersale })
    expect(fetcher.mock.calls[0][0]).toBe(`/commerce/orders/${id}/cancel-before-dispatch`)
    expect(fetcher.mock.calls[0][1]).toMatchObject({ method: 'POST', body: JSON.stringify(body) })
    expect(parseOrder(orderFixture).cancellation_requested).toBeUndefined()
    expect(() => parseOrder({ ...orderFixture, cancellation_requested: 'yes' })).toThrow()
    expect(() => parseOrder({ ...orderFixture, aftersale: { ...aftersale, cancelled_before_dispatch: 'yes' } })).toThrow()
  })
  it('reads the side-effect-free visibility projection for hide recovery and binds its owned order ID', async () => {
    const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } })
    const fetcher = vi.fn().mockResolvedValueOnce(json({ ...orderFixture, hidden_from_customer: true }))
    const api = createPurchasingApi(createCommerceApi({ fetcher }))
    expect((await api.visibility(id)).hidden_from_customer).toBe(true)
    expect(fetcher.mock.calls[0][0]).toBe(`/commerce/orders/${id}/visibility`)
    fetcher.mockResolvedValueOnce(json({ ...orderFixture, order_id: '10000000-0000-4000-8000-000000000002', hidden_from_customer: true }))
    await expect(api.visibility(id)).rejects.toThrow()
  })
  it('reads confirmed payment consumption in the inventory ledger', async () => {
    const event = { event_id: id, product_id: id, operation: 'consume', order_no: 'TEST-001', delta_on_hand: -2, delta_reserved: -2, on_hand: 8, reserved: 0, version: 3, reason: null, occurred_at: new Date().toISOString() }
    const fetcher = vi.fn().mockResolvedValue(new Response(JSON.stringify({ items: [event] }), { headers: { 'Content-Type': 'application/json' } }))
    expect(await createPurchasingApi(createCommerceApi({ fetcher })).inventoryEvents(id)).toEqual([event])
  })
  it('rejects inconsistent stock and corrupted server totals', () => {
    expect(parseInventory({ product_id: id, on_hand: 10, reserved: 2, available: 8, version: 1 }).available).toBe(8)
    expect(() => parseInventory({ product_id: id, on_hand: 10, reserved: 2, available: 10, version: 1 })).toThrow()
    expect(parseCart(cartFixture).total_amount_minor).toBe(19800)
    expect(() => parseCart({ ...cartFixture, total_amount_minor: 1 })).toThrow()
    expect(() => parseOrder({ ...orderFixture, total_amount_minor: 1 })).toThrow()
    expect(() => parseCart({ ...cartFixture, items: [...cartFixture.items, ...cartFixture.items] })).toThrow()
    expect(parseCart({ ...cartFixture, items: [], currency: null, total_amount_minor: 0 }).total_amount_minor).toBe(0)
    expect(parseCart({ ...cartFixture, total_amount_minor: null }).total_amount_minor).toBeNull()
  })
  it('reads the persisted aftersale reference and rejects malformed references without turning them into eligibility', () => {
    const aftersale = { case_id: '61000000-0000-4000-8000-000000000001', status: 'requested', version: 1, created_at: '2026-10-21T00:00:00Z' }
    expect(parseOrder({ ...orderFixture, aftersale }).aftersale).toEqual(aftersale)
    expect(parseOrder(orderFixture).aftersale).toBeNull()
    for (const value of [{ ...aftersale, case_id: 'bad' }, { ...aftersale, status: 'unknown' }, { ...aftersale, version: 0 }, { ...aftersale, created_at: 'bad' }]) {
      expect(() => parseOrder({ ...orderFixture, aftersale: value })).toThrow()
    }
  })
  it('shares trusted request CSRF, identity cancellation and safe error mapping', async () => {
    const lifetime = new AbortController()
    const fetcher = vi.fn().mockResolvedValue(new Response(JSON.stringify({ error: { code: 'STOCK_INSUFFICIENT', detail: 'private' } }), { status: 409, headers: { 'Content-Type': 'application/json' } }))
    const api = createPurchasingApi(createCommerceApi({ fetcher, csrf: 'trusted', signal: lifetime.signal }))
    await expect(api.changeCart({ client_request_id: id, product_id: id, quantity: 2, expected_version: 1 })).rejects.toThrow('可售库存不足')
    expect(fetcher.mock.calls[0][1].headers['X-CSRF-Token']).toBe('trusted')
    lifetime.abort()
    expect(fetcher.mock.calls[0][1].signal.aborted).toBe(true)
  })
})
