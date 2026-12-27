import { StrictMode } from 'react'
import { act, fireEvent, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import { AftersaleRequestDialog } from './AftersaleRequestDialog'
import { createAftersalesApi } from './aftersalesApi'
import type { AfterSaleReceipt, AfterSaleRecovery } from './aftersalesApi'
import { aftersaleReceipt } from './aftersalesFixtures'
import { orderFixture } from './purchasingFixtures'
import { CommerceError } from './api'

const order = { ...orderFixture, status: 'paid' as const, items: orderFixture.items.map(({ product_id, sku, name, quantity, unit_price_minor, line_total_minor, currency }) => ({ product_id, sku, name, quantity, unit_price_minor, line_total_minor, currency, images: [] })) }
function setup(recovery = new Map<string, AfterSaleRecovery>()) {
  const api = { ...createAftersalesApi({ request: vi.fn() }), submit: vi.fn(), recover: vi.fn() }
  const props = { api, recovery, order, onClose: vi.fn(), onViewDetails: vi.fn(), onForbidden: vi.fn() }
  const mounted = render(<StrictMode><AftersaleRequestDialog {...props} /></StrictMode>)
  const dialog = screen.getByRole('dialog', { name: '申请整单售后' }), user = userEvent.setup()
  return { ...mounted, ...props, dialog, user }
}
const receipt = (pending: AfterSaleRecovery) => ({ ...aftersaleReceipt, client_request_id: pending.body.client_request_id,
  result: { ...aftersaleReceipt.result, case: { ...aftersaleReceipt.result.case, order_id: order.order_id, order_no: order.order_no, items: order.items, reason: 'reason' in pending.body ? pending.body.reason : '' } } })
async function fill(user: ReturnType<typeof userEvent.setup>) {
  await user.type(screen.getByLabelText('申请原因'), '商品与预期不符')
  await user.click(screen.getByRole('checkbox'))
  await user.click(screen.getByRole('button', { name: '确认提交售后申请' }))
}
it('requires a valid reason and confirmation, blocks double submits and closing, and keeps success visible', async () => {
  const { api, recovery, user, dialog, onClose, onViewDetails } = setup()
  let resolve!: (value: AfterSaleReceipt) => void
  api.submit.mockImplementation(() => new Promise<AfterSaleReceipt>(done => { resolve = done }))
  const submit = within(dialog).getByRole('button', { name: '确认提交售后申请' })
  expect(submit).toBeDisabled()
  fireEvent.change(screen.getByLabelText('申请原因'), { target: { value: '原因\n不可换行' } })
  await user.click(screen.getByRole('checkbox')); expect(submit).toBeDisabled()
  fireEvent.change(screen.getByLabelText('申请原因'), { target: { value: '' } })
  expect(screen.getByRole('checkbox')).not.toBeChecked()
  await fill(user)
  fireEvent.submit(dialog.querySelector('form')!)
  expect(api.submit).toHaveBeenCalledTimes(1)
  expect(screen.getByRole('button', { name: '关闭申请整单售后' })).toBeDisabled()
  expect(screen.getByRole('button', { name: '取消填写' })).toBeDisabled()
  expect(screen.getByRole('status')).toHaveTextContent('正在确认售后申请')
  const pending = api.submit.mock.calls[0][0] as AfterSaleRecovery
  expect(pending).toMatchObject({ orderId: order.order_id, action: 'create', body: { reason: '商品与预期不符' } })
  await act(async () => resolve(receipt(pending)))
  expect(screen.getByRole('status')).toHaveTextContent('售后申请提交成功')
  expect(screen.getByRole('status')).toHaveTextContent('等待商家人工审核')
  expect(screen.getByRole('status')).toHaveTextContent('不代表退款已完成')
  expect(recovery.size).toBe(0)
  expect(screen.queryByLabelText('申请原因')).not.toBeInTheDocument()
  expect(onClose).not.toHaveBeenCalled(); expect(onViewDetails).not.toHaveBeenCalled()
  await user.click(screen.getByRole('button', { name: '完成' })); expect(onClose).toHaveBeenCalledOnce()
})
it('shows a definite rejection as failure and requires confirmation again before another submission', async () => {
  const { api, recovery, user } = setup()
  api.submit.mockRejectedValueOnce(new CommerceError(409, 'ORDER_STATE_CONFLICT'))
    .mockImplementationOnce(async pending => receipt(pending))
  await fill(user)
  expect(await screen.findByRole('alert')).toHaveTextContent('申请提交失败')
  expect(recovery.size).toBe(0)
  expect(screen.getByLabelText('申请原因')).toBeEnabled()
  expect(screen.getByRole('checkbox')).not.toBeChecked()
  expect(screen.getByRole('button', { name: '确认提交售后申请' })).toBeDisabled()
  await user.click(screen.getByRole('checkbox')); await user.click(screen.getByRole('button', { name: '确认提交售后申请' }))
  expect(await screen.findByRole('status')).toHaveTextContent('提交成功')
  expect(api.submit.mock.calls[0][0].body.client_request_id).not.toBe(api.submit.mock.calls[1][0].body.client_request_id)
})
it('restores an uncertain request after closing and reads its receipt without a new write', async () => {
  const first = setup()
  first.api.submit.mockRejectedValueOnce(new CommerceError(503))
  await fill(first.user)
  expect(await screen.findByRole('alert')).toHaveTextContent('暂时无法确认申请结果')
  const pending = first.api.submit.mock.calls[0][0] as AfterSaleRecovery
  expect(first.recovery.get(pending.body.client_request_id)).toBe(pending)
  first.unmount()
  const second = setup(first.recovery)
  expect(screen.getByLabelText('申请原因')).toHaveValue('商品与预期不符')
  expect(screen.getByLabelText('申请原因')).toBeDisabled()
  second.api.recover.mockResolvedValueOnce(receipt(pending))
  await second.user.click(screen.getByRole('button', { name: '查询并恢复原售后请求' }))
  expect(await screen.findByRole('status')).toHaveTextContent('提交成功')
  expect(second.api.recover.mock.calls[0][0]).toBe(pending)
  expect(second.api.submit).not.toHaveBeenCalled()
})
it.each([true, false])('only a trusted missing receipt allows resubmitting original content (trusted=%s)', async trusted => {
  const { api, recovery, user } = setup()
  api.submit.mockRejectedValueOnce(new CommerceError(503)).mockImplementationOnce(async pending => receipt(pending))
  await fill(user)
  await screen.findByRole('alert')
  const pending = api.submit.mock.calls[0][0]
  api.recover.mockRejectedValueOnce(new CommerceError(404, trusted ? 'PURCHASE_NOT_FOUND' : 'http_404'))
  await user.click(screen.getByRole('button', { name: '查询并恢复原售后请求' }))
  if (trusted) {
    expect(await screen.findByRole('status')).toHaveTextContent('提交成功')
    expect(api.submit.mock.calls[1][0]).toBe(pending)
    expect(recovery.size).toBe(0)
  } else {
    expect(await screen.findByRole('alert')).toHaveTextContent('暂时无法确认申请结果')
    expect(api.submit).toHaveBeenCalledTimes(1)
    expect(recovery.get(pending.body.client_request_id)).toBe(pending)
  }
})
it('aborts hidden transport while retaining recovery and ignores its late success', async () => {
  const { api, recovery, user } = setup()
  let resolve!: (value: AfterSaleReceipt) => void
  api.submit.mockImplementation(() => new Promise<AfterSaleReceipt>(done => { resolve = done }))
  await fill(user)
  const pending = api.submit.mock.calls[0][0], signal = api.submit.mock.calls[0][1] as AbortSignal
  const prior = Object.getOwnPropertyDescriptor(document, 'visibilityState')
  try {
    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'hidden' })
    fireEvent(document, new Event('visibilitychange'))
    expect(signal.aborted).toBe(true)
    await act(async () => resolve(receipt(pending)))
    expect(screen.queryByText(/售后申请提交成功/)).not.toBeInTheDocument()
    expect(recovery.get(pending.body.client_request_id)).toBe(pending)
    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' })
    fireEvent(document, new Event('visibilitychange'))
    api.recover.mockResolvedValueOnce(receipt(pending))
    await user.click(screen.getByRole('button', { name: '查询并恢复原售后请求' }))
    expect(await screen.findByRole('status')).toHaveTextContent('提交成功')
  } finally {
    if (prior) Object.defineProperty(document, 'visibilityState', prior)
    else Reflect.deleteProperty(document, 'visibilityState')
  }
})
it('blocks a different pending customer request without restoring it under the wrong order', async () => {
  const api = createAftersalesApi({ request: vi.fn() })
  const original = api.creation('62000000-0000-4000-8000-000000000001', { client_request_id: aftersaleReceipt.client_request_id, reason: '另一单的私有原因' })
  const current = setup(new Map([[original.body.client_request_id, original]]))
  expect(screen.getByLabelText('申请原因')).toBeDisabled()
  expect(screen.queryByText('另一单的私有原因')).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '查询并恢复原售后请求' })).not.toBeInTheDocument()
  await current.user.click(screen.getByRole('button', { name: '查看售后记录' }))
  expect(current.onViewDetails).toHaveBeenCalledWith()
  expect(current.api.submit).not.toHaveBeenCalled()
})
