import type { ReactNode } from 'react'
import { SuccessFeedbackProvider } from './SuccessNotice'
import { fireEvent, render as renderUI, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import { CartProposals } from './CartProposals'
import { CommerceError } from './api'
import { parseCartProposal, type CartProposalApi, type CartRecovery } from './cartProposalApi'
import { cartProposalFixture as pending, appliedCartProposal as applied } from './cartProposalFixtures'

function setup() {
  const api: CartProposalApi = { list: vi.fn().mockResolvedValue([pending]), get: vi.fn().mockResolvedValue(pending), confirm: vi.fn().mockResolvedValue(applied), reject: vi.fn().mockResolvedValue({ ...pending, status: 'rejected', finished_at: pending.created_at }), clearExpired: vi.fn().mockResolvedValue({ cleared_count: 1 }), expiredSummary: vi.fn().mockResolvedValue({ expired_count: 1, cutoff: pending.created_at }) }
  return { api, recovery: new Map<string, CartRecovery>(), onForbidden: vi.fn(), openCart: vi.fn() }
}

it('confirms clearing expired history, reloads the list and leaves active proposals unchanged', async () => {
  const props = { ...setup(), onChanged: vi.fn() }, user = userEvent.setup()
  const expired = { ...pending, proposal_id: 'a1000000-0000-4000-8000-000000000009', status: 'expired' as const, finished_at: pending.created_at }
  vi.mocked(props.api.list).mockResolvedValueOnce([pending, expired]).mockResolvedValue([pending])
  render(<CartProposals {...props} />)
  const clear = await screen.findByRole('button', { name: '一键清空过期提案' })
  await waitFor(() => expect(clear).toBeEnabled())
  await user.click(clear)
  const dialog = screen.getByRole('dialog', { name: '清空过期提案' })
  expect(dialog).toHaveTextContent('待确认')
  expect(props.api.clearExpired).not.toHaveBeenCalled()
  await user.click(within(dialog).getByRole('button', { name: '取消' }))
  expect(props.api.clearExpired).not.toHaveBeenCalled()
  await user.click(clear)
  await user.click(within(screen.getByRole('dialog', { name: '清空过期提案' })).getByRole('button', { name: '确认清空' }))
  await screen.findByText('已清空 1 条过期提案。')
  expect(props.api.clearExpired).toHaveBeenCalledExactlyOnceWith(expect.any(AbortSignal), pending.created_at)
  expect(props.api.list).toHaveBeenCalledTimes(2)
  expect(props.api.reject).not.toHaveBeenCalled()
  expect(props.api.confirm).not.toHaveBeenCalled()
  expect(screen.queryByText('已过期 · 未执行')).not.toBeInTheDocument()
  expect(screen.getByText('待确认 · 尚未修改')).toBeVisible()
  expect(props.onChanged).toHaveBeenCalledOnce()
})

it('keeps cleanup available when older expired proposals are outside the visible page', async () => {
  const props = setup(), user = userEvent.setup()
  vi.mocked(props.api.clearExpired).mockResolvedValue({ cleared_count: 26 })
  vi.mocked(props.api.expiredSummary).mockResolvedValue({ expired_count: 26, cutoff: pending.created_at })
  render(<CartProposals {...props} />)
  const clear = await screen.findByRole('button', { name: '一键清空过期提案' })
  await waitFor(() => expect(clear).toBeEnabled())
  await user.click(clear)
  expect(screen.getByRole('dialog', { name: '清空过期提案' })).toHaveTextContent('本次将清理 26 条过期提案')
  await user.click(within(screen.getByRole('dialog', { name: '清空过期提案' })).getByRole('button', { name: '确认清空' }))
  await screen.findByText('已清空 26 条过期提案。')
  expect(screen.getByText('待确认 · 尚未修改')).toBeVisible()
})

it('disables cleanup for a server-wide zero count even when the visible list still has an expired card', async () => {
  const props = setup(), user = userEvent.setup()
  vi.mocked(props.api.expiredSummary).mockResolvedValue({ expired_count: 0, cutoff: pending.created_at })
  vi.mocked(props.api.list).mockResolvedValue([{ ...pending, status: 'expired', finished_at: pending.created_at }])
  render(<CartProposals {...props} />)
  const clear = await screen.findByRole('button', { name: '一键清空过期提案' })
  await screen.findByText('已过期 · 未执行')
  expect(clear).toBeDisabled()
  await user.click(clear)
  expect(screen.queryByRole('dialog', { name: '清空过期提案' })).not.toBeInTheDocument()
  expect(props.api.clearExpired).not.toHaveBeenCalled()
})

it('uses a fresh server count and cutoff in the confirmation instead of the initial summary', async () => {
  const props = setup(), user = userEvent.setup()
  const cutoff = new Date(Date.parse(pending.created_at) + 1000).toISOString()
  vi.mocked(props.api.expiredSummary).mockResolvedValueOnce({ expired_count: 1, cutoff: pending.created_at }).mockResolvedValue({ expired_count: 26, cutoff })
  render(<CartProposals {...props} />)
  const clear = await screen.findByRole('button', { name: '一键清空过期提案' })
  await waitFor(() => expect(clear).toBeEnabled())
  await user.click(clear)
  const dialog = screen.getByRole('dialog', { name: '清空过期提案' })
  expect(dialog).toHaveTextContent('本次将清理 26 条过期提案')
  await user.click(within(dialog).getByRole('button', { name: '确认清空' }))
  await waitFor(() => expect(props.api.clearExpired).toHaveBeenCalledExactlyOnceWith(expect.any(AbortSignal), cutoff))
})

it('disables cleanup when its count is unknown and allows a read-only refresh to recover it', async () => {
  const props = setup(), user = userEvent.setup()
  vi.mocked(props.api.expiredSummary).mockRejectedValueOnce(new CommerceError(503)).mockResolvedValue({ expired_count: 2, cutoff: pending.created_at })
  render(<CartProposals {...props} />)
  await screen.findByRole('alert')
  const clear = screen.getByRole('button', { name: '一键清空过期提案' })
  expect(clear).toBeDisabled()
  await user.click(screen.getByRole('button', { name: '刷新购物车提案' }))
  await waitFor(() => expect(clear).toBeEnabled())
  expect(props.api.clearExpired).not.toHaveBeenCalled()
})

it('disables confirmation and the original button when the fresh preview becomes empty', async () => {
  const props = setup(), user = userEvent.setup()
  vi.mocked(props.api.expiredSummary).mockResolvedValueOnce({ expired_count: 1, cutoff: pending.created_at }).mockResolvedValue({ expired_count: 0, cutoff: pending.created_at })
  render(<CartProposals {...props} />)
  const clear = await screen.findByRole('button', { name: '一键清空过期提案' })
  await waitFor(() => expect(clear).toBeEnabled())
  await user.click(clear)
  const dialog = screen.getByRole('dialog', { name: '清空过期提案' })
  expect(dialog).toHaveTextContent('当前没有需要清空的过期提案。')
  expect(within(dialog).getByRole('button', { name: '确认清空' })).toBeDisabled()
  await user.click(within(dialog).getByRole('button', { name: '取消' }))
  expect(clear).toBeDisabled()
  expect(props.api.clearExpired).not.toHaveBeenCalled()
})

it('ignores a canceled preview arriving after a newer preview', async () => {
  const props = setup(), user = userEvent.setup()
  let finish!: (value: { expired_count: number; cutoff: string }) => void
  vi.mocked(props.api.expiredSummary).mockResolvedValueOnce({ expired_count: 1, cutoff: pending.created_at }).mockImplementationOnce(() => new Promise(resolve => { finish = resolve })).mockResolvedValue({ expired_count: 3, cutoff: pending.created_at })
  render(<CartProposals {...props} />)
  const clear = await screen.findByRole('button', { name: '一键清空过期提案' })
  await waitFor(() => expect(clear).toBeEnabled())
  await user.click(clear)
  const dialog = screen.getByRole('dialog', { name: '清空过期提案' })
  expect(within(dialog).getByRole('button', { name: '确认清空' })).toBeDisabled()
  const signal = vi.mocked(props.api.expiredSummary).mock.calls[1][0]!
  await user.click(within(dialog).getByRole('button', { name: '取消' }))
  expect(signal.aborted).toBe(true)
  await user.click(clear)
  await waitFor(() => expect(screen.getByRole('dialog', { name: '清空过期提案' })).toHaveTextContent('本次将清理 3 条过期提案'))
  finish({ expired_count: 0, cutoff: pending.created_at })
  await waitFor(() => expect(screen.getByRole('dialog', { name: '清空过期提案' })).toHaveTextContent('本次将清理 3 条过期提案'))
  expect(props.api.clearExpired).not.toHaveBeenCalled()
})

it('keeps a failed preview read-only and permits explicit recount', async () => {
  const props = setup(), user = userEvent.setup()
  vi.mocked(props.api.expiredSummary).mockResolvedValueOnce({ expired_count: 1, cutoff: pending.created_at }).mockRejectedValueOnce(new CommerceError(503)).mockResolvedValue({ expired_count: 2, cutoff: pending.created_at })
  render(<CartProposals {...props} />)
  const clear = await screen.findByRole('button', { name: '一键清空过期提案' })
  await waitFor(() => expect(clear).toBeEnabled())
  await user.click(clear)
  const dialog = screen.getByRole('dialog', { name: '清空过期提案' })
  await within(dialog).findByRole('alert')
  expect(within(dialog).getByRole('button', { name: '确认清空' })).toBeDisabled()
  await user.click(within(dialog).getByRole('button', { name: '重新统计' }))
  await within(dialog).findByText('本次将清理 2 条过期提案')
  expect(within(dialog).getByRole('button', { name: '确认清空' })).toBeEnabled()
  expect(props.api.clearExpired).not.toHaveBeenCalled()
})

it('disables cleanup after individually deleting the last expired proposal', async () => {
  const props = setup(), user = userEvent.setup()
  vi.mocked(props.api.expiredSummary).mockResolvedValueOnce({ expired_count: 1, cutoff: pending.created_at }).mockResolvedValue({ expired_count: 0, cutoff: pending.created_at })
  vi.mocked(props.api.list).mockResolvedValue([{ ...pending, status: 'expired', finished_at: pending.created_at }])
  render(<CartProposals {...props} />)
  await confirmDeletion(user)
  await screen.findByText('提案已删除，未修改购物车。')
  await waitFor(() => expect(screen.getByRole('button', { name: '一键清空过期提案' })).toBeDisabled())
})

it('does not claim success or automatically retry an uncertain cleanup', async () => {
  const props = { ...setup(), onChanged: vi.fn() }, user = userEvent.setup()
  vi.mocked(props.api.clearExpired).mockRejectedValue(new CommerceError(503))
  render(<CartProposals {...props} />)
  const clear = await screen.findByRole('button', { name: '一键清空过期提案' })
  await waitFor(() => expect(clear).toBeEnabled())
  await user.click(clear)
  await user.click(within(screen.getByRole('dialog', { name: '清空过期提案' })).getByRole('button', { name: '确认清空' }))
  await screen.findByRole('alert')
  expect(screen.queryByText(/已清空 \d+ 条/)).not.toBeInTheDocument()
  expect(screen.getByText('待确认 · 尚未修改')).toBeVisible()
  expect(props.api.clearExpired).toHaveBeenCalledOnce()
  expect(props.onChanged).not.toHaveBeenCalled()
})

it('distinguishes confirmed cleanup from a failed list refresh', async () => {
  const props = { ...setup(), onChanged: vi.fn() }, user = userEvent.setup()
  vi.mocked(props.api.list).mockResolvedValueOnce([pending]).mockRejectedValue(new CommerceError(503))
  render(<CartProposals {...props} />)
  const clear = await screen.findByRole('button', { name: '一键清空过期提案' })
  await waitFor(() => expect(clear).toBeEnabled())
  await user.click(clear)
  await user.click(within(screen.getByRole('dialog', { name: '清空过期提案' })).getByRole('button', { name: '确认清空' }))
  await screen.findByText('已清空 1 条过期提案，但列表刷新失败，请刷新后核对。')
  expect(screen.getByRole('alert')).toBeVisible()
  expect(props.onChanged).toHaveBeenCalledOnce()
  expect(screen.getByText('待确认 · 尚未修改')).toBeVisible()
})

it('submits an expired cleanup double click only once and reports an empty result', async () => {
  const props = setup(), user = userEvent.setup()
  let finish!: (value: { cleared_count: number }) => void
  vi.mocked(props.api.clearExpired).mockImplementation(() => new Promise(resolve => { finish = resolve }))
  render(<CartProposals {...props} />)
  const clear = await screen.findByRole('button', { name: '一键清空过期提案' })
  await waitFor(() => expect(clear).toBeEnabled())
  await user.click(clear)
  const confirm = within(screen.getByRole('dialog', { name: '清空过期提案' })).getByRole('button', { name: '确认清空' })
  fireEvent.click(confirm); fireEvent.click(confirm)
  expect(props.api.clearExpired).toHaveBeenCalledOnce()
  expect(clear).toBeDisabled()
  finish({ cleared_count: 0 })
  await screen.findByText('暂无需要清空的过期提案。')
  expect(screen.getByText('待确认 · 尚未修改')).toBeVisible()
})

async function confirmDeletion(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole('button', { name: '删除提案' }))
  const dialog = await screen.findByRole('dialog', { name: '删除提案' })
  await user.click(within(dialog).getByRole('button', { name: '确认删除' }))
}

it.each(['cancel', 'close', 'escape'])('asks before deleting and leaves the proposal unchanged on %s', async method => {
  const props = { ...setup(), onChanged: vi.fn() }, user = userEvent.setup()
  render(<CartProposals {...props} />)
  await user.click(await screen.findByRole('button', { name: '删除提案' }))
  expect(props.api.reject).not.toHaveBeenCalled()
  expect(props.recovery.size).toBe(0)
  const dialog = await screen.findByRole('dialog', { name: '删除提案' })
  expect(within(dialog).getByText(pending.snapshot.product.name)).toBeVisible()
  expect(dialog).toHaveTextContent('1 件 → 3 件')
  if (method === 'escape') fireEvent(dialog, new Event('cancel', { bubbles: true, cancelable: true }))
  else await user.click(within(dialog).getByRole('button', { name: method === 'cancel' ? '取消' : '关闭删除提案' }))
  expect(screen.queryByRole('dialog', { name: '删除提案' })).not.toBeInTheDocument()
  expect(screen.getByRole('heading', { name: pending.snapshot.product.name })).toBeVisible()
  expect(props.api.reject).not.toHaveBeenCalled()
  expect(props.onChanged).not.toHaveBeenCalled()
})

it('waits for a confirmed delete result and submits a double click only once', async () => {
  const props = { ...setup(), onChanged: vi.fn() }, user = userEvent.setup()
  let finish!: (value: typeof pending) => void
  vi.mocked(props.api.reject).mockImplementation(() => new Promise(resolve => { finish = resolve }))
  render(<CartProposals {...props} />)
  await user.click(await screen.findByRole('button', { name: '删除提案' }))
  const dialog = await screen.findByRole('dialog', { name: '删除提案' })
  const button = within(dialog).getByRole('button', { name: '确认删除' })
  fireEvent.click(button); fireEvent.click(button)
  expect(props.api.reject).toHaveBeenCalledOnce()
  expect(props.onChanged).not.toHaveBeenCalled()
  expect(screen.getByRole('heading', { name: pending.snapshot.product.name })).toBeVisible()
  finish({ ...pending, status: 'rejected', finished_at: pending.created_at })
  await screen.findByText('提案已删除，未修改购物车。')
  expect(props.onChanged).toHaveBeenCalledOnce()
})

it('discards an expired proposal only after confirmation, without cart execution, and keeps it removed on refresh', async () => {
  const props = setup(), user = userEvent.setup()
  const expired = { ...pending, status: 'expired' as const, finished_at: pending.created_at }
  vi.mocked(props.api.list).mockResolvedValue([expired])
  render(<CartProposals {...props} />)
  await confirmDeletion(user)
  await screen.findByText('提案已删除，未修改购物车。')
  expect(props.api.reject).toHaveBeenCalledExactlyOnceWith(pending.proposal_id, expect.any(AbortSignal))
  expect(props.api.confirm).not.toHaveBeenCalled()
  expect(screen.queryByRole('heading', { name: pending.snapshot.product.name })).not.toBeInTheDocument()
  vi.mocked(props.api.list).mockResolvedValue([{ ...expired, status: 'rejected' }])
  await user.click(screen.getByRole('button', { name: '刷新购物车提案' }))
  await waitFor(() => expect(screen.queryByRole('heading', { name: pending.snapshot.product.name })).not.toBeInTheDocument())
})

it('keeps an uncertain delete for an expired proposal until the original withdrawal is recovered', async () => {
  const props = setup(), user = userEvent.setup()
  const expired = { ...pending, status: 'expired' as const, finished_at: pending.created_at }
  props.recovery.set(pending.proposal_id, { id: pending.proposal_id, digest: pending.digest, action: 'reject' })
  vi.mocked(props.api.list).mockResolvedValue([expired])
  vi.mocked(props.api.get).mockResolvedValue(expired)
  render(<CartProposals {...props} />)
  await screen.findByText('已过期 · 未执行')
  expect(props.recovery.size).toBe(1)
  await user.click(screen.getByRole('button', { name: '查询并恢复原操作' }))
  await screen.findByText('提案已删除，未修改购物车。')
  expect(props.api.reject).toHaveBeenCalledOnce()
  expect(props.api.confirm).not.toHaveBeenCalled()
})

it('shows the published product image without changing the reviewed quantity or price', async () => {
  const props = setup(), product = pending.snapshot.product
  const asset = '70000000-0000-4000-8000-000000000001'
  const fetcher = vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({ product_id: product.product_id, sku: product.sku, name: product.name, category: 'digital', description: '公开资料', price_minor: 99900, currency: 'CNY', images: [{ asset_id: asset, alt: '提案商品图片' }] }), { headers: { 'Content-Type': 'application/json' } }))
  try {
    render(<CartProposals {...props} />)
    expect(await screen.findByRole('img', { name: '提案商品图片' })).toHaveAttribute('src', `/storefront/products/${product.product_id}/images/${asset}`)
    expect(screen.getByText(/1 件 → 3 件/)).toBeVisible()
    expect(props.api.confirm).not.toHaveBeenCalled()
  } finally { fetcher.mockRestore() }
})

it('retains the original delete action when a reply does not prove withdrawal or prior execution', async () => {
  const props = setup(), user = userEvent.setup()
  vi.mocked(props.api.reject).mockResolvedValue({ ...pending, status: 'expired', finished_at: pending.created_at })
  render(<CartProposals {...props} />)
  await confirmDeletion(user)
  await screen.findByRole('alert')
  expect(props.recovery.get(pending.proposal_id)).toEqual({ id: pending.proposal_id, digest: pending.digest, action: 'reject' })
  expect(screen.getByRole('button', { name: '查询并恢复原操作' })).toBeVisible()
  expect(props.api.confirm).not.toHaveBeenCalled()
})
it('reviews absolute quantity and prices then requires explicit second confirmation', async () => {
  const props = setup(), user = userEvent.setup()
  render(<CartProposals {...props} />)
  await screen.findByRole('heading', { name: '无线降噪耳机' })
  expect(screen.getByText(/1 件 → 3 件/)).toBeVisible()
  expect(screen.getByText(/库存不足/)).toBeVisible()
  await user.click(screen.getByRole('button', { name: '核对购物车修改' }))
  const dialog = screen.getByRole('dialog', { name: '确认修改购物车' })
  expect(dialog.parentElement).toBe(document.body)
  expect(dialog).toHaveTextContent('1 件 → 3 件')
  expect(dialog).toHaveTextContent('CNY 897.00')
  expect(screen.queryByRole('group', { name: '明确确认购物车修改' })).not.toBeInTheDocument()
  expect(props.api.confirm).not.toHaveBeenCalled()
  await user.click(screen.getByRole('button', { name: '暂不执行' }))
  expect(screen.queryByRole('dialog', { name: '确认修改购物车' })).not.toBeInTheDocument()
  expect(props.api.confirm).not.toHaveBeenCalled()
  await user.click(screen.getByRole('button', { name: '核对购物车修改' }))
  await user.click(screen.getByRole('button', { name: '已核对，确认修改购物车' }))
  await screen.findByText('本次执行结果')
  expect(props.api.confirm).toHaveBeenCalledTimes(1)
  await user.click(screen.getByRole('button', { name: '前往购物车核对' }))
  expect(props.openCart).toHaveBeenCalledOnce()
})
it.each(['confirm', 'reject'] as const)('unknown %s keeps the original action across remount', async action => {
  const props = setup(), user = userEvent.setup()
  vi.mocked(props.api[action]).mockRejectedValueOnce(new CommerceError())
  const view = render(<CartProposals {...props} />)
  if (action === 'confirm') {
    await user.click(await screen.findByRole('button', { name: '核对购物车修改' }))
    await user.click(screen.getByRole('button', { name: '已核对，确认修改购物车' }))
  } else await confirmDeletion(user)
  await screen.findByRole('alert'); expect(props.recovery.size).toBe(1)
  view.unmount(); vi.mocked(props.api.list).mockResolvedValue([])
  render(<CartProposals {...props} />)
  await user.click(await screen.findByRole('button', { name: '查询并恢复原操作' }))
  await waitFor(() => expect(props.api[action]).toHaveBeenCalledTimes(2))
  expect(vi.mocked(props.api[action]).mock.calls[0].slice(0, -1)).toEqual(vi.mocked(props.api[action]).mock.calls[1].slice(0, -1))
})
it('closes cart review without submitting and disables confirmation when its proposal expires while open', async () => {
  const props = setup(), user = userEvent.setup()
  render(<CartProposals {...props} />)
  await user.click(await screen.findByRole('button', { name: '核对购物车修改' }))
  fireEvent(screen.getByRole('dialog', { name: '确认修改购物车' }), new Event('cancel', { bubbles: true, cancelable: true }))
  expect(screen.queryByRole('dialog', { name: '确认修改购物车' })).not.toBeInTheDocument()
  expect(props.api.confirm).not.toHaveBeenCalled()
  await user.click(screen.getByRole('button', { name: '核对购物车修改' }))
  const clock = vi.spyOn(Date, 'now').mockReturnValue(Date.parse(pending.expires_at) + 1)
  try {
    const dialog = screen.getByRole('dialog', { name: '确认修改购物车' })
    const submit = within(dialog).getByRole('button', { name: '已核对，确认修改购物车' })
    await waitFor(() => expect(submit).toBeDisabled(), { timeout: 2000 })
    expect(within(dialog).getByText('确认期限已到，请刷新状态')).toBeVisible()
    await user.click(submit)
    expect(props.api.confirm).not.toHaveBeenCalled()
    await user.click(within(dialog).getByRole('button', { name: '关闭确认修改购物车' }))
    expect(screen.queryByRole('dialog', { name: '确认修改购物车' })).not.toBeInTheDocument()
  } finally { clock.mockRestore() }
})
it('recovers committed results by reading and never repeats a write', async () => {
  const props = setup(), user = userEvent.setup()
  props.recovery.set(pending.proposal_id, { id: pending.proposal_id, digest: pending.digest, action: 'confirm' })
  vi.mocked(props.api.get).mockResolvedValue(applied)
  render(<CartProposals {...props} />)
  await user.click(await screen.findByRole('button', { name: '查询并恢复原操作' }))
  await screen.findByText('本次执行结果')
  expect(props.api.confirm).not.toHaveBeenCalled(); expect(props.recovery.size).toBe(0)
})

it.each([
  { proposal: { ...pending, status: 'expired' as const, finished_at: pending.created_at }, label: '已过期 · 未执行' },
  {
    proposal: {
      ...pending,
      created_at: new Date(Date.now() - 1_000_000).toISOString(),
      expires_at: new Date(Date.now() - 100_000).toISOString(),
    },
    label: '确认期限已到，请刷新状态',
  },
])('blocks confirmation for expired proposal state %#', async ({ proposal, label }) => {
  const props = setup()
  vi.mocked(props.api.list).mockResolvedValue([proposal])
  render(<CartProposals {...props} />)
  expect(await screen.findByText(label)).toBeVisible()
  expect(screen.queryByRole('button', { name: '核对购物车修改' })).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: '删除提案' })).toBeEnabled()
  expect(props.api.confirm).not.toHaveBeenCalled()
  expect(props.api.reject).not.toHaveBeenCalled()
})

it.each(['applied', 'stale'] as const)('shows the recovered %s outcome while preserving another targeted proposal', async status => {
  const props = setup(), user = userEvent.setup()
  const target = { ...pending, proposal_id: '10000000-0000-4000-8000-000000000099', snapshot: { ...pending.snapshot, product: { ...pending.snapshot.product, name: '另一件商品' } } }
  props.recovery.set(pending.proposal_id, { id: pending.proposal_id, digest: pending.digest, action: 'confirm' })
  vi.mocked(props.api.get).mockResolvedValueOnce(target).mockResolvedValueOnce({ ...applied, status, result: status === 'applied' ? applied.result : null })
  render(<CartProposals {...props} proposalId={target.proposal_id} />)
  await screen.findByRole('heading', { name: '另一件商品' })
  await user.click(screen.getByRole('button', { name: '查询并恢复原操作' }))
  await screen.findByText(status === 'applied' ? '已修改购物车' : '购物车或商品已变化 · 未执行，请重新提案')
  expect(screen.getByRole('heading', { name: '另一件商品' })).toBeVisible()
  if (status === 'applied') {
    await user.click(screen.getByRole('button', { name: '前往购物车核对' }))
    expect(props.openCart).toHaveBeenCalledOnce()
  }
  expect(props.api.confirm).not.toHaveBeenCalled()
  expect(props.recovery.size).toBe(0)
})
it.each([
  { result: { ...applied.result!, quantity: 4 } }, { result: { ...applied.result!, cart_version: 1 } },
  { snapshot: { ...pending.snapshot, before_quantity: 3 } },
  { input: { ...pending.input, quantity: true } }, { digest: 'bad' }, { unexpected: true },
])('rejects mismatched or unreviewable proposal data %j', value => {
  expect(() => parseCartProposal({ ...applied, ...value })).toThrow()
})

function render(ui: ReactNode) { return renderUI(ui, { wrapper: SuccessFeedbackProvider }) }
