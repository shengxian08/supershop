import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import { createCommerceApi } from './api'
import { ProductDetails } from './ProductDetails'
const id = 'd3000000-0000-4000-8000-000000000001'
const product = { product_id: id, sku: 'HEADPHONE', name: '测试耳机', price_minor: 19900, currency: 'CNY', category: 'digital' as const, images: [], description: '公开描述' }
it('reads a product without writing or submitting an agent request and aborts on close', async () => {
  const api = { ...createCommerceApi(), published: vi.fn().mockResolvedValue(product) }, onClose = vi.fn(), onAsk = vi.fn(), user = userEvent.setup()
  const mounted = render(<div hidden><ProductDetails id={id} api={api} onClose={onClose} onAsk={onAsk} /></div>)
  expect(await screen.findByText('公开描述')).toBeVisible()
  expect(onAsk).not.toHaveBeenCalled()
  const signal = api.published.mock.calls[0][1] as AbortSignal
  await user.click(screen.getByRole('button', { name: '关闭详情' })); expect(onClose).toHaveBeenCalledOnce()
  mounted.unmount(); expect(signal.aborted).toBe(true)
})
it('rejects a response for another product instead of showing the wrong selection', async () => {
  const api = { ...createCommerceApi(), published: vi.fn().mockResolvedValue({ ...product, product_id: 'd3000000-0000-4000-8000-000000000002' }) }
  render(<ProductDetails id={id} api={api} onClose={vi.fn()} onAsk={vi.fn()} />)
  expect(await screen.findByRole('alert')).toBeVisible()
  expect(screen.queryByText('公开描述')).not.toBeInTheDocument()
})
