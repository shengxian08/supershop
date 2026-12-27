import { render, screen, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { DispatchCompletionReply } from './DispatchCompletionReply'
import { MerchantOrderPhotosProvider } from '../components/MerchantOrderPhotos'
import { appliedDispatchFixture as applied } from './dispatchProposalFixtures'

afterEach(() => vi.unstubAllGlobals())
const snapshotPhoto = { asset_id: '10000000-0000-4000-8000-000000000091', alt: '发货快照商品图片' }
const queuePhoto = { asset_id: '10000000-0000-4000-8000-000000000092', alt: '已核验订单商品图片' }
const receipt = { ...applied, order: { ...applied.order, items: applied.order.items.map(line => ({ ...line, images: [snapshotPhoto] })) } }

it('shows a compact accessible verified-result table using canonical photos matched by order number, order id and product id', async () => {
  const orders = vi.fn().mockResolvedValue({ items: [{ ...receipt.order, items: receipt.order.items.map(line => ({ ...line, images: [queuePhoto] })) }], has_more: false, next_cursor: null })
  render(<MerchantOrderPhotosProvider api={{ orders }} enabled><DispatchCompletionReply receipts={[receipt]} /></MerchantOrderPhotosProvider>)
  const table = screen.getByRole('table', { name: '已核验的发货结果' })
  expect(within(table).getAllByRole('columnheader').map(cell => cell.textContent)).toEqual(['订单号', '商品及数量', '承运商', '运单号', '状态'])
  expect(within(table).getByRole('rowheader', { name: receipt.order.order_no })).toHaveAttribute('scope', 'row')
  expect(within(table).getByRole('cell', { name: receipt.input.carrier })).toBeVisible()
  expect(within(table).getByRole('cell', { name: receipt.input.tracking_number })).toBeVisible()
  expect(within(table).getByRole('cell', { name: '已发货' })).toBeVisible()
  expect(within(table).getByText(`${receipt.order.items[0].name} × ${receipt.order.items[0].quantity}`)).toBeVisible()
  const image = await within(table).findByRole('img', { name: queuePhoto.alt })
  expect(image).toHaveAttribute('src', `/storefront/products/${receipt.order.items[0].product_id}/images/${queuePhoto.asset_id}`)
  expect(screen.getByRole('region', { name: '发货结果表，可横向滚动' })).toHaveAttribute('tabindex', '0')
  expect(orders).toHaveBeenCalledOnce()
})

it('falls back to validated receipt images when queue identity does not match and performs no address or product-detail reads', async () => {
  const fetcher = vi.fn(); vi.stubGlobal('fetch', fetcher)
  const orders = vi.fn().mockResolvedValue({ items: [{ ...receipt.order, order_id: '10000000-0000-4000-8000-000000000099', items: receipt.order.items.map(line => ({ ...line, images: [queuePhoto] })) }], has_more: false, next_cursor: null })
  render(<MerchantOrderPhotosProvider api={{ orders }} enabled><DispatchCompletionReply receipts={[receipt]} /></MerchantOrderPhotosProvider>)
  const image = await screen.findByRole('img', { name: snapshotPhoto.alt })
  expect(image).toHaveAttribute('src', `/storefront/products/${receipt.order.items[0].product_id}/images/${snapshotPhoto.asset_id}`)
  expect(screen.queryByRole('img', { name: queuePhoto.alt })).not.toBeInTheDocument()
  expect(fetcher).not.toHaveBeenCalled()
})

it('keeps a legacy receipt without photos readable without automatic extra detail requests', () => {
  const fetcher = vi.fn(); vi.stubGlobal('fetch', fetcher)
  render(<DispatchCompletionReply receipts={[applied]} />)
  expect(screen.getByRole('table', { name: '已核验的发货结果' })).toBeVisible()
  expect(screen.getByRole('img', { name: `${applied.order.items[0].name}暂无商品图片` })).toBeVisible()
  expect(fetcher).not.toHaveBeenCalled()
})
