import { act, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import { ImageProposals } from './ImageProposals'
import { CommerceError, createCommerceApi, parseImageProposal } from './api'

const id = '10000000-0000-4000-8000-000000000001'
const fixture = {
  proposal_id: id, client_request_id: id, digest: 'c'.repeat(64), model: 'fixed-image-model',
  input: { prompt: '保持商品标识，白色背景', operation: 'generate', input_asset_ids: [], size: '1024x1024', quality: 'high', output_format: 'png', background: 'opaque' },
  references: [], status: 'pending', job_id: null, created_at: '2026-09-12T00:00:00Z', expires_at: '2099-09-12T00:15:00Z', finished_at: null,
}
it('shows model, exact prompt and billable options before explicit confirmation', async () => {
  const user = userEvent.setup(), pending = parseImageProposal(fixture)
  const api = { ...createCommerceApi(), imageProposals: vi.fn().mockResolvedValue([pending]), confirmImageProposal: vi.fn().mockResolvedValue(pending) }
  render(<ImageProposals api={api} />)
  await screen.findByText('保持商品标识，白色背景')
  expect(screen.getByText(/fixed-image-model/)).toBeInTheDocument()
  expect(screen.getByText(/可能产生调用费用/)).toBeInTheDocument()
  expect(api.confirmImageProposal).not.toHaveBeenCalled()
  await user.click(screen.getByRole('button', { name: '确认并提交图片任务' }))
  expect(api.confirmImageProposal.mock.calls[0].slice(0, 2)).toEqual([id, fixture.digest])
})
it('keeps unknown confirmation tied to the original digest and restores the accepted task', async () => {
  const user = userEvent.setup(), pending = parseImageProposal(fixture)
  const accepted = parseImageProposal({ ...fixture, status: 'accepted', job_id: id, finished_at: '2026-09-12T00:01:00Z' })
  const job = { job_id: id, status: 'succeeded', input: pending.input, model: pending.model, output_asset_id: id, usage: null, provider_request_id: null }
  const api = { ...createCommerceApi(), imageProposals: vi.fn().mockResolvedValue([pending]), confirmImageProposal: vi.fn().mockRejectedValueOnce(new CommerceError()).mockResolvedValue(accepted), imageJob: vi.fn().mockResolvedValue(job) }
  const view = render(<ImageProposals api={api} />)
  await user.click(await screen.findByRole('button', { name: '确认并提交图片任务' }))
  await screen.findByRole('alert')
  expect(screen.queryByText('已提交任务')).not.toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: '确认并提交图片任务' }))
  await screen.findByText('图片已完成')
  expect(api.confirmImageProposal.mock.calls[0].slice(0, 2)).toEqual(api.confirmImageProposal.mock.calls[1].slice(0, 2))
  view.unmount(); api.imageProposals.mockResolvedValue([accepted])
  render(<ImageProposals api={api} />)
  await waitFor(() => expect(screen.getByText('图片已完成')).toBeInTheDocument())
  expect(screen.queryByRole('button', { name: '确认并提交图片任务' })).not.toBeInTheDocument()
})
it('rejects inconsistent references, unknown state, missing job and invalid model', () => {
  expect(parseImageProposal(fixture).status).toBe('pending')
  for (const change of [{ status: 'applied' }, { status: 'accepted' }, { digest: 'bad' }, { model: '\nmodel' },
    { references: [{ asset_id: id }] }, { input: { ...fixture.input, operation: 'edit', input_asset_ids: [id] } }]) {
    expect(() => parseImageProposal({ ...fixture, ...change })).toThrow()
  }
})

it.each(['read', 'confirm', 'reject'])('removes private image prompt after confirmed %s denial', async stage => {
  const user = userEvent.setup(), pending = parseImageProposal(fixture), onForbidden = vi.fn()
  const denied = new CommerceError(403, 'ASSET_FORBIDDEN')
  const api = { ...createCommerceApi(), imageProposals: vi.fn().mockResolvedValueOnce([pending]).mockRejectedValue(denied), confirmImageProposal: vi.fn().mockRejectedValue(denied), rejectImageProposal: vi.fn().mockRejectedValue(denied) }
  render(<ImageProposals api={api} onForbidden={onForbidden} />)
  await screen.findByText(fixture.input.prompt)
  await user.click(screen.getByRole('button', { name: stage === 'read' ? '刷新图片提案' : stage === 'confirm' ? '确认并提交图片任务' : '拒绝图片提案' }))
  await waitFor(() => expect(onForbidden).toHaveBeenCalledTimes(1))
  expect(screen.queryByText(fixture.input.prompt)).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: '刷新图片提案' })).toBeDisabled()
})

it('removes the whole proposal when its confirmed image job becomes forbidden', async () => {
  const user = userEvent.setup(), onForbidden = vi.fn()
  const accepted = parseImageProposal({ ...fixture, status: 'accepted', job_id: id, finished_at: '2026-09-12T00:01:00Z' })
  const job = { job_id: id, status: 'succeeded', input: accepted.input, model: accepted.model, output_asset_id: id, usage: null, provider_request_id: 'private-provider-id' }
  const api = { ...createCommerceApi(), imageProposals: vi.fn().mockResolvedValue([accepted]), imageJob: vi.fn().mockResolvedValueOnce(job).mockRejectedValue(new CommerceError(403, 'ASSET_FORBIDDEN')) }
  render(<ImageProposals api={api} onForbidden={onForbidden} />)
  await screen.findByAltText('已生成的商品图片')
  await user.click(screen.getByRole('button', { name: '刷新图片任务' }))
  await waitFor(() => expect(onForbidden).toHaveBeenCalledTimes(1))
  expect(screen.queryByAltText('已生成的商品图片')).not.toBeInTheDocument()
  expect(screen.queryByText(fixture.input.prompt)).not.toBeInTheDocument()
  expect(screen.queryByText(/private-provider-id/)).not.toBeInTheDocument()
})

it('clears a running image task after cancellation is denied', async () => {
  const user = userEvent.setup(), onForbidden = vi.fn()
  const accepted = parseImageProposal({ ...fixture, status: 'accepted', job_id: id, finished_at: '2026-09-12T00:01:00Z' })
  const job = { job_id: id, status: 'running', input: accepted.input, model: accepted.model, output_asset_id: null, usage: null, provider_request_id: null }
  const api = { ...createCommerceApi(), imageProposals: vi.fn().mockResolvedValue([accepted]), imageJob: vi.fn().mockResolvedValue(job), cancelImageJob: vi.fn().mockRejectedValue(new CommerceError(403, 'ASSET_FORBIDDEN')) }
  render(<ImageProposals api={api} onForbidden={onForbidden} />)
  await user.click(await screen.findByRole('button', { name: '取消已确认任务' }))
  await waitFor(() => expect(onForbidden).toHaveBeenCalledTimes(1))
  expect(screen.queryByText(fixture.input.prompt)).not.toBeInTheDocument()
  expect(screen.queryByRole('region', { name: '已确认图片任务' })).not.toBeInTheDocument()
})

it('ignores a late denied write after the proposal panel unmounts', async () => {
  const user = userEvent.setup(), onForbidden = vi.fn(), pending = parseImageProposal(fixture)
  let reject!: (cause: Error) => void
  const confirm = vi.fn().mockImplementation(() => new Promise((_resolve, fail) => { reject = fail }))
  const api = { ...createCommerceApi(), imageProposals: vi.fn().mockResolvedValue([pending]), confirmImageProposal: confirm }
  const view = render(<ImageProposals api={api} onForbidden={onForbidden} />)
  await user.click(await screen.findByRole('button', { name: '确认并提交图片任务' }))
  const signal = confirm.mock.calls[0][2] as AbortSignal
  view.unmount()
  expect(signal.aborted).toBe(true)
  await act(async () => reject(new CommerceError(403, 'FORBIDDEN')))
  expect(onForbidden).not.toHaveBeenCalled()
})


it('opens an exact older proposal without falling back to the recent list or writing', async () => {
  const pending = parseImageProposal(fixture), user = userEvent.setup()
  const api = { ...createCommerceApi(), imageProposal: vi.fn().mockResolvedValue(pending), imageProposals: vi.fn().mockResolvedValue([]) }
  render(<ImageProposals api={api} proposalId={pending.proposal_id} />)
  await waitFor(() => expect(api.imageProposal).toHaveBeenCalledWith(pending.proposal_id, expect.any(AbortSignal)))
  expect(api.imageProposals).not.toHaveBeenCalled()
  await user.click(screen.getByRole('button', { name: '刷新图片提案' }))
  await waitFor(() => expect(api.imageProposal).toHaveBeenCalledTimes(2))
})
