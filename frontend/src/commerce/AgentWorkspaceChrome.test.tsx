import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import { AgentApprovalBar, AgentWorkspaceHeader } from './AgentWorkspaceChrome'
import { CommerceError } from './api'
import type { CommerceApi } from './api'
import type { CartProposalApi } from './cartProposalApi'
import type { DispatchProposalApi } from './dispatchProposalApi'
import type { MerchantOverviewApi } from './merchantOverviewApi'

const pending = { status: 'pending', expires_at: '2099-09-28T00:00:00Z' }

it.each([
  ['catalog_manager', true, '/demo/app#merchant'],
  ['catalog_editor', true, '/demo/app#merchant'],
  [null, true, '/demo/app#agent'],
  ['catalog_manager', false, '/app#merchant'],
  ['catalog_editor', false, '/app#merchant'],
  [null, false, '/app#agent'],
] as const)('brands the %s workspace and makes its home link work in portfolio=%s', async (role, portfolio, href) => {
  const navigate = vi.fn(), user = userEvent.setup()
  render(<AgentWorkspaceHeader role={role} portfolio={portfolio} accountName="测试用户" storeName="测试店铺" leaving={false}
    tab={role ? 'merchant' : 'agent'} navigate={navigate} ask={vi.fn()} tasks={vi.fn()} logout={vi.fn()} />)
  const home = screen.getByRole('link', { name: role ? '商枢商家首页' : '商枢购物助手' })
  expect(home).toHaveAttribute('href', href)
  expect(home).toHaveTextContent('商枢')
  expect(home).toHaveTextContent(role ? '商家工作台' : '顾客工作台')
  expect(home).toHaveTextContent(role ? '经营有序，增长有据' : '好商品 · 更大的可能')
  expect(home.querySelector('img')).toHaveAttribute('src', '/assets/shangshu-mark.svg')
  await user.click(home)
  expect(navigate).toHaveBeenCalledExactlyOnceWith(role ? 'merchant' : 'agent')
})

it('preserves a modified logo click as a real home link instead of changing the current workspace', () => {
  const navigate = vi.fn()
  render(<AgentWorkspaceHeader role="catalog_manager" portfolio accountName="周宁" storeName="测试店铺" leaving={false}
    navigate={navigate} ask={vi.fn()} tasks={vi.fn()} logout={vi.fn()} />)
  let preventedBeforeNativeNavigation = true
  const preventNativeNavigation = (event: MouseEvent) => { preventedBeforeNativeNavigation = event.defaultPrevented; event.preventDefault() }
  document.addEventListener('click', preventNativeNavigation, { once: true })
  fireEvent.click(screen.getByRole('link', { name: '商枢商家首页' }), { ctrlKey: true })
  expect(preventedBeforeNativeNavigation).toBe(false)
  expect(navigate).not.toHaveBeenCalled()
})

it('preserves search, notifications and the account menu around the rebranded header', async () => {
  const user = userEvent.setup(), ask = vi.fn(), tasks = vi.fn(), logout = vi.fn()
  render(<AgentWorkspaceHeader role="catalog_manager" portfolio accountName="周宁" storeName="传入的店铺名称" leaving={false}
    navigate={vi.fn()} ask={ask} tasks={tasks} logout={logout} />)
  await user.type(screen.getByRole('textbox', { name: '搜索商品、订单或问题' }), '  查询订单  {Enter}')
  expect(ask).toHaveBeenCalledExactlyOnceWith('查询订单')
  await user.click(screen.getByRole('button', { name: '查看待审批任务' }))
  expect(tasks).toHaveBeenCalledOnce()
  await user.click(screen.getByLabelText('打开账户菜单'))
  expect(screen.getByText('传入的店铺名称')).toBeVisible()
  await user.click(screen.getByRole('button', { name: '退出本站' }))
  expect(logout).toHaveBeenCalledOnce()
})

function sources() {
  const proposals = vi.fn().mockResolvedValue([pending, { ...pending, expires_at: '2000-01-01T00:00:00Z' }])
  const carts = vi.fn().mockResolvedValue([pending]), shipments = vi.fn().mockResolvedValue([])
  const read = vi.fn().mockResolvedValue({ buckets: [{ kind: 'refund_review', count: 2, capped: false }, { kind: 'payment_review', count: 0, capped: false }, { kind: 'bill_attention', count: 0, capped: false }] })
  return { proposals, carts, shipments, read, api: { proposals } as unknown as CommerceApi, cart: { list: carts } as unknown as CartProposalApi,
    dispatch: { list: shipments } as unknown as DispatchProposalApi, overview: { read } as unknown as MerchantOverviewApi }
}

it('keeps the merchant reminder dot until pending approvals are actually cleared', async () => {
  const data = sources(), open = vi.fn(), denied = vi.fn(), user = userEvent.setup()
  const view = render(<AgentApprovalBar {...data} role="catalog_manager" refresh={0} open={open} onForbidden={denied} />)
  const button = screen.getByRole('button', { name: '待确认操作' })
  await waitFor(() => expect(button).toHaveTextContent('待我审批 3 项'))
  expect(button.querySelector('.approval-attention-dot')).not.toBeNull()
  expect(button).toHaveAttribute('aria-description', '有待处理审批')
  await user.click(button)
  expect(open).toHaveBeenCalledOnce()
  expect(button.querySelector('.approval-attention-dot')).not.toBeNull()
  data.proposals.mockResolvedValue([])
  data.read.mockResolvedValue({ buckets: ['refund_review','payment_review','bill_attention'].map(kind => ({ kind, count: 0, capped: false })) })
  view.rerender(<AgentApprovalBar {...data} role="catalog_manager" refresh={1} open={open} onForbidden={denied} />)
  await waitFor(() => expect(button).toHaveTextContent('待我审批 0 项'))
  expect(button.querySelector('.approval-attention-dot')).toBeNull()
  expect(button).not.toHaveAttribute('aria-description')
})

it('does not show a merchant reminder for customer items, loading, or only expired proposals', async () => {
  const data = sources(), open = vi.fn(), denied = vi.fn()
  const view = render(<AgentApprovalBar {...data} role={null} refresh={0} open={open} onForbidden={denied} />)
  await waitFor(() => expect(screen.getByRole('button', { name: '待确认操作' })).toHaveTextContent('待我确认 1 项'))
  expect(document.querySelector('.approval-attention-dot')).toBeNull()
  data.proposals.mockResolvedValue([{...pending, expires_at:'2000-01-01T00:00:00Z'}])
  data.read.mockResolvedValue({ buckets: ['refund_review','payment_review','bill_attention'].map(kind => ({ kind, count: 0, capped: false })) })
  view.rerender(<AgentApprovalBar {...data} role="catalog_manager" refresh={1} open={open} onForbidden={denied} />)
  expect(document.querySelector('.approval-attention-dot')).toBeNull()
  await waitFor(() => expect(screen.getByRole('button', { name: '待确认操作' })).toHaveTextContent('待我审批 0 项'))
  expect(document.querySelector('.approval-attention-dot')).toBeNull()
})

it('keeps a reminder for verified merchant work when another count is unavailable, and clears on identity change', async () => {
  const data = sources(), open = vi.fn(), denied = vi.fn()
  data.proposals.mockRejectedValue(new CommerceError(503))
  const view = render(<AgentApprovalBar {...data} role="catalog_manager" refresh={0} open={open} onForbidden={denied} />)
  await screen.findByText('部分数据待核对')
  expect(screen.getByRole('button', { name: '待确认操作' })).toHaveTextContent('—')
  expect(document.querySelector('.approval-attention-dot')).not.toBeNull()
  view.rerender(<AgentApprovalBar {...data} role={null} refresh={1} open={open} onForbidden={denied} />)
  expect(document.querySelector('.approval-attention-dot')).toBeNull()
  await waitFor(() => expect(screen.getByRole('button', { name: '待确认操作' })).toHaveTextContent('待我确认 1 项'))
  expect(document.querySelector('.approval-attention-dot')).toBeNull()
})

it('counts current pending proposals and actual merchant attention without including expired proposals', async () => {
  const data = sources(), open = vi.fn(), user = userEvent.setup()
  render(<AgentApprovalBar {...data} role="catalog_manager" refresh={0} open={open} onForbidden={vi.fn()} />)
  const bar = screen.getByRole('region', { name: '待处理任务概览' })
  await waitFor(() => expect(within(bar).getByRole('button', { name: '待确认操作' })).toHaveTextContent('待我审批 3 项'))
  expect(within(bar).getByText(/个商品变更待审核/)).toHaveTextContent('1 个商品变更待审核')
  await user.click(within(bar).getByRole('button', { name: '待确认操作' }))
  expect(open).toHaveBeenCalledOnce()
  expect(data.carts).not.toHaveBeenCalled()
})

it('does not present a failed read as zero and reports confirmed access revocation', async () => {
  const data = sources(), denied = vi.fn()
  data.proposals.mockRejectedValueOnce(new CommerceError(503))
  const view = render(<AgentApprovalBar {...data} role="catalog_manager" refresh={0} open={vi.fn()} onForbidden={denied} />)
  await screen.findByText('部分数据待核对')
  expect(screen.getByRole('button', { name: '待确认操作' })).toHaveTextContent('—')
  expect(denied).not.toHaveBeenCalled()
  data.proposals.mockRejectedValueOnce(new CommerceError(403, 'FORBIDDEN'))
  view.rerender(<AgentApprovalBar {...data} role="catalog_manager" refresh={1} open={vi.fn()} onForbidden={denied} />)
  await waitFor(() => expect(denied).toHaveBeenCalledOnce())
})

it('reads only customer cart proposals for a customer identity', async () => {
  const data = sources()
  render(<AgentApprovalBar {...data} role={null} refresh={0} open={vi.fn()} onForbidden={vi.fn()} />)
  await waitFor(() => expect(screen.getByRole('button', { name: '待确认操作' })).toHaveTextContent('待我确认 1 项'))
  expect(data.carts).toHaveBeenCalledOnce()
  expect(data.proposals).not.toHaveBeenCalled()
  expect(data.shipments).not.toHaveBeenCalled()
  expect(data.read).not.toHaveBeenCalled()
})

it('opens the actual operational list represented by each merchant count', async () => {
  const data = sources(), navigate = vi.fn(), openList = vi.fn(), user = userEvent.setup()
  data.read.mockResolvedValue({ buckets: [{ kind: 'refund_review', count: 2, capped: false }, { kind: 'payment_review', count: 1, capped: false }, { kind: 'bill_attention', count: 2, capped: false }] })
  render(<AgentApprovalBar {...data} role="catalog_manager" refresh={0} open={vi.fn()} openList={openList} navigate={navigate} onForbidden={vi.fn()} />)
  await waitFor(() => expect(screen.getByRole('button', { name: '待确认操作' })).toHaveTextContent('6 项'))
  await user.click(screen.getByRole('button', { name: '2 个退款核查待处理' }))
  expect(navigate).toHaveBeenLastCalledWith('refund-reviews')
  await user.click(screen.getByRole('button', { name: '1 个支付记录待核查' }))
  expect(navigate).toHaveBeenLastCalledWith('payment-reviews')
  await user.click(screen.getByRole('button', { name: '2 个账单差异待处理' }))
  expect(navigate).toHaveBeenLastCalledWith('reconciliation-reviews')
  await user.click(screen.getByRole('button', { name: '1 个商品变更待审核' }))
  expect(openList).toHaveBeenCalledWith('catalog')
})

it('keeps unavailable billing outside the visible task total in the portfolio Demo', async () => {
  const data = sources()
  data.read.mockResolvedValue({ buckets: [{ kind: 'refund_review', count: 2, capped: false }, { kind: 'payment_review', count: 1, capped: false }, { kind: 'bill_attention', count: 2, capped: false }] })
  render(<AgentApprovalBar {...data} role="catalog_manager" refresh={0} open={vi.fn()} billingAvailable={false} onForbidden={vi.fn()} />)
  await waitFor(() => expect(screen.getByRole('button', { name: '待确认操作' })).toHaveTextContent('4 项'))
  expect(screen.queryByRole('button', { name: /账单差异待处理/ })).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: /支付记录待核查/ })).toHaveTextContent('1 个支付记录待核查')
})
