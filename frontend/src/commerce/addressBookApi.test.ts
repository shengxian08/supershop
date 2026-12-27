import { expect, it, vi } from 'vitest'
import { createCommerceApi } from './api'
import { createAddressBookApi, parseAddressBook } from './addressBookApi'
import { orderFixture } from './purchasingFixtures'

const id = 'a1000000-0000-4000-8000-000000000001'
const item = { address_id: id, label: '家', shipping: orderFixture.shipping, updated_at: orderFixture.created_at }
it('validates bounded private addresses, unique IDs and default membership', () => {
  expect(parseAddressBook({ version: 1, items: [item], default_address_id: id }).items[0].shipping).toEqual(orderFixture.shipping)
  for (const patch of [{ version: -1 }, { version: 0 }, { items: [item, item] }, { items: Array(21).fill(item) }, { default_address_id: 'a2000000-0000-4000-8000-000000000001' }, { items: [{ ...item, label: '\u0000' }] }, { items: [{ ...item, shipping: { ...item.shipping, phone: '' } }] }]) {
    expect(() => parseAddressBook({ version: 1, items: [item], default_address_id: id, ...patch })).toThrow()
  }
})
it('uses scoped CSRF transport and binds mutation receipts to the original command', async () => {
  const body = { client_request_id: id, expected_version: 1, operation: 'delete' as const, address_id: id }
  const receipt = { client_request_id: id, version: 2, operation: 'delete', address_id: id }
  const fetcher = vi.fn().mockResolvedValue(new Response(JSON.stringify(receipt), { headers: { 'Content-Type': 'application/json' } }))
  await createAddressBookApi(createCommerceApi({ fetcher, csrf: 'c'.repeat(43) })).change(body)
  expect(fetcher.mock.calls[0][0]).toBe('/commerce/addresses/changes')
  expect(fetcher.mock.calls[0][1]).toMatchObject({ method: 'POST', cache: 'no-store', credentials: 'same-origin', headers: { 'X-CSRF-Token': 'c'.repeat(43) } })
  expect(JSON.parse(fetcher.mock.calls[0][1].body)).toEqual(body)
  for (const patch of [{ version: 3 }, { operation: 'update' }, { client_request_id: 'a2000000-0000-4000-8000-000000000001' }, { address_id: 'a2000000-0000-4000-8000-000000000001' }]) {
    const bad = vi.fn().mockResolvedValue(new Response(JSON.stringify({ ...receipt, ...patch }), { headers: { 'Content-Type': 'application/json' } }))
    await expect(createAddressBookApi(createCommerceApi({ fetcher: bad })).change(body)).rejects.toThrow()
  }
})
