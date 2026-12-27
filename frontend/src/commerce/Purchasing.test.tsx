import type { ReactNode } from 'react'
import { SuccessFeedbackProvider } from './SuccessNotice'
import { act, fireEvent, render as renderUI, renderHook, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import { CommerceError, createCommerceApi } from './api'
import { createPurchasingApi } from './purchasingApi'
import { Purchasing, usePurchasing } from './Purchasing'
import { cartFixture, orderFixture } from './purchasingFixtures'
import { DiscussionContext } from '../components/DiscussionContext'
import { UiContextProvider } from '../context/UiContext'
import type { PurchaseWorkspace } from './Purchasing'
import { createFulfillmentApi } from './fulfillmentApi'
import type { FulfillmentView } from './fulfillmentApi'

it('loads trusted dispatch/receipt facts as status advances and keeps them through later order reads', async () => {
  const at = '2026-10-22T00:00:00Z'
  const fulfillment: FulfillmentView = { order_id: orderFixture.order_id, shipment: { shipment_id: '40000000-0000-4000-8000-000000000001', carrier: '测试承运商', tracking_number: 'TRACK-1', status: 'label_created', source: 'merchant_recorded', created_at: at, updated_at: at }, events: [{ operation: 'dispatch', occurred_at: at }] }
  const api = { ...createPurchasingApi(createCommerceApi()), orders: vi.fn().mockResolvedValue({ items: [{ ...orderFixture, status: 'shipped' }], has_more: false, next_cursor: null }) }
  const logistics = { ...createFulfillmentApi(createCommerceApi()), get: vi.fn().mockResolvedValue(fulfillment) }
  const { result } = renderHook(() => usePurchasing(api, logistics))
  const sync = () => result.current.refreshOrderStates([{ id: orderFixture.order_id }], new AbortController().signal)
  await act(async () => { await sync(); await sync() })
  expect(logistics.get).toHaveBeenCalledTimes(1)
  expect(result.current.verifiedOrders[orderFixture.order_id].fulfillment?.shipment?.tracking_number).toBe('TRACK-1')
  api.orders.mockResolvedValue({ items: [{ ...orderFixture, status: 'delivered' }], has_more: false, next_cursor: null })
  logistics.get.mockResolvedValue({ ...fulfillment, shipment: { ...fulfillment.shipment!, status: 'delivered', source: 'customer_confirmed' }, events: [...fulfillment.events, { operation: 'receive', occurred_at: at }] })
  await act(async () => { await sync() })
  expect(logistics.get).toHaveBeenCalledTimes(2)
  expect(result.current.verifiedOrders[orderFixture.order_id].fulfillment?.shipment?.status).toBe('delivered')
})

it('refreshes only referenced owned orders after payment without resetting pagination or calling the expiry-capable order read', async () => {
  const unrelated = { ...orderFixture, order_id: '10000000-0000-4000-8000-000000000099', order_no: 'UNRELATED' }
  const api = { ...createPurchasingApi(createCommerceApi()), orders: vi.fn().mockResolvedValue({ items: [{ ...orderFixture, status: 'paid' }, unrelated], has_more: false, next_cursor: null }), order: vi.fn() }
  const { result } = renderHook(() => usePurchasing(api))
  await act(async () => result.current.refreshOrderStates([{ id: orderFixture.order_id }], new AbortController().signal))
  expect(result.current.verifiedOrders[orderFixture.order_id].status).toBe('paid')
  expect(result.current.verifiedOrders[unrelated.order_id]).toBeUndefined()
  api.orders.mockResolvedValue({ items: [{ ...orderFixture, status: 'shipped' }, unrelated], has_more: false, next_cursor: null })
  await act(async () => result.current.refreshOrderStates([{ orderNo: orderFixture.order_no }], new AbortController().signal))
  expect(result.current.orderStatuses[orderFixture.order_id]).toBe('shipped')
  expect(result.current.orders.items).toHaveLength(1)
  expect(api.order).not.toHaveBeenCalled()
})

it('prevents a late status-list response from regressing a newer verified shipment', async () => {
  let finish!: (value: { items: (typeof orderFixture)[]; has_more: boolean; next_cursor: null }) => void
  const api = { ...createPurchasingApi(createCommerceApi()), orders: vi.fn().mockReturnValue(new Promise(resolve => { finish = resolve })) }
  const { result } = renderHook(() => usePurchasing(api))
  let reading!: Promise<void>
  act(() => { reading = result.current.refreshOrderStates([{ id: orderFixture.order_id }], new AbortController().signal) })
  act(() => result.current.recordOrder({ ...orderFixture, status: 'shipped' }))
  await act(async () => { finish({ items: [orderFixture], has_more: false, next_cursor: null }); await reading })
  expect(result.current.verifiedOrders[orderFixture.order_id].status).toBe('shipped')
})

it('does not attach an old dispatch response to a newer delivered order', async () => {
  const at = '2026-10-22T00:00:00Z'
  let finish!: (value: FulfillmentView) => void
  const api = { ...createPurchasingApi(createCommerceApi()), orders: vi.fn().mockResolvedValue({ items: [{ ...orderFixture, status: 'shipped' }], has_more: false, next_cursor: null }) }
  const logistics = { get: vi.fn().mockImplementation(() => new Promise<FulfillmentView>(resolve => { finish = resolve })) }
  const { result } = renderHook(() => usePurchasing(api, logistics))
  let reading!: Promise<void>
  await act(async () => { reading = result.current.refreshOrderStates([{ id: orderFixture.order_id }], new AbortController().signal) })
  act(() => result.current.recordOrder({ ...orderFixture, status: 'delivered' }))
  await act(async () => { finish({ order_id: orderFixture.order_id, shipment: { shipment_id: '40000000-0000-4000-8000-000000000001', carrier: '测试快递', tracking_number: 'TRACK-OLD', status: 'label_created', source: 'merchant_recorded', created_at: at, updated_at: at }, events: [{ operation: 'dispatch', occurred_at: at }] }); await reading })
  expect(result.current.verifiedOrders[orderFixture.order_id].status).toBe('delivered')
  expect(result.current.verifiedOrders[orderFixture.order_id].fulfillment).toBeUndefined()
})

it('updates other order states even when one shipment read fails', async () => {
  const second = { ...orderFixture, order_id: '10000000-0000-4000-8000-000000000002', order_no: 'SECOND', status: 'paid' }
  const api = { ...createPurchasingApi(createCommerceApi()), orders: vi.fn().mockResolvedValue({ items: [{ ...orderFixture, status: 'shipped' }, second], has_more: false, next_cursor: null }) }
  const { result } = renderHook(() => usePurchasing(api, { get: vi.fn().mockRejectedValue(new Error('unavailable')) }))
  await act(async () => { await expect(result.current.refreshOrderStates([{ id: orderFixture.order_id }, { id: second.order_id }], new AbortController().signal)).rejects.toThrow() })
  expect(result.current.verifiedOrders[second.order_id]?.status).toBe('paid')
})

it('does not let a late pending poll overwrite a newer verified paid order', async () => {
  let finish!: (value: typeof orderFixture) => void
  const api = { ...createPurchasingApi(createCommerceApi()), order: vi.fn().mockReturnValue(new Promise(resolve => { finish = resolve })) }
  const { result } = renderHook(() => usePurchasing(api))
  let reading!: Promise<void>
  act(() => { reading = result.current.readOrder(orderFixture.order_id) })
  act(() => result.current.recordOrder({ ...orderFixture, status: 'paid' }))
  await act(async () => { finish(orderFixture); await reading })
  expect(result.current.orderStatuses[orderFixture.order_id]).toBe('paid')
  expect(result.current.orders.items[0].status).toBe('paid')
})

it('returns the newest verified snapshot when an older dialog read completes after a newer paid read', async () => {
  let finishOld!: (value: typeof orderFixture) => void
  const api = { ...createPurchasingApi(createCommerceApi()), order: vi.fn().mockReturnValueOnce(new Promise(resolve => { finishOld = resolve })).mockResolvedValueOnce({ ...orderFixture, status: 'paid' }) }
  const { result } = renderHook(() => usePurchasing(api))
  let oldRead!: ReturnType<PurchaseWorkspace['readOrderDetails']>
  act(() => { oldRead = result.current.readOrderDetails(orderFixture.order_id) })
  await act(async () => { await result.current.readOrderDetails(orderFixture.order_id) })
  let restored!: Awaited<typeof oldRead>
  await act(async () => { finishOld(orderFixture); restored = await oldRead })
  expect(restored.status).toBe('paid')
  expect(result.current.orderStatuses[orderFixture.order_id]).toBe('paid')
})

it('keeps newer order facts when a previously started order-list response arrives late', async () => {
  let finishList!: (value: { items: (typeof orderFixture)[]; has_more: boolean; next_cursor: null }) => void
  const api = { ...createPurchasingApi(createCommerceApi()), orders: vi.fn().mockReturnValue(new Promise(resolve => { finishList = resolve })) }
  const { result } = renderHook(() => usePurchasing(api))
  let reading!: Promise<void>
  act(() => { reading = result.current.loadOrders() })
  act(() => result.current.recordOrder({ ...orderFixture, status: 'paid' }))
  await act(async () => { finishList({ items: [orderFixture], has_more: false, next_cursor: null }); await reading })
  expect(result.current.orderStatuses[orderFixture.order_id]).toBe('paid')
  expect(result.current.orders.items[0].status).toBe('paid')
})

it('loads the newest focused order after a preceding order read finishes', async () => {
  const first = { ...orderFixture, status: 'paid' as const }, second = { ...orderFixture, order_id: '10000000-0000-4000-8000-000000000002', order_no: 'NEW-ORDER', status: 'paid' as const }
  let finish!: (value: typeof first) => void
  const api = { ...createPurchasingApi(createCommerceApi()), cart: vi.fn().mockResolvedValue(cartFixture),
    orders: vi.fn().mockResolvedValue({ items: [first, second], has_more: false, next_cursor: null }),
    order: vi.fn().mockImplementation((id: string) => id === first.order_id ? new Promise(resolve => { finish = resolve }) : Promise.resolve(second)) }
  function Harness({ id }: { id: string }) { return <Purchasing model={usePurchasing(api)} active focusOrderId={id} /> }
  const view = render(<Harness id={first.order_id} />)
  await waitFor(() => expect(api.order).toHaveBeenCalledWith(first.order_id))
  view.rerender(<Harness id={second.order_id} />)
  await act(async () => finish(first))
  const current = await screen.findByRole('region', { name: '本次订单' })
  expect(await within(current).findByRole('button', { name: `讨论订单 ${second.order_no}` })).toBeVisible()
  expect(api.order).toHaveBeenCalledWith(second.order_id)
})

it('shows an explicitly requested earlier product order instead of suppressing it behind the latest purchase activity', async () => {
  const earlier = { ...orderFixture, status: 'paid' as const }
  const latest = { ...earlier, order_id: '10000000-0000-4000-8000-000000000002', order_no: 'LATEST-OTHER-PRODUCT' }
  const api = { ...createPurchasingApi(createCommerceApi()), cart: vi.fn().mockResolvedValue(cartFixture), orders: vi.fn().mockResolvedValue({ items: [earlier, latest], has_more: false, next_cursor: null }), order: vi.fn().mockResolvedValue(earlier) }
  function Harness() { return <Purchasing model={usePurchasing(api)} active focusOrderId={earlier.order_id} focusOrderRequest={1} purchaseActivity={{ requestId: 'latest-request', phase: 'created', orderId: latest.order_id }} /> }
  render(<Harness />)
  const displayed = await screen.findByRole('region', { name: '本次订单' })
  expect(within(displayed).getByRole('heading', { name: earlier.order_no })).toBeVisible()
  expect(within(displayed).queryByText(latest.order_no)).not.toBeInTheDocument()
  await waitFor(() => expect(displayed).toHaveFocus())
})

it('keeps the order and aftersale terminal states aligned after a trusted detail update and stale reads', async () => {
  const user = userEvent.setup()
  const aftersale = { case_id: '61000000-0000-4000-8000-000000000001', status: 'refund_processing' as const, version: 3, created_at: '2026-10-21T00:00:00Z' }
  const order = { ...orderFixture, status: 'refund_pending' as const, aftersale }
  const api = { ...createPurchasingApi(createCommerceApi()), cart: vi.fn().mockResolvedValue(cartFixture),
    orders: vi.fn().mockResolvedValue({ items: [order], has_more: false, next_cursor: null }), order: vi.fn().mockResolvedValue(order) }
  let model!: PurchaseWorkspace
  function Harness() { model = usePurchasing(api); return <Purchasing model={model} active /> }
  render(<Harness />)
  await screen.findByText('退款处理中，尚未确认退款成功。', { exact: false })
  await act(async () => model.recordAftersale(order.order_id, { ...aftersale, status: 'refunded', version: 4 }, 'refunded'))
  expect(model.orderStatuses[order.order_id]).toBe('refunded')
  await act(async () => model.recordAftersale(order.order_id, aftersale, 'refund_pending'))
  expect(model.orderStatuses[order.order_id]).toBe('refunded')
  const history = screen.getByRole('region', { name: '历史订单' })
  expect(within(history).getByText('已退款', { exact: true })).toBeVisible()
  expect(within(history).getByText('售后已完成', { exact: true })).toBeVisible()
  expect(within(history).queryByText(/尚未确认退款成功/)).not.toBeInTheDocument()
  await user.click(within(history).getByRole('button', { name: '刷新订单' }))
  await waitFor(() => expect(within(history).getByRole('button', { name: '刷新订单' })).toBeEnabled())
  expect(within(history).getByText('已退款', { exact: true })).toBeVisible()
  // A split database read may already carry the new case version with the preceding order status.
  api.order.mockResolvedValue({ ...order, aftersale: { ...aftersale, status: 'refunded', version: 4 } })
  await act(async () => model.readOrder(order.order_id))
  expect(within(history).getByText('已退款', { exact: true })).toBeVisible()
  expect(within(history).queryByText(/尚未确认退款成功/)).not.toBeInTheDocument()
})

it.each([
  ['requested', '售后处理中'], ['return_required', '售后处理中'], ['refund_processing', '售后处理中'],
  ['refunded', '售后已完成'], ['rejected', '售后已拒绝'], ['withdrawn', '售后已撤回'],
] as const)('shows %s aftersale on both order cards and opens the existing case without reapplying', async (status, label) => {
  const user = userEvent.setup(), onAftersale = vi.fn(), onViewAftersale = vi.fn()
  const paid = { ...orderFixture, status: 'paid' as const, aftersale: { case_id: '61000000-0000-4000-8000-000000000001', status, version: 2, created_at: '2026-10-21T00:00:00Z' } }
  const api = { ...createPurchasingApi(createCommerceApi()), cart: vi.fn().mockResolvedValue(cartFixture),
    orders: vi.fn().mockResolvedValue({ items: [paid], has_more: false, next_cursor: null }), order: vi.fn().mockResolvedValue(paid) }
  function Harness() { return <Purchasing model={usePurchasing(api)} active focusOrderId={paid.order_id} onAftersale={onAftersale} onViewAftersale={onViewAftersale} /> }
  render(<Harness />)
  for (const name of ['本次订单', '历史订单']) {
    const region = await screen.findByRole('region', { name })
    expect(await within(region).findByText(label)).toBeVisible()
    expect(within(region).queryByRole('button', { name: /^申请整单售后/ })).not.toBeInTheDocument()
    await user.click(within(region).getByRole('button', { name: `查看售后详情 · ${paid.order_no}` }))
    expect(onViewAftersale).toHaveBeenLastCalledWith(paid.aftersale.case_id)
  }
  expect(onAftersale).not.toHaveBeenCalled()
})

it.each(['历史订单', '本次订单'])('toggles discussion and reflects composer cancellation for %s', async section => {
  const user = userEvent.setup()
  const paid = { ...orderFixture, status: 'paid' as const }
  const api = { ...createPurchasingApi(createCommerceApi()), cart: vi.fn().mockResolvedValue(cartFixture),
    orders: vi.fn().mockResolvedValue({ items: [paid], has_more: false, next_cursor: null }), order: vi.fn().mockResolvedValue(paid) }
  function Harness() { return <><Purchasing model={usePurchasing(api)} active focusOrderId={section === '本次订单' ? paid.order_id : null} onAftersale={vi.fn()} /><DiscussionContext /></> }
  render(<UiContextProvider initialPage="purchases"><Harness /></UiContextProvider>)
  const target = await screen.findByRole('region', { name: section })
  const button = await within(target).findByRole('button', { name: `讨论订单 ${paid.order_no}` })
  if (screen.queryByRole('button', { name: '清除讨论对象' })) await user.click(screen.getByRole('button', { name: '清除讨论对象' }))
  await user.click(button)
  expect(button).toHaveAttribute('aria-pressed', 'true')
  await user.click(button)
  expect(button).toHaveAttribute('aria-pressed', 'false')
  expect(screen.queryByRole('region', { name: '当前讨论对象' })).not.toBeInTheDocument()
  await user.click(button)
  await user.click(screen.getByRole('button', { name: `取消选择${paid.order_no}` }))
  expect(button).toHaveAttribute('aria-pressed', 'false')
})

it('opens an order confirmation dialog containing item quantities, unit prices, totals and address fields', async () => {
  const user = userEvent.setup()
  const api = { ...createPurchasingApi(createCommerceApi()), cart: vi.fn().mockResolvedValue(cartFixture),
    orders: vi.fn().mockResolvedValue({ items: [], has_more: false, next_cursor: null }), checkout: vi.fn() }
  function Harness() { return <Purchasing model={usePurchasing(api)} active /> }
  render(<Harness />)
  await screen.findByText('耳机')
  await user.click(screen.getByRole('button', { name: '去结算' }))
  const dialog = screen.getByRole('dialog', { name: '确认订单' })
  const items = within(dialog).getByRole('region', { name: '结算商品' })
  expect(within(items).getByText('耳机')).toBeVisible()
  expect(within(items).getByText(/数量：2/)).toBeVisible()
  expect(within(items).getByText(/单价.*99\.00/)).toBeVisible()
  expect(within(dialog).getByText(/共 2 件商品/)).toBeVisible()
  expect(within(dialog).getByLabelText('收货人')).toBeVisible()
  expect(within(dialog).getByRole('button', { name: '确认提交订单' })).toBeDisabled()
  expect(api.checkout).not.toHaveBeenCalled()
})

it('shows address fields only during checkout and preserves the draft when returning to orders', async () => {
  const user = userEvent.setup()
  const api = { ...createPurchasingApi(createCommerceApi()), cart: vi.fn().mockResolvedValue(cartFixture),
    orders: vi.fn().mockResolvedValue({ items: [], has_more: false, next_cursor: null }), checkout: vi.fn() }
  function Harness() { return <Purchasing model={usePurchasing(api)} active /> }
  render(<Harness />)
  await screen.findByText('耳机')
  expect(screen.queryByLabelText('收货人')).not.toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: '去结算' }))
  await user.type(screen.getByLabelText('收货人'), '临时地址草稿')
  await user.click(screen.getByRole('button', { name: '返回订单' }))
  expect(screen.queryByLabelText('收货人')).not.toBeInTheDocument()
  expect(api.checkout).not.toHaveBeenCalled()
  await user.click(screen.getByRole('button', { name: '去结算' }))
  expect(screen.getByLabelText('收货人')).toHaveValue('临时地址草稿')
})

it.each(['buying', 'checking', 'unknown'] as const)('blocks a separate checkout while a one-click purchase is %s', async phase => {
  const api = { ...createPurchasingApi(createCommerceApi()), cart: vi.fn().mockResolvedValue(cartFixture),
    orders: vi.fn().mockResolvedValue({ items: [], has_more: false, next_cursor: null }) }
  function Harness() { return <Purchasing model={usePurchasing(api)} active purchaseActivity={{ requestId: '90000000-0000-4000-8000-000000000001', phase }} /> }
  render(<Harness />)
  await screen.findByText('耳机')
  expect(screen.getByRole('button', { name: '去结算' })).toBeDisabled()
  expect(screen.queryByLabelText('收货人')).not.toBeInTheDocument()
})

it('binds the explicitly chosen cart product and order as separate discussion objects', async () => {
  const user = userEvent.setup()
  const api = { ...createPurchasingApi(createCommerceApi()), cart: vi.fn().mockResolvedValue(cartFixture), orders: vi.fn().mockResolvedValue({ items: [orderFixture], has_more: false, next_cursor: null }) }
  function Harness() { return <><Purchasing model={usePurchasing(api)} active /><DiscussionContext /></> }
  render(<UiContextProvider initialPage="purchases"><Harness /></UiContextProvider>)
  const cart = await screen.findByRole('region', { name: '购物车' })
  await user.click(await within(cart).findByRole('button', { name: '讨论商品 耳机' }))
  expect(within(screen.getByRole('region', { name: '当前讨论对象' })).getByText('耳机')).toBeVisible()
  await user.click(screen.getByRole('button', { name: `讨论订单 ${orderFixture.order_no}` }))
  expect(within(screen.getByRole('region', { name: '当前讨论对象' })).getByText(orderFixture.order_no)).toBeVisible()
})

it('shows real product photos on cart and historical order lines', async () => {
  const images = [{ asset_id: '70000000-0000-4000-8000-000000000001', alt: '耳机商品实拍' }]
  const api = { ...createPurchasingApi(createCommerceApi()),
    cart: vi.fn().mockResolvedValue({ ...cartFixture, items: cartFixture.items.map(line => ({ ...line, images })) }),
    orders: vi.fn().mockResolvedValue({ items: [{ ...orderFixture, items: orderFixture.items.map(line => ({ ...line, images })) }], has_more: false, next_cursor: null }) }
  function Harness() { return <Purchasing model={usePurchasing(api)} active /> }
  render(<Harness />)
  await waitFor(() => expect(screen.getAllByRole('img', { name: '耳机商品实拍' })).toHaveLength(2))
  for (const photo of screen.getAllByRole('img', { name: '耳机商品实拍' })) expect(photo.getAttribute('src')).toContain('/images/70000000-0000-4000-8000-000000000001')
})

it('opens the Agent-created order without checkout or payment clicks', async () => {
  const api = { ...createPurchasingApi(createCommerceApi()),
    cart: vi.fn().mockResolvedValue(cartFixture),
    orders: vi.fn().mockResolvedValue({ items: [], has_more: false, next_cursor: null }),
    order: vi.fn().mockResolvedValue(orderFixture) }
  function Harness() { const model = usePurchasing(api); return <Purchasing model={model} active focusOrderId={orderFixture.order_id} autoPaymentOrderId={orderFixture.order_id} /> }
  render(<Harness />)
  const latest = await screen.findByRole('region', { name: '本次订单' })
  expect(within(latest).getByRole('heading', { name: orderFixture.order_no })).toBeVisible()
  expect(within(latest).getByText('耳机 × 2')).toBeVisible()
  expect(api.order).toHaveBeenCalledWith(orderFixture.order_id)
  expect(within(latest).getByText(/模拟付款自动处理中/)).toBeVisible()
})

it('freezes checkout address and request after an unknown response; retry creates no new intent', async () => {
  const user = userEvent.setup()
  const api = { ...createPurchasingApi(createCommerceApi()), cart: vi.fn().mockResolvedValue(cartFixture),
    orders: vi.fn().mockResolvedValue({ items: [], has_more: false, next_cursor: null }),
    checkout: vi.fn().mockRejectedValueOnce(new CommerceError(503)).mockResolvedValueOnce(orderFixture) }
  function Harness() { const model = usePurchasing(api); return <Purchasing model={model} active /> }
  render(<Harness />)
  await screen.findByText('耳机')
  await user.click(screen.getByRole('button', { name: '去结算' }))
  for (const [label, value] of [['收货人', '测试顾客'], ['联系电话', '13800000000'], ['省 / 州', '上海'], ['城市', '上海'], ['详细地址', '测试地址']]) await user.type(screen.getByLabelText(label), value)
  await user.click(screen.getByRole('checkbox', { name: /我已核对/ }))
  await user.click(screen.getByRole('button', { name: '确认提交订单' }))
  await screen.findByRole('button', { name: '重试原结算请求' })
  const uncertainDialog = screen.getByRole('dialog', { name: '确认订单' })
  fireEvent(uncertainDialog, new Event('cancel', { bubbles: true, cancelable: true }))
  expect(uncertainDialog).toBeVisible()
  expect(within(uncertainDialog).getByRole('button', { name: '返回订单' })).toBeDisabled()
  expect(screen.getByLabelText('收货人')).toBeDisabled()
  expect(screen.getByRole('button', { name: '确认提交订单' })).toBeDisabled()
  await user.click(screen.getByRole('button', { name: '重试原结算请求' }))
  await waitFor(() => expect(api.checkout).toHaveBeenCalledTimes(2))
  expect(api.checkout.mock.calls[0]).toEqual(api.checkout.mock.calls[1])
  expect(await screen.findAllByText('耳机 × 2')).toHaveLength(2)
  expect(within(screen.getByRole('region', { name: '本次订单' })).getByRole('heading', { name: orderFixture.order_no })).toBeVisible()
  await waitFor(() => {
    // Closing checkout reparents the viewport feedback out of its native modal.
    // Query the current node instead of retaining the pre-close portal element.
    const acknowledgement = screen.getAllByText(/请打开订单的微信支付面板/)[0]
    expect(acknowledgement).toBeVisible()
    expect(acknowledgement.closest('.commerce-success-layer')).not.toBeNull()
  })
})

it('retains a cart request and blocks new additions until original result is confirmed', async () => {
  const user = userEvent.setup()
  const api = { ...createPurchasingApi(createCommerceApi()), cart: vi.fn().mockResolvedValue(cartFixture),
    changeCart: vi.fn().mockRejectedValueOnce(new CommerceError()).mockResolvedValueOnce(cartFixture) }
  function Harness() { const model = usePurchasing(api); return <><button onClick={() => void model.add(cartFixture.items[0].product_id)}>加购</button><button onClick={() => void model.retry()}>原请求</button></> }
  render(<Harness />)
  await user.click(screen.getByText('加购'))
  await waitFor(() => expect(api.changeCart).toHaveBeenCalledTimes(1))
  await user.click(screen.getByText('加购'))
  expect(api.changeCart).toHaveBeenCalledTimes(1)
  await user.click(screen.getByText('原请求'))
  await waitFor(() => expect(api.changeCart).toHaveBeenCalledTimes(2))
  expect(api.changeCart.mock.calls[0]).toEqual(api.changeCart.mock.calls[1])
  expect(api.changeCart.mock.calls[0][0]).toMatchObject({ quantity: 3, expected_version: 1 })
})

it('requires quantity drafts to be applied before the user can confirm checkout', async () => {
  const user = userEvent.setup()
  const api = { ...createPurchasingApi(createCommerceApi()), cart: vi.fn().mockResolvedValue(cartFixture), orders: vi.fn().mockResolvedValue({ items: [], has_more: false, next_cursor: null }) }
  function Harness() { const model = usePurchasing(api); return <Purchasing model={model} active /> }
  render(<Harness />)
  const quantity = await screen.findByLabelText('数量 · 耳机')
  await user.clear(quantity)
  await user.type(quantity, '3')
  expect(screen.getByRole('button', { name: '去结算' })).toBeDisabled()
  expect(screen.queryByRole('dialog', { name: '确认订单' })).not.toBeInTheDocument()
})


function render(ui: ReactNode) { return renderUI(ui, { wrapper: SuccessFeedbackProvider }) }
