import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { parsePresentation } from '../api/presentation'
import type { VerifiedOrders } from '../commerce/purchaseState'
import { customerOrdersData, taskSnapshot } from '../test/customerTaskFixtures'
import { ResultCards } from './ResultCards'

const order = customerOrdersData.items[0]
const products = [
  { product_id: 'd3000000-0000-4000-8000-000000000051', name: '折叠雨伞', asset_id: 'a3000000-0000-4000-8000-000000000051' },
  { product_id: 'd3000000-0000-4000-8000-000000000052', name: '阅读台灯', asset_id: 'a3000000-0000-4000-8000-000000000052' },
]
const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } })
const published = (product: typeof products[number]) => ({ product_id: product.product_id, name: product.name, sku: 'CURRENT',
  description: '公开商品', category: 'daily', price_minor: 99999, currency: 'JPY', images: [{ asset_id: product.asset_id, alt: product.name }] })
const verified: VerifiedOrders = { [order.order_id]: { order_id: order.order_id, order_no: order.order_no,
  status: 'delivered', product_ids: products.map(product => product.product_id).reverse() } }
const presentation = () => parsePresentation(taskSnapshot('customer_orders', { ...customerOrdersData,
  items: [{ ...order, item_names: ['查询时的雨伞', '查询时的台灯'] }] }))

beforeEach(() => { vi.spyOn(globalThis, 'fetch').mockRejectedValue(new Error('Published product unavailable')) })
afterEach(() => vi.restoreAllMocks())

describe('customer order product thumbnails', () => {
  it('shows typed order products before current status reads exist and keeps each image with its own product name', async () => {
    const fetcher = vi.mocked(fetch).mockImplementation(async input => {
      const product = products.find(item => input === `/storefront/products/${item.product_id}`)
      if (!product) throw new Error('Unexpected read')
      return json(published(product))
    })
    const source = parsePresentation(taskSnapshot('customer_orders', { ...customerOrdersData,
      items: [{ ...order, item_products: products.map(({ product_id, name }) => ({ product_id, name })) }] }))
    render(<ResultCards presentation={source} fill={vi.fn()} disabled={false} />)
    for (const product of products) {
      const image = await screen.findByRole('img', { name: product.name })
      expect(image).toHaveAttribute('src', `/storefront/products/${product.product_id}/images/${product.asset_id}`)
      expect(within(image.closest('li')!).getByText(product.name)).toBeVisible()
    }
    expect(screen.getByText(/CNY\s*299.00/)).toBeVisible()
    expect(screen.queryByText(/JPY/)).not.toBeInTheDocument()
    expect(fetcher).toHaveBeenCalledTimes(2)
  })

  it('shows every product from the matching verified order without guessing from the order names or changing historical totals', async () => {
    const fetcher = vi.mocked(fetch).mockImplementation(async input => {
      const product = products.find(item => input === `/storefront/products/${item.product_id}`)
      if (!product) throw new Error('Unexpected read')
      return json(published(product))
    })
    const source = presentation()
    const saved = structuredClone(source)
    const fill = vi.fn()
    render(<ResultCards presentation={source} verifiedOrders={verified} fill={fill} disabled={false} />)
    const card = screen.getByRole('table', { name: '订单与物流查询结果' })
    for (const product of products) {
      expect(await within(card).findByRole('img', { name: product.name }))
        .toHaveAttribute('src', `/storefront/products/${product.product_id}/images/${product.asset_id}`)
    }
    expect(within(card).getByText('查询时的雨伞、查询时的台灯')).toBeVisible()
    expect(within(card).getByText(/CNY\s*299.00/)).toBeVisible()
    expect(within(card).queryByText(/JPY/)).not.toBeInTheDocument()
    expect(source).toEqual(saved)
    expect(fill).not.toHaveBeenCalled()
    expect(fetcher).toHaveBeenCalledTimes(2)
    for (const product of products) expect(fetcher).toHaveBeenCalledWith(`/storefront/products/${product.product_id}`, expect.objectContaining({ method: 'GET' }))
  })

  it.each([
    undefined,
    { [order.order_id]: { ...verified[order.order_id], order_no: 'ANOTHER-ORDER' } },
    { [order.order_id]: { ...verified[order.order_id], order_id: 'e4000000-0000-4000-8000-000000000099' } },
    { unrelated: verified[order.order_id] },
  ])('keeps a legacy names-only order usable without fetching addresses or guessing product IDs when verified identity is absent: %j', facts => {
    const fetcher = vi.mocked(fetch)
    render(<ResultCards presentation={presentation()} verifiedOrders={facts} fill={vi.fn()} disabled={false} />)
    expect(screen.getByText('查询时的雨伞、查询时的台灯')).toBeVisible()
    expect(screen.getByRole('button', { name: '查看订单' })).toBeEnabled()
    expect(screen.queryByRole('img')).not.toBeInTheDocument()
    expect(fetcher).not.toHaveBeenCalled()
  })

  it('preserves the order and shows unavailable images after a mismatched reply, broken image or offline read', async () => {
    vi.mocked(fetch).mockImplementation(async () => json(published(products[0])))
    const view = render(<ResultCards presentation={presentation()} verifiedOrders={verified} fill={vi.fn()} disabled={false} />)
    const image = await screen.findByRole('img', { name: '折叠雨伞' })
    fireEvent.error(image)
    expect(screen.queryByRole('img', { name: '阅读台灯' })).not.toBeInTheDocument()
    expect(screen.getByRole('img', { name: '折叠雨伞' })).toHaveTextContent('图片暂不可用')
    expect(await screen.findByRole('img', { name: '订单商品暂无商品图片' })).toBeVisible()
    expect(screen.getByText(/CNY\s*299.00/)).toBeVisible()
    view.unmount()
    vi.mocked(fetch).mockRejectedValue(new Error('Offline'))
    render(<ResultCards presentation={presentation()} verifiedOrders={verified} fill={vi.fn()} disabled={false} />)
    expect(await screen.findAllByRole('img', { name: '订单商品暂无商品图片' })).toHaveLength(2)
    expect(screen.getByText('查询时的雨伞、查询时的台灯')).toBeVisible()
  })

  it('aborts product reads when an order is removed and ignores late images from that order', async () => {
    let resolveOld!: (value: Response) => void
    const fetcher = vi.mocked(fetch).mockImplementation(() => new Promise<Response>(resolve => { resolveOld = resolve }))
    const single: VerifiedOrders = { [order.order_id]: { ...verified[order.order_id], product_ids: [products[0].product_id] } }
    const view = render(<ResultCards presentation={presentation()} verifiedOrders={single} fill={vi.fn()} disabled={false} />)
    await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(1))
    view.rerender(<ResultCards presentation={parsePresentation(taskSnapshot('customer_orders', { ...customerOrdersData, items: [] }))} verifiedOrders={single} fill={vi.fn()} disabled={false} />)
    await act(async () => resolveOld(json(published(products[0]))))
    expect(screen.queryByRole('img')).not.toBeInTheDocument()
    expect(screen.getByText(/未查询到你的订单/)).toBeVisible()
    expect((fetcher.mock.calls[0][1] as RequestInit).signal?.aborted).toBe(true)
  })
})
