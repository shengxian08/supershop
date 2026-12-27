import { fireEvent, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { money, ResultCards } from './ResultCards'
import type { Presentation } from '../api/presentation'
import { parsePresentation } from '../api/presentation'

const id = 'd3000000-0000-4000-8000-000000000001'
const presentation: Presentation = { version: 1, truncated: true, blocks: [
  { kind: 'product_search', data: { items: [{ product_id: id, sku: 'HEADPHONE', name: '无线耳机', price_minor: 29900, currency: 'CNY' }], has_more: true, next_offset: 1 } },
  { kind: 'order_detail', data: { order_no: 'ORDER-42', status: 'shipped', created_at: '2026-09-01T00:00:00Z', currency: 'CNY', total_amount_minor: 51800, items_has_more: false, items: [{ line_no: 1, product_name_snapshot: '无线耳机', sku_snapshot: 'HEADPHONE', quantity: 2, unit_price_minor: 25900 }] } },
  { kind: 'order_status', data: { order_no: 'ORDER-42', status: 'shipped', shipment: { carrier: '测试快递', tracking_number: 'SF123', status: 'in_transit', latest_event: { description: '已离开发货仓', location: '上海', occurred_at: '2026-09-02T01:00:00Z' }, estimated_delivery_at: null } } },
] }
describe('structured commerce results', () => {
  it('updates only the matching purchase card from the verified live order without rewriting its saved snapshot', () => {
    const snapshot: Presentation = { version: 1, truncated: false, blocks: [{ kind: 'portfolio_purchase', data: {
      order_id: id, order_no: 'EC-LIVE', status: 'pending_payment', product_id: id, quantity: 1, total_amount_minor: 29900, currency: 'CNY',
    } }] }
    const { rerender } = render(<ResultCards presentation={snapshot} fill={vi.fn()} disabled={false} livePurchaseStatuses={{ 'd4000000-0000-4000-8000-000000000002': 'paid' }} />)
    expect(screen.getByText('待付款')).toBeVisible()
    rerender(<ResultCards presentation={snapshot} fill={vi.fn()} disabled={false} livePurchaseStatuses={{ [id]: 'paid' }} />)
    expect(screen.getByText('待发货')).toBeVisible()
    expect(snapshot.blocks[0].kind === 'portfolio_purchase' && snapshot.blocks[0].data.status).toBe('pending_payment')
  })
  it.each([undefined, null])('loads a published photo for restored legacy image metadata %s', async images => {
    const asset = 'd4000000-0000-4000-8000-000000000002'
    const fetcher = vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({ product_id: id, sku: 'HEADPHONE', name: '无线耳机', description: '公开描述', price_minor: 29900, currency: 'CNY', category: 'digital', images: [{ asset_id: asset, alt: '历史记录耳机照片' }] }), { headers: { 'Content-Type': 'application/json' } }))
    try {
      const restored = parsePresentation({ ...presentation, blocks: [{ kind: 'product_search', data: { items: [{ product_id: id, sku: 'HEADPHONE', name: '无线耳机', price_minor: 29900, currency: 'CNY', ...(images === null ? { images: null } : {}) }], has_more: false, next_offset: null } }] })
      render(<ResultCards presentation={restored} fill={vi.fn()} disabled={false} />)
      expect(await screen.findByRole('img', { name: '历史记录耳机照片' })).toHaveAttribute('src', `/storefront/products/${id}/images/${asset}`)
      expect(fetcher).toHaveBeenCalledWith(`/storefront/products/${id}`, expect.objectContaining({ method: 'GET' }))
    } finally { fetcher.mockRestore() }
  })
  it('renders the published product photo from the server snapshot and keeps an understandable failure state', () => {
    const asset = 'd4000000-0000-4000-8000-000000000001'
    const photoPresentation = parsePresentation({ version: 1, truncated: false, blocks: [{ kind: 'product_search', data: {
      items: [{ product_id: id, sku: 'HEADPHONE', name: '无线耳机', price_minor: 29900, currency: 'CNY', images: [{ asset_id: asset, alt: '无线耳机实物照片' }] }], has_more: false, next_offset: null,
    } }] })
    render(<ResultCards presentation={photoPresentation} fill={vi.fn()} disabled={false} />)
    const photo = screen.getByRole('img', { name: '无线耳机实物照片' })
    expect(photo).toHaveAttribute('src', `/storefront/products/${id}/images/${asset}`)
    fireEvent.error(photo)
    expect(screen.getByText('图片暂不可用')).toBeVisible()
    expect(screen.getByText('无线耳机')).toBeVisible()
  })
  it('uses actual identifiers for follow-up prompts and separates current, historical and total amounts', async () => {
    const fill = vi.fn(), user = userEvent.setup()
    render(<ResultCards presentation={presentation} fill={fill} disabled={false} />)
    expect(screen.getByText(/CNY\s*299.00/)).toBeVisible()
    expect(screen.getByText(/CNY\s*259.00/)).toBeVisible()
    expect(screen.getByText(/CNY\s*518.00/)).toBeVisible()
    expect(screen.getByText('运输中')).toBeVisible()
    expect(screen.getByText('已离开发货仓')).toBeVisible()
    expect(screen.getByText(/部分结果未展示/)).toBeVisible()
    await user.click(screen.getByRole('button', { name: '查看商品详情' }))
    expect(fill).toHaveBeenLastCalledWith('查看商品「无线耳机」的详情。', { kind: 'product', id, label: '无线耳机' })
    await user.click(screen.getByRole('button', { name: '查询物流' }))
    expect(fill).toHaveBeenLastCalledWith('查看订单 ORDER-42 的物流。')
  })
  it('uses the currency minor unit and never invents missing money', () => {
    expect(money(299, 'JPY')).toMatch(/JPY\s*299/)
    expect(money(1234, 'KWD')).toMatch(/KWD\s*1.234/)
    expect(money(null, 'CNY')).toBe('暂无记录')
    expect(money(29900, null)).toBe('暂无记录')
  })
  it('explains no results and no shipment without a fabricated timeline', () => {
    render(<ResultCards presentation={{ version: 1, truncated: false, blocks: [
      { kind: 'product_search', data: { items: [], has_more: false, next_offset: null } },
      { kind: 'order_status', data: { order_no: 'ORDER-1', status: 'paid', shipment: null } },
    ] }} fill={vi.fn()} disabled={false} />)
    expect(screen.getByText(/没有找到匹配商品/)).toBeVisible()
    expect(screen.getByText('付款已确认，等待商家发货。')).toBeVisible()
  })
})
