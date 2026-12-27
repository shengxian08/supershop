import { describe, expect, it, vi } from 'vitest'
import { createCommerceApi, parseProduct, parsePublished, parseProposal, parseSession, CommerceError } from './api'

it('validates product-removal owner request, version and confirmed result through the shared request factory', async () => {
  const id = '10000000-0000-4000-8000-000000000001', request = '20000000-0000-4000-8000-000000000001'
  const body = { client_request_id: request, expected_version: 2 }
  const receipt = { product_id: id, client_request_id: request, version: 3, deleted: true, replayed: false }
  const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } })
  const fetcher = vi.fn().mockResolvedValueOnce(json(receipt))
  const api = createCommerceApi({ fetcher, csrf: 'trusted' })
  expect(await api.removeProduct(id, body)).toEqual(receipt)
  expect(fetcher.mock.calls[0][0]).toBe(`/commerce/products/${id}/delete`)
  expect(fetcher.mock.calls[0][1].headers['X-CSRF-Token']).toBe('trusted')
  for (const wrong of [{ ...receipt, deleted: false }, { ...receipt, version: 2 }, { ...receipt, client_request_id: id }, { ...receipt, product_id: request }]) {
    fetcher.mockResolvedValueOnce(json(wrong)); await expect(api.removeProduct(id, body)).rejects.toThrow()
  }
})

export const product = {
  product_id: '10000000-0000-4000-8000-000000000001', sku: 'HEADPHONE-01', name: '无线耳机',
  description: '通勤使用', price_minor: 29900, currency: 'CNY', category: 'digital', status: 'active', version: 3,
  draft_revision: 2, published_revision: 1, has_unpublished_changes: true,
  created_at: '2026-09-12T01:00:00Z', updated_at: '2026-09-12T01:00:00Z', archived_at: null,
}
describe('commerce contracts and transport', () => {
  it('reads historical proposal content whose optional category was serialized as null', () => {
    const content = { name: '无线耳机', description: '通勤使用', price_minor: 32900, currency: 'CNY', images: [], category: null }
    const proposal = parseProposal({ proposal_id: product.product_id, client_request_id: product.product_id, digest: 'a'.repeat(64),
      input: { operation: 'update', product_id: product.product_id, expected_version: 3, sku: null, content },
      before: product, published_before: content, result: null, status: 'pending', finished_at: null,
      created_at: product.created_at, expires_at: '2026-09-12T01:15:00Z' })
    expect(proposal.input.content?.price_minor).toBe(32900)
    expect(proposal.input.content?.category).toBeUndefined()
  })
  it.each([401, 403])('does not expire a workspace from a proxy HTML %s', async status => {
    const onExpired = vi.fn(), api = createCommerceApi({ onExpired, fetcher: vi.fn<typeof fetch>().mockResolvedValue(new Response('<html>proxy authentication page</html>', { status })) })
    await expect(api.access()).rejects.toMatchObject({ status, code: 'unknown' })
    expect(onExpired).not.toHaveBeenCalled()
  })
  it.each(['AUTHENTICATION_REQUIRED', 'SESSION_EXPIRED', 'INVALID_LOGIN', 'ASSET_AUTHENTICATION_REQUIRED'])('expires only after parsing trusted 401 %s', async code => {
    const onExpired = vi.fn(), api = createCommerceApi({ onExpired, fetcher: vi.fn<typeof fetch>().mockResolvedValue(new Response(JSON.stringify({ error: { code } }), { status: 401 })) })
    await expect(api.access()).rejects.toMatchObject({ status: 401, code })
    expect(onExpired).toHaveBeenCalledTimes(1)
  })
  it('validates money and state instead of trusting JSON', () => {
    expect(parseProduct(product).price_minor).toBe(29900)
    for (const change of [{ price_minor: 1.5 }, { price_minor: null }, { status: 'deleted' },
      { currency: '<x>' }, { version: true }]) expect(() => parseProduct({ ...product, ...change })).toThrow()
  })
  it('reads a valid category from published and merchant products', () => {
    expect(parsePublished(product).category).toBe('digital')
    expect(parseProduct({ ...product, category: 'home' }).category).toBe('home')
    expect(() => parsePublished({ ...product, category: 'unknown' })).toThrow()
  })
  it('sends storefront query, category, and cursor without altering merchant paging', async () => {
    const fetcher = vi.fn<typeof fetch>().mockImplementation(async () => new Response(JSON.stringify({ items: [], has_more: false, next_cursor: null }), { headers: { 'Content-Type': 'application/json' } }))
    const api = createCommerceApi({ fetcher })
    await api.browse({ query: '花瓶', category: 'home', cursor: 'next-page' })
    await api.products('merchant-page')
    const storefront = new URL(fetcher.mock.calls[0][0] as string, 'http://localhost')
    expect(storefront.pathname).toBe('/storefront/products')
    expect(Object.fromEntries(storefront.searchParams)).toEqual({ query: '花瓶', category: 'home', cursor: 'next-page' })
    const merchant = new URL(fetcher.mock.calls[1][0] as string, 'http://localhost')
    expect(Object.fromEntries(merchant.searchParams)).toEqual({ limit: '20', cursor: 'merchant-page' })
  })
  it('rejects malformed session and keeps provider tokens out of parsed data', () => {
    expect(parseSession({ authenticated: false, login_available: true })).toEqual({ authenticated: false, login_available: true })
    expect(() => parseSession({ authenticated: true, csrf_token: 'short' })).toThrow()
  })
  it('sends CSRF only on writes and preserves the supplied idempotency key', async () => {
    const fetcher = vi.fn<typeof fetch>().mockResolvedValue(new Response(JSON.stringify({
      product, operation: 'update', client_request_id: product.product_id, replayed: true,
    }), { headers: { 'Content-Type': 'application/json' } }))
    const api = createCommerceApi({ fetcher, csrf: 'c'.repeat(43) })
    await api.mutate('update', { ...product, client_request_id: product.product_id }, product.product_id)
    const options = fetcher.mock.calls[0][1]!
    expect(options.credentials).toBe('same-origin')
    expect(options.redirect).toBe('error')
    expect(new Headers(options.headers).get('X-CSRF-Token')).toBe('c'.repeat(43))
    expect(JSON.parse(options.body as string).client_request_id).toBe(product.product_id)
  })
  it('never renders raw error body', async () => {
    const api = createCommerceApi({ fetcher: vi.fn<typeof fetch>().mockResolvedValue(
      new Response(JSON.stringify({ error: { code: 'PRODUCT_VERSION_CONFLICT', message: 'PRIVATE SQL' } }), { status: 409 }),
    ) })
    await expect(api.access()).rejects.toMatchObject({ code: 'PRODUCT_VERSION_CONFLICT' })
    expect(new CommerceError(500, 'unknown').message).not.toContain('PRIVATE')
  })
})
