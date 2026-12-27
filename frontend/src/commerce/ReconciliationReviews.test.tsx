import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { CommerceError } from './api'
import { ReconciliationReviews } from './ReconciliationReviews'
import type { BillReviewDetail, BillReviewPending, BillReviewReceipt, ReconciliationReviewApi } from './reconciliationReviewApi'

const reportId = '20000000-0000-4000-8000-000000000001', stamp = '2026-09-12T12:00:00+08:00'
const detail: BillReviewDetail = { item: { reconciliation_id: reportId, bill_date: '2026-09-12', entry: { ordinal: 1, kind: 'payment', issue: 'missing_local', trade_no: 'trade-one', refund_no: null, order_no: null, payment_id: null, refund_id: null, order_id: null, channel_amount_minor: 200, local_amount_minor: null, channel_state: 'SUCCESS', local_state: null, occurred_at: stamp, local_occurred_at: null, fee_minor: 1 }, review: { case_id: null, state: 'unreviewed', version: 0, created_at: null, updated_at: null } }, events: [], has_more: false, next_cursor: null }
function result(p: BillReviewPending): BillReviewReceipt {
  const event = { version: 1, client_request_id: p.input.client_request_id, action: 'begin' as const, before_state: 'unreviewed' as const, after_state: 'in_progress' as const, note: p.input.note, actor_subject: 'merchant', created_at: stamp }
  return { event, current: { ...detail, item: { ...detail.item, review: { case_id: reportId, version: 1, state: 'in_progress', created_at: stamp, updated_at: stamp } }, events: [event] }, replayed: true }
}
function setup() {
  const api: ReconciliationReviewApi = { queue: vi.fn().mockResolvedValue({ items: [detail.item], has_more: false, next_cursor: null }), detail: vi.fn().mockResolvedValue(detail), events: vi.fn(), submit: vi.fn().mockImplementation(async p => result(p)), recover: vi.fn().mockImplementation(async p => result(p)) }
  return { api, recovery: new Map<string, BillReviewPending>(), onForbidden: vi.fn() }
}
describe('merchant bill investigations', () => {
  it('opens facts without writing and requires a note for an explicit action', async () => {
    const props = setup(), user = userEvent.setup()
    render(<ReconciliationReviews {...props} />)
    await user.click(await screen.findByRole('button', { name: /处理差异.*#1/ }))
    const region = screen.getByRole('region', { name: '差异详情' })
    expect(await within(region).findByText('trade-one')).toBeInTheDocument()
    expect(within(region).getByRole('heading', { name: '差异详情' })).toHaveFocus()
    expect(props.api.submit).not.toHaveBeenCalled()
    expect(screen.getByRole('button', { name: '开始核对' })).toBeDisabled()
    await user.type(screen.getByLabelText('核对说明'), '开始核查')
    await user.click(screen.getByRole('button', { name: '开始核对' }))
    await waitFor(() => expect(props.api.submit).toHaveBeenCalledTimes(1))
    expect(vi.mocked(props.api.submit).mock.calls[0][0]).toMatchObject({ target: { reportId, ordinal: 1 }, input: { action: 'begin', note: '开始核查', expected_version: 0 } })
  })
  it('keeps an uncertain write across navigation and recovers before any resend', async () => {
    const props = setup(), user = userEvent.setup()
    vi.mocked(props.api.submit).mockRejectedValue(new CommerceError(0, 'network'))
    const page = render(<ReconciliationReviews {...props} />)
    await user.click(await screen.findByRole('button', { name: /处理差异.*#1/ }))
    await user.type(await screen.findByLabelText('核对说明'), '原说明')
    await user.click(screen.getByRole('button', { name: '开始核对' }))
    await screen.findByRole('alert')
    expect(props.recovery.size).toBe(1)
    const pending = [...props.recovery.values()][0]
    page.unmount()
    render(<ReconciliationReviews {...props} />)
    await user.click(screen.getByRole('button', { name: '查询并恢复原处理请求' }))
    await waitFor(() => expect(props.recovery.size).toBe(0))
    expect(props.api.recover).toHaveBeenCalledWith(pending, expect.any(AbortSignal))
    expect(props.api.submit).toHaveBeenCalledTimes(1)
    expect(await screen.findByText(/已确认原操作.*第 1 次/)).toBeInTheDocument()
  })
  it('resends only after a trusted missing receipt and keeps the original command', async () => {
    const props = setup(), user = userEvent.setup()
    const pending: BillReviewPending = { target: { reportId, ordinal: 1 }, input: { client_request_id: reportId, action: 'begin', note: '原说明', expected_version: 0 } }
    props.recovery.set(reportId, pending)
    vi.mocked(props.api.recover).mockRejectedValue(new CommerceError(404, 'PURCHASE_NOT_FOUND'))
    render(<ReconciliationReviews {...props} />)
    await user.click(screen.getByRole('button', { name: '查询并恢复原处理请求' }))
    await waitFor(() => expect(props.recovery.size).toBe(0))
    expect(props.api.submit).toHaveBeenCalledWith(pending, expect.any(AbortSignal))
  })
  it('aborts old detail reads immediately and ignores a late response from another entry', async () => {
    const props = setup(), user = userEvent.setup()
    const second = { ...detail, item: { ...detail.item, entry: { ...detail.item.entry, ordinal: 2, trade_no: 'trade-two' } } }
    vi.mocked(props.api.queue).mockResolvedValue({ items: [detail.item, second.item], has_more: false, next_cursor: null })
    let resolveFirst!: (v: BillReviewDetail) => void
    vi.mocked(props.api.detail).mockImplementation(target => target.ordinal === 1 ? new Promise(resolve => { resolveFirst = resolve }) : Promise.resolve(second))
    render(<ReconciliationReviews {...props} />)
    await user.click(await screen.findByRole('button', { name: /处理差异.*#1/ }))
    await user.click(screen.getByRole('button', { name: /处理差异.*#2/ }))
    expect(vi.mocked(props.api.detail).mock.calls[0][1]?.aborted).toBe(true)
    await within(screen.getByRole('region', { name: '差异详情' })).findByText('trade-two')
    await act(async () => resolveFirst(detail))
    expect(within(screen.getByRole('region', { name: '差异详情' })).queryByText('trade-one')).not.toBeInTheDocument()
  })
  it('preserves unknown requests on proxy errors and clears them on verified revocation', async () => {
    const props = setup()
    props.recovery.set(reportId, { target: { reportId, ordinal: 1 }, input: { client_request_id: reportId, action: 'begin', note: '原说明', expected_version: 0 } })
    vi.mocked(props.api.queue).mockRejectedValue(new CommerceError(403, 'invalid'))
    const page = render(<ReconciliationReviews {...props} />)
    await screen.findByRole('alert')
    expect(props.recovery.size).toBe(1)
    page.unmount()
    vi.mocked(props.api.queue).mockRejectedValue(new CommerceError(403, 'PURCHASE_FORBIDDEN'))
    render(<ReconciliationReviews {...props} />)
    await waitFor(() => expect(props.recovery.size).toBe(0))
    expect(props.onForbidden).toHaveBeenCalled()
  })
})
