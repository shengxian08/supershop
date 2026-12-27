import { act, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { parsePresentation } from '../api/presentation'
import { ResultCards } from './ResultCards'

const id = 'd3000000-0000-4000-8000-000000000001'
const data = { cart_version: 4, item_count: 12, currency: 'CNY', total_amount_minor: 30000, has_more: true, next_offset: 10,
  items: [{ product_id: id, sku: 'CART-1', name: '购物车耳机', quantity: 2, unit_price_minor: 1250, currency: 'CNY', line_total_minor: 2500, available_quantity: 1, purchasable: true }] }
const snapshot = (overrides = {}) => ({ version: 1, truncated: false, blocks: [{ kind: 'cart', data: { ...data, ...overrides } }] })
const imageProducts = [
  { product_id: id, name: '折叠雨伞', asset_id: 'a3000000-0000-4000-8000-000000000001' },
  { product_id: 'd3000000-0000-4000-8000-000000000002', name: '轻量耳机', asset_id: 'a3000000-0000-4000-8000-000000000002' },
  { product_id: 'd3000000-0000-4000-8000-000000000003', name: '阅读台灯', asset_id: 'a3000000-0000-4000-8000-000000000003' },
]
const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } })
const published = (product: typeof imageProducts[number]) => ({ ...product, sku: 'CURRENT', description: '公开商品', category: 'daily',
  price_minor: 99999, currency: 'JPY', images: [{ asset_id: product.asset_id, alt: product.name }] })

beforeEach(() => { vi.spyOn(globalThis, 'fetch').mockRejectedValue(new Error('Published product unavailable')) })
afterEach(() => vi.restoreAllMocks())

describe('customer cart result', () => {
  it('shows each published image by the exact cart product ID while keeping query-time amounts and stock', async () => {
    const fetcher = vi.mocked(fetch).mockImplementation(async input => {
      const product = imageProducts.find(item => input === `/storefront/products/${item.product_id}`)
      if (!product) throw new Error('Unexpected read')
      return json(published(product))
    })
    const source = snapshot({ item_count: 3, has_more: false, next_offset: null,
      items: imageProducts.map(product => ({ ...data.items[0], product_id: product.product_id, name: product.name })) })
    const saved = structuredClone(source)
    const fill = vi.fn()
    render(<ResultCards presentation={parsePresentation(source)} fill={fill} disabled={false} />)
    for (const product of imageProducts) {
      const image = await screen.findByRole('img', { name: product.name })
      expect(image).toHaveAttribute('src', `/storefront/products/${product.product_id}/images/${product.asset_id}`)
      const line = within(image.closest('li')!)
      expect(line.getByText(product.name)).toBeVisible()
      expect(line.getByText(/CNY\s*12.50/)).toBeVisible()
      expect(line.getByText(/数量 2/)).toBeVisible()
      expect(line.getByText(/库存不足，当前可用 1 件/)).toBeVisible()
    }
    expect(screen.getByText(/CNY\s*300.00/)).toBeVisible()
    expect(screen.queryByText(/JPY/)).not.toBeInTheDocument()
    expect(source).toEqual(saved)
    expect(fill).not.toHaveBeenCalled()
    expect(fetcher).toHaveBeenCalledTimes(3)
    for (const product of imageProducts) expect(fetcher).toHaveBeenCalledWith(`/storefront/products/${product.product_id}`, expect.objectContaining({ method: 'GET' }))
  })

  it('keeps matching unavailable-image fallbacks after a wrong-product reply or failed published read', async () => {
    const fetcher = vi.mocked(fetch).mockResolvedValueOnce(json(published(imageProducts[1])))
      .mockRejectedValueOnce(new Error('Offline'))
    const items = imageProducts.slice(0, 2).map(product => ({ ...data.items[0], product_id: product.product_id, name: product.name }))
    render(<ResultCards presentation={parsePresentation(snapshot({ item_count: 2, items, has_more: false, next_offset: null }))} fill={vi.fn()} disabled={false} />)
    for (const item of items) expect(await screen.findByRole('img', { name: `${item.name}暂无商品图片` })).toBeVisible()
    expect(document.querySelector('img')).toBeNull()
    expect(screen.getAllByText(/CNY\s*12.50/)).toHaveLength(2)
    expect(fetcher).toHaveBeenCalledTimes(2)
  })

  it('aborts an old cart thumbnail read and ignores its late reply after the cart product changes', async () => {
    let resolveFirst!: (value: Response) => void
    const fetcher = vi.mocked(fetch).mockImplementationOnce(() => new Promise<Response>(resolve => { resolveFirst = resolve }))
      .mockResolvedValueOnce(json(published(imageProducts[1])))
    const cart = (product: typeof imageProducts[number]) => parsePresentation(snapshot({ item_count: 1, has_more: false, next_offset: null,
      items: [{ ...data.items[0], product_id: product.product_id, name: product.name }] }))
    const view = render(<ResultCards presentation={cart(imageProducts[0])} fill={vi.fn()} disabled={false} />)
    view.rerender(<ResultCards presentation={cart(imageProducts[1])} fill={vi.fn()} disabled={false} />)
    expect(await screen.findByRole('img', { name: '轻量耳机' })).toHaveAttribute('src', `/storefront/products/${imageProducts[1].product_id}/images/${imageProducts[1].asset_id}`)
    await act(async () => resolveFirst(json(published(imageProducts[0]))))
    expect(screen.queryByRole('img', { name: '折叠雨伞' })).not.toBeInTheDocument()
    expect((fetcher.mock.calls[0][1] as RequestInit).signal?.aborted).toBe(true)
  })

  it('shows current estimates, shortages, whole-cart totals and fills real follow-up queries', async () => {
    const user = userEvent.setup(), fill = vi.fn(), presentation = parsePresentation(snapshot())
    expect(presentation).not.toBeNull()
    render(<ResultCards presentation={presentation} fill={fill} disabled={false} />)
    expect(screen.getByText(/查询时的购物车/)).toBeVisible()
    expect(screen.getByText(/12 种商品/)).toBeVisible()
    expect(screen.getByText(/CNY\s*300.00/)).toBeVisible()
    expect(screen.getByText(/CNY\s*12.50/)).toBeVisible()
    expect(screen.getByText(/库存不足/)).toBeVisible()
    expect(screen.getByText(/结算时重新核对/)).toBeVisible()
    await user.click(screen.getByRole('button', { name: '查看商品详情' }))
    expect(fill).toHaveBeenLastCalledWith('查看商品「购物车耳机」的详情。', { kind: 'product', id, label: '购物车耳机' })
    await user.click(screen.getByRole('button', { name: '查询下一页购物车' }))
    expect(fill).toHaveBeenLastCalledWith('查询我的购物车，从第 11 种商品开始，最多 10 种。')
    await user.click(screen.getByRole('button', { name: '重新查询购物车' }))
    expect(fill).toHaveBeenLastCalledWith('查询我的购物车。')
  })
  it('distinguishes empty cart, no results on this page, mixed totals and unavailable products', () => {
    const fill = vi.fn()
    const view = render(<ResultCards presentation={parsePresentation(snapshot({ items: [], item_count: 0, has_more: false, next_offset: null, currency: null, total_amount_minor: 0 }))} fill={fill} disabled={false} />)
    expect(screen.getByText('购物车还是空的，可以先去商城挑选商品。')).toBeVisible()
    view.rerender(<ResultCards presentation={parsePresentation(snapshot({ items: [], has_more: false, next_offset: null }))} fill={fill} disabled={false} />)
    expect(screen.getByText(/当前页没有商品/)).toBeVisible()
    view.rerender(<ResultCards presentation={parsePresentation(snapshot({ currency: null, total_amount_minor: null, items: [{ ...data.items[0], purchasable: false }] }))} fill={fill} disabled />)
    expect(screen.getByText('当前不可购买')).toBeVisible()
    expect(screen.getByText(/无法合计/)).toBeVisible()
    expect(screen.getByRole('button', { name: '重新查询购物车' })).toBeDisabled()
  })
  it.each([
    { cart_version: -1 }, { item_count: 51 }, { next_offset: 0 }, { next_offset: null },
    { total_amount_minor: '30000' }, { currency: 'cny' },
    { items: [{ ...data.items[0], quantity: 0 }] },
    { items: [{ ...data.items[0], purchasable: 'true' }] },
    { items: [{ ...data.items[0], product_id: 'untrusted' }] },
    { items: [{ ...data.items[0], line_total_minor: 2499 }] },
    { items: Array.from({ length: 11 }, () => data.items[0]) },
  ])('falls back to text for invalid cart data %j', overrides => {
    expect(parsePresentation(snapshot(overrides))).toBeNull()
  })
})
