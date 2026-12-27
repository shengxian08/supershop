import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeAll, expect, it, vi } from 'vitest'
import { ShopProductDialog } from './ShopProductDialog'

beforeAll(() => {
  HTMLDialogElement.prototype.showModal = function () { this.open = true }
  HTMLDialogElement.prototype.close = function () { this.open = false; this.dispatchEvent(new Event('close')) }
})

const product = { product_id: '10000000-0000-4000-8000-000000000001', sku: 'CUP-01', name: '随行保温杯',
  description: '不锈钢保温杯', price_minor: 9900, currency: 'CNY', category: 'daily' as const, images: [] }

it('opens a modal detail, closes it with Escape, and restores the triggering focus', async () => {
  const user = userEvent.setup()
  const trigger = document.createElement('button')
  document.body.append(trigger)
  trigger.focus()
  const close = vi.fn()
  const view = render(<ShopProductDialog product={product} loading={false} error="" onClose={close} onRetry={vi.fn()} onAsk={vi.fn()} returnFocus={trigger} />)
  const dialog = screen.getByRole('dialog', { name: '随行保温杯' })
  expect(dialog).toHaveAttribute('open')
  expect(screen.getByText('不锈钢保温杯')).toBeInTheDocument()
  await user.keyboard('{Escape}')
  expect(close).toHaveBeenCalled()
  view.unmount()
  expect(trigger).toHaveFocus()
  trigger.remove()
})

it('offers retry on detail failure and disables cart while a request is pending', async () => {
  const user = userEvent.setup(), retry = vi.fn(), add = vi.fn(), ask = vi.fn()
  const view = render(<ShopProductDialog product={null} loading={false} error="读取失败" onClose={vi.fn()} onRetry={retry} onAsk={ask} returnFocus={null} />)
  await user.click(screen.getByRole('button', { name: '重试读取详情' }))
  expect(retry).toHaveBeenCalled()
  view.rerender(<ShopProductDialog product={product} loading={false} error="" onClose={vi.fn()} onRetry={retry} onAsk={ask} onAdd={add} addPending returnFocus={null} />)
  expect(screen.getByRole('button', { name: '加入购物车' })).toBeDisabled()
  await user.click(screen.getByRole('button', { name: '向 Agent 提问' }))
  expect(ask).toHaveBeenCalledWith(product.product_id)
})

it('shows each published image through the product image route', () => {
  const images = [
    { asset_id: '10000000-0000-4000-8000-000000000011', alt: '保温杯正面' },
    { asset_id: '10000000-0000-4000-8000-000000000012', alt: '保温杯侧面' },
  ]
  render(<ShopProductDialog product={{ ...product, images }} loading={false} error="" onClose={vi.fn()} onRetry={vi.fn()} onAsk={vi.fn()} returnFocus={null} />)
  for (const image of images) expect(screen.getByAltText(image.alt)).toHaveAttribute('src', `/storefront/products/${product.product_id}/images/${image.asset_id}`)
})

it('brings new cart feedback into the current dialog viewport without moving focus or scrolling unchanged feedback again', () => {
  const scroll = vi.fn(), previous = HTMLElement.prototype.scrollIntoView
  HTMLElement.prototype.scrollIntoView = scroll
  try {
    const props = { product, loading: false, error: '', onClose: vi.fn(), onRetry: vi.fn(), onAsk: vi.fn(), returnFocus: null }
    const view = render(<ShopProductDialog {...props} />)
    expect(scroll).not.toHaveBeenCalled()
    const close = screen.getByRole('button', { name: '关闭详情' })
    close.focus()
    view.rerender(<ShopProductDialog {...props} addFeedback={<p role="status">已加入购物车</p>} />)
    expect(scroll).toHaveBeenCalledWith({ block: 'nearest', inline: 'nearest' })
    expect(close).toHaveFocus()
    view.rerender(<ShopProductDialog {...props} addFeedback={<p role="status">已加入购物车</p>} />)
    expect(scroll).toHaveBeenCalledTimes(1)
    view.rerender(<ShopProductDialog {...props} />)
    view.rerender(<ShopProductDialog {...props} addFeedback={<p role="alert">请核对原请求</p>} />)
    expect(scroll).toHaveBeenCalledTimes(2)
    expect(close).toHaveFocus()
  } finally { HTMLElement.prototype.scrollIntoView = previous }
})
