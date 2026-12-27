import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { Reconciliations } from './Reconciliations'
import { CommerceError } from './api'
import type { ReconciliationApi, ReconciliationDetail, ReconciliationInput } from './reconciliationApi'

const id = '20000000-0000-4000-8000-000000000001'
const request = '20000000-0000-4000-8000-000000000002'
const detail: ReconciliationDetail = {
  report: { reconciliation_id: id, bill_date: '2026-09-12', state: 'succeeded', outcome: 'no_statement', failure_code: null,
    created_at: '2026-09-13T04:00:00Z', started_at: '2026-09-13T04:00:01Z', finished_at: '2026-09-13T04:00:02Z',
    total_count: 0, matched_count: 0, difference_count: 0, undated_local_count: 0, bill_payment_minor: 0, bill_refund_minor: 0, local_payment_minor: 0, local_refund_minor: 0, currency: 'CNY' },
  client_request_id: request, reason: '日账单', snapshot_at: '2026-09-13T04:00:02Z', sha256: null, channel_sha1: null,
}
function setup() {
  const api: ReconciliationApi = { config: vi.fn().mockResolvedValue({ enabled: true, min_bill_date: '2026-06-13', max_bill_date: '2026-09-12', timezone: 'Asia/Shanghai' }),
    list: vi.fn().mockResolvedValue({ items: [detail.report], has_more: false, next_cursor: null }),
    detail: vi.fn().mockResolvedValue(detail), entries: vi.fn().mockResolvedValue({ items: [], has_more: false, next_cursor: null }),
    recover: vi.fn().mockResolvedValue(detail), submit: vi.fn().mockResolvedValue(detail) }
  return { api, recovery: new Map<string, ReconciliationInput>(), onForbidden: vi.fn(), onPayment: vi.fn(), onRefund: vi.fn() }
}
describe('daily trade bills', () => {
  it('reads a historical no-statement snapshot without submitting money operations', async () => {
    const props = setup(), user = userEvent.setup()
    render(<Reconciliations {...props} />)
    await user.click(await screen.findByRole('button', { name: '查看对账快照 · 2026-09-12' }))
    expect(await screen.findByText(/渠道已认证确认当日无账单/)).toBeInTheDocument()
    expect(props.api.submit).not.toHaveBeenCalled()
  })
  it('retains an unknown write across remount and recovers the original identity first', async () => {
    const props = setup(), user = userEvent.setup()
    vi.mocked(props.api.submit).mockRejectedValue(new CommerceError(0, 'network'))
    const page = render(<Reconciliations {...props} />)
    await screen.findByRole('button', { name: '查看对账快照 · 2026-09-12' })
    await user.type(screen.getByLabelText('对账原因'), '日账单')
    await user.click(screen.getByRole('button', { name: '创建交易账单快照' }))
    await screen.findByRole('button', { name: '查询并恢复原对账请求' })
    const input = [...props.recovery.values()][0]
    expect(input.reason).toBe('日账单')
    page.unmount()
    vi.mocked(props.api.recover).mockResolvedValue({ ...detail, client_request_id: input.client_request_id })
    render(<Reconciliations {...props} />)
    await user.click(screen.getByRole('button', { name: '查询并恢复原对账请求' }))
    await waitFor(() => expect(props.recovery.size).toBe(0))
    expect(props.api.submit).toHaveBeenCalledTimes(1)
    expect(props.api.recover).toHaveBeenCalledWith(input.client_request_id, expect.any(AbortSignal))
  })
  it('preserves unknown requests on a proxy error but clears them on confirmed revocation', async () => {
    const props = setup()
    props.recovery.set(request, { client_request_id: request, reason: '日账单', bill_date: '2026-09-12' })
    vi.mocked(props.api.config).mockRejectedValue(new CommerceError(403, 'invalid'))
    const page = render(<Reconciliations {...props} />)
    await screen.findByRole('alert')
    expect(props.recovery.size).toBe(1)
    page.unmount()
    vi.mocked(props.api.config).mockRejectedValue(new CommerceError(403, 'PURCHASE_FORBIDDEN'))
    render(<Reconciliations {...props} />)
    await waitFor(() => expect(props.recovery.size).toBe(0))
    expect(props.onForbidden).toHaveBeenCalled()
  })
})
