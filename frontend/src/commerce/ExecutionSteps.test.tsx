import { act, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import { ExecutionSteps } from './ExecutionSteps'
import { parseStepPage } from './executionApi'
import { runId, stepFixture, stepPage } from './executionFixtures'

it('opens the actual proposal only on an explicit click and shows normalized input', async () => {
  const api = { read: vi.fn().mockResolvedValue(parseStepPage(stepPage, runId, 0)) }, open = vi.fn(), fill = vi.fn(), user = userEvent.setup()
  render(<ExecutionSteps api={api} runId={runId} role="catalog_manager" open={open} fill={fill} onAccessChanged={vi.fn()} />)
  await user.click(await screen.findByText(/准备图片任务提案/))
  await screen.findByText('白底耳机主图')
  expect(open).not.toHaveBeenCalled(); expect(fill).not.toHaveBeenCalled()
  await user.click(screen.getByRole('button', { name: '查看当前提案并核对' }))
  expect(open).toHaveBeenCalledWith({ kind: 'image', proposal_id: runId })
})

it('refreshes an unfinished tail and clears private snapshots if the current role changed', async () => {
  vi.useFakeTimers()
  try {
    const running = parseStepPage({ ...stepPage, run_status: 'running', items: [{ ...stepFixture, status: 'running', completed_at: null, duration_ms: null, display: { ...stepFixture.display, proposal: null } }] }, runId, 0)
    const api = { read: vi.fn().mockResolvedValueOnce(running).mockResolvedValueOnce(parseStepPage({ ...stepPage, access_role: null, items: [] }, runId, 1)) }, onAccessChanged = vi.fn()
    render(<ExecutionSteps api={api} runId={runId} role="catalog_manager" open={vi.fn()} fill={vi.fn()} onAccessChanged={onAccessChanged} />)
    await act(async () => { await Promise.resolve() })
    await act(async () => { await vi.advanceTimersByTimeAsync(2000) })
    expect(api.read.mock.calls[1].slice(0, 2)).toEqual([runId, 1])
    expect(onAccessChanged).toHaveBeenCalledTimes(1)
    expect(screen.queryByText(/准备图片任务提案/)).not.toBeInTheDocument()
    await act(async () => { await vi.advanceTimersByTimeAsync(4000) })
    expect(api.read).toHaveBeenCalledTimes(2)
  } finally { vi.useRealTimers() }
})

it('ignores old run responses after a switch and cancels the previous request', async () => {
  let finish!: (value: ReturnType<typeof parseStepPage>) => void
  const other = '10000000-0000-4000-8000-000000000002'
  const api = { read: vi.fn().mockImplementationOnce(() => new Promise(resolve => { finish = resolve })).mockResolvedValue(parseStepPage({ ...stepPage, run_id: other, items: [] }, other, 0)) }
  const props = { api, role: 'catalog_manager' as const, open: vi.fn(), fill: vi.fn(), onAccessChanged: vi.fn() }
  const view = render(<ExecutionSteps {...props} runId={runId} />)
  view.rerender(<ExecutionSteps {...props} runId={other} />)
  expect(api.read.mock.calls[0][2].aborted).toBe(true)
  await act(async () => finish(parseStepPage(stepPage, runId, 0)))
  await waitFor(() => expect(screen.queryByText(/准备图片任务提案/)).not.toBeInTheDocument())
})


it('appends the next page without duplicate steps and sends its bound cursor', async () => {
  const first = parseStepPage({ ...stepPage, has_more: true, next_after: 2 }, runId, 0)
  const second = parseStepPage({ ...stepPage, items: [{ ...stepFixture, sequence: 4, model_step: 2 }] }, runId, 2)
  const api = { read: vi.fn().mockResolvedValueOnce(first).mockResolvedValueOnce(second) }, user = userEvent.setup()
  render(<ExecutionSteps api={api} runId={runId} role="catalog_manager" open={vi.fn()} fill={vi.fn()} onAccessChanged={vi.fn()} />)
  await user.click(await screen.findByRole('button', { name: '加载更多步骤' }))
  await waitFor(() => expect(screen.getAllByText(/准备图片任务提案/)).toHaveLength(2))
  expect(api.read.mock.calls[1].slice(0, 2)).toEqual([runId, 2])
  expect(screen.queryByRole('button', { name: '加载更多步骤' })).not.toBeInTheDocument()
})

it('aborts on inspector removal and does not deliver late denial to a new identity', async () => {
  let reject!: (error: Error) => void
  const api = { read: vi.fn().mockImplementation(() => new Promise((_resolve, fail) => { reject = fail })) }, changed = vi.fn()
  const view = render(<ExecutionSteps api={api} runId={runId} role="catalog_manager" open={vi.fn()} fill={vi.fn()} onAccessChanged={changed} />)
  view.unmount()
  expect(api.read.mock.calls[0][2].aborted).toBe(true)
  await act(async () => reject(new Error('late response')))
  expect(changed).not.toHaveBeenCalled()
})
