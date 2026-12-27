import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { CommerceError, createCommerceApi } from './api'
import { createPurchasingApi } from './purchasingApi'
import type { PurchaseOrder } from './purchasingApi'
import { Purchasing, usePurchasing } from './Purchasing'
import type { PurchaseWorkspace } from './Purchasing'
import { cartFixture, orderFixture, shippingFixture } from './purchasingFixtures'
import { SuccessFeedbackProvider } from './SuccessNotice'
import { createPaymentApi } from './paymentApi'
import type { PaymentApi } from './paymentApi'

beforeEach(() => { vi.useFakeTimers() })
afterEach(() => { vi.useRealTimers() })
const pending = orderFixture as PurchaseOrder
const paid: PurchaseOrder = { ...pending, status: 'paid' }
const page = { items: [] as PurchaseOrder[], has_more: false, next_cursor: null }
function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>(done => { resolve = done })
  return { promise, resolve }
}
function apiFor() {
  return { ...createPurchasingApi(createCommerceApi()), cart: vi.fn().mockResolvedValue(cartFixture),
    orders: vi.fn().mockResolvedValue(page), checkout: vi.fn().mockResolvedValue(pending),
    order: vi.fn().mockResolvedValue(pending) }
}
const flush = () => act(async () => { await vi.advanceTimersByTimeAsync(0) })
function mount(api = apiFor(), mode: 'manual' | 'synthetic_auto' | 'unavailable' = 'synthetic_auto', payments?: PaymentApi) {
  let model!: PurchaseWorkspace
  function Harness({ active = true, request = 0 }: { active?: boolean; request?: number }) {
    model = usePurchasing(api, undefined, mode)
    return <SuccessFeedbackProvider><button>另一个操作</button><Purchasing model={model} active={active} cartEntryRequest={request} payments={payments} /></SuccessFeedbackProvider>
  }
  const view = render(<Harness />)
  return { ...view, api, model: () => model, reroute: (active: boolean, request = 0) => view.rerender(<Harness active={active} request={request} />) }
}
async function confirm() {
  await act(async () => { await vi.advanceTimersByTimeAsync(32) })
  fireEvent.click(screen.getByRole('button', { name: '去结算' }))
  for (const [label, value] of [['收货人', shippingFixture.recipient], ['联系电话', shippingFixture.phone], ['省 / 州', shippingFixture.region], ['城市', shippingFixture.city], ['详细地址', shippingFixture.address_line]]) {
    fireEvent.change(screen.getByLabelText(label), { target: { value } })
  }
  fireEvent.click(screen.getByRole('checkbox', { name: /我已核对/ }))
  fireEvent.click(screen.getByRole('button', { name: '确认提交订单' }))
  await flush()
}

it('keeps one native confirmation dialog through submitting, simulated payment and fresh matching payment success', async () => {
  const api = apiFor(), admission = deferred<PurchaseOrder>()
  api.checkout.mockReturnValue(admission.promise)
  const view = mount(api)
  await confirm()
  const dialog = screen.getByRole('dialog', { name: '确认订单' })
  expect(within(dialog).getByRole('heading', { name: '正在提交订单' })).toBeVisible()
  fireEvent.submit(dialog.querySelector('form') ?? dialog)
  expect(api.checkout).toHaveBeenCalledTimes(1)
  await act(async () => { admission.resolve(pending) })
  await flush()
  expect(screen.getAllByRole('dialog')).toHaveLength(1)
  expect(within(dialog).getByRole('heading', { name: '正在模拟付款' })).toBeVisible()
  expect(within(dialog).queryByLabelText('收货人')).not.toBeInTheDocument()
  expect(screen.queryByText(/微信|付款码|二维码/)).not.toBeInTheDocument()
  expect(screen.queryByRole('heading', { name: '支付成功' })).not.toBeInTheDocument()
  api.order.mockResolvedValue(paid)
  await act(async () => { await vi.advanceTimersByTimeAsync(1000) })
  expect(within(dialog).getByRole('heading', { name: '支付成功' })).toBeVisible()
  expect(within(dialog).getByRole('img', { name: '支付成功' })).toBeVisible()
  expect(within(dialog).getByText(`订单号 ${paid.order_no}`)).toBeVisible()
  expect(api.checkout.mock.calls[0][0]).toMatchObject({ cart_version: cartFixture.version, quote_digest: cartFixture.quote_digest, shipping: shippingFixture })
  await act(async () => { await vi.advanceTimersByTimeAsync(1500) })
  await act(async () => { await vi.advanceTimersByTimeAsync(32) })
  expect(screen.queryByRole('dialog', { name: '确认订单' })).not.toBeInTheDocument()
  expect(document.activeElement).toHaveClass('purchase-order')
  expect(document.activeElement?.textContent).toContain(paid.order_no)
  expect(view.model().orderStatuses[paid.order_id]).toBe('paid')
  expect(api.checkout).toHaveBeenCalledTimes(1)
  expect(document.body.style.overflow).not.toBe('hidden')
})

it('retains the exact frozen checkout UUID, address and quote after an unknown submission and verifies the replay afresh', async () => {
  const api = apiFor()
  api.checkout.mockRejectedValueOnce(new CommerceError(503)).mockResolvedValueOnce(paid)
  mount(api)
  await confirm()
  const dialog = screen.getByRole('dialog', { name: '确认订单' })
  expect(within(dialog).getByRole('heading', { name: '提交结果待确认' })).toBeVisible()
  expect(within(dialog).getByRole('button', { name: '返回订单' })).toBeDisabled()
  const original = api.checkout.mock.calls[0][0]
  fireEvent.click(within(dialog).getByRole('button', { name: '重试原结算请求' }))
  await flush()
  expect(api.checkout).toHaveBeenCalledTimes(2)
  expect(api.checkout.mock.calls[1][0]).toBe(original)
  expect(within(dialog).getByRole('heading', { name: '正在模拟付款' })).toBeVisible()
  expect(within(dialog).queryByRole('heading', { name: '支付成功' })).not.toBeInTheDocument()
  api.order.mockResolvedValue(paid)
  await act(async () => { await vi.advanceTimersByTimeAsync(1000) })
  expect(within(dialog).getByRole('heading', { name: '支付成功' })).toBeVisible()
})

it('does not use a paid checkout acknowledgement, another paid order or a failing fresh read as payment success', async () => {
  const api = apiFor()
  api.checkout.mockResolvedValue(paid)
  api.orders.mockResolvedValue({ ...page, items: [{ ...paid, order_id: '10000000-0000-4000-8000-000000000099', order_no: 'UNRELATED-PAID' }] })
  api.order.mockRejectedValue(new CommerceError(503))
  mount(api)
  await confirm()
  const dialog = screen.getByRole('dialog', { name: '确认订单' })
  expect(within(dialog).getByRole('heading', { name: '支付状态待核实' })).toBeVisible()
  expect(within(dialog).queryByRole('img', { name: '支付成功' })).not.toBeInTheDocument()
  expect(within(dialog).queryByText('UNRELATED-PAID')).not.toBeInTheDocument()
  await act(async () => { await vi.advanceTimersByTimeAsync(5000) })
  expect(dialog).toBeVisible()
  api.order.mockResolvedValue(paid)
  fireEvent.click(within(dialog).getByRole('button', { name: '重新读取支付状态' }))
  await flush()
  expect(within(dialog).getByRole('heading', { name: '支付成功' })).toBeVisible()
  expect(api.checkout).toHaveBeenCalledTimes(1)
})

it('rejects a paid fresh response for a different order', async () => {
  const api = apiFor()
  api.order.mockResolvedValue({ ...paid, order_id: '10000000-0000-4000-8000-000000000099' })
  mount(api)
  await confirm()
  expect(screen.getByRole('heading', { name: '支付状态待核实' })).toBeVisible()
  expect(screen.queryByRole('heading', { name: '支付成功' })).not.toBeInTheDocument()
})

it.each([
  ['cancelled', '订单已取消'], ['refund_pending', '订单退款处理中'], ['refunded', '订单已退款'],
] as const)('keeps the fresh %s state truthful', async (status, title) => {
  const api = apiFor()
  api.order.mockResolvedValue({ ...pending, status, cancelled_reason: status === 'cancelled' ? 'user' : null })
  mount(api)
  await confirm()
  expect(screen.getByRole('heading', { name: title })).toBeVisible()
  expect(screen.queryByRole('heading', { name: '支付成功' })).not.toBeInTheDocument()
})

it('aborts a closed progress read and ignores its late paid response', async () => {
  const api = apiFor(), reading = deferred<PurchaseOrder>()
  api.order.mockReturnValue(reading.promise)
  mount(api)
  await confirm()
  const signal = api.order.mock.calls[0][1] as AbortSignal
  fireEvent.click(screen.getByRole('button', { name: '返回订单' }))
  expect(signal.aborted).toBe(true)
  screen.getByRole('button', { name: '另一个操作' }).focus()
  await act(async () => { reading.resolve(paid); await vi.advanceTimersByTimeAsync(5000) })
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: '另一个操作' })).toHaveFocus()
})

it('cancels automatic completion and positioning when navigation supersedes the successful dialog', async () => {
  const api = apiFor()
  api.order.mockResolvedValue(paid)
  const view = mount(api)
  await confirm()
  expect(screen.getByRole('heading', { name: '支付成功' })).toBeVisible()
  view.reroute(false)
  screen.getByRole('button', { name: '另一个操作' }).focus()
  await act(async () => { await vi.advanceTimersByTimeAsync(5000) })
  expect(screen.getByRole('button', { name: '另一个操作' })).toHaveFocus()
  view.reroute(true, 1)
  await flush()
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
})

it('does not complete after its authenticated workspace unmounts', async () => {
  const api = apiFor(), reading = deferred<PurchaseOrder>()
  api.order.mockReturnValue(reading.promise)
  const view = mount(api)
  await confirm()
  const signal = api.order.mock.calls[0][1] as AbortSignal
  view.unmount()
  await act(async () => { reading.resolve(paid); await vi.advanceTimersByTimeAsync(5000) })
  expect(signal.aborted).toBe(true)
  expect(document.body.style.overflow).not.toBe('hidden')
})

it('shows payment review truthfully while the current order is still pending payment', async () => {
  const payments = { ...createPaymentApi(createCommerceApi()), get: vi.fn().mockResolvedValue({ payment_id: '20000000-0000-4000-8000-000000000001', order_id: pending.order_id,
    provider: 'wechatpay', state: 'review', amount_minor: pending.total_amount_minor, currency: pending.currency, code_url: null, cancel_requested: false,
    expires_at: pending.expires_at, updated_at: pending.created_at, failure_code: 'PAYMENT_REVIEW_REQUIRED' }), start: vi.fn() }
  mount(apiFor(), 'synthetic_auto', payments)
  await confirm()
  expect(screen.getByRole('heading', { name: '支付结果需要核实' })).toBeVisible()
  expect(screen.queryByRole('heading', { name: '支付成功' })).not.toBeInTheDocument()
  expect(payments.get).toHaveBeenCalledTimes(1)
  expect(payments.start).not.toHaveBeenCalled()
})

it('recovers a legacy replay with no payment job through its original order and an explicit simulation action', async () => {
  const api = apiFor(), record = { payment_id: '20000000-0000-4000-8000-000000000001', order_id: pending.order_id,
    provider: 'wechatpay', state: 'processing', amount_minor: pending.total_amount_minor, currency: pending.currency, code_url: null, cancel_requested: false,
    expires_at: pending.expires_at, updated_at: pending.created_at, failure_code: null }
  const payments = { ...createPaymentApi(createCommerceApi()), config: vi.fn().mockResolvedValue({ enabled: true, provider: 'wechatpay', mode: 'native' }),
    get: vi.fn().mockRejectedValue(new CommerceError(404, 'PAYMENT_NOT_FOUND')), start: vi.fn().mockResolvedValue(record) }
  mount(api, 'synthetic_auto', payments)
  await confirm()
  const dialog = screen.getByRole('dialog', { name: '确认订单' })
  expect(within(dialog).getByRole('heading', { name: '模拟付款尚未开始' })).toBeVisible()
  expect(within(dialog).getByRole('button', { name: '重新读取支付状态' })).toBeVisible()
  expect(payments.start).not.toHaveBeenCalled()
  fireEvent.click(within(dialog).getByRole('button', { name: '查看本次订单' }))
  await flush()
  const order = screen.getByRole('region', { name: '本次订单' })
  fireEvent.click(within(order).getByRole('button', { name: '模拟付款' }))
  await flush()
  expect(payments.start).not.toHaveBeenCalled()
  fireEvent.click(within(order).getByRole('button', { name: '开始模拟付款' }))
  await flush()
  expect(payments.start).toHaveBeenCalledTimes(1)
  expect(payments.start.mock.calls[0][0]).toBe(pending.order_id)
  expect(api.checkout).toHaveBeenCalledTimes(1)
  expect(screen.queryByRole('heading', { name: '支付成功' })).not.toBeInTheDocument()
  expect(screen.queryByText(/微信|付款码|二维码/)).not.toBeInTheDocument()
})

it('does not reposition after a newer modal opens and closes during the completion list refresh', async () => {
  const api = apiFor(), refresh = deferred<typeof page>()
  api.orders.mockResolvedValueOnce(page).mockReturnValueOnce(refresh.promise)
  api.order.mockResolvedValue(paid)
  mount(api)
  await confirm()
  await act(async () => { await vi.advanceTimersByTimeAsync(1500) })
  expect(api.orders).toHaveBeenCalledTimes(2)
  const newer = document.createElement('dialog')
  document.body.append(newer); newer.showModal()
  await flush()
  newer.close(); newer.remove()
  screen.getByRole('button', { name: '另一个操作' }).focus()
  await act(async () => { refresh.resolve({ ...page, items: [paid] }) })
  await act(async () => { await vi.advanceTimersByTimeAsync(32) })
  expect(screen.getByRole('button', { name: '另一个操作' })).toHaveFocus()
})

it('keeps late submission acknowledgement in history without reopening checkout after navigation', async () => {
  const api = apiFor(), admission = deferred<PurchaseOrder>()
  api.checkout.mockReturnValue(admission.promise)
  const view = mount(api)
  await confirm()
  view.reroute(false)
  await act(async () => { admission.resolve(paid) })
  view.reroute(true, 1)
  await flush()
  expect(screen.queryByRole('dialog', { name: '确认订单' })).not.toBeInTheDocument()
  expect(screen.queryByRole('heading', { name: '支付成功' })).not.toBeInTheDocument()
  expect(api.order).not.toHaveBeenCalled()
  expect(api.checkout).toHaveBeenCalledTimes(1)
})

it('keeps manual production checkout on its existing payment path', async () => {
  const api = apiFor()
  mount(api, 'manual')
  await confirm()
  expect(screen.queryByRole('dialog', { name: '确认订单' })).not.toBeInTheDocument()
  expect(screen.getAllByText(/请打开订单的微信支付面板/).length).toBeGreaterThan(0)
  expect(screen.queryByRole('heading', { name: '支付成功' })).not.toBeInTheDocument()
  expect(api.order).not.toHaveBeenCalled()
})

it('does not offer checkout before the Demo payment mode is verified', async () => {
  const view = mount(apiFor(), 'unavailable')
  await flush()
  expect(screen.getByRole('button', { name: '去结算' })).toBeDisabled()
  expect(screen.getByText(/暂时无法确认演示支付配置/)).toBeVisible()
  expect(view.api.checkout).not.toHaveBeenCalled()
})
