import { act, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'
import { CommerceError, createCommerceApi } from './api'
import { createPurchasingApi } from './purchasingApi'
import type { PurchaseOrder } from './purchasingApi'
import { Purchasing, usePurchasing } from './Purchasing'
import { cartFixture, orderFixture } from './purchasingFixtures'

const paid = { ...orderFixture, status: 'paid' as const }
const refunded = { ...paid, status: 'refund_pending' as const, cancellation_requested: true,
  aftersale: { case_id: '61000000-0000-4000-8000-000000000001', status: 'refund_processing' as const, version: 1, created_at: '2026-10-23T00:00:00Z', cancelled_before_dispatch: true } }
function apiFor(order: PurchaseOrder = paid) {
  return { ...createPurchasingApi(createCommerceApi()), cart: vi.fn().mockResolvedValue(cartFixture),
    orders: vi.fn().mockResolvedValue({ items: [order], has_more: false, next_cursor: null }), order: vi.fn().mockResolvedValue(order),
    cancelBeforeDispatch: vi.fn().mockResolvedValue(refunded) }
}

afterEach(() => vi.useRealTimers())

it.each(['pointerdown', 'keydown', 'inactive'] as const)('clears an old positioning highlight on %s without another business write', async interaction => {
  const api = apiFor(), user = userEvent.setup(), next = { ...paid, order_id: '20000000-0000-4000-8000-000000000002', order_no: 'EC-HIGHLIGHT-NEXT' }
  api.orders.mockResolvedValueOnce({ items: [paid, next], has_more: false, next_cursor: null })
    .mockResolvedValue({ items: [refunded, next], has_more: false, next_cursor: null })
  function Harness({ active }: { active: boolean }) { return <Purchasing model={usePurchasing(api)} active={active} /> }
  const view = render(<Harness active />)
  await user.click(await screen.findByRole('button', { name: `取消订单 · ${paid.order_no}` }))
  vi.useFakeTimers()
  await act(async () => fireEvent.click(within(screen.getByRole('dialog', { name: '取消订单' })).getByRole('button', { name: '确认取消订单' })))
  await act(async () => vi.advanceTimersByTimeAsync(1500))
  await act(async () => vi.advanceTimersByTimeAsync(50))
  const located = screen.getByRole('heading', { name: next.order_no }).closest('article')
  expect(located).toHaveClass('order-auto-located')
  if (interaction === 'inactive') view.rerender(<Harness active={false} />)
  else if (interaction === 'pointerdown') fireEvent.pointerDown(window)
  else fireEvent.keyDown(window, { key: 'Tab' })
  expect(located).not.toHaveClass('order-auto-located')
  await act(async () => vi.advanceTimersByTimeAsync(3500))
  expect(document.querySelector('.order-auto-located')).toBeNull()
  expect(api.cancelBeforeDispatch).toHaveBeenCalledOnce()
})

it.each(['pending_payment', 'paid', 'processing'] as const)('waits for refreshed orders then focuses the next %s order without opening or reading its details', async status => {
  const api = apiFor(), user = userEvent.setup()
  const stale = { ...paid, order_id: '20000000-0000-4000-8000-000000000002', order_no: 'EC-STALE-NEXT' }
  const next = { ...paid, status, order_id: '20000000-0000-4000-8000-000000000003', order_no: 'EC-FRESH-NEXT' }
  type Page = { items: PurchaseOrder[]; has_more: boolean; next_cursor: null }
  let finish!: (page: Page) => void
  api.orders.mockResolvedValueOnce({ items: [paid, stale], has_more: false, next_cursor: null })
    .mockImplementationOnce(() => new Promise<Page>(resolve => { finish = resolve }))
  function Harness() { return <Purchasing model={usePurchasing(api)} active /> }
  render(<Harness />)
  await user.click(await screen.findByRole('button', { name: `取消订单 · ${paid.order_no}` }))
  vi.useFakeTimers()
  await act(async () => fireEvent.click(within(screen.getByRole('dialog', { name: '取消订单' })).getByRole('button', { name: '确认取消订单' })))
  await act(async () => vi.advanceTimersByTimeAsync(1550))
  expect(screen.queryByRole('dialog', { name: '取消订单' })).not.toBeInTheDocument()
  expect(api.orders).toHaveBeenCalledTimes(2)
  const history = screen.getByRole('region', { name: '历史订单' })
  expect(within(history).getByRole('heading', { name: stale.order_no }).closest('article')).not.toHaveFocus()
  await act(async () => finish({ items: [refunded, { ...stale, status: 'cancelled', cancelled_reason: 'user' }, next], has_more: false, next_cursor: null }))
  await act(async () => vi.advanceTimersByTimeAsync(50))
  const located = within(history).getByRole('heading', { name: next.order_no }).closest('article')
  expect(located).toHaveFocus()
  expect(located).toHaveClass('order-auto-located')
  expect(history.querySelectorAll('.order-auto-located')).toHaveLength(1)
  await act(async () => vi.advanceTimersByTimeAsync(2999))
  expect(located).toHaveClass('order-auto-located')
  await act(async () => vi.advanceTimersByTimeAsync(1))
  expect(located).not.toHaveClass('order-auto-located')
  expect(located).toHaveFocus()
  expect(api.order).not.toHaveBeenCalled()
  expect(api.cancelBeforeDispatch).toHaveBeenCalledOnce()
})

it('keeps a failed refresh visible and locates the next already verified actionable order', async () => {
  const api = apiFor(), user = userEvent.setup(), next = { ...paid, order_id: '20000000-0000-4000-8000-000000000002', order_no: 'EC-KNOWN-NEXT' }
  api.orders.mockResolvedValueOnce({ items: [paid, next], has_more: false, next_cursor: null })
    .mockRejectedValueOnce(new CommerceError(503))
  function Harness() { return <Purchasing model={usePurchasing(api)} active /> }
  render(<Harness />)
  await user.click(await screen.findByRole('button', { name: `取消订单 · ${paid.order_no}` }))
  vi.useFakeTimers()
  await act(async () => fireEvent.click(within(screen.getByRole('dialog', { name: '取消订单' })).getByRole('button', { name: '确认取消订单' })))
  await act(async () => vi.advanceTimersByTimeAsync(1600))
  await act(async () => vi.advanceTimersByTimeAsync(50))
  const history = screen.getByRole('region', { name: '历史订单' })
  expect(within(history).getByRole('alert')).toBeVisible()
  expect(within(history).getByRole('heading', { name: next.order_no }).closest('article')).toHaveFocus()
  expect(api.order).not.toHaveBeenCalled()
})

it('returns to the list heading when the remaining pending order already has cancellation accepted', async () => {
  const api = apiFor(), user = userEvent.setup(), pending = { ...orderFixture, status: 'pending_payment' as const, cancellation_requested: true, order_id: '20000000-0000-4000-8000-000000000002', order_no: 'EC-ALREADY-CANCELLING' }
  api.orders.mockResolvedValueOnce({ items: [paid, pending], has_more: false, next_cursor: null })
    .mockResolvedValue({ items: [refunded, pending], has_more: false, next_cursor: null })
  function Harness() { return <Purchasing model={usePurchasing(api)} active /> }
  render(<Harness />)
  await user.click(await screen.findByRole('button', { name: `取消订单 · ${paid.order_no}` }))
  vi.useFakeTimers()
  await act(async () => fireEvent.click(within(screen.getByRole('dialog', { name: '取消订单' })).getByRole('button', { name: '确认取消订单' })))
  await act(async () => vi.advanceTimersByTimeAsync(1500))
  await act(async () => vi.advanceTimersByTimeAsync(50))
  expect(screen.getByRole('heading', { name: '历史订单' })).toHaveFocus()
  expect(document.querySelector('.order-auto-located')).toBeNull()
  expect(screen.queryByRole('dialog', { name: '取消订单' })).not.toBeInTheDocument()
})

it('does not steal focus when the refresh finishes after leaving and returning to the page', async () => {
  const api = apiFor(), user = userEvent.setup(), next = { ...paid, order_id: '20000000-0000-4000-8000-000000000002', order_no: 'EC-NAV-NEXT' }
  type Page = { items: PurchaseOrder[]; has_more: boolean; next_cursor: null }
  let finish!: (page: Page) => void
  api.orders.mockResolvedValueOnce({ items: [paid, next], has_more: false, next_cursor: null })
    .mockImplementationOnce(() => new Promise<Page>(resolve => { finish = resolve }))
    .mockResolvedValue({ items: [refunded, next], has_more: false, next_cursor: null })
  function Harness({ active }: { active: boolean }) { return <><button>新的操作</button><Purchasing model={usePurchasing(api)} active={active} /></> }
  const view = render(<Harness active />)
  await user.click(await screen.findByRole('button', { name: `取消订单 · ${paid.order_no}` }))
  vi.useFakeTimers()
  await act(async () => fireEvent.click(within(screen.getByRole('dialog', { name: '取消订单' })).getByRole('button', { name: '确认取消订单' })))
  await act(async () => vi.advanceTimersByTimeAsync(1500))
  view.rerender(<Harness active={false} />)
  view.rerender(<Harness active />)
  screen.getByRole('button', { name: '新的操作' }).focus()
  await act(async () => finish({ items: [refunded, next], has_more: false, next_cursor: null }))
  await act(async () => vi.advanceTimersByTimeAsync(100))
  expect(screen.getByRole('button', { name: '新的操作' })).toHaveFocus()
  expect(screen.queryByRole('dialog', { name: '取消订单' })).not.toBeInTheDocument()
  expect(api.order).not.toHaveBeenCalled()
})

it.each(['checkout', 'external'] as const)('a %s modal opened and closed during the refresh supersedes old positioning', async kind => {
  const api = apiFor(), user = userEvent.setup(), next = { ...paid, order_id: '20000000-0000-4000-8000-000000000002', order_no: 'EC-MODAL-NEXT' }
  type Page = { items: PurchaseOrder[]; has_more: boolean; next_cursor: null }
  let finish!: (page: Page) => void
  api.orders.mockResolvedValueOnce({ items: [paid, next], has_more: false, next_cursor: null })
    .mockImplementationOnce(() => new Promise<Page>(resolve => { finish = resolve }))
  function Harness() { return <><button>新的操作</button><Purchasing model={usePurchasing(api)} active /></> }
  render(<Harness />)
  await user.click(await screen.findByRole('button', { name: `取消订单 · ${paid.order_no}` }))
  vi.useFakeTimers()
  await act(async () => fireEvent.click(within(screen.getByRole('dialog', { name: '取消订单' })).getByRole('button', { name: '确认取消订单' })))
  await act(async () => vi.advanceTimersByTimeAsync(1500))
  if (kind === 'checkout') {
    await act(async () => fireEvent.click(screen.getByRole('button', { name: '去结算' })))
    await act(async () => fireEvent.click(screen.getByRole('button', { name: '返回订单' })))
  } else {
    const modal = document.createElement('dialog')
    modal.innerHTML = '<button>其他弹窗</button>'
    await act(async () => { document.body.append(modal); modal.showModal() })
    await act(async () => { modal.close(); modal.remove() })
  }
  screen.getByRole('button', { name: '新的操作' }).focus()
  await act(async () => finish({ items: [refunded, next], has_more: false, next_cursor: null }))
  await act(async () => vi.advanceTimersByTimeAsync(100))
  expect(screen.getByRole('button', { name: '新的操作' })).toHaveFocus()
  expect(api.order).not.toHaveBeenCalled()
})

it('puts unpaid and unshipped orders before history and sinks cancellation immediately on its authoritative receipt', async () => {
  const createdAt = Date.parse(paid.created_at), day = 86_400_000
  const pending = { ...orderFixture, status: 'pending_payment' as const, order_id: '20000000-0000-4000-8000-000000000002', order_no: 'EC-PAY-FIRST', created_at: new Date(createdAt - 2 * day).toISOString() }
  const history = { ...paid, order_id: '20000000-0000-4000-8000-000000000003', status: 'delivered' as const, created_at: new Date(createdAt + day).toISOString() }
  const cancelled = { ...paid, order_id: '20000000-0000-4000-8000-000000000004', status: 'cancelled' as const, cancelled_reason: 'user' as const, created_at: new Date(createdAt + 2 * day).toISOString() }
  const api = apiFor()
  const { result } = renderHook(() => usePurchasing(api))
  act(() => [cancelled, history, paid, pending].forEach(order => result.current.recordOrder(order)))
  expect(result.current.orders.items.map(order => order.order_id)).toEqual([paid.order_id, pending.order_id, history.order_id, cancelled.order_id])
  await act(async () => { expect(await result.current.cancelOrder(paid.order_id)).toBe(true) })
  expect(result.current.orders.items.map(order => order.order_id)).toEqual([pending.order_id, history.order_id, cancelled.order_id, paid.order_id])
})

it('reorders an accepted cancellation case update without waiting for another list read', () => {
  const next = { ...paid, order_id: '20000000-0000-4000-8000-000000000002', created_at: '2026-10-20T00:00:00Z' }
  const { result } = renderHook(() => usePurchasing(apiFor()))
  act(() => { result.current.recordOrder(paid); result.current.recordOrder(next) })
  expect(result.current.orders.items[0].order_id).toBe(paid.order_id)
  act(() => result.current.recordAftersale(paid.order_id, refunded.aftersale, 'refund_pending'))
  expect(result.current.orders.items.map(order => order.order_id)).toEqual([next.order_id, paid.order_id])
})

it('shows accepted cancellation before automatically closing and refreshing the authoritative order list', async () => {
  const api = apiFor(), changed = vi.fn()
  window.addEventListener('commerce-order-changed', changed)
  function Harness() { return <Purchasing model={usePurchasing(api)} active /> }
  try {
    render(<Harness />)
    const opener = await screen.findByRole('button', { name: `取消订单 · ${paid.order_no}` })
    vi.useFakeTimers()
    fireEvent.click(opener)
    api.orders.mockResolvedValue({ items: [refunded], has_more: false, next_cursor: null })
    await act(async () => fireEvent.click(within(screen.getByRole('dialog', { name: '取消订单' })).getByRole('button', { name: '确认取消订单' })))
    const dialog = screen.getByRole('dialog', { name: '取消订单' })
    expect(within(dialog).getByRole('status')).toHaveTextContent('订单取消成功')
    expect(within(dialog).getByRole('status')).toHaveTextContent('退款处理中')
    expect(within(dialog).queryByRole('button', { name: '确认取消订单' })).not.toBeInTheDocument()
    expect(within(dialog).queryByText('确认取消这笔订单？')).not.toBeInTheDocument()
    expect(within(dialog).getByRole('button', { name: '关闭' })).toBeEnabled()
    expect(changed).toHaveBeenCalledOnce()
    expect(api.orders).toHaveBeenCalledOnce()
    await act(async () => vi.advanceTimersByTimeAsync(1499))
    expect(dialog).toBeVisible()
    await act(async () => vi.advanceTimersByTimeAsync(1))
    expect(screen.queryByRole('dialog', { name: '取消订单' })).not.toBeInTheDocument()
    expect(api.orders).toHaveBeenCalledTimes(2)
    expect(screen.getByText('取消已受理 · 退款处理中')).toBeVisible()
    expect(api.cancelBeforeDispatch).toHaveBeenCalledOnce()
    await act(async () => vi.advanceTimersByTimeAsync(50))
    expect(screen.getByRole('heading', { name: '历史订单' })).toHaveFocus()
  } finally { window.removeEventListener('commerce-order-changed', changed) }
})

it('never announces success or closes the confirmation for an unknown cancellation', async () => {
  const api = apiFor(), changed = vi.fn(), user = userEvent.setup()
  api.cancelBeforeDispatch.mockRejectedValue(new CommerceError(503))
  window.addEventListener('commerce-order-changed', changed)
  function Harness() { return <Purchasing model={usePurchasing(api)} active /> }
  try {
    render(<Harness />)
    await user.click(await screen.findByRole('button', { name: `取消订单 · ${paid.order_no}` }))
    await user.click(within(screen.getByRole('dialog', { name: '取消订单' })).getByRole('button', { name: '确认取消订单' }))
    await within(screen.getByRole('dialog', { name: '取消订单' })).findByRole('alert')
    vi.useFakeTimers()
    await act(async () => vi.advanceTimersByTimeAsync(2000))
    expect(screen.getByRole('dialog', { name: '取消订单' })).toBeVisible()
    expect(screen.queryByText('订单取消成功')).not.toBeInTheDocument()
    expect(screen.queryByText('取消申请提交成功')).not.toBeInTheDocument()
    expect(changed).not.toHaveBeenCalled()
    expect(api.orders).toHaveBeenCalledOnce()
  } finally { window.removeEventListener('commerce-order-changed', changed) }
})

it('cancels the closing timer on navigation and refreshes on return without reopening the old confirmation', async () => {
  const api = apiFor(), user = userEvent.setup()
  function Harness({ active }: { active: boolean }) { return <Purchasing model={usePurchasing(api)} active={active} /> }
  const view = render(<Harness active />)
  await user.click(await screen.findByRole('button', { name: `取消订单 · ${paid.order_no}` }))
  vi.useFakeTimers()
  await act(async () => fireEvent.click(within(screen.getByRole('dialog', { name: '取消订单' })).getByRole('button', { name: '确认取消订单' })))
  view.rerender(<Harness active={false} />)
  const reads = api.orders.mock.calls.length
  await act(async () => vi.advanceTimersByTimeAsync(2000))
  expect(screen.queryByRole('dialog', { name: '取消订单' })).not.toBeInTheDocument()
  expect(api.orders).toHaveBeenCalledTimes(reads)
  view.rerender(<Harness active />)
  await act(async () => vi.advanceTimersByTimeAsync(10))
  expect(screen.queryByRole('dialog', { name: '取消订单' })).not.toBeInTheDocument()
  expect(api.orders.mock.calls.length).toBeGreaterThan(reads)
  expect(api.cancelBeforeDispatch).toHaveBeenCalledOnce()
})

it('does not let a previous success timer close or focus away from a newly opened order confirmation', async () => {
  const api = apiFor(), other = { ...paid, order_id: '20000000-0000-4000-8000-000000000002', order_no: 'EC-OTHER-CONFIRM' }
  api.orders.mockResolvedValue({ items: [paid, other], has_more: false, next_cursor: null })
  function Harness() { return <Purchasing model={usePurchasing(api)} active /> }
  render(<Harness />)
  await screen.findByRole('button', { name: `取消订单 · ${paid.order_no}` })
  vi.useFakeTimers()
  fireEvent.click(screen.getByRole('button', { name: `取消订单 · ${paid.order_no}` }))
  await act(async () => fireEvent.click(within(screen.getByRole('dialog', { name: '取消订单' })).getByRole('button', { name: '确认取消订单' })))
  fireEvent.click(screen.getByRole('button', { name: '关闭取消订单' }))
  fireEvent.click(screen.getByRole('button', { name: `取消订单 · ${other.order_no}` }))
  const next = screen.getByRole('dialog', { name: '取消订单' })
  within(next).getByRole('button', { name: '确认取消订单' }).focus()
  await act(async () => vi.advanceTimersByTimeAsync(2000))
  expect(next).toBeVisible(); expect(next).toHaveTextContent(other.order_no)
  expect(within(next).getByRole('button', { name: '确认取消订单' })).toHaveFocus()
  expect(within(next).queryByText('订单取消成功')).not.toBeInTheDocument()
  expect(api.cancelBeforeDispatch).toHaveBeenCalledOnce()
})

it('removes every order deletion control and confirms paid cancellation with the product and amount before writing', async () => {
  const user = userEvent.setup(), api = apiFor()
  function Harness() { return <Purchasing model={usePurchasing(api)} active /> }
  render(<Harness />)
  const cancel = await screen.findByRole('button', { name: `取消订单 · ${paid.order_no}` })
  expect(screen.queryByText(/删除订单/)).not.toBeInTheDocument()
  await user.click(cancel)
  const dialog = screen.getByRole('dialog', { name: '取消订单' })
  expect(dialog).toHaveTextContent(paid.order_no)
  expect(dialog).toHaveTextContent(paid.items[0].name)
  expect(dialog).toHaveTextContent('198.00')
  expect(dialog).toHaveTextContent('原路退款')
  expect(api.cancelBeforeDispatch).not.toHaveBeenCalled()
  await user.click(within(dialog).getByRole('button', { name: '暂不取消' }))
  expect(api.cancelBeforeDispatch).not.toHaveBeenCalled()
  await user.click(cancel)
  await user.click(within(screen.getByRole('dialog', { name: '取消订单' })).getByRole('button', { name: '确认取消订单' }))
  expect(await screen.findByText('取消已受理 · 退款处理中')).toBeVisible()
  expect(api.cancelBeforeDispatch).toHaveBeenCalledOnce()
  expect(api.cancelBeforeDispatch.mock.calls[0][1]).toEqual({ client_request_id: expect.any(String) })
  expect(screen.queryByText('已取消', { exact: true })).not.toBeInTheDocument()
})

it.each(['shipped', 'delivered', 'refund_pending', 'refunded', 'cancelled'] as const)('offers no cancellation or deletion for %s orders', async status => {
  const api = apiFor({ ...paid, status })
  function Harness() { return <Purchasing model={usePurchasing(api)} active /> }
  render(<Harness />)
  await screen.findByText(paid.order_no)
  expect(screen.queryByRole('button', { name: /^取消订单/ })).not.toBeInTheDocument()
  expect(screen.queryByText(/删除订单/)).not.toBeInTheDocument()
})

it('keeps hidden history hidden through stale reads', () => {
  const { result } = renderHook(() => usePurchasing(apiFor()))
  act(() => { result.current.recordOrder({ ...paid, hidden_from_customer: true }); result.current.recordOrder(paid) })
  expect(result.current.orders.items).toHaveLength(0)
  expect(result.current.verifiedOrders[paid.order_id].hidden_from_customer).toBe(true)
})

it('recovers an unknown cancellation with GET first and only replays its exact request when still needed', async () => {
  const api = apiFor(); api.cancelBeforeDispatch.mockRejectedValueOnce(new CommerceError(503))
  const { result } = renderHook(() => usePurchasing(api))
  await act(async () => { expect(await result.current.cancelOrder(paid.order_id)).toBe(false) })
  const request = api.cancelBeforeDispatch.mock.calls[0][1]
  expect(result.current.cancelPending).toBe(paid.order_id)
  await act(async () => { await result.current.readOrder(paid.order_id) })
  expect(result.current.cancelPending).toBe(paid.order_id)
  api.order.mockClear()
  await act(async () => { expect(await result.current.cancelOrder(paid.order_id)).toBe(true) })
  expect(api.order).toHaveBeenCalledOnce()
  expect(api.cancelBeforeDispatch.mock.calls[1][1]).toEqual(request)
  expect(api.order.mock.invocationCallOrder[0]).toBeLessThan(api.cancelBeforeDispatch.mock.invocationCallOrder[1])
})

it('retains recovery after its row leaves pagination and resolves a committed cancellation without another write', async () => {
  const user = userEvent.setup(), api = apiFor()
  api.cancelBeforeDispatch.mockRejectedValueOnce(new CommerceError(503))
  function Harness() { return <Purchasing model={usePurchasing(api)} active /> }
  render(<Harness />)
  await user.click(await screen.findByRole('button', { name: `取消订单 · ${paid.order_no}` }))
  await user.click(within(screen.getByRole('dialog', { name: '取消订单' })).getByRole('button', { name: '确认取消订单' }))
  await within(screen.getByRole('dialog', { name: '取消订单' })).findByRole('alert')
  await user.click(within(screen.getByRole('dialog', { name: '取消订单' })).getByRole('button', { name: '暂不取消' }))
  api.orders.mockResolvedValue({ items: [], has_more: false, next_cursor: null })
  await user.click(screen.getByRole('button', { name: '刷新订单' }))
  api.order.mockResolvedValue(refunded)
  await user.click(await screen.findByRole('button', { name: '核对并恢复原取消请求' }))
  await waitFor(() => expect(screen.queryByRole('button', { name: '核对并恢复原取消请求' })).not.toBeInTheDocument())
  expect(api.cancelBeforeDispatch).toHaveBeenCalledOnce()
  expect(await screen.findByText('订单取消成功', { exact: true })).toBeVisible()
  expect(screen.getByText('订单取消成功', { exact: true }).closest('.commerce-success-layer')).not.toBeNull()
  await waitFor(() => expect(api.orders).toHaveBeenCalledTimes(3))
  // The recovered order can still be outside the freshly read first page.
  expect(screen.queryByText(paid.order_no, { exact: true })).not.toBeInTheDocument()
})

it('returns a precise cart acknowledgement and retains the original unknown request', async () => {
  const api = apiFor(); const changeCart = vi.fn().mockRejectedValueOnce(new CommerceError(503)).mockResolvedValue(cartFixture)
  const { result } = renderHook(() => usePurchasing({ ...api, changeCart }))
  await act(async () => { expect(await result.current.add(cartFixture.items[0].product_id)).toBe(false) })
  await act(async () => { expect(await result.current.add(cartFixture.items[0].product_id)).toBe(false) })
  expect(changeCart).toHaveBeenCalledOnce()
  await act(async () => { await result.current.retry() })
  expect(changeCart.mock.calls[1]).toEqual(changeCart.mock.calls[0])
  await act(async () => { expect(await result.current.add(cartFixture.items[0].product_id)).toBe(true) })
})

it('keeps cancellation and refund markers through stale reads and later case updates', async () => {
  const { result } = renderHook(() => usePurchasing(apiFor()))
  act(() => { result.current.recordOrder(refunded); result.current.recordOrder(paid) })
  expect(result.current.orders.items[0].status).toBe('refund_pending')
  expect(result.current.verifiedOrders[paid.order_id]).toMatchObject({ cancelled_before_dispatch: true, cancellation_requested: true })
  act(() => result.current.recordAftersale(paid.order_id, { ...refunded.aftersale, cancelled_before_dispatch: undefined, status: 'refunded', version: 2 }, 'refunded'))
  expect(result.current.orders.items[0].aftersale?.cancelled_before_dispatch).toBe(true)
})

it('blocks a stale open confirmation when a current read discovers shipment or an active aftersale', async () => {
  const user = userEvent.setup(), api = apiFor()
  const { Purchasing: Component } = await import('./Purchasing')
  let model!: ReturnType<typeof usePurchasing>
  function Harness() { model = usePurchasing(api); return <Component model={model} active /> }
  render(<Harness />)
  await user.click(await screen.findByRole('button', { name: `取消订单 · ${paid.order_no}` }))
  act(() => model.recordOrder({ ...paid, status: 'shipped' }))
  await user.click(within(screen.getByRole('dialog', { name: '取消订单' })).getByRole('button', { name: '确认取消订单' }))
  expect(api.cancelBeforeDispatch).not.toHaveBeenCalled()
})

it('does not publish an aborted cancellation or accept a response for a different order', async () => {
  const api = apiFor(); api.cancelBeforeDispatch.mockResolvedValueOnce({ ...refunded, order_id: '10000000-0000-4000-8000-000000000099' })
  const { result, unmount } = renderHook(() => usePurchasing(api))
  await act(async () => { expect(await result.current.cancelOrder(paid.order_id)).toBe(false) })
  expect(result.current.verifiedOrders[paid.order_id]).toBeUndefined()
  let finish!: (value: PurchaseOrder) => void
  api.order.mockResolvedValue(paid)
  api.cancelBeforeDispatch.mockImplementation(() => new Promise(resolve => { finish = resolve }))
  let write!: Promise<boolean>
  await act(async () => { write = result.current.cancelOrder(paid.order_id) })
  const signal = api.cancelBeforeDispatch.mock.calls[1][2]!
  unmount(); expect(signal.aborted).toBe(true)
  finish(refunded); expect(await write).toBe(false)
})

it('locks repeated confirmation synchronously and preserves pending payment reconciliation as accepted', async () => {
  const api = apiFor({ ...orderFixture, status: 'pending_payment' })
  let finish!: (value: PurchaseOrder) => void
  api.cancelBeforeDispatch.mockImplementation(() => new Promise(resolve => { finish = resolve }))
  const { result } = renderHook(() => usePurchasing(api))
  let first!: Promise<boolean>
  act(() => { first = result.current.cancelOrder(paid.order_id) })
  await act(async () => { expect(await result.current.cancelOrder(paid.order_id)).toBe(false) })
  expect(api.cancelBeforeDispatch).toHaveBeenCalledOnce()
  await act(async () => { finish({ ...orderFixture, status: 'pending_payment', cancellation_requested: true }); expect(await first).toBe(true) })
  expect(result.current.orders.items[0]).toMatchObject({ status: 'pending_payment', cancellation_requested: true })
  expect(result.current.cancelSuccess?.title).toBe('取消申请提交成功')
})

it('keeps cancellation processing until payment closure is verified, then shows actual cancellation success', async () => {
  const pending = { ...orderFixture, status: 'pending_payment' as const }, api = apiFor(pending), user = userEvent.setup()
  api.cancelBeforeDispatch.mockResolvedValue({ ...pending, cancellation_requested: true })
  let model!: ReturnType<typeof usePurchasing>
  function Harness() { model = usePurchasing(api); return <Purchasing model={model} active /> }
  render(<Harness />)
  await user.click(await screen.findByRole('button', { name: `取消订单 · ${paid.order_no}` }))
  vi.useFakeTimers()
  await act(async () => fireEvent.click(within(screen.getByRole('dialog', { name: '取消订单' })).getByRole('button', { name: '确认取消订单' })))
  const progress = screen.getByRole('dialog', { name: '取消订单进度' })
  expect(within(progress).getByRole('status')).toHaveTextContent('取消订单中')
  expect(screen.queryByText('订单取消成功', { exact: true })).not.toBeInTheDocument()
  await act(async () => vi.advanceTimersByTimeAsync(1600))
  expect(progress).toBeVisible()
  expect(api.orders).toHaveBeenCalledTimes(1)
  act(() => model.recordOrder({ ...pending, status: 'cancelled', cancelled_reason: 'user', cancellation_requested: true }))
  expect(screen.queryByRole('dialog', { name: '取消订单进度' })).not.toBeInTheDocument()
  expect(within(screen.getByRole('dialog', { name: '取消订单' })).getByRole('status')).toHaveTextContent('订单取消成功')
  expect(api.cancelBeforeDispatch).toHaveBeenCalledOnce()
})

it('blocks unrelated active aftersale and keeps an unknown request when its recovery GET fails', async () => {
  const active = { ...paid, aftersale: { ...refunded.aftersale, cancelled_before_dispatch: false, status: 'requested' as const } }
  const api = apiFor(active)
  const { result } = renderHook(() => usePurchasing(api))
  act(() => result.current.recordOrder(active))
  await act(async () => { expect(await result.current.cancelOrder(paid.order_id)).toBe(false) })
  expect(api.cancelBeforeDispatch).not.toHaveBeenCalled()
  act(() => result.current.recordOrder(paid))
  api.cancelBeforeDispatch.mockRejectedValueOnce(new CommerceError(503))
  await act(async () => { await result.current.cancelOrder(paid.order_id) })
  const original = api.cancelBeforeDispatch.mock.calls[0][1]
  api.order.mockRejectedValueOnce(new CommerceError(403))
  await act(async () => { expect(await result.current.cancelOrder(paid.order_id)).toBe(false) })
  expect(result.current.cancelPending).toBe(paid.order_id)
  expect(api.cancelBeforeDispatch).toHaveBeenCalledOnce()
  await act(async () => { expect(await result.current.cancelOrder(paid.order_id)).toBe(true) })
  expect(api.cancelBeforeDispatch.mock.calls[1][1]).toEqual(original)
})

it('shows cancellation processing while the original write is pending, then switches to verified success', async () => {
  const api = apiFor(), user = userEvent.setup()
  let finish!: (order: PurchaseOrder) => void
  api.cancelBeforeDispatch.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  function Harness() { return <Purchasing model={usePurchasing(api)} active /> }
  render(<Harness />)
  await user.click(await screen.findByRole('button', { name: `取消订单 · ${paid.order_no}` }))
  const confirmation = screen.getByRole('dialog', { name: '取消订单' })
  await user.click(within(confirmation).getByRole('button', { name: '确认取消订单' }))
  const processing = screen.getByRole('dialog', { name: '取消订单进度' })
  expect(within(processing).getByRole('status')).toHaveTextContent('取消订单中')
  expect(within(processing).getByRole('status')).toHaveAttribute('aria-busy', 'true')
  expect(screen.queryByText('订单取消成功', { exact: true })).not.toBeInTheDocument()
  expect(api.cancelBeforeDispatch).toHaveBeenCalledOnce()
  await act(async () => finish(refunded))
  expect(screen.queryByRole('dialog', { name: '取消订单进度' })).not.toBeInTheDocument()
  expect(screen.getByText('订单取消成功', { exact: true })).toBeVisible()
  expect(screen.getByText('订单取消成功', { exact: true }).closest('[role="status"]')).toHaveTextContent('退款处理中')
  expect(api.cancelBeforeDispatch).toHaveBeenCalledOnce()
})

it('removes the processing overlay on an unknown write without claiming cancellation success', async () => {
  const api = apiFor(), user = userEvent.setup()
  let fail!: (reason: unknown) => void
  api.cancelBeforeDispatch.mockImplementationOnce(() => new Promise((_resolve, reject) => { fail = reject }))
  function Harness() { return <Purchasing model={usePurchasing(api)} active /> }
  render(<Harness />)
  await user.click(await screen.findByRole('button', { name: `取消订单 · ${paid.order_no}` }))
  await user.click(within(screen.getByRole('dialog', { name: '取消订单' })).getByRole('button', { name: '确认取消订单' }))
  expect(screen.getByRole('dialog', { name: '取消订单进度' })).toBeVisible()
  await act(async () => fail(new CommerceError(503)))
  expect(screen.queryByRole('dialog', { name: '取消订单进度' })).not.toBeInTheDocument()
  const confirmation = screen.getByRole('dialog', { name: '取消订单' })
  expect(within(confirmation).getByRole('button', { name: '核对原取消请求' })).toBeEnabled()
  expect(screen.queryByText('订单取消成功', { exact: true })).not.toBeInTheDocument()
  expect(api.cancelBeforeDispatch).toHaveBeenCalledOnce()
})

it('does not show cancellation processing when an unrelated list refresh follows an unknown result', async () => {
  const api = apiFor(), user = userEvent.setup()
  api.cancelBeforeDispatch.mockRejectedValueOnce(new CommerceError(503))
  function Harness() { return <Purchasing model={usePurchasing(api)} active /> }
  render(<Harness />)
  await user.click(await screen.findByRole('button', { name: `取消订单 · ${paid.order_no}` }))
  await user.click(within(screen.getByRole('dialog', { name: '取消订单' })).getByRole('button', { name: '确认取消订单' }))
  await within(screen.getByRole('dialog', { name: '取消订单' })).findByRole('alert')
  await user.click(within(screen.getByRole('dialog', { name: '取消订单' })).getByRole('button', { name: '暂不取消' }))
  let finish!: (page: { items: PurchaseOrder[]; has_more: boolean; next_cursor: null }) => void
  api.orders.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  await user.click(screen.getByRole('button', { name: '刷新订单' }))
  expect(screen.queryByRole('dialog', { name: '取消订单进度' })).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: '核对并恢复原取消请求' })).toBeInTheDocument()
  await act(async () => finish({ items: [paid], has_more: false, next_cursor: null }))
  expect(api.cancelBeforeDispatch).toHaveBeenCalledOnce()
})

it('keeps the cancellation spinner and close lock when a concurrent list read completes first', async () => {
  const api = apiFor(), user = userEvent.setup()
  let finish!: (order: PurchaseOrder) => void, model!: ReturnType<typeof usePurchasing>
  api.cancelBeforeDispatch.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  function Harness() { model = usePurchasing(api); return <Purchasing model={model} active /> }
  render(<Harness />)
  await user.click(await screen.findByRole('button', { name: `取消订单 · ${paid.order_no}` }))
  await user.click(within(screen.getByRole('dialog', { name: '取消订单' })).getByRole('button', { name: '确认取消订单' }))
  await act(async () => model.loadOrders())
  const progress = screen.getByRole('dialog', { name: '取消订单进度' })
  expect(progress).toBeVisible()
  expect(within(progress).getByRole('button', { name: '关闭取消订单进度' })).toBeDisabled()
  expect(api.cancelBeforeDispatch).toHaveBeenCalledOnce()
  await act(async () => finish(refunded))
  expect(screen.getByText('订单取消成功', { exact: true })).toBeVisible()
})

it('does not move focus later when the customer explicitly leaves accepted cancellation processing', async () => {
  const pending = { ...orderFixture, status: 'pending_payment' as const }, api = apiFor(pending), user = userEvent.setup()
  api.cancelBeforeDispatch.mockResolvedValue({ ...pending, cancellation_requested: true })
  let model!: ReturnType<typeof usePurchasing>
  function Harness() { model = usePurchasing(api); return <Purchasing model={model} active /> }
  render(<Harness />)
  await user.click(await screen.findByRole('button', { name: `取消订单 · ${pending.order_no}` }))
  await user.click(within(screen.getByRole('dialog', { name: '取消订单' })).getByRole('button', { name: '确认取消订单' }))
  await user.click(within(screen.getByRole('dialog', { name: '取消订单进度' })).getByRole('button', { name: '稍后查看' }))
  const chosen = screen.getByRole('button', { name: '刷新购物车' }); chosen.focus()
  vi.useFakeTimers()
  act(() => model.recordOrder({ ...pending, status: 'cancelled', cancelled_reason: 'user', cancellation_requested: true }))
  await act(async () => vi.advanceTimersByTimeAsync(1800))
  expect(chosen).toHaveFocus()
  expect(api.orders).toHaveBeenCalledTimes(1)
  expect(api.cancelBeforeDispatch).toHaveBeenCalledOnce()
})
