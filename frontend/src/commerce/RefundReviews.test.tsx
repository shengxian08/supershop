import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import { CommerceError, createCommerceApi } from './api'
import { createRefundReviewApi } from './refundReviewApi'
import { RefundReviews } from './RefundReviews'
import type { RefundReviewApi, RefundReviewRecovery } from './refundReviewApi'
import { managedRefundFixture as refund, refundRecheckFixture as operation, resolvedRecheckFixture as resolved, refundNotificationFixture as notification, managedDetailFixture as detail } from './refundReviewFixtures'
function setup() {
  const api: RefundReviewApi = {
    list: vi.fn().mockResolvedValue({ items: [refund], has_more: false, next_cursor: null }), detail: vi.fn().mockResolvedValue({ refund, rechecks: [], rechecks_has_more: false, notifications: [], notifications_has_more: false }),
    submit: vi.fn().mockImplementation(async (_id, input) => ({ ...operation, ...input })), recheck: vi.fn().mockResolvedValue(operation),
  }
  return { api, recovery: new Map<string, RefundReviewRecovery>(), onForbidden: vi.fn() }
}
async function open(props: ReturnType<typeof setup>) {
  const user = userEvent.setup(), view = render(<RefundReviews {...props} />)
  await user.click(await screen.findByRole('button', { name: `查看核查详情 · ${refund.order_no}` }))
  await screen.findByLabelText('核查原因')
  return { user, view }
}
it('shows each refunded product in the record and selected detail without submitting a check', async () => {
  const props = setup(), productId = '71000000-0000-4000-8000-000000000001', assetId = '72000000-0000-4000-8000-000000000001'
  const withProducts = { ...refund, products: [
    { product_id: productId, sku: 'REFUND-PHOTO-01', name: '退款耳机', quantity: 2, images: [{ asset_id: assetId, alt: '退款耳机主图' }] },
    { product_id: '71000000-0000-4000-8000-000000000002', sku: 'REFUND-PHOTO-02', name: '退款收纳袋', quantity: 1, images: [] },
  ] }
  vi.mocked(props.api.list).mockResolvedValue({ items: [withProducts], has_more: false, next_cursor: null })
  vi.mocked(props.api.detail).mockResolvedValue({ ...detail, refund: withProducts })
  await open(props)
  for (const region of ['退款核查列表', '退款核查详情']) {
    const panel = within(screen.getByRole('region', { name: region }))
    expect(panel.getByRole('img', { name: '退款耳机主图' })).toHaveAttribute('src', `/storefront/products/${productId}/images/${assetId}`)
    expect(panel.getByText('退款耳机')).toBeVisible()
    expect(panel.getByText('数量 × 2')).toBeVisible()
    expect(panel.getByRole('img', { name: '退款收纳袋暂无商品图片' })).toBeVisible()
    expect(panel.getByText('CNY 299.00')).toBeVisible()
  }
  expect(props.api.submit).not.toHaveBeenCalled()
})
it('requires a valid explicit reason and only submits a query request', async () => {
  const props = setup(), { user } = await open(props)
  expect(screen.getByText('原退款仍需核实，请核对原退款与订单状态。')).toBeInTheDocument()
  expect(screen.queryByText(/联系商家/)).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: '提交退款核查' })).toBeDisabled()
  fireEvent.change(screen.getByLabelText('核查原因'), { target: { value: 'A\nB' } })
  expect(screen.getByRole('button', { name: '提交退款核查' })).toBeDisabled()
  fireEvent.change(screen.getByLabelText('核查原因'), { target: { value: '  核实  渠道退款结果  ' } })
  expect(props.api.submit).not.toHaveBeenCalled()
  await user.click(screen.getByRole('button', { name: '提交退款核查' }))
  await waitFor(() => expect(props.api.submit).toHaveBeenCalledTimes(1))
  expect(vi.mocked(props.api.submit).mock.calls[0][1]).toEqual({ client_request_id: expect.any(String), reason: '核实 渠道退款结果' })
  expect(screen.queryByRole('button', { name: /强制到账|付款码/ })).not.toBeInTheDocument()
})
it.each(['queued', 'processing'] as const)('allows query-only checking of an already submitted %s refund', async state => {
  const props = setup(); vi.mocked(props.api.detail).mockResolvedValue({ ...detail, refund: { ...refund, state } })
  const { user } = await open(props)
  await user.type(screen.getByLabelText('核查原因'), operation.reason)
  expect(screen.getByRole('button', { name: '提交退款核查' })).toBeEnabled()
  expect(screen.getByText(/只查询原退款，不发起新的退款/)).toBeInTheDocument()
})
it('notification success hints and processed rows never claim the local review refund succeeded', async () => {
  const props = setup()
  vi.mocked(props.api.detail).mockResolvedValue({ ...detail, notifications: [notification, { ...notification, notification_id: operation.operation_id, status: 'done', next_attempt_at: null }, { ...notification, notification_id: operation.client_request_id, status: 'failed', attempts: 3, next_attempt_at: null, failure_code: 'REFUND_UNAVAILABLE' }] })
  await open(props)
  expect(screen.getByText('本地退款结果：待核实，尚未确认退款成功')).toBeInTheDocument()
  expect(screen.getByText('退款异常待处理')).toBeVisible()
  for (const text of ['通知处理：待处理', '通知处理：已处理', '通知处理：处理失败', '已尝试 3 次（最多 3 次）']) expect(screen.getByText(text)).toBeInTheDocument()
  expect(screen.getAllByText('通知提示：退款成功')).toHaveLength(3)
  expect(screen.getByText(/通知提示是渠道送达的信息，不等于本地已退款/)).toBeInTheDocument()
})
it('keeps total notification counts and marks truncated histories on a confirmed refund', async () => {
  const props = setup(), user = userEvent.setup()
  vi.mocked(props.api.detail).mockResolvedValue({ ...detail, refund: { ...refund, state: 'succeeded', notification_failed: 42 }, rechecks_has_more: true, notifications_has_more: true, rechecks: Array.from({ length: 20 }, (_, i) => ({ ...resolved, operation_id: `64000000-0000-4000-8000-${String(i).padStart(12, '0')}` })), notifications: Array.from({ length: 20 }, (_, i) => ({ ...notification, notification_id: `66000000-0000-4000-8000-${String(i).padStart(12, '0')}` })) })
  render(<RefundReviews {...props} />); await user.click(await screen.findByRole('button', { name: `查看核查详情 · ${refund.order_no}` }))
  expect(await screen.findByText('退款已确认，历史通知处理失败')).toBeInTheDocument()
  expect(screen.getByText(/还有更早的核查记录未展示/)).toBeInTheDocument()
  expect(screen.getByText(/还有更早的通知记录未展示；上方计数包含全部记录/)).toBeInTheDocument()
  expect(screen.getByText('42')).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '提交退款核查' })).not.toBeInTheDocument()
})
it('preserves independent record drafts when recovering an older unknown request', async () => {
  const props = setup(), second = { ...refund, refund_id: operation.operation_id, order_no: 'REFUND-TEST-002' }
  props.recovery.set(refund.refund_id, { refundId: refund.refund_id, input: { client_request_id: operation.client_request_id, reason: operation.reason } })
  vi.mocked(props.api.list).mockResolvedValue({ items: [refund, second], has_more: false, next_cursor: null })
  vi.mocked(props.api.detail).mockImplementation(async id => ({ ...detail, refund: id === refund.refund_id ? refund : second }))
  const user = userEvent.setup(); render(<RefundReviews {...props} />)
  await user.click(await screen.findByRole('button', { name: `查看核查详情 · ${second.order_no}` }))
  // A pending request prevents a second POST; its immutable reason stays separate.
  expect(await screen.findByLabelText('核查原因')).toHaveValue('')
  await user.click(screen.getByRole('button', { name: '查询并恢复原核查请求' }))
  await waitFor(() => expect(props.recovery.size).toBe(0))
  await user.click(screen.getByRole('button', { name: `查看核查详情 · ${second.order_no}` }))
  await user.type(await screen.findByLabelText('核查原因'), '另一条退款草稿')
  await user.click(screen.getByRole('button', { name: `查看核查详情 · ${refund.order_no}` }))
  await user.click(screen.getByRole('button', { name: `查看核查详情 · ${second.order_no}` }))
  expect(await screen.findByLabelText('核查原因')).toHaveValue('另一条退款草稿')
  expect(props.api.submit).not.toHaveBeenCalled()
})
it('clears the previous refund details immediately when recovering a different original request', async () => {
  const props = setup(), second = { ...refund, refund_id: operation.operation_id, order_no: 'REFUND-TEST-002' }
  props.recovery.set(refund.refund_id, { refundId: refund.refund_id, input: { client_request_id: operation.client_request_id, reason: operation.reason } })
  vi.mocked(props.api.list).mockResolvedValue({ items: [refund, second], has_more: false, next_cursor: null })
  vi.mocked(props.api.detail).mockImplementation(id => id === second.refund_id ? Promise.resolve({ ...detail, refund: second }) : new Promise(() => {}))
  const user = userEvent.setup(); render(<RefundReviews {...props} />)
  await user.click(await screen.findByRole('button', { name: `查看核查详情 · ${second.order_no}` }))
  await screen.findByLabelText('核查原因')
  await user.click(screen.getByRole('button', { name: '查询并恢复原核查请求' }))
  await screen.findByRole('region', { name: '本次核查请求' })
  expect(within(screen.getByRole('region', { name: '退款核查详情' })).queryByText(second.order_no)).not.toBeInTheDocument()
})
it.each([
  { provider_matches: false }, { state: 'succeeded' as const }, { recheck_pending: true }, { next_recheck_at: new Date(Date.now() + 60000).toISOString() },
])('reads details while disallowing ineligible query %#', async change => {
  const props = setup(); vi.mocked(props.api.detail).mockResolvedValue({ refund: { ...refund, ...change }, rechecks: [], rechecks_has_more: false, notifications: [], notifications_has_more: false })
  const user = userEvent.setup(); render(<RefundReviews {...props} />)
  await user.click(await screen.findByRole('button', { name: `查看核查详情 · ${refund.order_no}` }))
  await screen.findByRole('heading', { name: '退款详情与核查记录' })
  expect(screen.queryByRole('button', { name: '提交退款核查' })).not.toBeInTheDocument(); expect(props.api.submit).not.toHaveBeenCalled()
})
it('unknown submit survives remount and uses GET 404 then the original UUID and reason', async () => {
  const props = setup(); vi.mocked(props.api.submit).mockRejectedValueOnce(new CommerceError())
  const { user, view } = await open(props); await user.type(screen.getByLabelText('核查原因'), operation.reason); await user.click(screen.getByRole('button', { name: '提交退款核查' }))
  await screen.findByRole('button', { name: '查询并恢复原核查请求' }); const original = vi.mocked(props.api.submit).mock.calls[0][1]; view.unmount()
  vi.mocked(props.api.list).mockResolvedValue({ items: [], has_more: false, next_cursor: null }); vi.mocked(props.api.recheck).mockRejectedValue(new CommerceError(404, 'PURCHASE_NOT_FOUND'))
  render(<RefundReviews {...props} />); await user.click(await screen.findByRole('button', { name: '查询并恢复原核查请求' }))
  await waitFor(() => expect(props.api.submit).toHaveBeenCalledTimes(2)); expect(vi.mocked(props.api.submit).mock.calls[1][1]).toEqual(original)
  expect(vi.mocked(props.api.recheck).mock.invocationCallOrder[0]).toBeLessThan(vi.mocked(props.api.submit).mock.invocationCallOrder[1])
})
it.each(['queued', 'succeeded'] as const)('recovering existing %s request never POSTs again', async status => {
  const props = setup(), user = userEvent.setup(); props.recovery.set(refund.refund_id, { refundId: refund.refund_id, input: { client_request_id: operation.client_request_id, reason: operation.reason } })
  vi.mocked(props.api.recheck).mockResolvedValue(status === 'queued' ? operation : resolved)
  render(<RefundReviews {...props} />); await user.click(await screen.findByRole('button', { name: '查询并恢复原核查请求' }))
  await waitFor(() => expect(props.recovery.size).toBe(0)); expect(props.api.submit).not.toHaveBeenCalled()
  await screen.findByRole('region', { name: '本次核查请求' })
})
it('failed recovery GET never generates another UUID or drops metadata', async () => {
  const props = setup(), user = userEvent.setup(), original = { refundId: refund.refund_id, input: { client_request_id: operation.client_request_id, reason: operation.reason } }
  props.recovery.set(refund.refund_id, original); vi.mocked(props.api.recheck).mockRejectedValue(new CommerceError(503))
  render(<RefundReviews {...props} />); await user.click(await screen.findByRole('button', { name: '查询并恢复原核查请求' }))
  await screen.findByRole('alert'); expect(props.recovery.get(refund.refund_id)).toEqual(original); expect(props.api.submit).not.toHaveBeenCalled()
})
it.each([409, 429])('definitive POST non-admission %s releases only its pending request and refreshes current state', async status => {
  const props = setup(), { user } = await open(props)
  vi.mocked(props.api.submit).mockRejectedValue(new CommerceError(status, status === 429 ? 'PURCHASE_CAPACITY' : 'REFUND_REVIEW_REQUIRED'))
  await user.type(screen.getByLabelText('核查原因'), operation.reason)
  await user.click(screen.getByRole('button', { name: '提交退款核查' }))
  await waitFor(() => expect(props.recovery.size).toBe(0))
  expect(screen.queryByRole('button', { name: '查询并恢复原核查请求' })).not.toBeInTheDocument()
  await waitFor(() => expect(vi.mocked(props.api.detail).mock.calls.length).toBeGreaterThan(1))
  await waitFor(() => expect(vi.mocked(props.api.list).mock.calls.length).toBeGreaterThan(1))
  expect(screen.getByRole('button', { name: '提交退款核查' })).toBeEnabled()
})
it.each([408, 503])('ambiguous POST status %s retains the exact original recovery', async status => {
  const props = setup(), { user } = await open(props); vi.mocked(props.api.submit).mockRejectedValue(new CommerceError(status))
  await user.type(screen.getByLabelText('核查原因'), operation.reason); await user.click(screen.getByRole('button', { name: '提交退款核查' }))
  await screen.findByRole('button', { name: '查询并恢复原核查请求' }); expect(props.recovery.size).toBe(1)
})
it.each([['read', 404], ['submit', 409]] as const)('real proxy HTML %s %s preserves uncertain refund recheck identity', async (stage, status) => {
  const props = setup(), original = { refundId: refund.refund_id, input: { client_request_id: operation.client_request_id, reason: operation.reason } }
  props.recovery.set(refund.refund_id, original)
  const fetcher = vi.fn<typeof fetch>(async input => String(input).endsWith(operation.client_request_id) ? stage === 'read' ? new Response('<html>proxy error</html>', { status }) : new Response(JSON.stringify({ error: { code: 'PURCHASE_NOT_FOUND' } }), { status: 404 }) : new Response('<html>proxy error</html>', { status }))
  const real = createRefundReviewApi(createCommerceApi({ fetcher, csrf: 'c'.repeat(43) })); props.api.recheck = real.recheck; props.api.submit = real.submit
  render(<RefundReviews {...props} />); await userEvent.click(await screen.findByRole('button', { name: '查询并恢复原核查请求' })); await screen.findByRole('alert')
  expect(fetcher).toHaveBeenCalledTimes(stage === 'read' ? 1 : 2); expect(props.recovery.get(refund.refund_id)).toBe(original)
})
it('a refund settled before POST refreshes as succeeded and does not block a different review refund', async () => {
  const props = setup(), second = { ...refund, refund_id: operation.operation_id, order_no: 'REVIEW-TEST-002' }
  vi.mocked(props.api.list).mockResolvedValue({ items: [refund, second], has_more: false, next_cursor: null })
  const { user } = await open(props)
  vi.mocked(props.api.detail).mockImplementation(async id => ({ refund: id === refund.refund_id ? { ...refund, state: 'succeeded' } : second, rechecks: [], rechecks_has_more: false, notifications: [], notifications_has_more: false }))
  vi.mocked(props.api.submit).mockRejectedValueOnce(new CommerceError(409, 'REFUND_REVIEW_REQUIRED'))
  await user.type(screen.getByLabelText('核查原因'), operation.reason); await user.click(screen.getByRole('button', { name: '提交退款核查' }))
  await screen.findByText('仅已提交且处于排队、处理中或待核实的原退款可提交核查。'); expect(props.recovery.size).toBe(0)
  await user.click(screen.getByRole('button', { name: `查看核查详情 · ${second.order_no}` }))
  await user.type(await screen.findByLabelText('核查原因'), '核实另一笔退款')
  expect(screen.getByRole('button', { name: '提交退款核查' })).toBeEnabled()
  expect(props.api.recheck).not.toHaveBeenCalled()
})
it('a recovery GET 409 remains unknown and cannot be mistaken for POST non-admission', async () => {
  const props = setup(), user = userEvent.setup(), original = { refundId: refund.refund_id, input: { client_request_id: operation.client_request_id, reason: operation.reason } }
  props.recovery.set(refund.refund_id, original); vi.mocked(props.api.recheck).mockRejectedValue(new CommerceError(409, 'PURCHASE_CONFLICT'))
  render(<RefundReviews {...props} />); await user.click(await screen.findByRole('button', { name: '查询并恢复原核查请求' }))
  await screen.findByRole('alert'); expect(props.recovery.get(refund.refund_id)).toEqual(original); expect(props.api.submit).not.toHaveBeenCalled()
})
it('unmount aborts queued detail reads and uncertain writes without accepting late responses', async () => {
  const props = setup(); let finish!: (value: typeof operation) => void
  vi.mocked(props.api.submit).mockImplementation(() => new Promise(resolve => { finish = resolve }))
  const { user, view } = await open(props); await user.type(screen.getByLabelText('核查原因'), operation.reason); await user.click(screen.getByRole('button', { name: '提交退款核查' }))
  const signal = vi.mocked(props.api.submit).mock.calls[0][2]!; view.unmount(); expect(signal.aborted).toBe(true)
  await act(async () => finish(operation)); expect(props.recovery.size).toBe(1)
})
it('403 removes details and clears the identity recovery state', async () => {
  const props = setup(), { user } = await open(props)
  props.recovery.set(refund.refund_id, { refundId: refund.refund_id, input: { client_request_id: operation.client_request_id, reason: operation.reason } })
  vi.mocked(props.api.detail).mockRejectedValue(new CommerceError(403, 'PURCHASE_FORBIDDEN'))
  await user.click(screen.getByRole('button', { name: '刷新退款详情' })); await waitFor(() => expect(props.onForbidden).toHaveBeenCalled())
  expect(props.recovery.size).toBe(0); expect(screen.queryByLabelText('核查原因')).not.toBeInTheDocument()
})
it.each([401, 403])('untrusted proxy %s preserves the uncertain request and cannot assert revocation', async status => {
  const props = setup(), { user } = await open(props)
  vi.mocked(props.api.submit).mockRejectedValue(new CommerceError(status))
  await user.type(screen.getByLabelText('核查原因'), operation.reason)
  await user.click(screen.getByRole('button', { name: '提交退款核查' }))
  await screen.findByRole('alert')
  expect(props.recovery.size).toBe(1)
  expect(props.onForbidden).not.toHaveBeenCalled()
  expect(screen.getByRole('button', { name: '查询并恢复原核查请求' })).toBeEnabled()
})
it('pagination and state filters preserve unknown metadata and use the server cursor', async () => {
  const props = setup(), user = userEvent.setup()
  props.recovery.set(refund.refund_id, { refundId: refund.refund_id, input: { client_request_id: operation.client_request_id, reason: operation.reason } })
  vi.mocked(props.api.list).mockResolvedValueOnce({ items: [refund], has_more: true, next_cursor: refund.refund_id }).mockResolvedValue({ items: [], has_more: false, next_cursor: null })
  render(<RefundReviews {...props} />); await user.click(await screen.findByRole('button', { name: '下一页退款' }))
  await waitFor(() => expect(props.api.list).toHaveBeenLastCalledWith('all', refund.refund_id, expect.any(AbortSignal)))
  await user.selectOptions(screen.getByLabelText('筛选退款状态'), 'attention')
  await waitFor(() => expect(props.api.list).toHaveBeenLastCalledWith('attention', null, expect.any(AbortSignal)))
  expect(screen.getByRole('button', { name: '查询并恢复原核查请求' })).toBeEnabled(); expect(props.recovery.size).toBe(1)
})
it('only polls visible active details, cancels hidden reads and renders the authenticated outcome', async () => {
  vi.useFakeTimers(); const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible')
  try {
    const props = setup(); vi.mocked(props.api.detail).mockResolvedValue({ refund: { ...refund, recheck_pending: true }, rechecks: [operation], rechecks_has_more: false, notifications: [], notifications_has_more: false })
    render(<RefundReviews {...props} />); await act(async () => {})
    fireEvent.click(screen.getByRole('button', { name: `查看核查详情 · ${refund.order_no}` })); await act(async () => {})
    expect(props.api.detail).toHaveBeenCalledTimes(1)
    await act(async () => { await vi.advanceTimersByTimeAsync(2000) }); expect(props.api.detail).toHaveBeenCalledTimes(2)
    const signal = vi.mocked(props.api.detail).mock.calls[1][1]!
    visibility.mockReturnValue('hidden'); fireEvent(document, new Event('visibilitychange'))
    expect(signal.aborted).toBe(true); await act(async () => { await vi.advanceTimersByTimeAsync(6000) }); expect(props.api.detail).toHaveBeenCalledTimes(2)
    vi.mocked(props.api.detail).mockResolvedValue({ refund: { ...refund, state: 'succeeded', recheck_pending: false }, rechecks: [resolved], rechecks_has_more: false, notifications: [], notifications_has_more: false })
    visibility.mockReturnValue('visible'); fireEvent(document, new Event('visibilitychange')); await act(async () => {})
    expect(screen.getByText('核查已确认退款')).toBeInTheDocument(); expect(screen.queryByRole('button', { name: '提交退款核查' })).not.toBeInTheDocument()
    expect(screen.getByText('本次查询观察：渠道报告退款成功')).toBeInTheDocument(); expect(screen.getByText('本次处理后的退款状态：已确认退款')).toBeInTheDocument()
    await act(async () => { await vi.advanceTimersByTimeAsync(6000) }); expect(props.api.detail).toHaveBeenCalledTimes(3)
  } finally { visibility.mockRestore(); vi.useRealTimers() }
})

it('opens review details in a portal dialog and closes without submitting or losing list position', async () => {
  const props = setup(), user = userEvent.setup()
  render(<RefundReviews {...props} />)
  const trigger = await screen.findByRole('button', { name: `查看核查详情 · ${refund.order_no}` })
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  expect(screen.queryByRole('heading', { name: '退款详情与核查记录' })).not.toBeInTheDocument()
  expect(props.api.detail).not.toHaveBeenCalled()
  expect(screen.getByLabelText('筛选退款状态')).toHaveValue('all')
  expect(props.api.list).toHaveBeenCalledWith('all', null, expect.any(AbortSignal))
  await user.click(trigger)
  const dialog = screen.getByRole('dialog', { name: '退款详情与核查记录' })
  expect(dialog.parentElement).toBe(document.body)
  await screen.findByLabelText('核查原因')
  expect(props.api.submit).not.toHaveBeenCalled()
  await user.click(screen.getByRole('button', { name: '关闭退款详情与核查记录' }))
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  expect(vi.mocked(props.api.detail).mock.calls[0][1]!.aborted).toBe(true)
  expect(trigger).toBeVisible()
  expect(props.api.list).toHaveBeenCalledTimes(1)
  expect(props.api.submit).not.toHaveBeenCalled()
  await user.click(trigger)
  await screen.findByLabelText('核查原因')
  expect(props.api.detail).toHaveBeenCalledTimes(2)
})
