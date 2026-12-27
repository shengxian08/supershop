import { StrictMode } from 'react'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import { Aftersales } from './Aftersales'
import { AftersaleRequestDialog } from './AftersaleRequestDialog'
import { CommerceError, createCommerceApi } from './api'
import { createAftersalesApi } from './aftersalesApi'
import type { AfterSaleDetail, AfterSaleRecovery } from './aftersalesApi'
import { aftersaleDetail as fixture, aftersaleReceipt, aftersaleSummary } from './aftersalesFixtures'
import { orderFixture } from './purchasingFixtures'
import type { PurchaseOrder } from './purchasingApi'

function setup(detail: AfterSaleDetail = structuredClone(fixture), merchant = true, recovery = new Map<string, AfterSaleRecovery>(), order?: PurchaseOrder) {
  const api = { ...createAftersalesApi({ request: vi.fn() }), list: vi.fn().mockResolvedValue({ items: [aftersaleSummary(detail)], has_more: false, next_cursor: null }), detail: vi.fn().mockResolvedValue(detail), submit: vi.fn(), recover: vi.fn() }
  const props = { api, merchant, recovery, onForbidden: vi.fn() }
  const mounted = render(<StrictMode>{order ? <AftersaleRequestDialog {...props} order={order} onClose={vi.fn()} onViewDetails={vi.fn()} /> : <Aftersales {...props} />}</StrictMode>)
  return { ...mounted, api, props, user: userEvent.setup() }
}
it('attributes system approval of a marked cancellation to cancellation acceptance', async () => {
  const marked: AfterSaleDetail = { ...structuredClone(fixture), case: { ...fixture.case, cancelled_before_dispatch: true }, events: [{ event_id: fixture.case.case_id, action: 'approve', actor_role: 'system', note: null, occurred_at: fixture.case.created_at }] }
  const { user } = setup(marked, false)
  await user.click(await screen.findByRole('button', { name: '查看售后详情' }))
  expect(await screen.findByRole('heading', { name: '未发货取消已受理' })).toBeVisible()
  expect(screen.queryByRole('heading', { name: '批准售后' })).not.toBeInTheDocument()
})
it('opens private aftersale detail in a dismissible overlay without submitting an action', async () => {
  const { api, user } = setup(undefined, false)
  await user.click(await screen.findByRole('button', { name: '查看售后详情' }))
  const dialog = await screen.findByRole('dialog', { name: '售后详情' })
  expect(await within(dialog).findByText(fixture.case.reason)).toBeVisible()
  await user.click(within(dialog).getByRole('button', { name: '关闭售后详情' }))
  expect(screen.queryByRole('dialog', { name: '售后详情' })).not.toBeInTheDocument()
  expect(api.submit).not.toHaveBeenCalled()
})
it('embeds only the detail dialog, without reading or rendering the aftersale page', async () => {
  const api = { ...createAftersalesApi({ request: vi.fn() }), list: vi.fn().mockResolvedValue({ items: [], has_more: false, next_cursor: null }), detail: vi.fn().mockResolvedValue(fixture) }
  const onClose = vi.fn(), onCaseChanged = vi.fn(), user = userEvent.setup()
  const mounted = render(<StrictMode><Aftersales api={api} merchant={false} recovery={new Map()} presentation="dialog" initialCaseId={fixture.case.case_id} onClose={onClose} onCaseChanged={onCaseChanged} onForbidden={vi.fn()} /></StrictMode>)
  const dialog = await screen.findByRole('dialog', { name: '售后详情' })
  expect(await within(dialog).findByText(fixture.case.reason)).toBeVisible()
  expect(screen.queryByRole('heading', { name: '售后与退款' })).not.toBeInTheDocument()
  expect(screen.queryByRole('region', { name: '售后列表' })).not.toBeInTheDocument()
  expect(api.list).not.toHaveBeenCalled()
  expect(onCaseChanged).toHaveBeenCalledWith(fixture)
  await user.click(within(dialog).getByRole('button', { name: '关闭售后详情' }))
  expect(onClose).toHaveBeenCalledOnce()
  mounted.unmount()
})
it('aborts an embedded private read when closed and ignores a late response', async () => {
  let complete!: (value: AfterSaleDetail) => void
  const api = { ...createAftersalesApi({ request: vi.fn() }), list: vi.fn().mockResolvedValue({ items: [], has_more: false, next_cursor: null }), detail: vi.fn().mockImplementation(() => new Promise<AfterSaleDetail>(resolve => { complete = resolve })) }
  const onCaseChanged = vi.fn()
  const mounted = render(<Aftersales api={api} merchant={false} recovery={new Map()} presentation="dialog" initialCaseId={fixture.case.case_id} onClose={vi.fn()} onCaseChanged={onCaseChanged} onForbidden={vi.fn()} />)
  const signal = api.detail.mock.calls[0][2] as AbortSignal
  mounted.unmount()
  expect(signal.aborted).toBe(true)
  await act(async () => complete(fixture))
  expect(onCaseChanged).not.toHaveBeenCalled()
  expect(api.list).not.toHaveBeenCalled()
})
it('shows purchased product names and photos in the list without reading private details', async () => {
  const { api, user } = setup(undefined, false)
  const asset = '66000000-0000-4000-8000-000000000001', product = fixture.case.items[0]
  api.list.mockResolvedValue({ items: [{ ...aftersaleSummary(), order_no: 'EC-05CBC6A3A9AC40DBB1FE1FF930D58CFF', products: [{ product_id: product.product_id, name: product.name, sku: product.sku, quantity: product.quantity, images: [{ asset_id: asset, alt: '售后耳机照片' }] }] }], has_more: false, next_cursor: null })
  await user.click(await screen.findByRole('button', { name: '刷新售后列表' }))
  const list = screen.getByRole('region', { name: '售后列表' })
  expect(await within(list).findByRole('img', { name: '售后耳机照片' })).toHaveAttribute('src', `/storefront/products/${product.product_id}/images/${asset}`)
  expect(within(list).getByRole('heading', { name: product.name })).toBeVisible()
  expect(within(list).queryByRole('heading', { name: /^EC-/ })).not.toBeInTheDocument()
  expect(api.detail).not.toHaveBeenCalled()
  await user.click(within(list).getByRole('button', { name: '查看售后详情' }))
  expect(api.detail).toHaveBeenCalledWith(fixture.case.case_id, false, expect.any(AbortSignal))
})
it('returns to the latest first page on refresh and resets the list scroll after paging', async () => {
  const { api, user } = setup()
  await screen.findByRole('button', { name: '查看售后详情' })
  const firstId = '61000000-0000-4000-8000-000000000002'
  api.list.mockImplementation(async (_merchant: boolean, cursor?: string | null) => cursor
    ? { items: [aftersaleSummary()], has_more: false, next_cursor: null }
    : { items: [{ ...aftersaleSummary(), case_id: firstId }], has_more: true, next_cursor: firstId })
  await user.click(screen.getByRole('button', { name: '刷新售后列表' }))
  const body = screen.getByRole('region', { name: '售后列表' }).querySelector('.commerce-panel-body')!
  body.scrollTop = 240
  await user.click(screen.getByRole('button', { name: '下一页售后' }))
  await screen.findByText('第 2 页')
  await waitFor(() => expect(screen.getByRole('button', { name: '下一页售后' })).toBeDisabled())
  expect(body.scrollTop).toBe(0)
  body.scrollTop = 240
  await user.click(screen.getByRole('button', { name: '刷新售后列表' }))
  await screen.findByText('第 1 页')
  await waitFor(() => expect(api.list).toHaveBeenLastCalledWith(true, null, expect.any(AbortSignal)))
  expect(body.scrollTop).toBe(0)
  expect(api.detail).not.toHaveBeenCalled()
})
it('reads private detail only on selection and requires amount/stock confirmation before approval', async () => {
  const { api, user } = setup()
  await screen.findByRole('button', { name: /查看售后详情/ }); expect(api.detail).not.toHaveBeenCalled(); expect(screen.queryByText(fixture.case.reason)).not.toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: /查看售后详情/ })); await user.type(await screen.findByLabelText('处理说明'), '人工核对同意整单退款')
  const submit = screen.getByRole('button', { name: '确认批准售后' }); expect(submit).toBeDisabled(); expect(screen.getByText(/批准后恢复原订单库存/)).toBeInTheDocument()
  await user.click(screen.getByRole('checkbox')); expect(submit).toBeEnabled(); await user.click(submit)
  expect(api.submit).toHaveBeenCalledTimes(1)
  expect(api.submit.mock.calls[0][0]).toMatchObject({ merchant: true, action: 'approve', caseId: fixture.case.case_id, body: { expected_version: 1, note: '人工核对同意整单退款' } })
})
it('creates from the actual order id only after confirmation, never accepts a typed order identity', async () => {
  const { api, user } = setup(undefined, false, undefined, { ...orderFixture, status: 'paid' } as PurchaseOrder)
  const dialog = screen.getByRole('dialog', { name: '申请整单售后' })
  expect(within(dialog).getByText(orderFixture.items[0].name)).toBeVisible()
  expect(within(dialog).getByText('数量 × 2')).toBeVisible()
  expect(within(dialog).getByText('整单退款金额')).toBeVisible()
  await user.type(screen.getByLabelText('申请原因'), '整单售后合成原因')
  const submit = screen.getByRole('button', { name: '确认提交售后申请' }); expect(submit).toBeDisabled()
  await user.click(screen.getByRole('checkbox')); await user.click(submit)
  expect(api.submit.mock.calls[0][0]).toMatchObject({ orderId: orderFixture.order_id, endpoint: `/commerce/orders/${orderFixture.order_id}/aftersales`, action: 'create', body: { reason: '整单售后合成原因' } })
})
it.each([true, false])('requires explicit restock %s on return acceptance', async restock => {
  const detail: AfterSaleDetail = { ...fixture, case: { ...fixture.case, status: 'return_in_transit', order_status: 'shipped', return_required: true, return_instructions: '合成退货地址', carrier: '合成快递', tracking_no: 'SYNTHETIC-001' } }
  const { api, user } = setup(detail)
  await user.click(await screen.findByRole('button', { name: /查看售后详情/ })); await user.type(await screen.findByLabelText('处理说明'), '已人工验收商品'); await user.click(screen.getByRole('checkbox'))
  const submit = screen.getByRole('button', { name: '确认验收退货并退款' }); expect(submit).toBeDisabled()
  await user.selectOptions(screen.getByLabelText('验收后的库存处理'), restock ? 'yes' : 'no'); expect(submit).toBeDisabled(); await user.click(screen.getByRole('checkbox')); await user.click(submit)
  expect(api.submit.mock.calls[0][0].body).toMatchObject({ action: 'accept_return', restock, expected_version: 1 })
})
it('requires return instructions for shipped approval and allows customer carrier/tracking submission', async () => {
  const detail: AfterSaleDetail = { ...fixture, case: { ...fixture.case, order_status: 'shipped' } }
  const merchant = setup(detail)
  await merchant.user.click(await screen.findByRole('button', { name: /查看售后详情/ })); await merchant.user.type(await screen.findByLabelText('处理说明'), '同意退货'); await merchant.user.click(screen.getByRole('checkbox'))
  expect(screen.getByRole('button', { name: '确认批准售后' })).toBeDisabled(); await merchant.user.type(screen.getByLabelText('退货说明'), '请寄至合成收件地址'); await merchant.user.click(screen.getByRole('checkbox')); await merchant.user.click(screen.getByRole('button', { name: '确认批准售后' }))
  expect(merchant.api.submit.mock.calls[0][0].body.return_instructions).toBe('请寄至合成收件地址'); merchant.unmount()
  const customer = setup({ ...detail, case: { ...detail.case, status: 'return_required', return_required: true, return_instructions: '请寄至合成收件地址' } }, false)
  await customer.user.click(await screen.findByRole('button', { name: /查看售后详情/ })); await customer.user.type(await screen.findByLabelText('退货承运商'), '合成快递'); await customer.user.type(screen.getByLabelText('退货运单号'), 'SYNTHETIC-001'); await customer.user.click(screen.getByRole('checkbox')); await customer.user.click(screen.getByRole('button', { name: '确认提交退货运单' }))
  expect(customer.api.submit.mock.calls[0][0].body).toMatchObject({ action: 'ship_return', carrier: '合成快递', tracking_no: 'SYNTHETIC-001' })
})
it('review resumes the same refund and cannot force success', async () => {
  const detail: AfterSaleDetail = { ...fixture, case: { ...fixture.case, status: 'review', order_status: 'refund_pending', refund_id: aftersaleReceipt.client_request_id, refund_state: 'review', failure_code: 'REFUND_REVIEW_REQUIRED' } }
  const { api, user } = setup(detail)
  await user.click(await screen.findByRole('button', { name: /查看售后详情/ })); await user.type(await screen.findByLabelText('处理说明'), '核实配置后恢复原退款'); await user.click(screen.getByRole('checkbox')); await user.click(screen.getByRole('button', { name: '确认恢复原退款处理' }))
  expect(api.submit.mock.calls[0][0].body).toMatchObject({ action: 'resume_refund', note: '核实配置后恢复原退款' }); expect(screen.getByText(/不人工标记成功/)).toBeInTheDocument()
})
it.each([404, 503, 403])('recovery GET %s only replays the same POST on authenticated absence', async status => {
  const recovery = new Map<string, AfterSaleRecovery>(), { api, user, props } = setup(undefined, true, recovery)
  api.submit.mockRejectedValue(new CommerceError(0, 'invalid'))
  await user.click(await screen.findByRole('button', { name: /查看售后详情/ })); await user.type(await screen.findByLabelText('处理说明'), '人工审核'); await user.click(screen.getByRole('checkbox')); await user.click(screen.getByRole('button', { name: '确认批准售后' }))
  const original = api.submit.mock.calls[0][0]; await screen.findByRole('button', { name: '查询并恢复原售后请求' })
  api.recover.mockRejectedValue(new CommerceError(status, status === 404 ? 'PURCHASE_NOT_FOUND' : 'unknown')); await user.click(screen.getByRole('button', { name: '查询并恢复原售后请求' }))
  await waitFor(() => expect(api.recover).toHaveBeenCalledTimes(1)); expect(recovery.size).toBe(1)
  expect(api.submit).toHaveBeenCalledTimes(status === 404 ? 2 : 1)
  if (status === 404) expect(api.submit.mock.calls[1][0]).toBe(original)
  if (status === 403) expect(props.onForbidden).not.toHaveBeenCalled()
})
it.each([409, 422, 408])('POST %s releases only definitive rejection', async status => {
  const recovery = new Map<string, AfterSaleRecovery>(), { api, user } = setup(undefined, true, recovery)
  api.submit.mockRejectedValue(new CommerceError(status, status === 409 ? 'ORDER_STATE_CONFLICT' : status === 422 ? 'INVALID_PURCHASE' : 'unknown'))
  await user.click(await screen.findByRole('button', { name: /查看售后详情/ })); await user.type(await screen.findByLabelText('处理说明'), '人工审核'); await user.click(screen.getByRole('checkbox')); await user.click(screen.getByRole('button', { name: '确认批准售后' }))
  await waitFor(() => expect(recovery.size).toBe(status === 408 ? 1 : 0))
  if (status !== 408) expect(await screen.findByText(/请求未被受理/)).toBeInTheDocument()
})
it('aborts hidden/unmounted reads and ignores late results while preserving unknown writes', async () => {
  const { api, user, unmount } = setup()
  let finish: (d: AfterSaleDetail) => void = () => {}
  api.detail.mockImplementation(() => new Promise(resolve => { finish = resolve }))
  await user.click(await screen.findByRole('button', { name: /查看售后详情/ }))
  const signal = api.detail.mock.calls[0][2] as AbortSignal
  Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'hidden' }); fireEvent(document, new Event('visibilitychange'))
  await waitFor(() => expect(signal.aborted).toBe(true)); await act(async () => finish(fixture)); expect(screen.queryByText(fixture.case.reason)).not.toBeInTheDocument()
  unmount(); Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' })
})
it.each([['read', 404], ['submit', 409], ['submit', 422]] as const)('retains original recovery for real malformed HTTP %s %s', async (stage, status) => {
  const factory = createAftersalesApi({ request: vi.fn() }), original = factory.creation(fixture.case.order_id, { client_request_id: aftersaleReceipt.client_request_id, reason: fixture.case.reason }), recovery = new Map([[original.body.client_request_id, original]])
  const fetcher = vi.fn<typeof fetch>(async input => String(input).includes('/requests/') ? stage === 'read' ? new Response('<html>proxy error</html>', { status, headers: { 'Content-Type': 'text/html' } }) : new Response(JSON.stringify({ error: { code: 'PURCHASE_NOT_FOUND' } }), { status: 404, headers: { 'Content-Type': 'application/json' } }) : new Response('<html>proxy error</html>', { status, headers: { 'Content-Type': 'text/html' } }))
  const realApi = createAftersalesApi(createCommerceApi({ fetcher, csrf: 'c'.repeat(43) })), api = { ...realApi, list: vi.fn().mockResolvedValue({ items: [], has_more: false, next_cursor: null }) }
  render(<Aftersales api={api} merchant={false} recovery={recovery} onForbidden={vi.fn()} />)
  await userEvent.click(screen.getByRole('button', { name: '查询并恢复原售后请求' })); await screen.findByRole('alert')
  expect(fetcher).toHaveBeenCalledTimes(stage === 'read' ? 1 : 2); expect(recovery.get(original.body.client_request_id)).toBe(original)
})
it('customer actions remain usable with same-identity merchant recovery pending', async () => {
  const factory = createAftersalesApi({ request: vi.fn() }), original = factory.action(fixture.case.case_id, true, { client_request_id: aftersaleReceipt.client_request_id, expected_version: 1, action: 'approve', note: '商家原请求' }), recovery = new Map([[original.body.client_request_id, original]])
  const { user, api } = setup(undefined, false, recovery, { ...orderFixture, status: 'paid' } as PurchaseOrder)
  await user.type(screen.getByLabelText('申请原因'), '顾客另一个订单申请'); await user.click(screen.getByRole('checkbox')); await user.click(screen.getByRole('button', { name: '确认提交售后申请' }))
  expect(api.submit).toHaveBeenCalledTimes(1); expect(recovery.get(original.body.client_request_id)).toBe(original)
})
