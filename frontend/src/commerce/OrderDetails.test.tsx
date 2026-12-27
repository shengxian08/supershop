import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import { CommerceError } from './api'
import { OrderDetails } from './OrderDetails'
import { orderFixture } from './purchasingFixtures'
import type { PurchaseOrder, PurchasingApi } from './purchasingApi'

const order: PurchaseOrder = { ...orderFixture, status: 'paid', items: orderFixture.items.map(line => ({ ...line, images: [] })) }
const reader = () => ({ order: vi.fn<PurchasingApi['order']>().mockResolvedValue(order) })

it('shows cancellation refund progress and only marks refunded after authoritative refund success', async () => {
  const pending: PurchaseOrder = { ...order, status: 'refund_pending', cancellation_requested: true, aftersale: { case_id: order.order_id, status: 'refund_processing', version: 1, created_at: order.created_at, cancelled_before_dispatch: true } }
  const api = reader(); api.order.mockResolvedValue(pending)
  const view = render(<OrderDetails id={order.order_id} api={api} onClose={vi.fn()} />)
  expect(await screen.findByText('取消已受理 · 退款处理中')).toBeVisible()
  view.rerender(<OrderDetails id={order.order_id} api={api} onClose={vi.fn()} liveOrder={{ ...pending, status: 'refunded', aftersale: { ...pending.aftersale!, status: 'refunded', version: 2 } }} />)
  expect(await screen.findByText('已取消 · 已退款')).toBeVisible()
})

it('shows the verified order products, quantity, money and full address as a top-level read-only dialog', async () => {
  const api = reader(), onClose = vi.fn(), onRead = vi.fn(), user = userEvent.setup()
  const view = render(<div hidden><OrderDetails id={order.order_id} api={api} onClose={onClose} onRead={onRead} /></div>)
  const dialog = await screen.findByRole('dialog', { name: '订单详情' })
  await within(dialog).findByText(order.order_no)
  expect(within(dialog).getByText(`${order.items[0].name} × ${order.items[0].quantity}`)).toBeVisible()
  expect(within(dialog).getByRole('region', { name: '订单金额' })).toHaveTextContent('CNY 198.00')
  const address = within(dialog).getByRole('region', { name: '收货地址' })
  expect(address).toHaveTextContent(order.shipping.recipient)
  expect(address).toHaveTextContent(order.shipping.phone)
  expect(address).toHaveTextContent(order.shipping.address_line)
  expect(onRead).toHaveBeenCalledExactlyOnceWith(order)
  expect(within(dialog).queryByRole('textbox')).not.toBeInTheDocument()
  expect(api.order).toHaveBeenCalledExactlyOnceWith(order.order_id, expect.any(AbortSignal))
  const signal = api.order.mock.calls[0][1]!
  await user.click(within(dialog).getByRole('button', { name: '关闭订单详情' }))
  expect(onClose).toHaveBeenCalledOnce()
  view.unmount(); expect(signal.aborted).toBe(true)
})

it('does not show a different order or its shipping address when a response identity is wrong', async () => {
  const api = reader(), onRead = vi.fn()
  api.order.mockResolvedValue({ ...order, order_id: '90000000-0000-4000-8000-000000000001' })
  render(<OrderDetails id={order.order_id} api={api} onClose={vi.fn()} onRead={onRead} />)
  await screen.findByRole('alert')
  expect(screen.queryByText(order.order_no)).not.toBeInTheDocument()
  expect(screen.queryByText(order.shipping.recipient)).not.toBeInTheDocument()
  expect(onRead).not.toHaveBeenCalled()
})

it('keeps access failures inside the dialog and retries only the same order read', async () => {
  const api = reader(), user = userEvent.setup()
  api.order.mockRejectedValueOnce(new CommerceError(403)).mockResolvedValueOnce(order)
  render(<OrderDetails id={order.order_id} api={api} onClose={vi.fn()} />)
  await screen.findByRole('alert')
  expect(screen.queryByText(order.shipping.recipient)).not.toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: '重新读取订单' }))
  await screen.findByText(order.order_no)
  expect(api.order.mock.calls.map(call => call[0])).toEqual([order.order_id, order.order_id])
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
})

it('aborts when closed while loading and never publishes a late order response', async () => {
  const api = reader(), onRead = vi.fn()
  let finish!: (value: PurchaseOrder) => void
  api.order.mockReturnValue(new Promise(resolve => { finish = resolve }))
  const view = render(<OrderDetails id={order.order_id} api={api} onClose={vi.fn()} onRead={onRead} />)
  await waitFor(() => expect(api.order).toHaveBeenCalledOnce())
  const signal = api.order.mock.calls[0][1]!
  view.unmount()
  expect(signal.aborted).toBe(true)
  await act(async () => finish(order))
  expect(onRead).not.toHaveBeenCalled()
})
