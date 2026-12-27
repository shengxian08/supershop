import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import { PaymentProgressDialog } from './PaymentProgressDialog'
import { orderFixture } from './purchasingFixtures'
import type { PurchaseOrder } from './purchasingApi'

it.each(['pending_payment', 'paid'] as const)('shows cancellation verification for a %s order with an accepted cancellation', status => {
  render(<PaymentProgressDialog activity={{ requestId: 'request', phase: 'created', orderId: orderFixture.order_id }}
    order={{ ...orderFixture, status, cancellation_requested: true }} readError="" onClose={vi.fn()} />)
  expect(screen.queryByLabelText('付款成功')).not.toBeInTheDocument()
  expect(screen.getByRole('heading', { name: '订单取消核实中' })).toBeVisible()
})

it.each(['requested', 'rejected', 'withdrawn'] as const)('reflects %s aftersale state instead of treating every paid order as a completed purchase', status => {
  render(<PaymentProgressDialog activity={{ requestId: 'request', phase: 'created', orderId: orderFixture.order_id }}
    order={{ ...orderFixture, status: 'paid', aftersale: { case_id: orderFixture.order_id, status, version: 1, created_at: orderFixture.created_at } }} readError="" onClose={vi.fn()} />)
  expect(screen.getByRole('heading', { name: status === 'requested' ? '订单售后处理中' : '付款成功' })).toBeVisible()
  if (status === 'requested') expect(screen.queryByLabelText('付款成功')).not.toBeInTheDocument()
})

it('shows a global payment dialog and a green check only after the matching server order is paid', () => {
  const close = vi.fn()
  const props = { activity: { requestId: 'request', phase: 'created' as const, orderId: orderFixture.order_id },
    order: { ...orderFixture, status: 'pending_payment' } as PurchaseOrder, readError: '', onClose: close }
  const { rerender } = render(<PaymentProgressDialog {...props} />)
  const dialog = screen.getByRole('dialog', { name: '本次付款' })
  expect(within(dialog).getByRole('heading', { name: '正在付款' })).toBeVisible()
  expect(within(dialog).queryByLabelText('付款成功')).not.toBeInTheDocument()
  expect(document.body.style.overflow).toBe('hidden')
  rerender(<PaymentProgressDialog {...props} order={{ ...props.order, status: 'paid' }} />)
  expect(within(dialog).getByRole('heading', { name: '付款成功' })).toBeVisible()
  expect(within(dialog).getByLabelText('付款成功')).toBeVisible()
  expect(within(dialog).queryByRole('button', { name: '完成，查看订单' })).not.toBeInTheDocument()
  expect(close).not.toHaveBeenCalled()
})

it('keeps verified success visible and opens the matching order only after an explicit click', () => {
  vi.useFakeTimers()
  try {
    const viewOrder = vi.fn(), close = vi.fn()
    const props = { activity: { requestId: 'first', phase: 'created' as const, orderId: orderFixture.order_id },
      order: { ...orderFixture, status: 'paid' } as PurchaseOrder, readError: '', onClose: close, onViewOrder: viewOrder }
    const { rerender, unmount } = render(<PaymentProgressDialog {...props} />)
    act(() => vi.advanceTimersByTime(5000))
    rerender(<PaymentProgressDialog {...props} order={{ ...props.order }} onViewOrder={id => viewOrder(id)} />)
    expect(viewOrder).not.toHaveBeenCalled()
    expect(close).not.toHaveBeenCalled()
    expect(screen.getByRole('heading', { name: '付款成功' })).toBeVisible()
    fireEvent.click(screen.getByRole('button', { name: '查看本次订单' }))
    expect(viewOrder).toHaveBeenCalledExactlyOnceWith(orderFixture.order_id)
    unmount()
  } finally { vi.useRealTimers() }
})

it('does not navigate automatically when another request takes over or payment can no longer be verified', () => {
  vi.useFakeTimers()
  try {
    const viewOrder = vi.fn(), close = vi.fn()
    const props = { activity: { requestId: 'first', phase: 'created' as const, orderId: orderFixture.order_id },
      order: { ...orderFixture, status: 'paid' } as PurchaseOrder, readError: '', onClose: close, onViewOrder: viewOrder }
    const { rerender, unmount } = render(<PaymentProgressDialog {...props} />)
    act(() => vi.advanceTimersByTime(1000))
    rerender(<PaymentProgressDialog {...props} activity={{ ...props.activity, requestId: 'second' }} />)
    act(() => vi.advanceTimersByTime(1000))
    expect(viewOrder).not.toHaveBeenCalled()
    rerender(<PaymentProgressDialog {...props} readError="状态读取失败" />)
    act(() => vi.advanceTimersByTime(5000))
    expect(viewOrder).not.toHaveBeenCalled()
    expect(screen.queryByLabelText('付款成功')).not.toBeInTheDocument()
    rerender(<PaymentProgressDialog {...props} />)
    unmount()
    act(() => vi.advanceTimersByTime(5000))
    expect(viewOrder).not.toHaveBeenCalled()
    expect(close).not.toHaveBeenCalled()
  } finally { vi.useRealTimers() }
})

it.each(['cancelled', 'refund_pending', 'refunded'] as const)('does not claim success for %s', status => {
  render(<PaymentProgressDialog activity={{ requestId: 'request', phase: 'created', orderId: orderFixture.order_id }}
    order={{ ...orderFixture, status } as PurchaseOrder} readError="" onClose={vi.fn()} />)
  expect(screen.queryByLabelText('付款成功')).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: '关闭本次付款' })).toBeEnabled()
})

it('ignores a different order and provides a read-only retry when status cannot be verified', () => {
  const retry = vi.fn()
  const props = { activity: { requestId: 'r', phase: 'created' as const, orderId: orderFixture.order_id },
    order: { ...orderFixture, order_id: 'other', status: 'paid' } as PurchaseOrder, readError: '网络异常', onClose: vi.fn(), onRefresh: retry }
  render(<PaymentProgressDialog {...props} />)
  expect(screen.queryByLabelText('付款成功')).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '重新读取付款状态' }))
  expect(retry).toHaveBeenCalledOnce()
})

it.each(['failed', 'needs_input'] as const)('keeps %s feedback neutral when free text claims payment success without an order', phase => {
  render(<PaymentProgressDialog activity={{ requestId: 'unverified', phase, detail: '付款成功，购买已完成。' }}
    order={null} readError="" onClose={vi.fn()} />)
  expect(screen.queryByText(/付款成功/)).not.toBeInTheDocument()
  expect(screen.queryByLabelText('付款成功')).not.toBeInTheDocument()
  expect(screen.getByText('请返回对话查看原因并补充信息。')).toBeVisible()
})
