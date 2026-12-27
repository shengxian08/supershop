import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import { CommerceError, createCommerceApi } from './api'
import { Inventory } from './Inventory'

const id = '10000000-0000-4000-8000-000000000001'
const stock = { product_id: id, on_hand: 10, reserved: 2, available: 8, version: 1 }
it('freezes unknown stock changes and retries the same versioned adjustment', async () => {
  const user = userEvent.setup(), onActivity = vi.fn(), bodies: unknown[] = []
  const request = vi.fn(async (path: string, _parse: unknown, _signal: unknown, method: unknown, body: unknown) => {
    if (method === 'POST') { bodies.push(body); if (bodies.length === 1) throw new CommerceError(); return stock }
    return path.endsWith('/events') ? [] : stock
  })
  const api = { ...createCommerceApi(), request: request as ReturnType<typeof createCommerceApi>['request'] }
  render(<Inventory api={api} productId={id} role="catalog_manager" onActivity={onActivity} />)
  await user.click(screen.getByRole('button', { name: '库存与台账' }))
  await waitFor(() => expect(screen.getByLabelText('调整数量')).toBeEnabled())
  await user.type(screen.getByLabelText('调整数量'), '3')
  await user.type(screen.getByLabelText('调整原因'), '入库')
  await user.click(screen.getByRole('button', { name: '确认调整库存' }))
  await screen.findByRole('button', { name: '重试原库存请求' })
  expect(screen.queryByText('库存调整成功')).not.toBeInTheDocument()
  expect(screen.getByLabelText('调整原因')).toBeDisabled()
  expect(onActivity).toHaveBeenLastCalledWith(true)
  await user.click(screen.getByRole('button', { name: '重试原库存请求' }))
  await waitFor(() => expect(onActivity).toHaveBeenLastCalledWith(false))
  expect(bodies).toHaveLength(2)
  expect(bodies[0]).toEqual(bodies[1])
  expect(bodies[0]).toMatchObject({ expected_version: 1, delta: 3, reason: '入库' })
  expect(screen.getByText('库存调整成功')).toBeVisible()
})

it('keeps a confirmed inventory adjustment acknowledged when refreshing its counters fails', async () => {
  const user = userEvent.setup(), onActivity = vi.fn()
  let written = false
  const request = vi.fn(async (path: string, _parse: unknown, _signal: unknown, method: unknown) => {
    if (method === 'POST') { written = true; return stock }
    if (written) throw new CommerceError()
    return path.endsWith('/events') ? [] : stock
  })
  const api = { ...createCommerceApi(), request: request as ReturnType<typeof createCommerceApi>['request'] }
  render(<Inventory api={api} productId={id} role="catalog_manager" onActivity={onActivity} />)
  await user.click(screen.getByRole('button', { name: '库存与台账' }))
  await waitFor(() => expect(screen.getByLabelText('调整数量')).toBeEnabled())
  expect(screen.queryByText('库存调整成功')).not.toBeInTheDocument()
  await user.type(screen.getByLabelText('调整数量'), '3')
  await user.type(screen.getByLabelText('调整原因'), '入库')
  await user.click(screen.getByRole('button', { name: '确认调整库存' }))
  expect(await screen.findByText('库存调整成功')).toBeVisible()
  expect(await screen.findByRole('alert')).toHaveTextContent('库存调整已保存，最新库存读取失败，请刷新核对。')
  expect(screen.queryByRole('button', { name: '重试原库存请求' })).not.toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: '刷新库存' }))
  await waitFor(() => expect(onActivity).toHaveBeenLastCalledWith(false))
  expect(request.mock.calls.filter(call => call[3] === 'POST')).toHaveLength(1)
})

it('does not expose adjustment controls to editors', async () => {
  const user = userEvent.setup()
  const request = vi.fn(async (path: string) => path.endsWith('/events') ? [] : stock)
  const api = { ...createCommerceApi(), request: request as ReturnType<typeof createCommerceApi>['request'] }
  render(<Inventory api={api} productId={id} role="catalog_editor" onActivity={() => {}} />)
  await user.click(screen.getByRole('button', { name: '库存与台账' }))
  expect(screen.queryByRole('button', { name: '确认调整库存' })).not.toBeInTheDocument()
  await screen.findByText('库存版本 1 · 可售 = 实物库存 − 已预留')
})
