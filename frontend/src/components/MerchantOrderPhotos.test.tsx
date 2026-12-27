import { StrictMode } from 'react'
import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'
import { AssistantAnswer } from './AssistantAnswer'
import { MerchantOrderPhotosProvider } from './MerchantOrderPhotos'
import type { MerchantOrderSummary } from '../commerce/fulfillmentApi'
import type { Page } from '../commerce/api'
import { CommerceError } from '../commerce/api'

const sid = 'c3100000-0000-4000-8000-000000000201'
const rid = 'c3200000-0000-4000-8000-000000000201'
const pid = 'c3300000-0000-4000-8000-000000000201'
const asset = 'c3400000-0000-4000-8000-000000000201'
const at = '2026-10-25T01:00:00Z'
const content = '请确认具体订单，承运商和运单号已经收到。\n\n| 序号 | 订单号 | 商品 | 金额 |\n|---|---|---|---|\n| 1 | EC-PHOTO-1 | 青岚降噪耳机 ×1 | ¥329.00 |\n\n承运商：模拟承运商；运单号：SYNTH-TRACK-2026。'
const line = { product_id: pid, sku: 'PHOTO-SKU', name: '青岚降噪耳机', quantity: 1, unit_price_minor: 32900, line_total_minor: 32900, currency: 'CNY', images: [{ asset_id: asset, alt: '耳机商品图' }] }
const order = { order_id: 'c3500000-0000-4000-8000-000000000201', order_no: 'EC-PHOTO-1', status: 'paid' as const, currency: 'CNY', total_amount_minor: 32900, created_at: at, items: [line] }
const page = (items: MerchantOrderSummary[], next_cursor: string | null = null): Page<MerchantOrderSummary> => ({ items, has_more: next_cursor !== null, next_cursor })
const source = (items: MerchantOrderSummary[] = [order]) => ({ orders: vi.fn().mockResolvedValue(page(items)) })
const answer = (api: ReturnType<typeof source>, enabled = true, text = content, hasCards = false) =>
  <MerchantOrderPhotosProvider api={api} enabled={enabled}><AssistantAnswer content={text} hasCards={hasCards} /></MerchantOrderPhotosProvider>

afterEach(() => { vi.unstubAllGlobals(); window.history.replaceState(null, '', '/app'); window.localStorage.clear() })

it('adds the owned product photo to the merchant conversation table without selecting or dispatching the order', async () => {
  const writes: string[] = [], paths: string[] = []
  const json = (v: unknown) => new Response(JSON.stringify(v), { headers: { 'Content-Type': 'application/json' } })
  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async (input, init) => {
    const path = new URL(String(input), window.location.origin).pathname; paths.push(path)
    if (init?.method && !['GET', 'HEAD'].includes(init.method)) { writes.push(path); throw new Error('Unexpected business write') }
    if (path === '/auth/session') return json({ authenticated: true, login_available: true, tenant_id: pid, customer_id: pid, subject: 'synthetic-merchant-photo', csrf_token: 'c'.repeat(43), expires_at: new Date(Date.now() + 3600000).toISOString() })
    if (path === '/commerce/access') return json({ role: 'catalog_manager' })
    if (path === '/demo/meta') return json({ model_provider: 'deterministic' })
    if (path === '/agent/sessions') return json({ sessions: [{ session_id: sid, title: '准备发货', status: 'active', created_at: at, updated_at: at, last_activity_at: at, version: 1 }], has_more: false, next_cursor: null })
    if (path === `/agent/sessions/${sid}/turns`) return json({ turns: [{ run_id: rid, completed_at: at, messages: [{ role: 'user', content: '准备待发货订单的发货提案。' }, { role: 'assistant', content }] }], has_more: false, next_cursor: null })
    if (path === `/agent/sessions/${sid}/runs`) return json({ runs: [], has_more: false, next_offset: null })
    if (path === '/commerce/merchant/orders') return json({ items: [order], has_more: false, next_cursor: null })
    if (path === '/commerce/merchant/notifications') return json({ items: [], unread_count: 0, pending_dispatch_count: 0, has_more: false, next_cursor: null })
    if (path === '/commerce/merchant/overview') return json({ version: 1, snapshot_at: at, buckets: ['payment_review', 'aftersale_requested', 'return_in_transit', 'refund_review', 'bill_attention'].map(kind => ({ kind, count: 0, capped: false })) })
    if (path === '/commerce/cart-proposals/expired-summary') return json({ expired_count: 0, cutoff: at })
    return json({ items: [], has_more: false, next_cursor: null })
  }))
  window.history.replaceState(null, '', `/demo/app?session=${sid}#agent`)
  const { CommerceApp } = await import('../commerce/CommerceApp')
  render(<CommerceApp />)
  const table = await screen.findByRole('table')
  const photo = await within(table).findByRole('img', { name: '耳机商品图' })
  expect(photo).toHaveAttribute('src', `/storefront/products/${pid}/images/${asset}`)
  expect(table).toHaveTextContent('EC-PHOTO-1')
  expect(table).toHaveTextContent('青岚降噪耳机 × 1')
  expect(screen.getByText(/承运商：模拟承运商/)).toBeVisible()
  expect(paths.some(path => path.startsWith('/commerce/merchant/orders/'))).toBe(false)
  expect(writes).toEqual([])
})

it('uses exact order numbers despite queue reordering and renders every canonical product and quantity', async () => {
  const cup = { ...line, product_id: 'c3300000-0000-4000-8000-000000000202', name: '随行保温杯', quantity: 2, unit_price_minor: 9900, line_total_minor: 19800,
    images: [{ asset_id: 'c3400000-0000-4000-8000-000000000202', alt: '保温杯商品图' }] }
  const second = { ...order, order_id: 'c3500000-0000-4000-8000-000000000202', order_no: 'EC-PHOTO-2', items: [cup] }
  const api = source([second, { ...order, items: [line, cup] }])
  const text = content.replace('青岚降噪耳机 ×1', '模型里不同的商品名 ×99').replace('EC-PHOTO-1', '`EC-PHOTO-1`')
    .replace('¥329.00 |', '¥329.00 |\n| 2 | EC-PHOTO-2 | 同名商品 | ¥198.00 |')
  render(answer(api, true, text))
  const photo = await screen.findByRole('img', { name: '耳机商品图' })
  const first = photo.closest('tr')!
  expect(first).toHaveTextContent('EC-PHOTO-1')
  expect(first).toHaveTextContent('青岚降噪耳机 × 1')
  expect(first).toHaveTextContent('随行保温杯 × 2')
  expect(first).not.toHaveTextContent('模型里不同的商品名')
  expect(within(first).getAllByRole('img')).toHaveLength(2)
  const rows = within(screen.getByRole('table')).getAllByRole('row')
  expect(rows[2]).toHaveTextContent('EC-PHOTO-2')
  expect(within(rows[2]).getByRole('img', { name: '保温杯商品图' })).toHaveAttribute('src', '/storefront/products/c3300000-0000-4000-8000-000000000202/images/c3400000-0000-4000-8000-000000000202')
  expect(api.orders).toHaveBeenCalledOnce()
})

it('never guesses a photo from an identical product name belonging to another order', async () => {
  const api = source([{ ...order, order_no: 'EC-OTHER-ORDER' }])
  const view = render(answer(api))
  await waitFor(() => expect(api.orders).toHaveBeenCalledOnce())
  await act(async () => {})
  expect(view.container.querySelector('img')).toBeNull()
  expect(screen.getByRole('table')).toHaveTextContent('青岚降噪耳机 ×1')
})

it('does not decorate ambiguous public order numbers from different owned identities', async () => {
  const api = source([order, { ...order, order_id: 'c3500000-0000-4000-8000-000000000202' }])
  const view = render(answer(api))
  await waitFor(() => expect(api.orders).toHaveBeenCalledOnce())
  await act(async () => {})
  expect(view.container.querySelector('img')).toBeNull()
})

it.each([false, true])('does not load merchant queues for absent or disabled merchant access (context=%s)', async withContext => {
  const api = source()
  const view = render(withContext ? answer(api, false) : <AssistantAnswer content={content} />)
  await act(async () => {})
  expect(api.orders).not.toHaveBeenCalled()
  expect(view.container.querySelector('img')).toBeNull()
})

it.each([
  '| 商品 | 金额 |\n|---|---|\n| 青岚降噪耳机 | ¥329.00 |',
  '| 订单号 | 商品 | 商品信息 |\n|---|---|---|\n| EC-PHOTO-1 | 耳机 | 耳机 |',
])('leaves unrelated or ambiguous table schemas alone: %s', async text => {
  const api = source(); render(answer(api, true, text))
  await act(async () => {})
  expect(api.orders).not.toHaveBeenCalled()
})

it('loads a collapsed textual detail table only when the user opens it', async () => {
  const api = source(), user = userEvent.setup()
  render(answer(api, true, content, true))
  await act(async () => {})
  expect(api.orders).not.toHaveBeenCalled()
  await user.click(screen.getByText('查看文字明细'))
  expect(await screen.findByRole('img', { name: '耳机商品图' })).toBeVisible()
  expect(api.orders).toHaveBeenCalledOnce()
})

it('coalesces identical candidate sets across tables and remains usable in StrictMode', async () => {
  const api = source()
  render(<StrictMode><MerchantOrderPhotosProvider api={api} enabled><AssistantAnswer content={content} /><AssistantAnswer content={content} /></MerchantOrderPhotosProvider></StrictMode>)
  await waitFor(() => expect(screen.getAllByRole('img', { name: '耳机商品图' })).toHaveLength(2))
  expect(api.orders.mock.calls.length).toBeLessThanOrEqual(2)
})

it('continues bounded queue pages and stops as soon as the referenced orders are found', async () => {
  const cursor = `0:${order.order_id}`
  const api = { orders: vi.fn().mockResolvedValueOnce(page([], cursor)).mockResolvedValueOnce(page([order], `0:${pid}`)) }
  render(answer(api))
  await screen.findByRole('img', { name: '耳机商品图' })
  expect(api.orders).toHaveBeenCalledTimes(2)
  expect(api.orders.mock.calls[1][0]).toBe(cursor)
})

it('bounds missing-order lookups to five pages rather than scanning all history', async () => {
  let i = 0
  const api = { orders: vi.fn().mockImplementation(async () => page([], `0:c3500000-0000-4000-8000-${String(++i).padStart(12, '0')}`)) }
  const view = render(answer(api))
  await waitFor(() => expect(api.orders).toHaveBeenCalledTimes(5))
  await act(async () => {})
  expect(view.container.querySelector('img')).toBeNull()
})

it('keeps the original text for denied reads and still blocks model-supplied remote image URLs', async () => {
  const api = { orders: vi.fn().mockRejectedValue(new Error('Forbidden')) }
  const view = render(answer(api, true, content + '\n\n![伪造商品图](https://example.com/tracker.png)'))
  await waitFor(() => expect(api.orders).toHaveBeenCalledOnce())
  expect(view.container.querySelector('img')).toBeNull()
  expect(screen.getByText('伪造商品图')).toBeVisible()
  expect(screen.getByRole('table')).toHaveTextContent('青岚降噪耳机 ×1')
})

it('clears loaded image access synchronously when the merchant scope is disabled', async () => {
  const api = source(), view = render(answer(api))
  await screen.findByRole('img', { name: '耳机商品图' })
  view.rerender(answer(api, false))
  expect(screen.queryByRole('img', { name: '耳机商品图' })).not.toBeInTheDocument()
  expect(screen.getByRole('table')).toHaveTextContent('青岚降噪耳机 ×1')
})

it('clears all existing table photos after a later candidate read confirms permission denial', async () => {
  const api = source(), forbidden = vi.fn()
  const tableB = content.replaceAll('EC-PHOTO-1', 'EC-PHOTO-2')
  const show = (second: boolean) => <MerchantOrderPhotosProvider api={api} enabled onForbidden={forbidden}>
    <AssistantAnswer content={content} />{second && <AssistantAnswer content={tableB} />}
  </MerchantOrderPhotosProvider>
  const view = render(show(false))
  await screen.findByRole('img', { name: '耳机商品图' })
  api.orders.mockRejectedValueOnce(new CommerceError(403, 'FORBIDDEN'))
  view.rerender(show(true))
  await waitFor(() => expect(forbidden).toHaveBeenCalledOnce())
  expect(screen.queryByRole('img', { name: '耳机商品图' })).not.toBeInTheDocument()
  expect(screen.getAllByRole('table')).toHaveLength(2)
  expect(api.orders).toHaveBeenCalledTimes(2)
})

it('does not revoke a new source for a late permission denial from an aborted old source', async () => {
  let reject!: (reason: unknown) => void
  const old = { orders: vi.fn().mockImplementation(() => new Promise<Page<MerchantOrderSummary>>((_resolve, fail) => { reject = fail })) }
  const current = source(), forbidden = vi.fn()
  const show = (api: ReturnType<typeof source>) => <MerchantOrderPhotosProvider api={api} enabled onForbidden={forbidden}><AssistantAnswer content={content} /></MerchantOrderPhotosProvider>
  const view = render(show(old))
  await waitFor(() => expect(old.orders).toHaveBeenCalledOnce())
  view.rerender(show(current))
  await screen.findByRole('img', { name: '耳机商品图' })
  await act(async () => { reject(new CommerceError(403, 'FORBIDDEN')) })
  expect(forbidden).not.toHaveBeenCalled()
  expect(screen.getByRole('img', { name: '耳机商品图' })).toBeVisible()
})

it('aborts an old scope and ignores its late response after the verified source changes', async () => {
  let release!: (v: Page<MerchantOrderSummary>) => void
  const old = { orders: vi.fn().mockImplementation(() => new Promise<Page<MerchantOrderSummary>>(resolve => { release = resolve })) }
  const current = source([{ ...order, items: [{ ...line, images: [{ asset_id: 'c3400000-0000-4000-8000-000000000202', alt: '新来源商品图' }] }] }])
  const view = render(answer(old))
  await waitFor(() => expect(old.orders).toHaveBeenCalledOnce())
  const signal = old.orders.mock.calls[0][1] as AbortSignal
  view.rerender(answer(current))
  await screen.findByRole('img', { name: '新来源商品图' })
  expect(signal.aborted).toBe(true)
  await act(async () => { release(page([order])) })
  expect(screen.queryByRole('img', { name: '耳机商品图' })).not.toBeInTheDocument()
  expect(screen.getByRole('img', { name: '新来源商品图' })).toBeVisible()
})

it('uses the ordinary no-photo placeholder for an owned product with no image', async () => {
  const api = source([{ ...order, items: [{ ...line, images: [] }] }])
  render(answer(api))
  expect(await screen.findByRole('img', { name: '青岚降噪耳机暂无商品图片' })).toBeVisible()
  expect(screen.getByRole('table')).toHaveTextContent('青岚降噪耳机 × 1')
})
