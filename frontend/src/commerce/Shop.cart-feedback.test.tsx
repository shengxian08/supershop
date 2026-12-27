import type { ReactNode } from 'react'
import { SuccessFeedbackProvider } from './SuccessNotice'
import { act, render as renderUI, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import { createCommerceApi } from './api'
import { Shop } from './Shop'
import { usePurchasing } from './Purchasing'
import type { PurchaseWorkspace } from './Purchasing'
import type { CartChange, CartView, PurchasingApi } from './purchasingApi'

function render(ui: ReactNode) { return renderUI(ui, { wrapper: SuccessFeedbackProvider }) }

const product = { product_id: '10000000-0000-4000-8000-000000000001', sku: 'CUP-01', name: '随行保温杯',
  description: '不锈钢保温杯', price_minor: 9900, currency: 'CNY', category: 'daily' as const, images: [] }
const second = { ...product, product_id: '10000000-0000-4000-8000-000000000002', name: '陶瓷花瓶' }
const catalog = () => ({ ...createCommerceApi(), browse: vi.fn().mockResolvedValue({ items: [product, second], has_more: false, next_cursor: null }),
  published: vi.fn().mockImplementation(async (id: string) => id === product.product_id ? product : second) })
const workspace = (add: PurchaseWorkspace['add'], extra = {}) => ({ busy: false, pending: null, error: '', notice: '', add, retry: vi.fn(), ...extra }) as unknown as PurchaseWorkspace
function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>(done => { resolve = done })
  return { promise, resolve }
}
async function openProduct(user: ReturnType<typeof userEvent.setup>, name = product.name) {
  await user.click(await screen.findByRole('button', { name: `查看${name}详情` }))
  return screen.findByRole('dialog', { name })
}

it('closes product detail after a verified add and returns focus to the same unchanged product list', async () => {
  const user = userEvent.setup(), first = deferred<boolean>(), next = deferred<boolean>(), api = catalog()
  const add = vi.fn().mockReturnValueOnce(first.promise).mockReturnValueOnce(next.promise)
  render(<Shop api={api} ask={vi.fn()} purchasing={workspace(add)} />)
  const opener = await screen.findByRole('button', { name: `查看${product.name}详情` })
  const card = opener.closest('article')!
  let dialog = await openProduct(user)
  const button = within(dialog).getByRole('button', { name: '加入购物车' })
  await user.click(button)
  expect(button).toBeDisabled()
  expect(screen.queryByText('加入购物车成功')).not.toBeInTheDocument()
  await user.click(button)
  expect(add).toHaveBeenCalledTimes(1)
  await act(async () => first.resolve(true))
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  expect(screen.getByText('加入购物车成功', { exact: true })).toBeVisible()
  expect(opener).toHaveFocus()
  expect(card).toBeInTheDocument()
  expect(api.browse).toHaveBeenCalledTimes(1)
  dialog = await openProduct(user)
  expect(screen.queryByText('加入购物车成功')).not.toBeInTheDocument()
  await user.click(within(dialog).getByRole('button', { name: '加入购物车' }))
  await act(async () => next.resolve(true))
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  expect(screen.getByText('加入购物车成功', { exact: true })).toBeVisible()
  expect(add.mock.calls).toEqual([[product.product_id], [product.product_id]])
})

it.each(['false', 'rejected'] as const)('shows recovery instead of success after an add returns %s', async result => {
  const user = userEvent.setup(), add = result === 'false' ? vi.fn().mockResolvedValue(false) : vi.fn().mockRejectedValue(new Error('offline'))
  render(<Shop api={catalog()} ask={vi.fn()} purchasing={workspace(add)} />)
  const dialog = await openProduct(user)
  await user.click(within(dialog).getByRole('button', { name: '加入购物车' }))
  expect(within(dialog).queryByText('已加入购物车')).not.toBeInTheDocument()
  expect(within(dialog).getByRole('alert')).toHaveTextContent('未能确认加入购物车')
})

it('does not reuse a previous cart success notice when the next add cannot be confirmed', async () => {
  const user = userEvent.setup()
  render(<Shop api={catalog()} ask={vi.fn()} purchasing={workspace(vi.fn().mockResolvedValue(false), { notice: '购物车已更新。' })} />)
  const dialog = await openProduct(user)
  await user.click(within(dialog).getByRole('button', { name: '加入购物车' }))
  expect(within(dialog).queryByRole('status')).not.toBeInTheDocument()
  expect(within(dialog).getByRole('alert')).toHaveTextContent('未能确认加入购物车')
})

it.each(['close', 'switch', 'leave', 'logout'] as const)('ignores a late acknowledgement after %s', async action => {
  const user = userEvent.setup(), request = deferred<boolean>(), api = catalog(), purchasing = workspace(vi.fn().mockReturnValue(request.promise))
  const view = render(<Shop api={api} ask={vi.fn()} purchasing={purchasing} />)
  const dialog = await openProduct(user)
  await user.click(within(dialog).getByRole('button', { name: '加入购物车' }))
  if (action === 'close' || action === 'switch') await user.click(within(dialog).getByRole('button', { name: '关闭详情' }))
  if (action === 'close') await openProduct(user)
  if (action === 'switch') await openProduct(user, second.name)
  if (action === 'leave') {
    view.rerender(<Shop api={api} ask={vi.fn()} purchasing={purchasing} active={false} />)
    view.rerender(<Shop api={api} ask={vi.fn()} purchasing={purchasing} active />)
    await openProduct(user)
  }
  if (action === 'logout') view.rerender(<Shop api={api} ask={vi.fn()} />)
  await act(async () => request.resolve(true))
  expect(screen.queryByText('已加入购物车')).not.toBeInTheDocument()
  if (action !== 'logout') expect(screen.getByRole('dialog')).toHaveAttribute('open')
})

function realCartApi() {
  let current: CartView = { version: 0, items: [], currency: null, total_amount_minor: 0, quote_digest: '0'.repeat(64) }
  const changeCart = vi.fn().mockImplementation(async (body: CartChange) => {
    current = { ...current, version: current.version + 1, currency: 'CNY', total_amount_minor: body.quantity * product.price_minor,
      items: [{ product_id: product.product_id, sku: product.sku, name: product.name, quantity: body.quantity,
        unit_price_minor: product.price_minor, currency: 'CNY', line_total_minor: body.quantity * product.price_minor,
        available_quantity: 99, purchasable: true }] }
    return current
  })
  return { cart: vi.fn().mockImplementation(async () => current), changeCart } as unknown as PurchasingApi & { changeCart: typeof changeCart }
}

it('shows viewport feedback and keeps server-backed cart quantities increasing by one on repeated additions', async () => {
  const user = userEvent.setup(), api = catalog(), purchasingApi = realCartApi()
  function CartShop() {
    const purchasing = usePurchasing(purchasingApi)
    return <><output aria-label="购物车件数">{purchasing.cart?.items.reduce((sum, item) => sum + item.quantity, 0) ?? 0}</output><Shop api={api} ask={vi.fn()} purchasing={purchasing} /></>
  }
  render(<CartShop />)
  const card = (await screen.findByRole('button', { name: product.name })).closest('article')!
  await user.click(within(card).getByRole('button', { name: '加入购物车' }))
  await waitFor(() => expect(screen.getByLabelText('购物车件数')).toHaveTextContent('1'))
  expect(screen.getByText('加入购物车成功', { exact: true }).closest('[role="status"]')).toHaveTextContent('已加入购物车')
  expect(card).not.toContainElement(screen.getByText('加入购物车成功', { exact: true }))
  await user.click(within(card).getByRole('button', { name: '加入购物车' }))
  await waitFor(() => expect(screen.getByLabelText('购物车件数')).toHaveTextContent('2'))
  expect(purchasingApi.changeCart.mock.calls.map(([body]) => body.quantity)).toEqual([1, 2])
  expect(purchasingApi.changeCart.mock.calls[0][0].client_request_id).not.toBe(purchasingApi.changeCart.mock.calls[1][0].client_request_id)
})

it('keeps unknown cart writes recoverable inside the dialog without issuing another add POST', async () => {
  const user = userEvent.setup(), api = catalog(), purchasingApi = realCartApi()
  purchasingApi.changeCart.mockRejectedValue(new Error('network result unknown'))
  function CartShop() { return <Shop api={api} ask={vi.fn()} purchasing={usePurchasing(purchasingApi)} /> }
  render(<CartShop />)
  const dialog = await openProduct(user)
  await user.click(within(dialog).getByRole('button', { name: '加入购物车' }))
  expect(within(dialog).queryByText('已加入购物车')).not.toBeInTheDocument()
  expect(within(dialog).getByRole('button', { name: '加入购物车' })).toBeDisabled()
  const retry = within(dialog).getByRole('button', { name: '重试原购物车请求' })
  expect(within(dialog).getByRole('alert')).toHaveTextContent('原请求')
  expect(purchasingApi.changeCart).toHaveBeenCalledTimes(1)
  const original = purchasingApi.changeCart.mock.calls[0][0]
  await user.click(retry)
  expect(purchasingApi.changeCart).toHaveBeenCalledTimes(2)
  expect(purchasingApi.changeCart.mock.calls[1][0]).toEqual(original)
})

it('closes the detail and shows success over the original list after recovering the exact original write', async () => {
  const user = userEvent.setup(), api = catalog(), purchasingApi = realCartApi()
  purchasingApi.changeCart.mockRejectedValueOnce(new Error('network result unknown'))
  function CartShop() { return <Shop api={api} ask={vi.fn()} purchasing={usePurchasing(purchasingApi)} /> }
  render(<CartShop />)
  const dialog = await openProduct(user)
  await user.click(within(dialog).getByRole('button', { name: '加入购物车' }))
  expect(within(dialog).queryByRole('status')).not.toBeInTheDocument()
  await user.click(within(dialog).getByRole('button', { name: '重试原购物车请求' }))
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  expect(screen.getByText('加入购物车成功', { exact: true })).toBeVisible()
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  expect(purchasingApi.changeCart.mock.calls[1][0]).toEqual(purchasingApi.changeCart.mock.calls[0][0])
  expect(await screen.findByRole('button', { name: `查看${product.name}详情` })).toHaveFocus()
})

it('returns immediately on the matching write receipt while the follow-up cart refresh is still pending', async () => {
  const user = userEvent.setup(), api = catalog(), purchasingApi = realCartApi()
  const accepted = deferred<void>(), refreshed = deferred<CartView>()
  const originalChange = purchasingApi.changeCart.getMockImplementation()!
  purchasingApi.changeCart.mockImplementationOnce(async body => { await accepted.promise; return originalChange(body) })
  const originalRead = vi.mocked(purchasingApi.cart).getMockImplementation()!
  vi.mocked(purchasingApi.cart).mockImplementationOnce(originalRead).mockReturnValueOnce(refreshed.promise)
  function CartShop() { return <Shop api={api} ask={vi.fn()} purchasing={usePurchasing(purchasingApi)} /> }
  render(<CartShop />)
  const dialog = await openProduct(user)
  await user.click(within(dialog).getByRole('button', { name: '加入购物车' }))
  expect(dialog).toBeVisible()
  await act(async () => accepted.resolve())
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  expect(screen.getByText('加入购物车成功', { exact: true })).toBeVisible()
  expect(screen.queryByText('正在确认交易数据…')).not.toBeInTheDocument()
  expect(purchasingApi.changeCart).toHaveBeenCalledTimes(1)
  await act(async () => refreshed.resolve(await originalRead()))
  expect(purchasingApi.changeCart).toHaveBeenCalledTimes(1)
})

it('does not repeat a card-add success when its later cart refresh finishes', async () => {
  const user = userEvent.setup(), api = catalog(), purchasingApi = realCartApi()
  const accepted = deferred<void>(), refreshed = deferred<CartView>()
  const originalChange = purchasingApi.changeCart.getMockImplementation()!
  purchasingApi.changeCart.mockImplementationOnce(async body => { await accepted.promise; return originalChange(body) })
  const originalRead = vi.mocked(purchasingApi.cart).getMockImplementation()!
  vi.mocked(purchasingApi.cart).mockImplementationOnce(originalRead).mockReturnValueOnce(refreshed.promise)
  function CartShop() { return <Shop api={api} ask={vi.fn()} purchasing={usePurchasing(purchasingApi)} /> }
  render(<CartShop />)
  const card = (await screen.findByRole('button', { name: product.name })).closest('article')!
  await user.click(within(card).getByRole('button', { name: '加入购物车' }))
  await act(async () => accepted.resolve())
  expect(screen.getByText('加入购物车成功', { exact: true })).toBeVisible()
  await user.click(screen.getByRole('button', { name: '关闭成功提示' }))
  expect(screen.queryByText('加入购物车成功', { exact: true })).not.toBeInTheDocument()
  await act(async () => refreshed.resolve(await originalRead()))
  expect(screen.queryByText('加入购物车成功', { exact: true })).not.toBeInTheDocument()
  expect(purchasingApi.changeCart).toHaveBeenCalledTimes(1)
})
