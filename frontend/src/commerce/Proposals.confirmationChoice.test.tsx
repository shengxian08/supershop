import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import { Proposals } from './Proposals'
import { createCommerceApi } from './api'
import { catalogApplied, catalogPending, catalogProductId, catalogProposalId } from './catalogProposalFixtures'
import { SuccessFeedbackProvider } from './SuccessNotice'

it.each(['是', '否', '关闭'] as const)('keeps a native publication choice until an explicit %s decision and consumes that choice once', async choice => {
  const user = userEvent.setup(), edit = vi.fn(), defer = vi.fn(), applied = vi.fn()
  const api = { ...createCommerceApi(), proposal: vi.fn().mockResolvedValue(catalogPending), confirmProposal: vi.fn().mockResolvedValue(catalogApplied) }
  render(<SuccessFeedbackProvider><Proposals api={api} proposalId={catalogProposalId} onApplied={applied} onEditProduct={edit} onDeferPublication={defer} /></SuccessFeedbackProvider>)
  await user.click(await screen.findByRole('button', { name: '确认执行：保存草稿修改' }))
  const dialog = await screen.findByRole('dialog', { name: '商品提案执行成功' })
  expect(dialog.tagName).toBe('DIALOG')
  expect(dialog).toHaveTextContent('是否前往商品发布页发布修改？')
  expect(screen.queryByRole('status', { name: '操作成功' })).not.toBeInTheDocument()
  expect(document.querySelector('.commerce-success-layer')).toBeNull()
  expect(edit).not.toHaveBeenCalled(); expect(defer).not.toHaveBeenCalled()
  expect(applied).toHaveBeenCalledExactlyOnceWith(catalogApplied)
  const button = within(dialog).getByRole('button', { name: choice === '关闭' ? '关闭商品提案执行成功' : choice })
  fireEvent.click(button); fireEvent.click(button)
  await waitFor(() => expect(screen.queryByRole('dialog', { name: '商品提案执行成功' })).not.toBeInTheDocument())
  if (choice === '是') { expect(edit).toHaveBeenCalledExactlyOnceWith(catalogProductId, catalogApplied); expect(defer).not.toHaveBeenCalled() }
  else { expect(defer).toHaveBeenCalledExactlyOnceWith(catalogApplied); expect(edit).not.toHaveBeenCalled() }
  expect(api.confirmProposal).toHaveBeenCalledOnce()
})

it.each(['wrong-id', 'wrong-digest', 'wrong-product', 'pending', 'rejected', 'expired'] as const)('does not show confirmation success for a %s receipt', async mode => {
  const user = userEvent.setup(), applied = vi.fn()
  const receipt = mode === 'wrong-id' ? { ...catalogApplied, proposal_id: catalogProductId }
    : mode === 'wrong-digest' ? { ...catalogApplied, digest: 'b'.repeat(64) }
      : mode === 'wrong-product' ? { ...catalogApplied, result: { ...catalogApplied.result!, product_id: catalogProposalId } }
        : { ...catalogApplied, status: mode }
  const api = { ...createCommerceApi(), proposal: vi.fn().mockResolvedValue(catalogPending), confirmProposal: vi.fn().mockResolvedValue(receipt) }
  render(<Proposals api={api} proposalId={catalogProposalId} onApplied={applied} />)
  await user.click(await screen.findByRole('button', { name: '确认执行：保存草稿修改' }))
  await screen.findByRole('alert')
  expect(screen.queryByRole('dialog', { name: '商品提案执行成功' })).not.toBeInTheDocument()
  expect(applied).not.toHaveBeenCalled()
})

it('does not present a selected proposal when the detail response belongs to another proposal', async () => {
  const api = { ...createCommerceApi(), proposal: vi.fn().mockResolvedValue({ ...catalogPending, proposal_id: catalogProductId }) }
  render(<Proposals api={api} proposalId={catalogProposalId} />)
  await screen.findByRole('alert')
  expect(screen.queryByRole('button', { name: '确认执行：保存草稿修改' })).not.toBeInTheDocument()
})
