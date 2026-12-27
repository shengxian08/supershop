import { expect, it } from 'vitest'
import { currentShipment } from './purchaseState'
import type { VerifiedOrderFact } from './purchaseState'
import type { OrderTracking } from '../api/presentation'

const snapshot: NonNullable<OrderTracking['shipment']> = { carrier: '承运商', tracking_number: 'TRACK-1', status: 'in_transit', latest_event: { description: '已离开发货仓', location: '上海', occurred_at: '2026-10-22T01:00:00Z' }, estimated_delivery_at: null }
const fact: VerifiedOrderFact = { order_id: 'order', order_no: 'EC-ORDER', status: 'shipped', product_ids: [], fulfillment: { order_id: 'order', shipment: null, events: [] } }
const shipped: VerifiedOrderFact = { ...fact, fulfillment: { order_id: 'order', shipment: { shipment_id: 'shipment', carrier: '承运商', tracking_number: 'TRACK-1', status: 'label_created', source: 'merchant_recorded', created_at: '2026-10-22T00:00:00Z', updated_at: '2026-10-22T00:00:00Z' }, events: [{ operation: 'dispatch', occurred_at: '2026-10-22T00:00:00Z' }] } }

it('does not erase existing carrier logistics when no manual fulfillment record exists', () => {
  expect(currentShipment(fact, snapshot)).toEqual(snapshot)
})

it.each(['in_transit', 'out_for_delivery', 'delivered', 'exception'] as const)('preserves existing %s carrier progress instead of replacing it with a dispatch label', status => {
  const existing = { ...snapshot, status }
  expect(currentShipment(shipped, existing)).toEqual(existing)
})

it('fills missing logistics using verified merchant facts and updates to confirmed delivery', () => {
  expect(currentShipment(shipped, null)?.tracking_number).toBe('TRACK-1')
  const delivered: VerifiedOrderFact = { ...shipped, status: 'delivered', fulfillment: { ...shipped.fulfillment!, shipment: { ...shipped.fulfillment!.shipment!, status: 'delivered', source: 'customer_confirmed' }, events: [{ operation: 'receive', occurred_at: '2026-10-22T02:00:00Z' }] } }
  expect(currentShipment(delivered, snapshot)?.status).toBe('delivered')
})
