import { act, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import { Proposals } from './Proposals'
import { CommerceError, createCommerceApi, parseProposal } from './api'

const id = '10000000-0000-4000-8000-000000000001'
export const proposalFixture = {
  proposal_id: id, client_request_id: id, digest: 'a'.repeat(64), status: 'pending',
  input: { operation: 'create', product_id: null, expected_version: null, sku: 'TEST-SKU',
    content: { name: '商品草稿', description: '需要确认的说明', price_minor: 12300, currency: 'CNY', images: [] } },
  before: null, published_before: null, result: null, created_at: '2026-09-12T00:00:00Z', expires_at: '2099-09-12T00:15:00Z', finished_at: null,
}
it('shows exact proposed values and sends only the saved digest on explicit confirmation', async () => {
  const user = userEvent.setup(), pending = parseProposal(proposalFixture)
  const api = { ...createCommerceApi(), proposals: vi.fn().mockResolvedValue([pending]), confirmProposal: vi.fn().mockResolvedValue(pending) }
  render(<Proposals api={api} />)
  await screen.findByText('需要确认的说明')
  expect(screen.getByText(/123.00/)).toBeInTheDocument()
  expect(api.confirmProposal).not.toHaveBeenCalled()
  await user.click(screen.getByRole('button', { name: '确认执行：新建草稿' }))
  await waitFor(() => expect(api.confirmProposal).toHaveBeenCalled())
  expect(api.confirmProposal.mock.calls[0].slice(0, 2)).toEqual([id, 'a'.repeat(64)])
})

it('explains that an applied price update remains a draft until a merchant publishes it', async () => {
  const product = {
    product_id: id, sku: 'QL-ANC-01', name: '青岚降噪耳机', description: '商品说明',
    price_minor: 49900, currency: 'CNY', status: 'active', version: 5,
    draft_revision: 3, published_revision: 3, has_unpublished_changes: false,
    created_at: '2026-09-12T00:00:00Z', updated_at: '2026-09-12T00:00:00Z',
    archived_at: null, images: [],
  }
  const applied = parseProposal({
    ...proposalFixture, status: 'applied', finished_at: '2026-09-12T00:01:00Z',
    input: { operation: 'update', product_id: id, expected_version: 5, sku: null,
      content: { name: product.name, description: product.description, price_minor: 32900, currency: 'CNY', images: [] } },
    before: product, published_before: { name: product.name, description: product.description, price_minor: 49900, currency: 'CNY', images: [] },
    result: { ...product, price_minor: 32900, version: 6, draft_revision: 4, published_revision: 3, has_unpublished_changes: true },
  })
  const api = { ...createCommerceApi(), proposals: vi.fn().mockResolvedValue([applied]) }
  const edit=vi.fn(), user=userEvent.setup()
  render(<Proposals api={api} onEditProduct={edit} />)
  expect(await screen.findByText(/工作草稿售价.*329\.00/)).toBeInTheDocument()
  expect(screen.getByText(/本次只保存工作草稿.*发布修改/)).toBeInTheDocument()
  expect(screen.getByText(/执行时顾客售价.*499\.00/)).toBeInTheDocument()
  await user.click(screen.getByRole('button',{name:'前往发布修改'}))
  expect(edit).toHaveBeenCalledWith(id, applied)
})
it('keeps confirmation retry bound to the original proposal and cannot claim unknown success', async () => {
  const user = userEvent.setup(), pending = parseProposal(proposalFixture), onChanged = vi.fn()
  const api = { ...createCommerceApi(), proposals: vi.fn().mockResolvedValue([pending]), confirmProposal: vi.fn().mockRejectedValue(new CommerceError()) }
  render(<Proposals api={api} onChanged={onChanged} />)
  const confirm = await screen.findByRole('button', { name: '确认执行：新建草稿' })
  await user.click(confirm)
  await screen.findByRole('alert')
  expect(screen.queryByText('已执行')).not.toBeInTheDocument()
  await user.click(confirm)
  expect(api.confirmProposal.mock.calls[0].slice(0, 2)).toEqual(api.confirmProposal.mock.calls[1].slice(0, 2))
  expect(onChanged).not.toHaveBeenCalled()
})
it('notifies the workbench after a validated rejection completes', async () => {
  const user = userEvent.setup(), pending = parseProposal(proposalFixture), onChanged = vi.fn()
  const api = { ...createCommerceApi(), proposals: vi.fn().mockResolvedValue([pending]), rejectProposal: vi.fn().mockResolvedValue({ ...pending, status: 'rejected' }) }
  render(<Proposals api={api} onChanged={onChanged} />)
  await user.click(await screen.findByRole('button', { name: '拒绝此提案' }))
  await screen.findByText('已拒绝')
  expect(onChanged).toHaveBeenCalledOnce()
})
it('rejects unknown states, inconsistent content and unbound versions', () => {
  expect(parseProposal(proposalFixture).status).toBe('pending')
  for (const changes of [{ status: 'approved' }, { digest: 'bad' }, { status: 'applied' },
    { input: { ...proposalFixture.input, operation: 'publish' } },
    { input: { ...proposalFixture.input, content: { ...proposalFixture.input.content, price_minor: -1 } } }]) {
    expect(() => parseProposal({ ...proposalFixture, ...changes })).toThrow()
  }
})

it.each(['read', 'confirm', 'reject'])('clears private catalog content after confirmed %s denial', async stage => {
  const user = userEvent.setup(), pending = parseProposal(proposalFixture), onForbidden = vi.fn()
  const denied = new CommerceError(403, 'FORBIDDEN')
  const api = { ...createCommerceApi(), proposals: vi.fn().mockResolvedValueOnce([pending]).mockRejectedValue(denied), confirmProposal: vi.fn().mockRejectedValue(denied), rejectProposal: vi.fn().mockRejectedValue(denied) }
  render(<Proposals api={api} onForbidden={onForbidden} />)
  await screen.findByText('需要确认的说明')
  await user.click(screen.getByRole('button', { name: stage === 'read' ? '刷新提案' : stage === 'confirm' ? '确认执行：新建草稿' : '拒绝此提案' }))
  await waitFor(() => expect(onForbidden).toHaveBeenCalledTimes(1))
  expect(screen.queryByText('需要确认的说明')).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '确认执行：新建草稿' })).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: '刷新提案' })).toBeDisabled()
})

it('does not treat a proxy 403 as proven revocation', async () => {
  const user = userEvent.setup(), pending = parseProposal(proposalFixture), onForbidden = vi.fn()
  const api = { ...createCommerceApi(), proposals: vi.fn().mockResolvedValue([pending]), confirmProposal: vi.fn().mockRejectedValue(new CommerceError(403, 'http')) }
  render(<Proposals api={api} onForbidden={onForbidden} />)
  await user.click(await screen.findByRole('button', { name: '确认执行：新建草稿' }))
  await screen.findByRole('alert')
  expect(onForbidden).not.toHaveBeenCalled()
  expect(screen.getByText('需要确认的说明')).toBeInTheDocument()
})

it('ignores a late denied write after the proposal panel unmounts', async () => {
  const user = userEvent.setup(), onForbidden = vi.fn(), pending = parseProposal(proposalFixture)
  let reject!: (cause: Error) => void
  const confirm = vi.fn().mockImplementation(() => new Promise((_resolve, fail) => { reject = fail }))
  const api = { ...createCommerceApi(), proposals: vi.fn().mockResolvedValue([pending]), confirmProposal: confirm }
  const view = render(<Proposals api={api} onForbidden={onForbidden} />)
  await user.click(await screen.findByRole('button', { name: '确认执行：新建草稿' }))
  const signal = confirm.mock.calls[0][2] as AbortSignal
  view.unmount()
  expect(signal.aborted).toBe(true)
  await act(async () => reject(new CommerceError(403, 'FORBIDDEN')))
  expect(onForbidden).not.toHaveBeenCalled()
})


it('opens an exact older proposal without falling back to the recent list or writing', async () => {
  const pending = parseProposal(proposalFixture), user = userEvent.setup()
  const api = { ...createCommerceApi(), proposal: vi.fn().mockResolvedValue(pending), proposals: vi.fn().mockResolvedValue([]) }
  render(<Proposals api={api} proposalId={pending.proposal_id} />)
  await waitFor(() => expect(api.proposal).toHaveBeenCalledWith(pending.proposal_id, expect.any(AbortSignal)))
  expect(api.proposals).not.toHaveBeenCalled()
  await user.click(screen.getByRole('button', { name: '刷新提案' }))
  await waitFor(() => expect(api.proposal).toHaveBeenCalledTimes(2))
})
