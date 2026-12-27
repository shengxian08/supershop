// Synthetic HTTP refund operations; never imported by production components.
export const managedRefundFixture = {
  refund_id: '61000000-0000-4000-8000-000000000001', case_id: '62000000-0000-4000-8000-000000000001', order_id: '63000000-0000-4000-8000-000000000001', order_no: 'REFUND-TEST-001',
  state: 'review' as const, case_status: 'review' as const, order_status: 'refund_pending', amount_minor: 29900, currency: 'CNY' as const,
  created_at: '2026-09-12T10:00:00Z', updated_at: '2026-09-12T11:00:00Z', failure_code: 'REFUND_REVIEW_REQUIRED' as const,
  submitted: true, provider_matches: true, recheck_pending: false, next_recheck_at: null, notification_pending: 1, notification_failed: 1, last_notification_at: '2026-09-12T11:00:00Z', needs_attention: true,
}
export const refundRecheckFixture = {
  operation_id: '64000000-0000-4000-8000-000000000001', client_request_id: '65000000-0000-4000-8000-000000000001', refund_id: managedRefundFixture.refund_id,
  reason: '核实合成订单退款结果', status: 'queued' as const, outcome: null, refund_state: null, observed_state: null, failure_code: null,
  created_at: '2026-09-12T11:00:00Z', started_at: null, finished_at: null,
}
export const resolvedRecheckFixture = { ...refundRecheckFixture, status: 'succeeded' as const, outcome: 'refunded' as const, refund_state: 'succeeded' as const, observed_state: 'succeeded' as const, started_at: refundRecheckFixture.created_at, finished_at: refundRecheckFixture.created_at }
export const refundNotificationFixture = {
  notification_id: '66000000-0000-4000-8000-000000000001', status: 'pending' as const, hint: 'succeeded' as const, attempts: 1, failure_code: null,
  created_at: '2026-09-12T10:00:00Z', updated_at: '2026-09-12T11:00:00Z', next_attempt_at: '2026-09-12T11:01:00Z',
}
export const managedDetailFixture = { refund: managedRefundFixture, rechecks: [], rechecks_has_more: false, notifications: [], notifications_has_more: false }
