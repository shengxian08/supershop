import { describe, expect, it } from 'vitest'
import { parsePresentation } from './presentation'
import { parseChat, parseTurns } from './contracts'
import { customerOrdersData, taskSnapshot } from '../test/customerTaskFixtures'

const product = { product_id: 'd3000000-0000-4000-8000-000000000001', sku: 'HEADPHONE', name: '无线耳机', price_minor: 29900, currency: 'CNY' }
describe('presentation boundary', () => {
  it('retains optional typed order product identities while stripping addresses and unrelated fields', () => {
    const item_products = [{ product_id: product.product_id, name: '订单里的耳机', shipping: { phone: 'PRIVATE' } }]
    const parsed = parsePresentation(taskSnapshot('customer_orders', { ...customerOrdersData,
      items: [{ ...customerOrdersData.items[0], item_products }] }))
    expect(parsed?.blocks[0]).toHaveProperty('data.items.0.item_products', [{ product_id: product.product_id, name: '订单里的耳机' }])
    expect(JSON.stringify(parsed)).not.toContain('PRIVATE')
    expect(parsePresentation(taskSnapshot('customer_orders', customerOrdersData))).not.toBeNull()
    const nullable = parsePresentation(taskSnapshot('customer_orders', { ...customerOrdersData,
      items: [{ ...customerOrdersData.items[0], item_products: null }] }))
    expect(nullable?.blocks[0]).toHaveProperty('data.items.0.item_products', null)
  })
  it('accepts a 200-code-point order product name containing a supplementary character', () => {
    const name = '商'.repeat(199) + '🎧'
    const parsed = parsePresentation(taskSnapshot('customer_orders', { ...customerOrdersData,
      items: [{ ...customerOrdersData.items[0], item_products: [{ product_id: product.product_id, name }] }] }))
    expect(parsed).not.toBeNull()
    expect(parsed?.blocks[0]).toHaveProperty('data.items.0.item_products.0.name', name)
  })
  it.each([
    [{ product_id: 'guessed', name: '耳机' }],
    [{ product_id: product.product_id, name: '' }],
    [{ product_id: product.product_id, name: 'x'.repeat(201) }],
    [{ product_id: product.product_id, name: 1 }],
    Array.from({ length: 7 }, () => ({ product_id: product.product_id, name: '耳机' })),
  ].map(item_products => ({ item_products })))('rejects invalid optional order products %j instead of resolving by a name', ({ item_products }) => {
    expect(parsePresentation(taskSnapshot('customer_orders', { ...customerOrdersData,
      items: [{ ...customerOrdersData.items[0], item_products }] }))).toBeNull()
  })
  it('accepts typed tool snapshots and strips unrelated fields', () => {
    const value = { version: 1, truncated: false, blocks: [{ kind: 'product_search', data: { items: [{ ...product, secret: 'private' }], has_more: false, next_offset: null } }] }
    expect(parsePresentation(value)).toEqual({ ...value, blocks: [{ kind: 'product_search', data: { items: [product], has_more: false, next_offset: null, display_mode: 'search' } }] })
  })
  it('accepts a portfolio purchase target and strips unrelated fields', () => {
    const data = { order_id: 'e4000000-0000-4000-8000-000000000099', order_no: 'EC-DEMO',
      status: 'pending_payment', product_id: product.product_id, quantity: 1,
      total_amount_minor: 29900, currency: 'CNY' }
    expect(parsePresentation({ version: 1, truncated: false, blocks: [
      { kind: 'portfolio_purchase', data: { ...data, secret: 'private' } },
    ] })).toEqual({ version: 1, truncated: false, blocks: [{ kind: 'portfolio_purchase', data }] })
  })
  it.each([undefined, null, { version: 2, blocks: [], truncated: false }, { version: 1, blocks: [{ kind: 'unknown', data: {} }], truncated: false }, { version: 1, blocks: [{ kind: 'product_detail', data: { ...product, description: 'x', price_minor: 1.5 } }], truncated: false }])('falls back for invalid or unsupported data', value => {
    expect(parsePresentation(value)).toBeNull()
  })
  it('rejects a snapshot beyond the UTF-8 byte budget', () => {
    expect(parsePresentation({ version: 1, truncated: false, blocks: [{ kind: 'product_detail', data: { ...product, description: '中'.repeat(11000) } }] })).toBeNull()
  })
  it('preserves missing historical money and no shipment', () => {
    const value = { version: 1, truncated: false, blocks: [
      { kind: 'order_detail', data: { order_no: 'A1', status: 'paid', created_at: '2026-09-01T00:00:00Z', currency: null, total_amount_minor: null, items: [], items_has_more: false } },
      { kind: 'order_status', data: { order_no: 'A1', status: 'paid', shipment: null } },
    ] }
    expect(parsePresentation(value)).toEqual(value)
  })
  it('keeps text usable when an API returns unsupported presentation', () => {
    const value = parseChat({ status: 'success', session_id: product.product_id, run_id: product.product_id, trace_id: product.product_id,
      answer: '完整的回答', model_steps: 1, tool_calls: 0, replayed: false, presentation: { version: 9 } })
    expect(value.answer).toBe('完整的回答')
    expect(value.presentation).toBeNull()
  })
  it('counts snapshots in the 128 KiB history budget', () => {
    const snapshot = { version: 1, truncated: false, blocks: [{ kind: 'product_detail', data: { ...product, description: 'a'.repeat(30000) } }] }
    const turn = { run_id: product.product_id, completed_at: '2026-09-01T00:00:00Z', messages: [{ role: 'user', content: 'q' }, { role: 'assistant', content: 'a' }], presentation: snapshot }
    expect(parseTurns({ turns: Array.from({ length: 4 }, () => turn), has_more: false, next_cursor: null }).turns).toHaveLength(4)
    expect(() => parseTurns({ turns: Array.from({ length: 5 }, () => turn), has_more: false, next_cursor: null })).toThrow()
  })
})
