import { act, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeAll, expect, it, vi } from 'vitest'
import { Shop } from './Shop'
import { createCommerceApi } from './api'
import { DiscussionContext } from '../components/DiscussionContext'
import { UiContextProvider, useUiContext } from '../context/UiContext'

const product = { product_id: '10000000-0000-4000-8000-000000000001', sku: 'DESK-01', name: '桌面好物',
  price_minor: 9900, currency: 'CNY', category: 'home' as const, images: [] }
beforeAll(() => {
  HTMLDialogElement.prototype.showModal = function () { this.open = true }
  HTMLDialogElement.prototype.close = function () { this.open = false; this.dispatchEvent(new Event('close')) }
})

it('keeps shop button state consistent with composer cancellation and supports explicitly selecting it again', async () => {
  const user = userEvent.setup()
  const api = { ...createCommerceApi(), browse: vi.fn().mockResolvedValue({ items: [product], has_more: false, next_cursor: null }),
    published: vi.fn().mockResolvedValue({ ...product, description: '商品介绍' }) }
  function Harness() {
    const context = useUiContext()
    return <><Shop api={api} ask={vi.fn()} active={context.activePage === 'shop'} />
      <button onClick={() => context.activate('agent')}>进入助手</button>
      <button onClick={() => context.activate('shop')}>返回商品页</button>
      <DiscussionContext /><output data-testid="snapshot">{JSON.stringify(context.snapshot() ?? null)}</output></>
  }
  render(<UiContextProvider initialPage="shop"><Harness /></UiContextProvider>)
  const button = await screen.findByRole('button', { name: '讨论桌面好物' })
  expect(button).toHaveAttribute('aria-pressed', 'false')
  await user.click(button)
  await user.click(screen.getByRole('button', { name: '进入助手' }))
  await user.click(screen.getByRole('button', { name: '取消选择桌面好物' }))
  await user.click(screen.getByRole('button', { name: '返回商品页' }))
  const returned = await screen.findByRole('button', { name: '讨论桌面好物' })
  expect(returned).toHaveAttribute('aria-pressed', 'false')
  await user.click(returned)
  expect(returned).toHaveAttribute('aria-pressed', 'true')
  await user.click(screen.getByRole('button', { name: '进入助手' }))
  expect(screen.getByText('已选 1 项')).toBeVisible()
  await user.click(screen.getByRole('button', { name: '清除讨论对象' }))
  await user.click(screen.getByRole('button', { name: '返回商品页' }))
  expect(await screen.findByRole('button', { name: '讨论桌面好物' })).toHaveAttribute('aria-pressed', 'false')
  // Viewing a detail is not an explicit choice for the assistant.
  await user.click(screen.getByRole('button', { name: '查看桌面好物详情' }))
  const dialog = await screen.findByRole('dialog', { name: product.name })
  await within(dialog).findByText('商品介绍')
  expect(screen.queryByRole('region', { name: '当前讨论对象' })).not.toBeInTheDocument()
  const snapshot = JSON.parse(screen.getByTestId('snapshot').textContent!)
  expect(snapshot).toBeNull()
  await act(async () => { dialog.dispatchEvent(new Event('cancel')) })
})
