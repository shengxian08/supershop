import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeAll, expect, it, vi } from 'vitest'
import { createCommerceApi } from './api'
import { Shop } from './Shop'
import type { PurchaseWorkspace } from './Purchasing'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'

beforeAll(() => {
  HTMLDialogElement.prototype.showModal = function () { this.open = true }
  HTMLDialogElement.prototype.close = function () { this.open = false; this.dispatchEvent(new Event('close')) }
})

it('keeps the editorial container full-width when commerce styles load after shop styles', () => {
  const shopCss = readFileSync(resolve('src/commerce/shop.css'), 'utf8')
  const commerceCss = readFileSync(resolve('src/commerce/commerce.css'), 'utf8')
  const sheet = document.createElement('style')
  sheet.textContent = `${shopCss}\n${commerceCss}`
  document.head.append(sheet)
  const main = document.createElement('main')
  main.className = 'commerce-main storefront'
  document.body.append(main)
  expect(getComputedStyle(main).maxWidth).toBe('none')
  expect(getComputedStyle(main).paddingTop).toBe('30px')
  expect(getComputedStyle(main).backgroundColor).toBe('rgb(244, 244, 245)')
  main.remove(); sheet.remove()
})

it('refreshes the published price when returning to the shop tab', async () => {
  let price = 49900
  const api = { ...createCommerceApi(), browse: vi.fn().mockImplementation(async () => ({
    items: [{ product_id: '10000000-0000-4000-8000-000000000001', sku: 'QL-ANC-01',
      name: '青岚降噪耳机', price_minor: price, currency: 'CNY', category: 'digital', images: [] }],
    has_more: false, next_cursor: null,
  })) }
  const view = render(<Shop api={api} ask={vi.fn()} active={false} />)
  expect(api.browse).not.toHaveBeenCalled()

  view.rerender(<Shop api={api} ask={vi.fn()} active />)
  expect(await screen.findByText('CNY 499.00')).toBeInTheDocument()
  view.rerender(<Shop api={api} ask={vi.fn()} active={false} />)
  price = 32900
  view.rerender(<Shop api={api} ask={vi.fn()} active />)
  await waitFor(() => expect(screen.getByText('CNY 329.00')).toBeInTheDocument())
  expect(api.browse).toHaveBeenCalledTimes(2)
})

it('renders the approved A hero and requests a real category combined with a keyword', async () => {
  const user = userEvent.setup()
  const api = { ...createCommerceApi(), browse: vi.fn().mockResolvedValue({ items: [], has_more: false, next_cursor: null }) }
  render(<Shop api={api} ask={vi.fn()} />)
  expect(screen.getByRole('heading', { name: '为日常挑一件真正喜欢的' })).toBeInTheDocument()
  expect(screen.getByText('数码、家居与生活好物')).toBeInTheDocument()
  expect(screen.getByRole('button', { name: '浏览商品' })).toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: '家居' }))
  await user.type(screen.getByRole('searchbox', { name: '搜索商品' }), '花瓶')
  await user.click(screen.getByRole('button', { name: '搜索' }))
  await waitFor(() => expect(api.browse).toHaveBeenLastCalledWith({ query: '花瓶', category: 'home', cursor: null }, expect.any(AbortSignal)))
  expect(screen.getByText('没有匹配的上架商品，试试其他关键词或品类。')).toBeInTheDocument()
})

it('aborts stale results on category switch and resets the page before replacing results', async () => {
  const user = userEvent.setup()
  const first = { product_id: '10000000-0000-4000-8000-000000000001', name: '旧商品', sku: 'OLD', price_minor: 100, currency: 'CNY', category: 'digital' as const, images: [] }
  const second = { ...first, product_id: '10000000-0000-4000-8000-000000000002', name: '新商品', category: 'home' as const }
  let release!: (value: { items: typeof first[]; has_more: boolean; next_cursor: string | null }) => void
  const delayed = new Promise<{ items: typeof first[]; has_more: boolean; next_cursor: string | null }>(resolve => { release = resolve })
  const api = { ...createCommerceApi(), browse: vi.fn().mockResolvedValueOnce({ items: [first], has_more: true, next_cursor: 'next' }).mockReturnValueOnce(delayed)
    .mockResolvedValueOnce({ items: [second], has_more: false, next_cursor: null }) }
  render(<Shop api={api} ask={vi.fn()} />)
  await screen.findByText('旧商品')
  await user.click(screen.getByRole('button', { name: '加载更多商品' }))
  const oldSignal = api.browse.mock.calls[1][1] as AbortSignal
  await user.click(screen.getByRole('button', { name: '家居' }))
  expect(oldSignal.aborted).toBe(true)
  release({ items: [first], has_more: false, next_cursor: null })
  await screen.findByText('新商品')
  expect(screen.queryByText('旧商品')).not.toBeInTheDocument()
  expect(api.browse.mock.calls[2][0]).toEqual({ query: '', category: 'home', cursor: null })
})

it('opens a published detail, hands the product to Agent, and closes on tab switch', async () => {
  const user = userEvent.setup(), ask = vi.fn()
  const product = { product_id: '10000000-0000-4000-8000-000000000003', sku: 'VASE-01', name: '陶瓷花瓶',
    price_minor: 12900, currency: 'CNY', category: 'home' as const, images: [] }
  let release!: (value: typeof product & { description: string }) => void
  const detail = new Promise<typeof product & { description: string }>(resolve => { release = resolve })
  const api = { ...createCommerceApi(), browse: vi.fn().mockResolvedValue({ items: [product], has_more: false, next_cursor: null }),
    published: vi.fn().mockReturnValueOnce(detail).mockResolvedValue({ ...product, description: '手作陶瓷' }) }
  const view = render(<Shop api={api} ask={ask} />)
  const open = await screen.findByRole('button', { name: '查看陶瓷花瓶详情' })
  await user.click(open)
  expect(screen.getByRole('dialog', { name: '商品详情' })).toBeInTheDocument()
  const signal = api.published.mock.calls[0][1] as AbortSignal
  view.rerender(<Shop api={api} ask={ask} active={false} />)
  expect(signal.aborted).toBe(true)
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  release({ ...product, description: '过期详情' })
  view.rerender(<Shop api={api} ask={ask} active />)
  await user.click(await screen.findByRole('button', { name: '查看陶瓷花瓶详情' }))
  await screen.findByText('手作陶瓷')
  await user.click(screen.getByRole('button', { name: '向 Agent 提问' }))
  expect(ask).toHaveBeenCalledWith(expect.objectContaining({ product_id: product.product_id, name: product.name }))
})

it('keeps cart actions disabled while an add request is pending', async () => {
  const user = userEvent.setup(), add = vi.fn()
  const product = { product_id: '10000000-0000-4000-8000-000000000004', sku: 'CUP-01', name: '随行保温杯',
    price_minor: 9900, currency: 'CNY', category: 'daily' as const, images: [] }
  const api = { ...createCommerceApi(), browse: vi.fn().mockResolvedValue({ items: [product], has_more: false, next_cursor: null }),
    published: vi.fn().mockResolvedValue({ ...product, description: '杯子' }) }
  const purchasing = { busy: false, pending: null, error: '', notice: '', add, retry: vi.fn() } as unknown as PurchaseWorkspace
  const view = render(<Shop api={api} ask={vi.fn()} purchasing={purchasing} />)
  await user.click(await screen.findByRole('button', { name: '加入购物车' }))
  expect(add).toHaveBeenCalledWith(product.product_id)
  view.rerender(<Shop api={api} ask={vi.fn()} purchasing={{ ...purchasing, busy: true }} />)
  expect(screen.getByRole('button', { name: '加入购物车' })).toBeDisabled()
})
