import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import { CommerceError, createCommerceApi } from './api'
import { createPaymentReviewApi } from './paymentReviewApi'
import { PaymentReviews } from './PaymentReviews'
import type { PaymentReviewApi, PaymentReviewRecovery } from './paymentReviewApi'
import { managedPaymentFixture as payment, paymentRecheckFixture as operation, resolvedRecheckFixture as resolved } from './paymentReviewFixtures'
function setup() {
  const api: PaymentReviewApi = {
    list: vi.fn().mockResolvedValue({ items: [payment], has_more: false, next_cursor: null }), detail: vi.fn().mockResolvedValue({ payment, rechecks: [] }),
    submit: vi.fn().mockImplementation(async (_id, input) => ({ ...operation, ...input })), recheck: vi.fn().mockResolvedValue(operation),
  }
  return { api, recovery: new Map<string, PaymentReviewRecovery>(), onForbidden: vi.fn() }
}
it('defaults to all statuses and shows order products in both list and detail', async () => {
  const props = setup(), user = userEvent.setup()
  const products = [{ product_id: '71000000-0000-4000-8000-000000000001', sku: 'CUP', name: '随行保温杯', quantity: 2, images: [{ asset_id: '72000000-0000-4000-8000-000000000001', alt: '保温杯商品图片' }] }]
  const value = { ...payment, products }
  vi.mocked(props.api.list).mockResolvedValue({ items: [value], has_more: false, next_cursor: null })
  vi.mocked(props.api.detail).mockResolvedValue({ payment: value, rechecks: [] })
  render(<PaymentReviews {...props} />)
  expect(screen.getByLabelText('筛选支付状态')).toHaveValue('all')
  await screen.findByRole('img', { name: '保温杯商品图片' })
  expect(props.api.list).toHaveBeenCalledWith('all', null, expect.any(AbortSignal))
  expect(screen.getByText('数量 × 2')).toBeVisible()
  await user.click(screen.getByRole('button', { name: `查看核查详情 · ${payment.order_no}` }))
  const dialog = screen.getByRole('dialog', { name: '支付详情与核查记录' })
  expect(await within(dialog).findByRole('img', { name: '保温杯商品图片' })).toHaveAttribute('src', `/storefront/products/${products[0].product_id}/images/${products[0].images[0].asset_id}`)
  expect(within(dialog).getByText('数量 × 2')).toBeVisible()
  expect(props.api.submit).not.toHaveBeenCalled()
})
async function open(props: ReturnType<typeof setup>) {
  const user = userEvent.setup(), view = render(<PaymentReviews {...props} />)
  await user.click(await screen.findByRole('button', { name: `查看核查详情 · ${payment.order_no}` }))
  await screen.findByLabelText('核查原因')
  return { user, view }
}
it('requires a valid explicit reason and only submits a query request', async () => {
  const props = setup(), { user } = await open(props)
  expect(screen.getByText('原支付仍需核实，请核对渠道交易、订单与库存状态。')).toBeInTheDocument()
  expect(screen.queryByText(/联系商家/)).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: '提交支付核查' })).toBeDisabled()
  fireEvent.change(screen.getByLabelText('核查原因'), { target: { value: 'A\nB' } })
  expect(screen.getByRole('button', { name: '提交支付核查' })).toBeDisabled()
  fireEvent.change(screen.getByLabelText('核查原因'), { target: { value: '  核实  渠道支付结果  ' } })
  expect(props.api.submit).not.toHaveBeenCalled()
  await user.click(screen.getByRole('button', { name: '提交支付核查' }))
  await waitFor(() => expect(props.api.submit).toHaveBeenCalledTimes(1))
  expect(vi.mocked(props.api.submit).mock.calls[0][1]).toEqual({ client_request_id: expect.any(String), reason: '核实 渠道支付结果' })
  expect(screen.queryByRole('button', { name: /退款|强制到账|付款码/ })).not.toBeInTheDocument()
})
it.each([
  { provider_matches: false }, { state: 'paid' as const }, { recheck_pending: true }, { next_recheck_at: new Date(Date.now() + 60000).toISOString() },
])('reads details while disallowing ineligible query %#', async change => {
  const props = setup(); vi.mocked(props.api.detail).mockResolvedValue({ payment: { ...payment, ...change }, rechecks: [] })
  const user = userEvent.setup(); render(<PaymentReviews {...props} />)
  await user.click(await screen.findByRole('button', { name: `查看核查详情 · ${payment.order_no}` }))
  await screen.findByRole('heading', { name: '支付详情与核查记录' })
  expect(screen.queryByRole('button', { name: '提交支付核查' })).not.toBeInTheDocument(); expect(props.api.submit).not.toHaveBeenCalled()
})
it('unknown submit survives remount and uses GET 404 then the original UUID and reason', async () => {
  const props = setup(); vi.mocked(props.api.submit).mockRejectedValueOnce(new CommerceError())
  const { user, view } = await open(props); await user.type(screen.getByLabelText('核查原因'), operation.reason); await user.click(screen.getByRole('button', { name: '提交支付核查' }))
  await screen.findByRole('button', { name: '查询并恢复原核查请求' }); const original = vi.mocked(props.api.submit).mock.calls[0][1]; view.unmount()
  vi.mocked(props.api.list).mockResolvedValue({ items: [], has_more: false, next_cursor: null }); vi.mocked(props.api.recheck).mockRejectedValue(new CommerceError(404, 'PAYMENT_NOT_FOUND'))
  render(<PaymentReviews {...props} />); await user.click(await screen.findByRole('button', { name: '查询并恢复原核查请求' }))
  await waitFor(() => expect(props.api.submit).toHaveBeenCalledTimes(2)); expect(vi.mocked(props.api.submit).mock.calls[1][1]).toEqual(original)
  expect(vi.mocked(props.api.recheck).mock.invocationCallOrder[0]).toBeLessThan(vi.mocked(props.api.submit).mock.invocationCallOrder[1])
})
it.each(['queued', 'succeeded'] as const)('recovering existing %s request never POSTs again', async status => {
  const props = setup(), user = userEvent.setup(); props.recovery.set(payment.payment_id, { paymentId: payment.payment_id, input: { client_request_id: operation.client_request_id, reason: operation.reason } })
  vi.mocked(props.api.recheck).mockResolvedValue(status === 'queued' ? operation : resolved)
  render(<PaymentReviews {...props} />); await user.click(await screen.findByRole('button', { name: '查询并恢复原核查请求' }))
  await waitFor(() => expect(props.recovery.size).toBe(0)); expect(props.api.submit).not.toHaveBeenCalled()
  await screen.findByRole('region', { name: '本次核查请求' })
})
it('failed recovery GET never generates another UUID or drops metadata', async () => {
  const props = setup(), user = userEvent.setup(), original = { paymentId: payment.payment_id, input: { client_request_id: operation.client_request_id, reason: operation.reason } }
  props.recovery.set(payment.payment_id, original); vi.mocked(props.api.recheck).mockRejectedValue(new CommerceError(503))
  render(<PaymentReviews {...props} />); await user.click(await screen.findByRole('button', { name: '查询并恢复原核查请求' }))
  await screen.findByRole('alert'); expect(props.recovery.get(payment.payment_id)).toEqual(original); expect(props.api.submit).not.toHaveBeenCalled()
})
it.each([409, 429])('definitive POST non-admission %s releases only its pending request and refreshes current state', async status => {
  const props = setup(), { user } = await open(props)
  vi.mocked(props.api.submit).mockRejectedValue(new CommerceError(status, status === 429 ? 'PURCHASE_CAPACITY' : 'PAYMENT_REVIEW_REQUIRED'))
  await user.type(screen.getByLabelText('核查原因'), operation.reason)
  await user.click(screen.getByRole('button', { name: '提交支付核查' }))
  await waitFor(() => expect(props.recovery.size).toBe(0))
  expect(screen.queryByRole('button', { name: '查询并恢复原核查请求' })).not.toBeInTheDocument()
  await waitFor(() => expect(vi.mocked(props.api.detail).mock.calls.length).toBeGreaterThan(1))
  await waitFor(() => expect(vi.mocked(props.api.list).mock.calls.length).toBeGreaterThan(1))
  expect(screen.getByRole('button', { name: '提交支付核查' })).toBeEnabled()
})
it.each([408, 503])('ambiguous POST status %s retains the exact original recovery', async status => {
  const props = setup(), { user } = await open(props); vi.mocked(props.api.submit).mockRejectedValue(new CommerceError(status))
  await user.type(screen.getByLabelText('核查原因'), operation.reason); await user.click(screen.getByRole('button', { name: '提交支付核查' }))
  await screen.findByRole('button', { name: '查询并恢复原核查请求' }); expect(props.recovery.size).toBe(1)
})
it.each([['read', 404], ['submit', 409]] as const)('real proxy HTML %s %s preserves uncertain payment recheck identity', async (stage, status) => {
  const props = setup(), original = { paymentId: payment.payment_id, input: { client_request_id: operation.client_request_id, reason: operation.reason } }
  props.recovery.set(payment.payment_id, original)
  const fetcher = vi.fn<typeof fetch>(async input => String(input).endsWith(operation.client_request_id) ? stage === 'read' ? new Response('<html>proxy error</html>', { status }) : new Response(JSON.stringify({ error: { code: 'PAYMENT_NOT_FOUND' } }), { status: 404 }) : new Response('<html>proxy error</html>', { status }))
  const real = createPaymentReviewApi(createCommerceApi({ fetcher, csrf: 'c'.repeat(43) })); props.api.recheck = real.recheck; props.api.submit = real.submit
  render(<PaymentReviews {...props} />); await userEvent.click(await screen.findByRole('button', { name: '查询并恢复原核查请求' })); await screen.findByRole('alert')
  expect(fetcher).toHaveBeenCalledTimes(stage === 'read' ? 1 : 2); expect(props.recovery.get(payment.payment_id)).toBe(original)
})
it('a payment settled before POST refreshes as paid and does not block a different review payment', async () => {
  const props = setup(), second = { ...payment, payment_id: operation.operation_id, order_no: 'REVIEW-TEST-002' }
  vi.mocked(props.api.list).mockResolvedValue({ items: [payment, second], has_more: false, next_cursor: null })
  const { user } = await open(props)
  vi.mocked(props.api.detail).mockImplementation(async id => ({ payment: id === payment.payment_id ? { ...payment, state: 'paid' } : second, rechecks: [] }))
  vi.mocked(props.api.submit).mockRejectedValueOnce(new CommerceError(409, 'PAYMENT_REVIEW_REQUIRED'))
  await user.type(screen.getByLabelText('核查原因'), operation.reason); await user.click(screen.getByRole('button', { name: '提交支付核查' }))
  await screen.findByText('仅“待核实”的支付可提交核查。'); expect(props.recovery.size).toBe(0)
  await user.click(screen.getByRole('button', { name: `查看核查详情 · ${second.order_no}` }))
  await user.type(await screen.findByLabelText('核查原因'), '核实另一笔支付')
  expect(screen.getByRole('button', { name: '提交支付核查' })).toBeEnabled()
  expect(props.api.recheck).not.toHaveBeenCalled()
})
it('a recovery GET 409 remains unknown and cannot be mistaken for POST non-admission', async () => {
  const props = setup(), user = userEvent.setup(), original = { paymentId: payment.payment_id, input: { client_request_id: operation.client_request_id, reason: operation.reason } }
  props.recovery.set(payment.payment_id, original); vi.mocked(props.api.recheck).mockRejectedValue(new CommerceError(409, 'PAYMENT_CONFLICT'))
  render(<PaymentReviews {...props} />); await user.click(await screen.findByRole('button', { name: '查询并恢复原核查请求' }))
  await screen.findByRole('alert'); expect(props.recovery.get(payment.payment_id)).toEqual(original); expect(props.api.submit).not.toHaveBeenCalled()
})
it('unmount aborts queued detail reads and uncertain writes without accepting late responses', async () => {
  const props = setup(); let finish!: (value: typeof operation) => void
  vi.mocked(props.api.submit).mockImplementation(() => new Promise(resolve => { finish = resolve }))
  const { user, view } = await open(props); await user.type(screen.getByLabelText('核查原因'), operation.reason); await user.click(screen.getByRole('button', { name: '提交支付核查' }))
  const signal = vi.mocked(props.api.submit).mock.calls[0][2]!; view.unmount(); expect(signal.aborted).toBe(true)
  await act(async () => finish(operation)); expect(props.recovery.size).toBe(1)
})
it('403 removes details and clears the identity recovery state', async () => {
  const props = setup(), { user } = await open(props)
  props.recovery.set(payment.payment_id, { paymentId: payment.payment_id, input: { client_request_id: operation.client_request_id, reason: operation.reason } })
  vi.mocked(props.api.detail).mockRejectedValue(new CommerceError(403, 'PURCHASE_FORBIDDEN'))
  await user.click(screen.getByRole('button', { name: '刷新支付详情' })); await waitFor(() => expect(props.onForbidden).toHaveBeenCalled())
  expect(props.recovery.size).toBe(0); expect(screen.queryByLabelText('核查原因')).not.toBeInTheDocument()
})
it('pagination and state filters preserve unknown metadata and use the server cursor', async () => {
  const props = setup(), user = userEvent.setup()
  props.recovery.set(payment.payment_id, { paymentId: payment.payment_id, input: { client_request_id: operation.client_request_id, reason: operation.reason } })
  vi.mocked(props.api.list).mockResolvedValueOnce({ items: [payment], has_more: true, next_cursor: payment.payment_id }).mockResolvedValue({ items: [], has_more: false, next_cursor: null })
  render(<PaymentReviews {...props} />); await user.click(await screen.findByRole('button', { name: '下一页支付' }))
  await waitFor(() => expect(props.api.list).toHaveBeenLastCalledWith('all', payment.payment_id, expect.any(AbortSignal)))
  await user.selectOptions(screen.getByLabelText('筛选支付状态'), 'all')
  await waitFor(() => expect(props.api.list).toHaveBeenLastCalledWith('all', null, expect.any(AbortSignal)))
  expect(screen.getByRole('button', { name: '查询并恢复原核查请求' })).toBeEnabled(); expect(props.recovery.size).toBe(1)
})
it('only polls visible active details, cancels hidden reads and renders the authenticated outcome', async () => {
  vi.useFakeTimers(); const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible')
  try {
    const props = setup(); vi.mocked(props.api.detail).mockResolvedValue({ payment: { ...payment, recheck_pending: true }, rechecks: [operation] })
    render(<PaymentReviews {...props} />); await act(async () => {})
    fireEvent.click(screen.getByRole('button', { name: `查看核查详情 · ${payment.order_no}` })); await act(async () => {})
    expect(props.api.detail).toHaveBeenCalledTimes(1)
    await act(async () => { await vi.advanceTimersByTimeAsync(2000) }); expect(props.api.detail).toHaveBeenCalledTimes(2)
    const signal = vi.mocked(props.api.detail).mock.calls[1][1]!
    visibility.mockReturnValue('hidden'); fireEvent(document, new Event('visibilitychange'))
    expect(signal.aborted).toBe(true); await act(async () => { await vi.advanceTimersByTimeAsync(6000) }); expect(props.api.detail).toHaveBeenCalledTimes(2)
    vi.mocked(props.api.detail).mockResolvedValue({ payment: { ...payment, state: 'paid', recheck_pending: false, reservation_status: 'consumed' }, rechecks: [resolved] })
    visibility.mockReturnValue('visible'); fireEvent(document, new Event('visibilitychange')); await act(async () => {})
    expect(screen.getByText('核查已确认到账')).toBeInTheDocument(); expect(screen.queryByRole('button', { name: '提交支付核查' })).not.toBeInTheDocument()
    expect(screen.getByText('本次渠道查询结果：已支付')).toBeInTheDocument(); expect(screen.getByText('本次处理后的支付状态：已到账')).toBeInTheDocument()
    await act(async () => { await vi.advanceTimersByTimeAsync(6000) }); expect(props.api.detail).toHaveBeenCalledTimes(3)
  } finally { visibility.mockRestore(); vi.useRealTimers() }
})

it('opens review details in a portal dialog and closes without submitting or losing list position', async () => {
  const props = setup(), user = userEvent.setup()
  render(<PaymentReviews {...props} />)
  const trigger = await screen.findByRole('button', { name: `查看核查详情 · ${payment.order_no}` })
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  expect(screen.queryByRole('heading', { name: '支付详情与核查记录' })).not.toBeInTheDocument()
  expect(props.api.detail).not.toHaveBeenCalled()
  await user.click(trigger)
  const dialog = screen.getByRole('dialog', { name: '支付详情与核查记录' })
  expect(dialog.parentElement).toBe(document.body)
  await screen.findByLabelText('核查原因')
  expect(props.api.submit).not.toHaveBeenCalled()
  await user.click(screen.getByRole('button', { name: '关闭支付详情与核查记录' }))
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  expect(vi.mocked(props.api.detail).mock.calls[0][1]!.aborted).toBe(true)
  expect(trigger).toBeVisible()
  expect(props.api.list).toHaveBeenCalledTimes(1)
  expect(props.api.submit).not.toHaveBeenCalled()
  await user.click(trigger)
  await screen.findByLabelText('核查原因')
  expect(props.api.detail).toHaveBeenCalledTimes(2)
})
