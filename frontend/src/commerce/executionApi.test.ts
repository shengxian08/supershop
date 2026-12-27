import { expect, it } from 'vitest'
import { parseStepPage } from './executionApi'

import { runId, stepFixture, stepPage } from './executionFixtures'

it('parses bounded typed snapshots and rejects wrong ownership, raw data and cursor mismatches', () => {
  expect(parseStepPage(stepPage, runId, 0).items[0].display.input[0].value).toBe('白底耳机主图')
  for (const change of [{ version: 2 }, { run_id: 'other' }, { items: [stepFixture, stepFixture] }, { has_more: true }, { raw_arguments: {} }, { next_after: 2 }, { access_role: 'owner' }]) expect(() => parseStepPage({ ...stepPage, ...change }, runId, 0)).toThrow()
  for (const change of [{ sequence: 1 }, { tool_name: 'injected' }, { status: 'running' }, { error: 'PRIVATE_ERROR' }, { duration_ms: -1 }, { display: { ...stepFixture.display, raw: 'PRIVATE' } }, { display: { ...stepFixture.display, input: [{ key: 'password', value: 'PRIVATE', currency: null }] } }]) expect(() => parseStepPage({ ...stepPage, items: [{ ...stepFixture, ...change }] }, runId, 0)).toThrow()
  expect(() => parseStepPage(stepPage, runId, 2)).toThrow()
})

it('accepts only named safe dialogue and effective-condition diagnostics', () => {
  const data = { ...stepPage, items: [{ ...stepFixture, tool_name: 'list_customer_orders', display: { ...stepFixture.display,
    proposal: null, input: [{ key: 'intent', value: 'tracking', currency: null }, { key: 'query_reused', value: true, currency: null }],
  } }] }
  expect(parseStepPage(data, runId, 0).items[0].display.input[1].value).toBe(true)
})

it('accepts safe exact merchant-order trace fields and rejects customer private fields', () => {
  const data = { ...stepPage, access_role: 'catalog_manager', items: [{ ...stepFixture, tool_name: 'get_managed_order', display: {
    ...stepFixture.display, proposal: null, input: [{ key: 'order_no', value: 'ORDER-1', currency: null }],
    output: [{ fields: [{ key: 'order_id', value: runId, currency: null }, { key: 'shipment_status', value: 'in_transit', currency: null },
      { key: 'carrier', value: 'Express', currency: null }, { key: 'tracking_number', value: 'TRACK1', currency: null }] },
    { fields: [{ key: 'unit_price_minor', value: 19900, currency: 'CNY' }, { key: 'line_total_minor', value: 19900, currency: 'CNY' }] }],
  } }] }
  expect(parseStepPage(data, runId, 0).items[0].tool_name).toBe('get_managed_order')
  for (const key of ['shipping', 'phone', 'customer_id', 'transaction_id', 'review_note']) {
    const bad = structuredClone(data)
    bad.items[0].display.input.push({ key, value: 'PRIVATE', currency: null })
    expect(() => parseStepPage(bad, runId, 0)).toThrow()
  }
})

it('parses manager refund facts with nullable lookup identifiers and rejects private fields', () => {
  const refund = '10000000-0000-4000-8000-000000000001'
  const data = { ...stepPage, access_role: 'catalog_manager', items: [{ ...stepFixture, tool_name: 'get_managed_refund', display: {
    input: [{ key: 'refund_id', value: refund, currency: null }, { key: 'order_no', value: null, currency: null }],
    output: [{ fields: [{ key: 'refund_id', value: refund, currency: null }, { key: 'case_id', value: refund, currency: null },
      { key: 'state', value: 'review', currency: null }, { key: 'submitted', value: true, currency: null },
      { key: 'recovery_available', value: true, currency: null }, { key: 'requires_confirmation', value: true, currency: null },
      { key: 'case_status', value: 'review', currency: null }, { key: 'order_status', value: 'refund_pending', currency: null },
      { key: 'amount_minor', value: 12900, currency: 'CNY' }] }], presentation: null, proposal: null, truncated: false,
  } }] }
  expect(parseStepPage(data, runId, 0).items[0].tool_name).toBe('get_managed_refund')
  const byOrder = structuredClone(data)
  byOrder.items[0].display.input[0].value = null
  byOrder.items[0].display.input[1].value = 'ORDER-1'
  expect(parseStepPage(byOrder, runId, 0).items[0].display.input[0].value).toBeNull()
  for (const key of ['transaction_id', 'review_reason', 'notification_body']) {
    const unsafe = structuredClone(data)
    unsafe.items[0].display.output[0].fields.push({ key, value: 'PRIVATE', currency: null })
    expect(() => parseStepPage(unsafe, runId, 0)).toThrow()
  }
})
