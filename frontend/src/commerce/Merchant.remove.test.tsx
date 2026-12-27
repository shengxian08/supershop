import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import { Merchant } from './Merchant'
import { createCommerceApi, CommerceError } from './api'

const product = { product_id: '10000000-0000-4000-8000-000000000001', sku: 'QL-ANC-01', name: '青岚降噪耳机', description: '商品说明', price_minor: 32900, currency: 'CNY', category: 'digital' as const, status: 'active' as const, version: 2, draft_revision: 1, published_revision: 1, has_unpublished_changes: false, created_at: '2026-10-22T00:00:00Z', updated_at: '2026-10-22T00:00:00Z', archived_at: null, images: [] }

it('requires explicit overlay confirmation for removal and keeps the item removed after refresh', async () => {
  const user = userEvent.setup()
  let deleted = false
  const api = { ...createCommerceApi(), products: vi.fn().mockImplementation(async () => ({ items: deleted ? [] : [product], has_more: false, next_cursor: null })),
    removeProduct: vi.fn().mockImplementation(async (_id: string, body: { client_request_id: string }) => { deleted = true; return { product_id: product.product_id, deleted: true, version: 3, client_request_id: body.client_request_id, replayed: false } }) }
  render(<Merchant api={api} role="catalog_manager" />)
  const remove = await screen.findByRole('button', { name: `删除商品 · ${product.name}` })
  await user.click(remove)
  const modal = screen.getByRole('dialog', { name: '删除商品' })
  expect(modal).toHaveTextContent(product.name); expect(modal).toHaveTextContent('329.00')
  await user.click(within(modal).getByRole('button', { name: '取消' }))
  expect(api.removeProduct).not.toHaveBeenCalled()
  await user.click(remove)
  await user.click(within(screen.getByRole('dialog', { name: '删除商品' })).getByRole('button', { name: '确认删除商品' }))
  await waitFor(() => expect(remove).not.toBeInTheDocument())
  expect(api.removeProduct).toHaveBeenCalledOnce()
  await user.click(screen.getByRole('button', { name: /^刷新$/ }))
  await waitFor(() => expect(screen.queryByRole('button', { name: `删除商品 · ${product.name}` })).not.toBeInTheDocument())
})

it.each([503, 408])('keeps an unknown %i removal request for explicit recovery after the dialog closes', async status => {
  const user = userEvent.setup()
  let deleted = false
  const api = { ...createCommerceApi(), products: vi.fn().mockImplementation(async () => ({ items: deleted ? [] : [product], has_more: false, next_cursor: null })),
    removeProduct: vi.fn().mockImplementation(async (_id: string, body: { client_request_id: string }) => {
      if (!deleted) { deleted = true; throw new CommerceError(status) }
      return { product_id: product.product_id, deleted: true, version: 3, client_request_id: body.client_request_id, replayed: true }
    }) }
  render(<Merchant api={api} role="catalog_manager" />)
  await user.click(await screen.findByRole('button', { name: `删除商品 · ${product.name}` }))
  let modal = screen.getByRole('dialog', { name: '删除商品' })
  await user.dblClick(within(modal).getByRole('button', { name: '确认删除商品' }))
  await within(modal).findByRole('alert')
  expect(api.removeProduct).toHaveBeenCalledOnce()
  await user.click(within(modal).getByRole('button', { name: '取消' }))
  await user.click(screen.getByRole('button', { name: '刷新' }))
  await user.click(await screen.findByRole('button', { name: '核对并重试原删除' }))
  modal = screen.getByRole('dialog', { name: '删除商品' })
  await user.click(within(modal).getByRole('button', { name: '核对并重试原删除' }))
  await waitFor(() => expect(screen.queryByRole('dialog', { name: '删除商品' })).not.toBeInTheDocument())
  expect(api.removeProduct).toHaveBeenCalledTimes(2)
  expect(api.removeProduct.mock.calls[0].slice(0, 2)).toEqual(api.removeProduct.mock.calls[1].slice(0, 2))
})

it('requires a fresh product version after a conflict and never offers removal to editors', async () => {
  const user = userEvent.setup(), newer = { ...product, version: 3, price_minor: 34900 }
  const api = { ...createCommerceApi(), products: vi.fn().mockResolvedValue({ items: [product], has_more: false, next_cursor: null }),
    product: vi.fn().mockResolvedValue(newer), removeProduct: vi.fn().mockRejectedValue(new CommerceError(409, 'PRODUCT_VERSION_CONFLICT')) }
  const view = render(<Merchant api={api} role="catalog_manager" />)
  await user.click(await screen.findByRole('button', { name: `删除商品 · ${product.name}` }))
  const modal = screen.getByRole('dialog', { name: '删除商品' })
  await user.click(within(modal).getByRole('button', { name: '确认删除商品' }))
  await within(modal).findByRole('alert')
  expect(within(modal).getByRole('button', { name: '确认删除商品' })).toBeDisabled()
  await user.click(within(modal).getByRole('button', { name: '重新读取商品' }))
  await waitFor(() => expect(modal).toHaveTextContent('349.00'))
  expect(within(modal).getByRole('button', { name: '确认删除商品' })).toBeEnabled()
  view.rerender(<Merchant api={api} role="catalog_editor" />)
  await waitFor(() => expect(screen.queryByRole('dialog', { name: '删除商品' })).not.toBeInTheDocument())
  expect(screen.queryByRole('button', { name: `删除商品 · ${product.name}` })).not.toBeInTheDocument()
})

it('ignores a late removal response after manager permission is lost', async () => {
  const user = userEvent.setup()
  let finish!: (value: { product_id: string; client_request_id: string; deleted: true; version: number; replayed: boolean }) => void
  const api = { ...createCommerceApi(), products: vi.fn().mockResolvedValue({ items: [product], has_more: false, next_cursor: null }),
    removeProduct: vi.fn().mockImplementation(() => new Promise(resolve => { finish = resolve })) }
  const view = render(<Merchant api={api} role="catalog_manager" />)
  await user.click(await screen.findByRole('button', { name: `删除商品 · ${product.name}` }))
  await user.click(within(screen.getByRole('dialog', { name: '删除商品' })).getByRole('button', { name: '确认删除商品' }))
  view.rerender(<Merchant api={api} role="catalog_editor" />)
  await act(async () => { finish({ product_id: product.product_id, client_request_id: product.product_id, deleted: true, version: 3, replayed: false }) })
  expect(screen.queryByText(/已删除，历史订单/)).not.toBeInTheDocument()
  expect(screen.queryByRole('dialog', { name: '删除商品' })).not.toBeInTheDocument()
})
