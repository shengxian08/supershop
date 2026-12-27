import { fireEvent, render, screen } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import { ShopProductCard } from './ShopProductCard'

it('retries display with the new primary asset after the old image fails', () => {
  const first = { asset_id: '10000000-0000-4000-8000-000000000011', alt: '旧主图' }
  const second = { asset_id: '10000000-0000-4000-8000-000000000012', alt: '新主图' }
  const product = { product_id: '10000000-0000-4000-8000-000000000001', sku: 'CUP-01', name: '随行保温杯',
    price_minor: 9900, currency: 'CNY', category: 'daily' as const, images: [first] }
  const view = render(<ShopProductCard product={product} onOpen={vi.fn()} addPending={false} />)
  fireEvent.error(screen.getByAltText('旧主图'))
  expect(screen.getByText('图片暂不可用')).toBeInTheDocument()
  view.rerender(<ShopProductCard product={{ ...product, images: [second] }} onOpen={vi.fn()} addPending={false} />)
  expect(screen.getByAltText('新主图')).toHaveAttribute('src', `/storefront/products/${product.product_id}/images/${second.asset_id}`)
})
