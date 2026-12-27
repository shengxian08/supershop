import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import { parseOrder } from './purchasingApi'
import { parseMerchantDetail, parseMerchantPage, createFulfillmentApi } from './fulfillmentApi'
import { fulfillmentFixture, detailFixture, merchantSummary } from './fulfillmentFixtures'
import { MerchantFulfillment } from './Fulfillment'
import { createCommerceApi } from './api'
import { parsePresentation } from '../api/presentation'

it.each(['refund_pending', 'refunded'] as const)('preserves original shipping facts for %s while removing dispatch controls', async status => {
  const order = { ...detailFixture.order, status }, detail = { order, fulfillment: fulfillmentFixture }, summary = { ...merchantSummary, status }
  expect(parseOrder(order).status).toBe(status)
  expect(parseMerchantDetail(detail).fulfillment.shipment).toEqual(fulfillmentFixture.shipment)
  expect(parseMerchantPage({ items: [summary], has_more: false, next_cursor: null }).items[0].status).toBe(status)
  const api = { ...createFulfillmentApi(createCommerceApi()), orders: vi.fn().mockResolvedValue({ items: [summary], has_more: false, next_cursor: null }), detail: vi.fn().mockResolvedValue(detail) }
  render(<MerchantFulfillment api={api} active onForbidden={vi.fn()} />)
  await userEvent.click(await screen.findByRole('button', { name: `查看履约详情 · ${order.order_no}` }))
  expect((await screen.findAllByText(status === 'refunded' ? '已退款' : '退款处理中')).length).toBeGreaterThan(0)
  expect(screen.queryByLabelText('承运商')).not.toBeInTheDocument(); expect(screen.queryByRole('button', { name: '确认登记发货' })).not.toBeInTheDocument()
  expect(parsePresentation({ version: 1, truncated: false, blocks: [{ kind: 'order_status', data: { order_no: order.order_no, status, shipment: null } }] })!.blocks[0].data).toMatchObject({ status })
})
