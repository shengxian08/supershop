import { act, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { MerchantOverview } from './MerchantOverview'
import { parseMerchantOverview, attentionKinds } from './merchantOverviewApi'
import type { Overview } from './merchantOverviewApi'
import { CommerceError } from './api'

const snapshot: Overview = { version: 1, snapshot_at: '2026-09-13T04:00:00Z', buckets: attentionKinds.map(kind => ({ kind, count: 0, capped: false })) }

describe('merchant overview contract', () => {
  it('accepts five bounded counts and a real timestamp', () => {
    expect(parseMerchantOverview(snapshot)).toEqual(snapshot)
    expect(parseMerchantOverview({ ...snapshot, buckets: snapshot.buckets.map(b => ({ ...b, count: 1000, capped: true })) }).buckets[0].capped).toBe(true)
  })
  it.each([
    { ...snapshot, version: 2 }, { ...snapshot, raw: 'private' }, { ...snapshot, snapshot_at: 'yesterday' },
    { ...snapshot, buckets: snapshot.buckets.slice(1) },
    ...[true, -1, 1001, 1.5, '2'].map(count => ({ ...snapshot, buckets: snapshot.buckets.map(b => ({ ...b, count })) })),
    { ...snapshot, buckets: snapshot.buckets.map(b => ({ ...b, capped: true })) },
    { ...snapshot, buckets: snapshot.buckets.map(b => ({ ...b, kind: 'payment_review' })) },
    { ...snapshot, buckets: snapshot.buckets.map(b => ({ ...b, note: 'private' })) },
  ])('rejects malformed or unexpected fields', value => expect(() => parseMerchantOverview(value)).toThrow(CommerceError))
})

describe('merchant attention', () => {
  it('shows honest state labels and routes each action to its existing queue', async () => {
    const onNavigate = vi.fn(), user = userEvent.setup()
    render(<MerchantOverview api={{ read: vi.fn().mockResolvedValue(snapshot) }} onNavigate={onNavigate} onForbidden={vi.fn()} />)
    await screen.findByText('当前没有待核查支付。')
    expect(screen.getByText(/提交退货运单后/)).toBeInTheDocument()
    for (const [name, target] of [['进入支付核查', 'payment-reviews'], ['审核售后申请', 'merchant-aftersales'], ['跟进退货与验收', 'merchant-aftersales'], ['进入退款核查', 'refund-reviews'], ['处理账单差异', 'reconciliation-reviews']]) {
      await user.click(screen.getByRole('button', { name }))
      expect(onNavigate).toHaveBeenLastCalledWith(target)
    }
  })
  it('does not turn failed refresh into zero or keep old counts', async () => {
    const read = vi.fn().mockResolvedValueOnce({ ...snapshot, buckets: snapshot.buckets.map(b => ({ ...b, count: 1000, capped: true })) }).mockRejectedValueOnce(new Error('PRIVATE')) .mockResolvedValue(snapshot)
    const user = userEvent.setup()
    render(<MerchantOverview api={{ read }} onNavigate={vi.fn()} onForbidden={vi.fn()} />)
    await screen.findAllByText('1,000+')
    await user.click(screen.getByRole('button', { name: '刷新待办' }))
    await screen.findByRole('alert')
    expect(screen.queryByText('1,000+')).not.toBeInTheDocument()
    expect(screen.queryByText('当前没有待核查支付。')).not.toBeInTheDocument()
    expect(screen.queryByText('PRIVATE')).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: '刷新待办' }))
    await screen.findByText('当前没有待核查支付。')
  })
  it('aborts on leave and ignores a late forbidden response', async () => {
    let reject!: (error: Error) => void
    const read = vi.fn().mockImplementation(() => new Promise((_resolve, fail) => { reject = fail })), onForbidden = vi.fn()
    const view = render(<MerchantOverview api={{ read }} onNavigate={vi.fn()} onForbidden={onForbidden} />)
    await waitFor(() => expect(read).toHaveBeenCalled())
    const signal = read.mock.calls[0][0] as AbortSignal
    view.unmount()
    expect(signal.aborted).toBe(true)
    await act(async () => reject(new CommerceError(403, 'PURCHASE_FORBIDDEN')))
    expect(onForbidden).not.toHaveBeenCalled()
  })
  it('rechecks access on a confirmed current permission failure', async () => {
    const onForbidden = vi.fn()
    render(<MerchantOverview api={{ read: vi.fn().mockRejectedValue(new CommerceError(403, 'PURCHASE_FORBIDDEN')) }} onNavigate={vi.fn()} onForbidden={onForbidden} />)
    await waitFor(() => expect(onForbidden).toHaveBeenCalledTimes(1))
    expect(screen.queryByText('当前没有待核查支付。')).not.toBeInTheDocument()
  })
})
