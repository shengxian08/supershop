import { act, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import { RunProposals } from './RunProposals'
import { CommerceError } from './api'
import { parseRunProposals, type RunProposalPage } from './runProposalApi'

const id = '10000000-0000-4000-8000-000000000001', other = '10000000-0000-4000-8000-000000000002'
const item = { kind: 'image' as const, proposal_id: id, status: 'pending' as const, created_at: '2026-09-13T00:00:00Z', expires_at: '2026-09-13T00:15:00Z' }
const page: RunProposalPage = { version: 1, run_id: id, access_role: 'catalog_manager', items: [item], has_more: false, next_cursor: null }

it('validates versions, run binding, typed states, closed fields and pagination anchors', () => {
  expect(parseRunProposals(page, id)).toEqual(page)
  for (const change of [{ version: 2 }, { run_id: other }, { arguments: 'private' }, { has_more: true }, { next_cursor: `image:${id}` },
    { items: [item, item] }, { items: [{ ...item, status: 'applied' }] }, { items: [{ ...item, digest: 'private' }] }, { items: [{ ...item, expires_at: 'bad' }] }]) {
    expect(() => parseRunProposals({ ...page, ...change }, id)).toThrow()
  }
  expect(() => parseRunProposals(page, id, `image:${id}`)).toThrow()
})
it('reads more references then opens an exact id without a write', async () => {
  const user = userEvent.setup(), open = vi.fn()
  const first: RunProposalPage = { ...page, items: Array.from({ length: 20 }, (_, i) => ({ ...item, proposal_id: `10000000-0000-4000-8000-${String(i + 3).padStart(12, '0')}` })), has_more: true, next_cursor: 'image:10000000-0000-4000-8000-000000000022' }
  const api = { read: vi.fn().mockResolvedValueOnce(first).mockResolvedValueOnce(page) }
  render(<RunProposals role="catalog_manager" api={api} runId={id} open={open} onForbidden={vi.fn()} />)
  await user.click(await screen.findByRole('button', { name: '更多关联提案' }))
  await waitFor(() => expect(screen.getAllByRole('button', { name: '查看图片任务提案' })).toHaveLength(21))
  expect(api.read.mock.calls[1].slice(0, 2)).toEqual([id, first.next_cursor])
  expect(open).not.toHaveBeenCalled()
  await user.click(screen.getAllByRole('button', { name: '查看图片任务提案' }).at(-1)!)
  expect(open).toHaveBeenCalledWith(item)
})
it('refreshes a pending proposal to the server reported applied state', async () => {
  const user = userEvent.setup()
  const applied = { ...page, items: [{ ...item, status: 'applied' as const }] }
  const api = { read: vi.fn().mockResolvedValueOnce(page).mockResolvedValueOnce(applied) }
  render(<RunProposals role="catalog_manager" api={api} runId={id} open={vi.fn()} onForbidden={vi.fn()} />)
  await screen.findByText('图片任务 · 待确认')
  await user.click(screen.getByRole('button', { name: '刷新关联提案' }))
  await screen.findByText('图片任务 · 已执行')
  expect(api.read).toHaveBeenCalledTimes(2)
})
it('aborts an older run read, hides old results and ignores late responses after switching', async () => {
  let finish!: (value: RunProposalPage) => void
  const api = { read: vi.fn().mockImplementationOnce(() => new Promise(resolve => { finish = resolve })).mockResolvedValue({ ...page, run_id: other, items: [] }) }
  const props = { api, open: vi.fn(), onForbidden: vi.fn() }
  const view = render(<RunProposals role="catalog_manager" {...props} runId={id} />)
  view.rerender(<RunProposals role="catalog_manager" {...props} runId={other} />)
  expect(api.read.mock.calls[0][2].aborted).toBe(true)
  await act(async () => finish(page))
  await screen.findByText(/暂无关联提案/)
  expect(screen.queryByRole('button', { name: '查看图片任务提案' })).not.toBeInTheDocument()
})
it('clears references and stops reads on proven access denial', async () => {
  const user = userEvent.setup(), onForbidden = vi.fn()
  const api = { read: vi.fn().mockResolvedValueOnce(page).mockRejectedValue(new CommerceError(403, 'PURCHASE_FORBIDDEN')) }
  render(<RunProposals role="catalog_manager" api={api} runId={id} open={vi.fn()} onForbidden={onForbidden} />)
  await screen.findByRole('button', { name: '查看图片任务提案' })
  await user.click(screen.getByRole('button', { name: '刷新关联提案' }))
  await waitFor(() => expect(onForbidden).toHaveBeenCalledTimes(1))
  expect(screen.queryByRole('button', { name: '查看图片任务提案' })).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: '刷新关联提案' })).toBeDisabled()
})

it('drops previous merchant references when a later page reports customer access', async () => {
  const user = userEvent.setup(), onForbidden = vi.fn()
  const first = { ...page, has_more: true, next_cursor: `image:${id}` }
  const api = { read: vi.fn().mockResolvedValueOnce(first).mockResolvedValue({ ...page, access_role: null, items: [] }) }
  render(<RunProposals role="catalog_manager" api={api} runId={id} open={vi.fn()} onForbidden={onForbidden} />)
  await screen.findByRole('button', { name: '查看图片任务提案' })
  await user.click(screen.getByRole('button', { name: '更多关联提案' }))
  await waitFor(() => expect(onForbidden).toHaveBeenCalledOnce())
  expect(screen.queryByRole('button', { name: '查看图片任务提案' })).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: '刷新关联提案' })).toBeDisabled()
})

it.each(['image', 'dispatch'] as const)('clears inaccessible %s pagination anchors before rechecking access', async kind => {
  const user = userEvent.setup(), onForbidden = vi.fn()
  const items = Array.from({ length: 20 }, (_, i) => ({ ...item, kind, proposal_id: `10000000-0000-4000-8000-${String(i + 3).padStart(12, '0')}` }))
  const first = { ...page, items, has_more: true, next_cursor: `${kind}:${items.at(-1)!.proposal_id}` }
  const api = { read: vi.fn().mockResolvedValueOnce(first).mockRejectedValue(new CommerceError(404, 'PURCHASE_NOT_FOUND')) }
  render(<RunProposals role="catalog_manager" api={api} runId={id} open={vi.fn()} onForbidden={onForbidden} />)
  await user.click(await screen.findByRole('button', { name: '更多关联提案' }))
  await waitFor(() => expect(onForbidden).toHaveBeenCalledOnce())
  expect(screen.queryByRole('button', { name: /^查看.*提案$/ })).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: '刷新关联提案' })).toBeDisabled()
})
