// Synthetic payment operations, never imported by production components.
export const managedPaymentFixture = {
  payment_id: '51000000-0000-4000-8000-000000000001', order_id: '52000000-0000-4000-8000-000000000001', order_no: 'REVIEW-TEST-001',
  state: 'review' as const, order_status: 'pending_payment' as const, amount_minor: 29900, currency: 'CNY' as const, reservation_status: 'held' as const,
  transaction_id: null, created_at: new Date(Date.now() - 3600000).toISOString(), expires_at: new Date(Date.now() - 2700000).toISOString(), updated_at: new Date(Date.now() - 600000).toISOString(),
  failure_code: 'PAYMENT_REVIEW_REQUIRED' as const, submitted: true, cancel_requested: false, provider_matches: true, recheck_pending: false, next_recheck_at: null,
}
export const paymentRecheckFixture = {
  operation_id: '53000000-0000-4000-8000-000000000001', client_request_id: '54000000-0000-4000-8000-000000000001', payment_id: managedPaymentFixture.payment_id,
  reason: '核实合成订单支付结果', status: 'queued' as const, outcome: null, payment_state: null, observed_state: null, failure_code: null,
  created_at: new Date().toISOString(), started_at: null, finished_at: null,
}
export const resolvedRecheckFixture = { ...paymentRecheckFixture, status: 'succeeded' as const, outcome: 'paid' as const, payment_state: 'paid' as const, observed_state: 'paid' as const, started_at: paymentRecheckFixture.created_at, finished_at: paymentRecheckFixture.created_at }
export const managedDetailFixture = { payment: managedPaymentFixture, rechecks: [] }
