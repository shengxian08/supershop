import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import { ResultCards } from './ResultCards'
import { parsePresentation } from '../api/presentation'
import { customerProduct, customerOrdersData, quoteData, taskSnapshot } from '../test/customerTaskFixtures'

it('opens quote product details directly and preserves the composer draft', async () => {
  const fill = vi.fn(), open = vi.fn(), user = userEvent.setup()
  render(<ResultCards presentation={parsePresentation(taskSnapshot('purchase_quote', quoteData))} fill={fill} disabled={false} onBusinessAction={open} />)
  await user.click(screen.getByRole('button', { name: '查看商品详情' }))
  expect(open).toHaveBeenCalledWith({ kind: 'navigate', target: 'shop', entity_id: customerProduct.product_id })
  expect(fill).not.toHaveBeenCalled()
})
it('opens a product through the shared read-only action without generating a chat message', async () => {
  const fill = vi.fn(), open = vi.fn(), user = userEvent.setup()
  render(<ResultCards presentation={parsePresentation(taskSnapshot('product_search', { items: [{ ...customerProduct, images: [] }], has_more: false, next_offset: null }))} fill={fill} disabled={false} onBusinessAction={open} />)
  await user.click(screen.getByRole('button', { name: '查看商品详情' }))
  expect(open).toHaveBeenCalledWith({ kind: 'navigate', target: 'shop', entity_id: customerProduct.product_id })
  expect(fill).not.toHaveBeenCalled()
})
it('keeps ordinary order and logistics viewing out of the composer', async () => {
  const fill = vi.fn(), open = vi.fn(), user = userEvent.setup()
  render(<ResultCards presentation={parsePresentation(taskSnapshot('customer_orders', { ...customerOrdersData, intent: 'tracking' }))} fill={fill} disabled={false} onBusinessAction={open} />)
  await user.click(screen.getByRole('button', { name: '查看物流' }))
  expect(open).toHaveBeenCalledWith({ kind: 'navigate', target: 'purchases', entity_id: customerOrdersData.items[0].order_id })
  expect(fill).not.toHaveBeenCalled()
})
it('routes a customer order with its verified ID rather than an ordinal or order number', async () => {
  const fill = vi.fn(), open = vi.fn(), user = userEvent.setup()
  render(<ResultCards presentation={parsePresentation(taskSnapshot('customer_orders', customerOrdersData))} fill={fill} disabled={false} onBusinessAction={open} />)
  await user.click(screen.getByRole('button', { name: '查看订单详情' }))
  expect(open).toHaveBeenCalledWith({ kind: 'navigate', target: 'purchases', entity_id: customerOrdersData.items[0].order_id })
  expect(fill).not.toHaveBeenCalled()
})
