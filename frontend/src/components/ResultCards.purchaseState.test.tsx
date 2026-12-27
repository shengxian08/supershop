import { render, screen, within } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import { ResultCards } from './ResultCards'
import type { Presentation } from '../api/presentation'
import type { VerifiedOrderFact } from '../commerce/purchaseState'

const productId = '10000000-0000-4000-8000-000000000001'
const fact: VerifiedOrderFact = { order_id: '20000000-0000-4000-8000-000000000001', order_no: 'EC-THIS', status: 'paid', product_ids: [productId] }
const snapshot: Presentation = { version: 1, truncated: false, blocks: [
  { kind: 'product_detail', data: { product_id: productId, sku: 'BAG', name: '帆布包', description: '商品描述', price_minor: 11900, currency: 'CNY', available: 24, images: [] } },
  { kind: 'order_status', data: { order_no: 'EC-THIS', status: 'pending_payment', shipment: null } },
  { kind: 'order_status', data: { order_no: 'EC-OTHER', status: 'pending_payment', shipment: null } },
] }

it('replaces the bought product action and stale logistics status only for the verified matching order', () => {
  render(<ResultCards presentation={snapshot} fill={vi.fn()} disabled={false} onBuy={vi.fn()} verifiedOrders={{ [fact.order_id]: fact }} />)
  const detail = screen.getByRole('region', { name: '商品详情结果' })
  expect(within(detail).getByText('购买成功')).toBeVisible()
  expect(within(detail).queryByRole('button', { name: '一键购买' })).not.toBeInTheDocument()
  expect(screen.getByText('待发货')).toBeVisible()
  expect(screen.getByText('待付款')).toBeVisible()
  expect(snapshot.blocks[1].kind === 'order_status' && snapshot.blocks[1].data.status).toBe('pending_payment')
})

it.each(['pending_payment', 'cancelled', 'refund_pending', 'refunded'] as const)('does not show bought for %s and preserves unrelated product actions', status => {
  render(<ResultCards presentation={snapshot} fill={vi.fn()} disabled={false} onBuy={vi.fn()} verifiedOrders={{ [fact.order_id]: { ...fact, status } }} />)
  expect(screen.queryByText('购买成功')).not.toBeInTheDocument()
  expect(screen.queryByText('待发货')).not.toBeInTheDocument()
})

it('keeps purchase, order details, order choices and logistics aligned from paid to dispatched', () => {
  const data: Presentation = { version: 1, truncated: false, blocks: [
    { kind: 'portfolio_purchase', data: { order_id: fact.order_id, order_no: fact.order_no, status: 'pending_payment', product_id: productId, quantity: 1, total_amount_minor: 11900, currency: 'CNY' } },
    { kind: 'order_detail', data: { order_no: fact.order_no, status: 'pending_payment', created_at: '2026-10-22T00:00:00Z', currency: 'CNY', total_amount_minor: 11900, items: [], items_has_more: false } },
    { kind: 'customer_orders', data: { items: [{ order_id: fact.order_id, order_no: fact.order_no, status: 'pending_payment', currency: 'CNY', total_amount_minor: 11900, created_at: '2026-10-22T00:00:00Z', item_names: ['帆布包'] }], has_more: false, next_cursor: null, observed_at: '2026-10-22T00:00:00Z' } },
    { kind: 'order_status', data: { order_no: fact.order_no, status: 'pending_payment', shipment: null } },
  ] }
  const { rerender } = render(<ResultCards presentation={data} fill={vi.fn()} disabled={false} verifiedOrders={{ [fact.order_id]: fact }} />)
  expect(screen.getAllByText('待发货')).toHaveLength(4)
  expect(screen.queryByText('待付款')).not.toBeInTheDocument()
  rerender(<ResultCards presentation={data} fill={vi.fn()} disabled={false} verifiedOrders={{ [fact.order_id]: { ...fact, status: 'shipped' } }} />)
  expect(screen.getAllByText('已发货')).toHaveLength(4)
  expect(screen.queryByText('待发货')).not.toBeInTheDocument()
  expect(data.blocks[0].kind === 'portfolio_purchase' && data.blocks[0].data.status).toBe('pending_payment')
})

it('replaces the product detail action with the matching conversation order link without using unrelated purchase history', () => {
  const open = vi.fn()
  const props = { presentation: snapshot, fill: vi.fn(), disabled: false, onBuy: vi.fn(), onBusinessAction: vi.fn(), onOpenPurchaseOrder: open, verifiedOrders: { [fact.order_id]: fact } }
  const { rerender } = render(<ResultCards {...props} />)
  const detail = screen.getByRole('region', { name: '商品详情结果' })
  expect(within(detail).queryByRole('button', { name: '查看本次订单' })).not.toBeInTheDocument()
  expect(within(detail).getByRole('button', { name: '查看最新商品详情' })).toBeVisible()
  rerender(<ResultCards {...props} purchaseOrderLinks={{ [productId]: fact.order_id }} />)
  expect(within(detail).queryByRole('button', { name: '查看最新商品详情' })).not.toBeInTheDocument()
  within(detail).getByRole('button', { name: '查看本次订单' }).click()
  expect(open).toHaveBeenCalledExactlyOnceWith(fact.order_id)
})
