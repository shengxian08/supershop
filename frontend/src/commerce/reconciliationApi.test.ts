import { describe, expect, it } from 'vitest'
import { parseEntryPage, parseReconciliationConfig, parseReconciliationEntry, parseReconciliationPage } from './reconciliationApi'

const entry = { ordinal: 1, kind: 'refund', issue: 'missing_local', trade_no: 'external-payment', refund_no: 'external-refund', order_no: null, payment_id: null, refund_id: null, order_id: null,
  channel_amount_minor: 200, local_amount_minor: null, channel_state: 'PROCESSING', local_state: null, occurred_at: '2026-09-12T02:00:00+08:00', local_occurred_at: null, fee_minor: -1 }
describe('trade bill response boundary', () => {
  it('keeps integer currency and negative refund fees', () => {
    expect(parseReconciliationEntry(entry).fee_minor).toBe(-1)
    expect(parseReconciliationEntry(entry).channel_amount_minor).toBe(200)
  })
  it.each([{ raw_tool_result: 'private' }, { channel_amount_minor: 1.5 }, { channel_amount_minor: Number.MAX_SAFE_INTEGER + 1 }, { payment_id: '20000000-0000-4000-8000-000000000001' }, { occurred_at: '2026-02-30T02:00:00Z' }])('rejects unsafe or inconsistent entry %j', change => {
    expect(() => parseReconciliationEntry({ ...entry, ...change })).toThrow()
  })
  it('rejects backward cursors and inconsistent page completion', () => {
    expect(() => parseEntryPage({ items: [entry, entry], has_more: false, next_cursor: null })).toThrow()
    expect(() => parseReconciliationPage({ items: [], has_more: true, next_cursor: null })).toThrow()
  })
  it('requires actual calendar dates and server timezone', () => {
    const config = { enabled: true, min_bill_date: '2026-06-13', max_bill_date: '2026-09-12', timezone: 'Asia/Shanghai' }
    expect(parseReconciliationConfig(config)).toEqual(config)
    expect(() => parseReconciliationConfig({ ...config, max_bill_date: '2026-02-30' })).toThrow()
    expect(() => parseReconciliationConfig({ ...config, timezone: 'UTC' })).toThrow()
  })
})
