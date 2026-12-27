// Synthetic test fixtures, never imported by production components.
import { orderFixture } from './purchasingFixtures'
import type { FulfillmentView, MerchantOrderDetail } from './fulfillmentApi'
export const fulfillmentFixture: FulfillmentView = { order_id: orderFixture.order_id, shipment: { shipment_id: '20000000-0000-4000-8000-000000000001', carrier: '测试快递', tracking_number: 'TEST-001', status: 'label_created', source: 'merchant_recorded', created_at: orderFixture.created_at, updated_at: orderFixture.created_at }, events: [{ operation: 'dispatch', occurred_at: orderFixture.created_at }] }
export const receivedFixture: FulfillmentView = { ...fulfillmentFixture, shipment: { ...fulfillmentFixture.shipment!, status: 'delivered', source: 'customer_confirmed' }, events: [...fulfillmentFixture.events, { operation: 'receive', occurred_at: orderFixture.created_at }] }
export const detailFixture: MerchantOrderDetail = { order: { ...orderFixture, status: 'paid' }, fulfillment: { order_id: orderFixture.order_id, shipment: null, events: [] } }
export const merchantSummary = { order_id: orderFixture.order_id, order_no: orderFixture.order_no, status: 'paid' as const, currency: 'CNY', total_amount_minor: 19800, created_at: orderFixture.created_at }
