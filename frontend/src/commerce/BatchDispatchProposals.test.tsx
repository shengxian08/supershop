import { act, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import { BatchDispatchProposals } from './BatchDispatchProposals'
import { appliedDispatchFixture as applied, dispatchProposalFixture as pending } from './dispatchProposalFixtures'
import type { DispatchProposal, DispatchRecovery } from './dispatchProposalApi'
import { CommerceError } from './api'
import { ORDER_CHANGED_EVENT } from './orderChanges'
import { SuccessFeedbackProvider } from './SuccessNotice'

const second = (proposal: DispatchProposal): DispatchProposal => ({ ...proposal, proposal_id: '10000000-0000-4000-8000-000000000082', client_request_id: '10000000-0000-4000-8000-000000000083', digest: 'b'.repeat(64), input: { ...proposal.input, order_id: '10000000-0000-4000-8000-000000000084', tracking_number: 'SYNTH-SECOND' }, order: { ...proposal.order, order_id: '10000000-0000-4000-8000-000000000084', order_no: 'ORDER-SECOND' }, result: proposal.result ? { ...proposal.result, order_id: '10000000-0000-4000-8000-000000000084', shipment: { ...proposal.result.shipment!, tracking_number: 'SYNTH-SECOND' } } : null })
const pending2 = second(pending), applied2 = second(applied)
const outcome = (proposals: DispatchProposal[]) => ({ items: proposals.map(proposal => ({ proposal_id: proposal.proposal_id, status: 'applied' as const, proposal, error_code: null })), applied_count: proposals.length, failed_count: 0, unknown_count: 0 })
function setup() {
  const api = { get: vi.fn().mockImplementation(async (id: string) => id === pending.proposal_id ? pending : pending2), list: vi.fn(), confirm: vi.fn(), reject: vi.fn(), confirmBatch: vi.fn().mockResolvedValue(outcome([applied, applied2])) }
  return { api, source: { proposalIds: [pending.proposal_id, pending2.proposal_id], sessionId: '10000000-0000-4000-8000-000000000091', runId: '10000000-0000-4000-8000-000000000092' }, recovery: new Map<string, DispatchRecovery>(), onForbidden: vi.fn(), onChanged: vi.fn(), onComplete: vi.fn() }
}
const confirm = /^确认发货（\d+笔）$/
it('reviews each order and unique tracking before one explicit batch write; returns the captured source after verified success', async () => {
  const props = setup(), user = userEvent.setup(), changed = vi.fn(); window.addEventListener(ORDER_CHANGED_EVENT, changed)
  try {
    render(<SuccessFeedbackProvider><BatchDispatchProposals {...props} /></SuccessFeedbackProvider>)
    await screen.findByRole('heading', { name: pending.order.order_no }); expect(screen.getByText(pending2.input.tracking_number)).toBeVisible()
    expect(props.api.confirmBatch).not.toHaveBeenCalled()
    await user.click(screen.getByRole('button', { name: confirm }))
    await screen.findByText('已发货 2 笔，正在返回原会话结果…')
    expect(screen.getByText('发货成功')).toBeVisible()
    expect(screen.getByText('提案确认成功，已登记2笔发货。')).toBeVisible()
    expect(props.api.confirmBatch).toHaveBeenCalledWith([{ proposal_id: pending.proposal_id, digest: pending.digest }, { proposal_id: pending2.proposal_id, digest: pending2.digest }], expect.any(AbortSignal))
    expect(props.api.confirm).not.toHaveBeenCalled(); expect(props.recovery.size).toBe(0); expect(changed).toHaveBeenCalledTimes(2)
    await waitFor(() => expect(props.onComplete).toHaveBeenCalledWith(props.source, [applied, applied2]), { timeout: 2000 })
  } finally { window.removeEventListener(ORDER_CHANGED_EVENT, changed) }
})

it('keeps partial/unknown results open and exact-GETs each unresolved item before retry; never repeats applied writes', async () => {
  const props = setup(), user = userEvent.setup()
  props.api.confirmBatch.mockResolvedValueOnce({ items: [{ proposal_id: pending.proposal_id, status: 'applied', proposal: applied, error_code: null }, { proposal_id: pending2.proposal_id, status: 'unknown', proposal: null, error_code: 'storage_unavailable' }], applied_count: 1, failed_count: 0, unknown_count: 1 })
  props.api.confirmBatch.mockResolvedValueOnce(outcome([applied2]))
  render(<SuccessFeedbackProvider><BatchDispatchProposals {...props} /></SuccessFeedbackProvider>); await screen.findByRole('heading', { name: pending.order.order_no })
  await user.click(screen.getByRole('button', { name: confirm })); await screen.findByText('已发货 1 笔 · 失败 0 笔 · 待核实 1 笔')
  expect(props.onComplete).not.toHaveBeenCalled(); expect([...props.recovery.keys()]).toEqual([pending2.proposal_id])
  expect(screen.queryByText('发货成功')).not.toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: '查询并恢复原批次' }))
  await waitFor(() => expect(props.api.confirmBatch).toHaveBeenCalledTimes(2))
  expect(props.api.get.mock.calls.at(-1)?.[0]).toBe(pending2.proposal_id)
  expect(props.api.get.mock.invocationCallOrder.at(-1)).toBeLessThan(props.api.confirmBatch.mock.invocationCallOrder[1])
  expect(props.api.confirmBatch.mock.calls[1][0]).toEqual([{ proposal_id: pending2.proposal_id, digest: pending2.digest }])
})

it('resolves committed ambiguous items by GET without posting them again across remount', async () => {
  const props = setup(), user = userEvent.setup(); props.api.confirmBatch.mockRejectedValueOnce(new CommerceError())
  const view = render(<BatchDispatchProposals {...props} />); await screen.findByRole('heading', { name: pending.order.order_no }); await user.click(screen.getByRole('button', { name: confirm }))
  await screen.findByRole('button', { name: '查询并恢复原批次' }); expect(props.recovery.size).toBe(2); view.unmount()
  props.api.get.mockImplementation(async (id: string) => id === pending.proposal_id ? applied : applied2)
  render(<BatchDispatchProposals {...props} />); await screen.findByRole('heading', { name: pending.order.order_no }); await user.click(screen.getByRole('button', { name: '查询并恢复原批次' }))
  await waitFor(() => expect(props.recovery.size).toBe(0)); expect(props.api.confirmBatch).toHaveBeenCalledTimes(1)
})

it('treats identity-mismatched batch receipts as unknown and retains every unresolved original input', async () => {
  const props = setup(), user = userEvent.setup(); props.api.confirmBatch.mockResolvedValueOnce(outcome([{ ...applied, input: { ...applied.input, carrier: '错误承运商' }, result: { ...applied.result!, shipment: { ...applied.result!.shipment!, carrier: '错误承运商' } } }, applied2]))
  render(<SuccessFeedbackProvider><BatchDispatchProposals {...props} /></SuccessFeedbackProvider>); await screen.findByRole('heading', { name: pending.order.order_no }); await user.click(screen.getByRole('button', { name: confirm }))
  await screen.findByRole('alert'); expect(props.recovery.size).toBe(2); expect(props.onComplete).not.toHaveBeenCalled(); expect(props.onChanged).not.toHaveBeenCalled()
  expect(screen.queryByText('发货成功')).not.toBeInTheDocument()
})

it('retains failures for review and clears scoped recovery only on confirmed permission denial', async () => {
  const props = setup(), user = userEvent.setup()
  props.api.confirmBatch.mockResolvedValueOnce({ items: [{ proposal_id: pending.proposal_id, status: 'applied', proposal: applied, error_code: null }, { proposal_id: pending2.proposal_id, status: 'failed', proposal: pending2, error_code: 'ORDER_NOT_DISPATCHABLE' }], applied_count: 1, failed_count: 1, unknown_count: 0 })
  render(<BatchDispatchProposals {...props} />); await screen.findByRole('heading', { name: pending.order.order_no }); await user.click(screen.getByRole('button', { name: confirm }))
  await screen.findByText('失败：订单当前不满足发货条件，请刷新订单后重新准备。'); expect(props.onComplete).not.toHaveBeenCalled(); expect(props.recovery.size).toBe(0)
  props.api.confirmBatch.mockRejectedValueOnce(new CommerceError(403, 'PURCHASE_FORBIDDEN'))
  await user.click(screen.getByRole('button', { name: confirm })); await waitFor(() => expect(props.onForbidden).toHaveBeenCalledOnce())
  expect(props.recovery.size).toBe(0); expect(screen.queryByRole('heading', { name: pending.order.order_no })).not.toBeInTheDocument()
})

it('covers viewport while writing and aborts on leave without dropping ambiguous metadata or accepting late callbacks', async () => {
  const props = setup(), user = userEvent.setup(); let finish!: (value: ReturnType<typeof outcome>) => void
  props.api.confirmBatch.mockImplementation(() => new Promise(resolve => { finish = resolve }))
  const view = render(<BatchDispatchProposals {...props} />); await screen.findByRole('heading', { name: pending.order.order_no }); await user.click(screen.getByRole('button', { name: confirm }))
  expect(screen.getByText('正在登记 2 笔发货')).toBeVisible(); view.unmount()
  expect(props.api.confirmBatch.mock.calls[0][1].aborted).toBe(true); expect(props.recovery.size).toBe(2)
  await act(async () => finish(outcome([applied, applied2]))); expect(props.onComplete).not.toHaveBeenCalled(); expect(props.onChanged).not.toHaveBeenCalled()
  expect(JSON.stringify([...props.recovery.values()])).not.toContain('13800000000')
})

it('shows effective original-operation navigation for an unrelated recovery and blocks new writes instead of offering a no-op batch recovery', async () => {
  const props = setup(), user = userEvent.setup(), onOpenRecovery = vi.fn()
  props.recovery.set('10000000-0000-4000-8000-000000000099', { id: '10000000-0000-4000-8000-000000000099', digest: 'f'.repeat(64), action: 'confirm' })
  render(<BatchDispatchProposals {...props} onOpenRecovery={onOpenRecovery} />)
  await screen.findByRole('heading', { name: pending.order.order_no })
  expect(screen.queryByRole('button', { name: '查询并恢复原批次' })).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: confirm })).toBeDisabled()
  await user.click(screen.getByRole('button', { name: '查看并恢复原发货操作' }))
  expect(onOpenRecovery).toHaveBeenCalledOnce(); expect(props.api.confirmBatch).not.toHaveBeenCalled()
})

it('uses an exact selection-aware confirmation count and submits only selected eligible pending orders once', async () => {
  const props = setup(), user = userEvent.setup(); props.api.confirmBatch.mockResolvedValueOnce(outcome([applied2]))
  render(<SuccessFeedbackProvider><BatchDispatchProposals {...props} /></SuccessFeedbackProvider>)
  await screen.findByRole('button', { name: '确认发货（2笔）' })
  await user.click(screen.getByRole('checkbox', { name: `确认此订单 ${pending2.order.order_no}` }))
  expect(screen.getByRole('button', { name: '确认发货（1笔）' })).toBeEnabled()
  await user.click(screen.getByRole('checkbox', { name: `确认此订单 ${pending.order.order_no}` }))
  expect(screen.getByRole('button', { name: '确认发货（0笔）' })).toBeDisabled()
  await user.click(screen.getByRole('checkbox', { name: `确认此订单 ${pending2.order.order_no}` }))
  await user.click(screen.getByRole('button', { name: '确认发货（1笔）' }))
  await waitFor(() => expect(props.api.confirmBatch).toHaveBeenCalledOnce())
  expect(props.api.confirmBatch).toHaveBeenCalledWith([{ proposal_id: pending2.proposal_id, digest: pending2.digest }], expect.any(AbortSignal))
  await waitFor(() => expect(screen.getByRole('button', { name: '确认发货（0笔）' })).toBeDisabled())
  expect(screen.getByText('发货成功')).toBeVisible()
  expect(screen.getByText('提案确认成功，已登记1笔发货；另1笔仍待确认。')).toBeVisible()
  expect(screen.getByRole('checkbox', { name: `确认此订单 ${pending.order.order_no}` })).toBeEnabled()
  expect(props.onComplete).not.toHaveBeenCalled()
})
