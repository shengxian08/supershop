import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import { AgentAftersaleProposal } from './AgentAftersaleProposal'
import type { AgentAftersaleApi, AgentAftersaleProposal as Proposal } from './agentAftersaleApi'

const pending: Proposal = { proposal_id: '10000000-0000-4000-8000-000000000001', digest: 'a'.repeat(64), content_version: 1, status: 'pending', input: { order_id: '20000000-0000-4000-8000-000000000001', reason: '测试商品损坏', policy_ids: [] }, snapshot: { order_no: 'PUBLIC-1', status: 'paid', currency: 'CNY', total_amount_minor: 597, observed_at: '2026-10-04T00:00:00Z' }, expires_at: '2099-10-04T00:00:00Z', requires_explicit_confirmation: true, result: null }
it('requires a separate click and recovers a lost confirmation response through the saved receipt', async () => {
  const get = vi.fn<AgentAftersaleApi['get']>().mockResolvedValue(pending)
  const confirm = vi.fn<AgentAftersaleApi['confirm']>().mockRejectedValue(new Error('lost response'))
  const api: AgentAftersaleApi = { get, confirm, reject: vi.fn(), policy: vi.fn() }
  render(<AgentAftersaleProposal api={api} proposalId={pending.proposal_id} onChanged={() => {}} onForbidden={() => {}} />)
  await screen.findByText('测试商品损坏')
  expect(confirm).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: '确认提交售后申请' }))
  await waitFor(() => expect(confirm).toHaveBeenCalledWith(pending.proposal_id, pending.digest))
  await screen.findByText(/结果尚未确认/)
  get.mockResolvedValue({ ...pending, status: 'confirmed', requires_explicit_confirmation: false, result: { case_id: '30000000-0000-4000-8000-000000000001' } })
  fireEvent.click(screen.getByRole('button', { name: '查询当前记录' }))
  await screen.findByText('申请已提交')
  expect(confirm).toHaveBeenCalledTimes(1)
})
