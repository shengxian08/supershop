import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import type { Presentation, Product, ResultBlock } from '../api/presentation'
import { ResultCards } from './ResultCards'

const product: Product = {
  product_id: 'd3000000-0000-4000-8000-000000000001', sku: 'HEADPHONE',
  name: '随行耳机', price_minor: 19900, currency: 'CNY', available: 8, images: [],
}
const observedAt = '2026-10-13T02:00:00Z'
const surfaces = ['product_search', 'product_detail', 'product_comparison'] as const
function snapshot(kind: typeof surfaces[number], item: Product): Presentation {
  const block: ResultBlock = kind === 'product_detail' ? { kind, data: { ...item, description: '轻巧便携' } }
    : kind === 'product_comparison' ? { kind, data: { items: [item], has_more: false, observed_at: observedAt } }
      : { kind, data: { items: [item], has_more: false, next_offset: null } }
  return { version: 1, truncated: false, blocks: [block] }
}

describe('product purchase actions', () => {
  it.each(surfaces)('offers an explicit purchase action on %s without buying on render', async kind => {
    const onBuy = vi.fn(), fill = vi.fn(), user = userEvent.setup()
    const presentation = snapshot(kind, product)
    render(<ResultCards presentation={presentation} fill={fill} disabled={false} onBuy={onBuy} />)

    expect(onBuy).not.toHaveBeenCalled()
    expect(fill).not.toHaveBeenCalled()
    await user.click(screen.getByRole('button', { name: '一键购买' }))
    expect(onBuy).toHaveBeenCalledTimes(1)
    expect(onBuy).toHaveBeenCalledWith(expect.objectContaining({ product_id: product.product_id, name: product.name }))
    expect(fill).not.toHaveBeenCalled()
    if (kind === 'product_comparison') {
      await user.click(screen.getByRole('button', { name: '选这款' }))
      expect(fill).toHaveBeenCalledWith(`我选商品「${product.name}」，请按当前条件继续，先核对价格和库存。`, { kind: 'product', id: product.product_id, label: product.name })
      expect(onBuy).toHaveBeenCalledTimes(1)
    }
  })

  it.each(surfaces)('hides the purchase option on %s when buying is not available', kind => {
    render(<ResultCards presentation={snapshot(kind, product)} fill={vi.fn()} disabled={false} />)
    expect(screen.queryByRole('button', { name: '一键购买' })).not.toBeInTheDocument()
  })

  it.each(surfaces)('blocks sold-out and busy purchases while allowing unknown stock on %s', async kind => {
    const onBuy = vi.fn(), user = userEvent.setup()
    const { rerender } = render(<ResultCards presentation={snapshot(kind, { ...product, available: 0 })} fill={vi.fn()} disabled={false} onBuy={onBuy} />)
    expect(screen.getByRole('button', { name: '一键购买' })).toBeDisabled()
    await user.click(screen.getByRole('button', { name: '一键购买' }))
    expect(onBuy).not.toHaveBeenCalled()

    rerender(<ResultCards presentation={snapshot(kind, product)} fill={vi.fn()} disabled onBuy={onBuy} />)
    expect(screen.getByRole('button', { name: '一键购买' })).toBeDisabled()
    await user.click(screen.getByRole('button', { name: '一键购买' }))
    expect(onBuy).not.toHaveBeenCalled()

    rerender(<ResultCards presentation={snapshot(kind, { ...product, available: null })} fill={vi.fn()} disabled={false} onBuy={onBuy} />)
    expect(screen.getByRole('button', { name: '一键购买' })).toBeEnabled()
    await user.click(screen.getByRole('button', { name: '一键购买' }))
    expect(onBuy).toHaveBeenCalledTimes(1)
  })

  it('buys the selected search result by its real identity and keeps details independent', async () => {
    const onBuy = vi.fn(), fill = vi.fn(), user = userEvent.setup()
    const second = { ...product, product_id: 'd3000000-0000-4000-8000-000000000002', name: '头戴耳机' }
    render(<ResultCards presentation={{ version: 1, truncated: false, blocks: [
      { kind: 'product_search', data: { items: [second, product], has_more: false, next_offset: null } },
    ] }} fill={fill} disabled={false} onBuy={onBuy} />)
    const results = screen.getByRole('region', { name: '商品搜索结果' })
    await user.click(within(results).getAllByRole('button', { name: '一键购买' })[1])
    expect(onBuy).toHaveBeenCalledWith(product)
    await user.click(within(results).getAllByRole('button', { name: '查看商品详情' })[0])
    expect(fill).toHaveBeenCalledWith(`查看商品「${second.name}」的详情。`, { kind: 'product', id: second.product_id, label: second.name })
    expect(onBuy).toHaveBeenCalledTimes(1)
  })
})
