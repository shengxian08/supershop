// Synthetic fixtures only; never imported by production code.
import { detailFixture, fulfillmentFixture } from './fulfillmentFixtures'
const { order_id, order_no, currency, total_amount_minor, created_at } = detailFixture.order
export const dispatchProposalFixture = {
  proposal_id: '30000000-0000-4000-8000-000000000001', client_request_id: '40000000-0000-4000-8000-000000000001', digest: 'd'.repeat(64),
  input: { order_id, carrier: '测试快递', tracking_number: 'TEST-001' },
  order: { order_id, order_no, status: 'paid' as const, currency, total_amount_minor, created_at, items: detailFixture.order.items.map(({ product_id, sku, name, quantity, unit_price_minor, line_total_minor, currency }) => ({ product_id, sku, name, quantity, unit_price_minor, line_total_minor, currency })) },
  status: 'pending' as const, created_at, expires_at: new Date(Date.parse(created_at) + 900000).toISOString(), finished_at: null, result: null,
}
export const appliedDispatchFixture = { ...dispatchProposalFixture, status: 'applied' as const, finished_at: dispatchProposalFixture.created_at, result: fulfillmentFixture }
