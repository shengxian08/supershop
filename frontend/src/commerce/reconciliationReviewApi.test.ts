import { describe, expect, it } from 'vitest'
import type { CommerceApi } from './api'
import { createReconciliationReviewApi, parseBillReviewDetail, parseBillReviewQueue, parseBillReviewReceipt } from './reconciliationReviewApi'

const report = '20000000-0000-4000-8000-000000000001'
const requestId = '20000000-0000-4000-8000-000000000002'
const time = '2026-09-12T12:00:00+08:00'
const entry = { ordinal: 1, kind: 'payment', issue: 'missing_local', trade_no: 'original-trade', refund_no: null, order_no: null, payment_id: null, refund_id: null, order_id: null, channel_amount_minor: 200, local_amount_minor: null, channel_state: 'SUCCESS', local_state: null, occurred_at: time, local_occurred_at: null, fee_minor: 1 }
const item = { reconciliation_id: report, bill_date: '2026-09-12', entry, review: { case_id: null, state: 'unreviewed', version: 0, created_at: null, updated_at: null } }
const event = { version: 1, client_request_id: requestId, action: 'begin', before_state: 'unreviewed', after_state: 'in_progress', note: '开始核查', actor_subject: 'merchant', created_at: time }
const current = { item: { ...item, review: { case_id: report, state: 'recorded', version: 2, created_at: time, updated_at: time } }, events: [{ ...event, version: 2, client_request_id: report, action: 'record', before_state: 'in_progress', after_state: 'recorded', note: '核查结论' }, event], has_more: false, next_cursor: null }
const receipt = { event, current, replayed: true }

describe('bill review boundary', () => {
  it('accepts legacy bill facts with no case and preserves original event versus current state', () => {
    expect(parseBillReviewDetail({ item, events: [], has_more: false, next_cursor: null }).item.review.version).toBe(0)
    const parsed = parseBillReviewReceipt(receipt)
    expect(parsed.event.version).toBe(1)
    expect(parsed.current.item.review.version).toBe(2)
    expect(parsed.current.item.entry.channel_amount_minor).toBe(200)
  })
  it.each([
    { review: { ...item.review, version: 1 } },
    { entry: { ...entry, issue: 'matched' } },
    { bill_date: '2026-02-30' },
    { raw_result: 'private' },
  ])('rejects invalid queue item %j', patch => {
    expect(() => parseBillReviewQueue({ items: [{ ...item, ...patch }], has_more: false, next_cursor: null })).toThrow()
  })
  it.each([
    { events: [event] },
    { events: [current.events[0], { ...event, after_state: 'recorded' }] },
    { events: [current.events[0], { ...event, note: 'secret\ntext' }] },
    { events: [current.events[0], { ...event, note: '  starts with spaces' }] },
    { events: [current.events[0], current.events[0]] },
    { has_more: true, next_cursor: 1 },
  ])('rejects inconsistent event history %j', patch => {
    expect(() => parseBillReviewDetail({ ...current, ...patch })).toThrow()
  })
  it('rejects a receipt event that conflicts with the current immutable history', () => {
    expect(() => parseBillReviewReceipt({ ...receipt, event: { ...event, note: 'changed event' } })).toThrow()
    expect(() => parseBillReviewReceipt({ ...receipt, event: { ...event, version: 3 } })).toThrow()
  })
  it('requires canonical, progressing queue cursors and unique entries', () => {
    expect(() => parseBillReviewQueue({ items: [item, item], has_more: false, next_cursor: null })).toThrow()
    expect(() => parseBillReviewQueue({ items: [item], has_more: true, next_cursor: `${report}:01` })).toThrow()
  })
  it('binds write and recovery results to the original target and complete command', async () => {
    const paths: string[] = [], bodies: unknown[] = []
    let response: unknown = receipt
    const request: CommerceApi['request'] = async (path, parse, _signal, _method, body) => {
      paths.push(path); bodies.push(body); return parse(response)
    }
    const api = createReconciliationReviewApi({ request })
    const pending = { target: { reportId: report, ordinal: 1 }, input: { client_request_id: requestId, expected_version: 0, action: 'begin' as const, note: '开始核查' } }
    expect((await api.submit(pending)).event.version).toBe(1)
    expect(bodies[0]).toEqual(pending.input)
    expect((await api.recover(pending)).current.item.review.version).toBe(2)
    expect(paths[1]).toContain(`/requests/${requestId}`)
    response = { ...receipt, current: { ...current, item: { ...current.item, entry: { ...entry, ordinal: 2 } } } }
    await expect(api.recover(pending)).rejects.toThrow()
    response = receipt
    await expect(api.submit({ ...pending, input: { ...pending.input, note: 'other note' } })).rejects.toThrow()
  })
})
