import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import { cartProposalFixture } from './cartProposalFixtures'
import type { CartProposal } from './cartProposalApi'

it('updates the real approval total and cart count after a confirmed deletion without closing the panel', async () => {
  const id = cartProposalFixture.input.product_id
  const secondId = 'a1000000-0000-4000-8000-000000000002'
  const proposals: CartProposal[] = [cartProposalFixture, { ...cartProposalFixture, proposal_id: secondId, client_request_id: secondId }]
  const writes: string[] = []
  const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } })
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input), window.location.origin).pathname
    if (init?.method === 'POST') writes.push(path)
    if (path === '/auth/session') return json({ authenticated: true, login_available: true, tenant_id: id, customer_id: id, subject: 'delete-fixture-customer', csrf_token: 'c'.repeat(43), expires_at: new Date(Date.now() + 3600000).toISOString() })
    if (path === '/demo/meta') return json({ model_provider: 'deterministic' })
    if (path === '/commerce/access') return json({ role: null })
    if (path === '/commerce/cart-proposals') return json({ items: proposals.filter(p => p.status !== 'rejected') })
    if (path === '/commerce/cart-proposals/expired-summary') return json({ expired_count: 0, cutoff: new Date().toISOString() })
    if (path === `/commerce/cart-proposals/${cartProposalFixture.proposal_id}/reject` && init?.method === 'POST') {
      proposals[0] = { ...proposals[0], status: 'rejected', finished_at: new Date().toISOString() }
      return json(proposals[0])
    }
    if (path === '/agent/sessions') return json({ sessions: [], has_more: false, next_cursor: null })
    return json({ items: [], has_more: false, next_cursor: null })
  }))
  window.history.replaceState(null, '', '/demo/app#agent')
  try {
    const { CommerceApp } = await import('./CommerceApp'), user = userEvent.setup()
    render(<CommerceApp />)
    const bar = await screen.findByRole('region', { name: '待处理任务概览' })
    const total = within(bar).getByRole('button', { name: '待确认操作' })
    await waitFor(() => expect(total).toHaveTextContent('待我确认 2 项'))
    await user.click(total)
    const panel = await screen.findByRole('region', { name: 'Agent 购物车修改提案' })
    const first = panel.querySelector(`[data-proposal-id="${cartProposalFixture.proposal_id}"]`) as HTMLElement
    await user.click(within(first).getByRole('button', { name: '删除提案' }))
    await user.click(within(screen.getByRole('dialog', { name: '删除提案' })).getByRole('button', { name: '取消' }))
    expect(total).toHaveTextContent('待我确认 2 项')
    expect(writes).toEqual([])
    await user.click(within(first).getByRole('button', { name: '删除提案' }))
    await user.click(within(screen.getByRole('dialog', { name: '删除提案' })).getByRole('button', { name: '确认删除' }))
    await screen.findByText('提案已删除，未修改购物车。')
    expect(panel).not.toContainElement(screen.getByText('提案已删除，未修改购物车。'))
    await waitFor(() => expect(total).toHaveTextContent('待我确认 1 项'))
    expect(within(bar).getByRole('button', { name: '1 个购物车方案待确认' })).toBeVisible()
    expect(panel.querySelector(`[data-proposal-id="${cartProposalFixture.proposal_id}"]`)).toBeNull()
    expect(panel.querySelector(`[data-proposal-id="${secondId}"]`)).not.toBeNull()
    expect(writes).toEqual([`/commerce/cart-proposals/${cartProposalFixture.proposal_id}/reject`])
  } finally { vi.unstubAllGlobals(); window.history.replaceState(null, '', '/app') }
})
