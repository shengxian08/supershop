import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import { CommerceError } from './api'
import { DispatchProposals } from './DispatchProposals'
import type { DispatchProposalApi, DispatchRecovery } from './dispatchProposalApi'
import { appliedDispatchFixture as applied, dispatchProposalFixture as pending } from './dispatchProposalFixtures'
import { detailFixture } from './fulfillmentFixtures'
import { MerchantOrderPhotosProvider } from '../components/MerchantOrderPhotos'
import type { MerchantOrderSummary } from './fulfillmentApi'
import { SuccessFeedbackProvider } from './SuccessNotice'
function setup() {
  const api: DispatchProposalApi = { list: vi.fn().mockResolvedValue([pending]), get: vi.fn().mockResolvedValue(pending), confirm: vi.fn().mockResolvedValue(applied), reject: vi.fn().mockResolvedValue({ ...pending, status: 'rejected', finished_at: pending.created_at }) }
  return { api, fulfillments: { detail: vi.fn().mockResolvedValue(detailFixture) }, recovery: new Map<string, DispatchRecovery>(), onForbidden: vi.fn() }
}
it('requires explicit second confirmation and only fetches address by a separate button', async () => {
  const props = setup(), user = userEvent.setup(); render(<DispatchProposals {...props} />)
  await screen.findByRole('heading', { name: pending.order.order_no }); expect(props.fulfillments.detail).not.toHaveBeenCalled()
  await user.click(screen.getByRole('button', { name: '确认发货方案' })); expect(props.api.confirm).not.toHaveBeenCalled()
  const dialog = screen.getByRole('dialog', { name: '确认订单发货' })
  expect(dialog).toHaveAttribute('open')
  expect(within(dialog).getByRole('heading', { name: pending.order.order_no })).toBeInTheDocument()
  expect(within(dialog).getByText(pending.input.carrier)).toBeInTheDocument()
  expect(within(dialog).getByText(pending.input.tracking_number, { selector: 'dd' })).toBeInTheDocument()
  expect(props.fulfillments.detail).not.toHaveBeenCalled()
  await user.click(screen.getByRole('button', { name: '暂不执行' })); expect(props.api.confirm).not.toHaveBeenCalled()
  expect(screen.queryByRole('dialog', { name: '确认订单发货' })).not.toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: '查看收货地址' })); await screen.findByText(/13800000000/)
  await user.click(screen.getByRole('button', { name: '隐藏收货地址' })); expect(screen.queryByText(/13800000000/)).not.toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: '确认发货方案' })); await user.click(screen.getByRole('button', { name: '已核对，确认登记整单发货' }))
  await screen.findByText('本次执行结果'); expect(props.api.confirm).toHaveBeenCalledTimes(1)
})

const queueImage = { asset_id: '50000000-0000-4000-8000-000000000001', alt: '队列商品照片' }
const snapshotImage = { asset_id: '50000000-0000-4000-8000-000000000002', alt: '快照商品照片' }
const queueOrder: MerchantOrderSummary = { ...pending.order, total_amount_minor: 99999, items: pending.order.items.map(line => ({ ...line, name: '队列新名称', quantity: 9, unit_price_minor: 11111, line_total_minor: 99999, images: [queueImage] })) }

it('uses exact canonical photos for empty legacy arrays while preserving snapshot names, SKU, quantity and amounts in both stages', async () => {
  const props = setup(), user = userEvent.setup()
  vi.mocked(props.api.list).mockResolvedValue([{ ...pending, order: { ...pending.order, items: pending.order.items.map(line => ({ ...line, images: [] })) } }])
  const orders = vi.fn().mockResolvedValue({ items: [queueOrder], has_more: false, next_cursor: null })
  render(<MerchantOrderPhotosProvider api={{ orders }} enabled><DispatchProposals {...props} /></MerchantOrderPhotosProvider>)
  const photo = await screen.findByRole('img', { name: '队列商品照片' })
  expect(photo).toHaveAttribute('src', `/storefront/products/${pending.order.items[0].product_id}/images/${queueImage.asset_id}`)
  expect(screen.getByText(`${pending.order.items[0].name} × ${pending.order.items[0].quantity}`)).toBeInTheDocument()
  expect(screen.getByText(pending.order.items[0].sku, { exact: false })).toBeInTheDocument()
  expect(screen.queryByText('队列新名称', { exact: false })).not.toBeInTheDocument()
  expect(screen.getByText('CNY 198.00')).toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: '确认发货方案' }))
  const dialog = within(screen.getByRole('dialog', { name: '确认订单发货' }))
  expect(dialog.getByRole('img', { name: '队列商品照片' })).toBeInTheDocument()
  expect(dialog.getByText(pending.order.items[0].sku, { exact: false })).toBeInTheDocument()
  expect(dialog.getByText('CNY 198.00')).toBeInTheDocument()
  expect(props.fulfillments.detail).not.toHaveBeenCalled(); expect(props.api.confirm).not.toHaveBeenCalled()
})

it('prefers explicit snapshot photos over newer queue photos', async () => {
  const props = setup()
  vi.mocked(props.api.list).mockResolvedValue([{ ...pending, order: { ...pending.order, items: pending.order.items.map(line => ({ ...line, images: [snapshotImage] })) } }])
  const orders = vi.fn().mockResolvedValue({ items: [queueOrder], has_more: false, next_cursor: null })
  render(<MerchantOrderPhotosProvider api={{ orders }} enabled><DispatchProposals {...props} /></MerchantOrderPhotosProvider>)
  expect(await screen.findByRole('img', { name: '快照商品照片' })).toHaveAttribute('src', expect.stringContaining(snapshotImage.asset_id))
  expect(screen.queryByRole('img', { name: '队列商品照片' })).not.toBeInTheDocument()
})

it.each(['order_no', 'order_id', 'product_id', 'missing'] as const)('does not borrow queue photos with %s mismatch or fetch product/address details', async mismatch => {
  const props = setup(), fetcher = vi.fn(); vi.stubGlobal('fetch', fetcher)
  const candidate = { ...queueOrder, ...(mismatch === 'order_no' ? { order_no: 'UNRELATED' } : mismatch === 'order_id' ? { order_id: '60000000-0000-4000-8000-000000000001' } : {}), items: queueOrder.items?.map(line => ({ ...line, ...(mismatch === 'product_id' ? { product_id: '60000000-0000-4000-8000-000000000002' } : {}) })) }
  const orders = vi.fn().mockResolvedValue({ items: mismatch === 'missing' ? [] : [candidate], has_more: false, next_cursor: null })
  try {
    render(<MerchantOrderPhotosProvider api={{ orders }} enabled><DispatchProposals {...props} /></MerchantOrderPhotosProvider>)
    await screen.findByRole('heading', { name: pending.order.order_no }); await waitFor(() => expect(orders).toHaveBeenCalledTimes(1))
    expect(screen.queryByRole('img', { name: '队列商品照片' })).not.toBeInTheDocument()
    expect(screen.getByRole('img', { name: `${pending.order.items[0].name}暂无商品图片` })).toBeInTheDocument()
    expect(fetcher).not.toHaveBeenCalled(); expect(props.fulfillments.detail).not.toHaveBeenCalled()
  } finally { vi.unstubAllGlobals() }
})

it('keeps an unknown confirmation in the covering dialog with one original recovery action and preserves it after closing', async () => {
  const props = setup(), user = userEvent.setup(); vi.mocked(props.api.confirm).mockRejectedValueOnce(new CommerceError())
  render(<DispatchProposals {...props} />)
  await user.click(await screen.findByRole('button', { name: '确认发货方案' }))
  await user.click(screen.getByRole('button', { name: '已核对，确认登记整单发货' }))
  const recover = await screen.findByRole('button', { name: '查询并恢复原操作' })
  const dialog = screen.getByRole('dialog', { name: '确认订单发货' })
  expect(dialog).toContainElement(recover)
  expect(screen.getAllByRole('button', { name: '查询并恢复原操作' })).toHaveLength(1)
  expect(within(dialog).queryByRole('button', { name: '已核对，确认登记整单发货' })).not.toBeInTheDocument()
  await user.click(within(dialog).getByRole('button', { name: '暂不执行' }))
  expect(props.recovery.get(pending.proposal_id)).toMatchObject({ id: pending.proposal_id, digest: pending.digest, action: 'confirm' })
  vi.mocked(props.api.get).mockResolvedValue(applied)
  await user.click(screen.getByRole('button', { name: '查询并恢复原操作' }))
  await screen.findByText('本次执行结果'); expect(props.api.confirm).toHaveBeenCalledTimes(1)
})

it('locks modal close while submitting and keeps the original list mounted and scroll position on cancellation', async () => {
  const props = setup(), user = userEvent.setup(); let finish!: (value: typeof applied) => void
  vi.mocked(props.api.confirm).mockImplementation(() => new Promise(resolve => { finish = resolve }))
  render(<DispatchProposals {...props} />)
  const heading = await screen.findByRole('heading', { name: pending.order.order_no }), panel = heading.closest('section')!
  panel.scrollTop = 212
  await user.click(screen.getByRole('button', { name: '确认发货方案' }))
  const dialog = screen.getByRole('dialog', { name: '确认订单发货' })
  await user.click(within(dialog).getByRole('button', { name: '关闭确认订单发货' }))
  expect(panel.scrollTop).toBe(212); expect(heading).toBeInTheDocument(); expect(props.api.confirm).not.toHaveBeenCalled()
  await user.click(screen.getByRole('button', { name: '确认发货方案' })); await user.click(screen.getByRole('button', { name: '已核对，确认登记整单发货' }))
  const locked = screen.getByRole('dialog', { name: '确认订单发货' })
  expect(within(locked).getByRole('button', { name: '关闭确认订单发货' })).toBeDisabled()
  expect(within(locked).getByRole('button', { name: '暂不执行' })).toBeDisabled()
  fireEvent(locked, new Event('cancel', { cancelable: true })); expect(locked).toHaveAttribute('open')
  await act(async () => finish(applied))
  await waitFor(() => expect(screen.queryByRole('dialog', { name: '确认订单发货' })).not.toBeInTheDocument())
  expect(props.api.confirm).toHaveBeenCalledTimes(1)
})

it('rechecks the deadline at the final modal click without creating recovery or a write', async () => {
  const props = setup(), user = userEvent.setup(), deadline = Date.now() + 60000
  vi.mocked(props.api.list).mockResolvedValue([{ ...pending, expires_at: new Date(deadline).toISOString() }])
  render(<DispatchProposals {...props} />)
  await user.click(await screen.findByRole('button', { name: '确认发货方案' }))
  const clock = vi.spyOn(Date, 'now').mockReturnValue(deadline + 1)
  try {
    await user.click(screen.getByRole('button', { name: '已核对，确认登记整单发货' }))
    expect(props.api.confirm).not.toHaveBeenCalled(); expect(props.recovery.size).toBe(0)
    expect(within(screen.getByRole('dialog', { name: '确认订单发货' })).getByText('确认期限已到，请刷新状态')).toBeInTheDocument()
  } finally { clock.mockRestore() }
})

it('keeps original recovery on recent-list terminal receipts until exact original GET validation', async () => {
  const props = setup(), user = userEvent.setup()
  props.recovery.set(pending.proposal_id, { id: pending.proposal_id, digest: pending.digest, action: 'confirm' })
  vi.mocked(props.api.list).mockResolvedValue([applied]); vi.mocked(props.api.get).mockResolvedValue(applied)
  render(<DispatchProposals {...props} />)
  await screen.findByRole('heading', { name: pending.order.order_no })
  expect(props.recovery.size).toBe(1)
  await user.click(screen.getByRole('button', { name: '查询并恢复原操作' }))
  await waitFor(() => expect(props.recovery.size).toBe(0))
  expect(props.api.get).toHaveBeenCalledWith(pending.proposal_id, expect.any(AbortSignal)); expect(props.api.confirm).not.toHaveBeenCalled()
})

it('rejects a recovery status with a different original proposal id before retrying', async () => {
  const props = setup(), user = userEvent.setup()
  props.recovery.set(pending.proposal_id, { id: pending.proposal_id, digest: pending.digest, action: 'confirm' })
  vi.mocked(props.api.get).mockResolvedValue({ ...pending, proposal_id: '60000000-0000-4000-8000-000000000001' })
  render(<DispatchProposals {...props} />)
  await user.click(await screen.findByRole('button', { name: '查询并恢复原操作' }))
  await screen.findByRole('alert'); expect(props.recovery.size).toBe(1); expect(props.api.confirm).not.toHaveBeenCalled()
})

it('aborts late queue photos after manager scope revocation', async () => {
  const props = setup(); let finish!: (value: { items: MerchantOrderSummary[]; has_more: boolean; next_cursor: null }) => void
  const orders = vi.fn().mockImplementation(() => new Promise(resolve => { finish = resolve })), api = { orders }
  const view = render(<MerchantOrderPhotosProvider api={api} enabled><DispatchProposals {...props} /></MerchantOrderPhotosProvider>)
  await screen.findByRole('heading', { name: pending.order.order_no }); await waitFor(() => expect(orders).toHaveBeenCalled())
  view.rerender(<MerchantOrderPhotosProvider api={api} enabled={false}><DispatchProposals {...props} /></MerchantOrderPhotosProvider>)
  expect(orders.mock.calls[0][1].aborted).toBe(true)
  await act(async () => finish({ items: [queueOrder], has_more: false, next_cursor: null }))
  expect(screen.queryByRole('img', { name: queueImage.alt })).not.toBeInTheDocument(); expect(props.fulfillments.detail).not.toHaveBeenCalled()
})

it('denied queue photo reads revoke their provider without fetching a private address', async () => {
  const props = setup(), denied = vi.fn(), orders = vi.fn().mockRejectedValue(new CommerceError(403, 'PURCHASE_FORBIDDEN'))
  render(<MerchantOrderPhotosProvider api={{ orders }} enabled onForbidden={denied}><DispatchProposals {...props} /></MerchantOrderPhotosProvider>)
  await waitFor(() => expect(denied).toHaveBeenCalledTimes(1))
  expect(screen.queryByRole('img', { name: queueImage.alt })).not.toBeInTheDocument(); expect(props.fulfillments.detail).not.toHaveBeenCalled()
})

it('does not announce shipment when opening or rejecting and acknowledges only the validated rejection', async () => {
  const props = setup(), user = userEvent.setup()
  render(<SuccessFeedbackProvider><DispatchProposals {...props} /></SuccessFeedbackProvider>)
  await user.click(await screen.findByRole('button', { name: '确认发货方案' }))
  expect(document.querySelector('.commerce-success-layer')).not.toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: '暂不执行' }))
  await user.click(screen.getByRole('button', { name: '拒绝发货提案' }))
  await screen.findByText('已拒绝 · 未执行')
  expect(screen.getByText('发货提案已拒绝')).toBeInTheDocument()
  expect(screen.queryByText('发货成功')).not.toBeInTheDocument()
})

it('closes the confirmation only for a matching applied receipt and emits 发货成功', async () => {
  const props = setup(), user = userEvent.setup()
  render(<SuccessFeedbackProvider><DispatchProposals {...props} /></SuccessFeedbackProvider>)
  await user.click(await screen.findByRole('button', { name: '确认发货方案' }))
  await user.click(screen.getByRole('button', { name: '已核对，确认登记整单发货' }))
  await screen.findByText('发货成功')
  expect(screen.queryByRole('dialog', { name: '确认订单发货' })).not.toBeInTheDocument()
  expect(props.recovery.size).toBe(0)
})

it.each(['order', 'tracking', 'client', 'receipt'] as const)('retains the original confirmation when a returned %s binding mismatches without success or another POST', async mismatch => {
  const props = setup(), user = userEvent.setup()
  vi.mocked(props.api.confirm).mockResolvedValue({ ...applied, ...(mismatch === 'order' ? { order: { ...applied.order, order_no: 'WRONG-ORDER' } } : mismatch === 'tracking' ? { input: { ...applied.input, tracking_number: 'WRONG-TRACKING' } } : mismatch === 'client' ? { client_request_id: '60000000-0000-4000-8000-000000000001' } : { result: { ...applied.result, order_id: '60000000-0000-4000-8000-000000000001' } }) })
  render(<SuccessFeedbackProvider><DispatchProposals {...props} /></SuccessFeedbackProvider>)
  await user.click(await screen.findByRole('button', { name: '确认发货方案' })); await user.click(screen.getByRole('button', { name: '已核对，确认登记整单发货' }))
  const recover = await screen.findByRole('button', { name: '查询并恢复原操作' })
  expect(screen.getByRole('dialog', { name: '确认订单发货' })).toContainElement(recover)
  expect(props.recovery.get(pending.proposal_id)?.expected).toEqual({ order_id: pending.order.order_id, order_no: 'TEST-001', carrier: '测试快递', tracking_number: 'TEST-001', client_request_id: pending.client_request_id })
  expect(document.querySelector('.commerce-success-layer')).not.toBeInTheDocument()
  vi.mocked(props.api.get).mockResolvedValue({ ...pending, input: { ...pending.input, tracking_number: 'WRONG-TRACKING' } })
  await user.click(recover)
  await waitFor(() => expect(props.api.get).toHaveBeenCalledTimes(1))
  expect(props.api.confirm).toHaveBeenCalledTimes(1); expect(props.recovery.size).toBe(1)
})
it.each(['confirm', 'reject'] as const)('unknown %s retains the original action across remount and GETs before retry', async action => {
  const props = setup(), user = userEvent.setup(); vi.mocked(props.api[action]).mockRejectedValueOnce(new CommerceError())
  const view = render(<DispatchProposals {...props} />); await screen.findByRole('heading', { name: pending.order.order_no })
  if (action === 'confirm') { await user.click(screen.getByRole('button', { name: '确认发货方案' })); await user.click(screen.getByRole('button', { name: '已核对，确认登记整单发货' })) }
  else await user.click(screen.getByRole('button', { name: '拒绝发货提案' }))
  await screen.findByRole('button', { name: '查询并恢复原操作' }); view.unmount()
  // The original proposal can disappear from the latest 20 list; recovery stays accessible.
  vi.mocked(props.api.list).mockResolvedValue([])
  render(<DispatchProposals {...props} />); await user.click(await screen.findByRole('button', { name: '查询并恢复原操作' }))
  await waitFor(() => expect(props.api[action]).toHaveBeenCalledTimes(2))
  expect(vi.mocked(props.api[action]).mock.calls[0].slice(0, -1)).toEqual(vi.mocked(props.api[action]).mock.calls[1].slice(0, -1))
  expect(vi.mocked(props.api.get).mock.invocationCallOrder[0]).toBeLessThan(vi.mocked(props.api[action]).mock.invocationCallOrder[1])
})
it('recovers a committed result with GET without another POST', async () => {
  const props = setup(), user = userEvent.setup(); props.recovery.set(pending.proposal_id, { id: pending.proposal_id, digest: pending.digest, action: 'confirm' })
  vi.mocked(props.api.get).mockResolvedValue(applied)
  render(<DispatchProposals {...props} />); await user.click(await screen.findByRole('button', { name: '查询并恢复原操作' }))
  await screen.findByText('本次执行结果'); expect(props.api.confirm).not.toHaveBeenCalled(); expect(props.recovery.size).toBe(0)
})
it('leaving cancels address read and write, retains only mutation metadata, ignores late replies', async () => {
  const props = setup(), user = userEvent.setup(); let finish!: (value: typeof detailFixture) => void
  props.fulfillments.detail.mockImplementation(() => new Promise(resolve => { finish = resolve }))
  vi.mocked(props.api.confirm).mockImplementation(() => new Promise(() => {}))
  const view = render(<DispatchProposals {...props} />); await screen.findByRole('heading', { name: pending.order.order_no })
  await user.click(screen.getByRole('button', { name: '查看收货地址' })); await user.click(screen.getByRole('button', { name: '确认发货方案' })); await user.click(screen.getByRole('button', { name: '已核对，确认登记整单发货' })); view.unmount()
  expect(props.fulfillments.detail.mock.calls[0][1].aborted).toBe(true); expect(vi.mocked(props.api.confirm).mock.calls[0][2]?.aborted).toBe(true)
  await act(async () => finish(detailFixture)); expect(JSON.stringify([...props.recovery.values()])).not.toContain('13800000000'); expect(props.recovery.size).toBe(1)
})
it('permission rejection clears the visible private detail and invalidates the manager panel', async () => {
  const props = setup(), user = userEvent.setup(); render(<DispatchProposals {...props} />)
  await user.click(await screen.findByRole('button', { name: '查看收货地址' })); await screen.findByText(/13800000000/)
  vi.mocked(props.api.list).mockRejectedValue(new CommerceError(403, 'PURCHASE_FORBIDDEN'))
  await user.click(screen.getByRole('button', { name: '刷新发货提案' })); await waitFor(() => expect(props.onForbidden).toHaveBeenCalled())
  expect(screen.queryByText(/13800000000/)).not.toBeInTheDocument()
})
it.each(['expired', 'stale', 'rejected'] as const)('terminal %s blocks execution and resolves unknown recovery without POST', async status => {
  const props = setup(), user = userEvent.setup(); props.recovery.set(pending.proposal_id, { id: pending.proposal_id, digest: pending.digest, action: 'confirm' })
  vi.mocked(props.api.get).mockResolvedValue({ ...pending, status, finished_at: pending.created_at })
  render(<DispatchProposals {...props} />); await user.click(await screen.findByRole('button', { name: '查询并恢复原操作' }))
  await waitFor(() => expect(props.recovery.size).toBe(0)); expect(props.api.confirm).not.toHaveBeenCalled()
  expect(screen.queryByRole('button', { name: '确认发货方案' })).not.toBeInTheDocument()
})
it('failed recovery read never sends another write or loses the original digest', async () => {
  const props = setup(), user = userEvent.setup(), original = { id: pending.proposal_id, digest: pending.digest, action: 'reject' as const }
  props.recovery.set(original.id, original); vi.mocked(props.api.get).mockRejectedValue(new CommerceError())
  render(<DispatchProposals {...props} />); await user.click(await screen.findByRole('button', { name: '查询并恢复原操作' }))
  await screen.findByRole('alert'); expect(props.api.reject).not.toHaveBeenCalled(); expect(props.recovery.get(original.id)).toEqual(original)
})
it('elapsed client deadline removes both confirmation stages without a write', async () => {
  const props = setup(); vi.mocked(props.api.list).mockResolvedValue([{ ...pending, expires_at: new Date(Date.now() - 1).toISOString() }])
  render(<DispatchProposals {...props} />); await screen.findByText('确认期限已到，请刷新状态')
  expect(screen.queryByRole('button', { name: '确认发货方案' })).not.toBeInTheDocument(); expect(props.api.confirm).not.toHaveBeenCalled()
})
it('mismatched rejection digest cannot release the original recovery record', async () => {
  const props = setup(), user = userEvent.setup(); vi.mocked(props.api.reject).mockResolvedValue({ ...pending, digest: 'b'.repeat(64), status: 'rejected', finished_at: pending.created_at })
  render(<DispatchProposals {...props} />); await user.click(await screen.findByRole('button', { name: '拒绝发货提案' }))
  await screen.findByRole('alert'); expect(props.recovery.get(pending.proposal_id)?.digest).toBe(pending.digest)
})


it('reads an exact older dispatch proposal without showing an unrelated recovery result', async () => {
  const props = setup()
  render(<DispatchProposals {...props} proposalId={pending.proposal_id} />)
  await screen.findByRole('heading', { name: pending.order.order_no })
  expect(props.api.get).toHaveBeenCalledWith(pending.proposal_id, expect.any(AbortSignal))
  expect(props.api.list).not.toHaveBeenCalled()
  expect(props.api.confirm).not.toHaveBeenCalled()
  expect(props.fulfillments.detail).not.toHaveBeenCalled()
})

it('leaves batch recovery metadata for its strict original batch reader even when the full list contains a terminal matching proposal', async () => {
  const props = setup()
  props.recovery.set(pending.proposal_id, { id: pending.proposal_id, digest: pending.digest, action: 'confirm', batch: true, batchSource: { proposalIds: [pending.proposal_id], sessionId: pending.client_request_id, runId: pending.proposal_id } })
  vi.mocked(props.api.list).mockResolvedValue([applied])
  render(<DispatchProposals {...props} />)
  await screen.findByRole('heading', { name: pending.order.order_no })
  expect(props.recovery.size).toBe(1)
  expect(screen.queryByRole('button', { name: '查询并恢复原操作' })).not.toBeInTheDocument()
  expect(props.api.get).not.toHaveBeenCalled(); expect(props.api.confirm).not.toHaveBeenCalled()
})
