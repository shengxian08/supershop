import { act, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { Merchant } from './Merchant'
import { createCommerceApi, CommerceError } from './api'
import type { Product } from './api'
import { catalogDraft, catalogPublished } from './catalogProposalFixtures'
let frames: Map<number, FrameRequestCallback>, nextFrame: number, reduced: boolean, writes: number[]
const rect = (top: number, height = 0): DOMRect => ({ top, bottom: top + height, left: 0, right: 900, width: 900, height, x: 0, y: top, toJSON: () => ({}) })
const body = () => document.querySelector<HTMLElement>('.aftersale-dialog-body')!
function frame(time: number) { act(() => { const pending = [...frames.values()]; frames.clear(); pending.forEach(callback => callback(time)) }) }
function finish() { act(() => vi.advanceTimersByTime(1000)); frame(0); frame(500); frame(1000) }
const deferred = <T,>() => { let resolve!: (value: T) => void; const promise = new Promise<T>(done => { resolve = done }); return { promise, resolve } }
function apiFor(product: Product = catalogDraft) { return { ...createCommerceApi(), products: vi.fn().mockResolvedValue({ items: [product], has_more: false, next_cursor: null }), product: vi.fn().mockResolvedValue(product), published: vi.fn().mockResolvedValue(catalogPublished), mutate: vi.fn() } }
async function click(name: string | RegExp) { await act(async () => { fireEvent.click(screen.getByRole('button', { name })) }) }
async function mount(api = apiFor()) { let view!: ReturnType<typeof render>; await act(async () => { view = render(<Merchant api={api} role="catalog_manager" />) }); return view }
beforeEach(() => {
  vi.useFakeTimers(); frames = new Map(); nextFrame = 0; reduced = false; writes = []
  vi.stubGlobal('matchMedia', () => ({ get matches() { return reduced }, addEventListener: vi.fn(), removeEventListener: vi.fn() }))
  vi.stubGlobal('requestAnimationFrame', (callback: FrameRequestCallback) => { frames.set(++nextFrame, callback); return nextFrame })
  vi.stubGlobal('cancelAnimationFrame', (id: number) => frames.delete(id))
  vi.spyOn(HTMLDialogElement.prototype, 'showModal').mockImplementation(function (this: HTMLDialogElement) {
    this.open = true
    const scroll = this.querySelector<HTMLElement>('.aftersale-dialog-body')!
    scroll.style.overflowY = 'auto'
    Object.defineProperties(scroll, { clientHeight: { configurable: true, value: 600 }, scrollHeight: { configurable: true, get: () => 2300 + Number.parseFloat(scroll.querySelector<HTMLElement>('.catalog-editor-reveal-space')?.style.height || '0') } })
    scroll.scrollTop = 620
    scroll.scrollTo = options => { scroll.scrollTop = typeof options === 'object' ? options.top ?? 0 : Number(options); writes.push(scroll.scrollTop) }
    this.querySelector<HTMLButtonElement>('.aftersale-dialog-close')?.focus({ preventScroll: true })
  })
  vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
    const offset = body()?.scrollTop ?? 0
    if (this.classList.contains('aftersale-dialog-body')) return rect(80, 600)
    if (this.classList.contains('catalog-editor-content')) return rect(104 - offset, 2200)
    if (this.classList.contains('catalog-editor-review')) return rect(1080 - offset, 720)
    if (this.classList.contains('editor-actions')) return rect(1640 - offset, 120)
    if (this.classList.contains('catalog-editor-reveal-space')) return rect(1800 - offset)
    return rect(0)
  })
})
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); vi.restoreAllMocks() })
it('opens at true body top, waits for public price, pauses 1s and slides 1s despite lazy images', async () => {
  const read = deferred<typeof catalogPublished>(), api = { ...apiFor(), published: vi.fn().mockReturnValue(read.promise) }
  await mount(api); await click(/管理商品/)
  const scroller = body(); expect(scroller.scrollTop).toBe(0)
  expect(body().querySelector('.image-editor-grid img')).toHaveAttribute('loading', 'lazy')
  finish(); expect(scroller.scrollTop).toBe(0)
  await act(async () => read.resolve(catalogPublished))
  act(() => vi.advanceTimersByTime(999)); frame(2000); expect(scroller.scrollTop).toBe(0)
  act(() => vi.advanceTimersByTime(1)); frame(2100); frame(2600); expect(scroller.scrollTop).toBeCloseTo(552)
  frame(3100); expect(scroller.scrollTop).toBe(1104)
  expect(document.activeElement).toHaveClass('catalog-editor-content'); expect(api.mutate).not.toHaveBeenCalled()
})
it.each(['wheel', 'touchstart', 'pointerdown', 'keydown', 'focusin', 'scroll', 'input', 'change'])('permanently cancels %s while metadata loads', async event => {
  const read = deferred<typeof catalogPublished>(), api = { ...apiFor(), published: vi.fn().mockReturnValue(read.promise) }
  await mount(api); await click(/管理商品/)
  if (event === 'scroll') { body().scrollTop = 170; fireEvent.scroll(body()) }
  else fireEvent(screen.getByLabelText('商品名称'), new Event(event, { bubbles: true }))
  body().scrollTop = 170; await act(async () => read.resolve(catalogPublished)); finish(); expect(body().scrollTop).toBe(170)
})
it.each(['pause', 'move'])('stops after interaction during %s', async phase => {
  await mount(); await click(/管理商品/); frame(0)
  if (phase === 'move') { act(() => vi.advanceTimersByTime(1000)); frame(10); frame(410); expect(body().scrollTop).toBeGreaterThan(0) }
  fireEvent.wheel(body()); const stopped = body().scrollTop; finish(); expect(body().scrollTop).toBe(stopped)
})
it('replays explicit same-row reopen without remounting or losing unsaved input', async () => {
  const api = apiFor(); await mount(api); await click(/管理商品/); finish()
  const input = screen.getByLabelText('商品名称'); fireEvent.change(input, { target: { value: '保留的草稿' } })
  await click('关闭商品编辑'); await click(/管理商品/)
  expect(screen.getByLabelText('商品名称')).toBe(input); expect(input).toHaveValue('保留的草稿'); expect(body().scrollTop).toBe(0)
  finish(); expect(body().scrollTop).toBe(1104); expect(api.product).toHaveBeenCalledTimes(1)
})
it('does not revive a closed entry after a late price read', async () => {
  const read = deferred<typeof catalogPublished>(), api = { ...apiFor(), published: vi.fn().mockReturnValue(read.promise) }
  await mount(api); await click(/管理商品/); await click('关闭商品编辑'); const count = writes.length
  await act(async () => read.resolve(catalogPublished)); finish(); expect(writes).toHaveLength(count)
})
it.each(['blank', 'archived', 'audit', 'public-error', 'reduced', 'inactive', 'revoked'] as const)('skips motion for %s', async mode => {
  const api = apiFor(mode === 'archived' ? { ...catalogDraft, status: 'archived' } : catalogDraft)
  if (mode === 'public-error') api.published.mockRejectedValue(new CommerceError(503))
  if (mode === 'reduced') reduced = true
  const view = await mount(api); await click(mode === 'blank' ? /新建商品/ : /管理商品/)
  if (mode === 'audit') { api.audit = vi.fn().mockResolvedValue({ items: [], has_more: false, next_cursor: null }); await click('操作记录') }
  if (mode === 'inactive') view.rerender(<Merchant api={api} role="catalog_manager" active={false} />)
  if (mode === 'revoked') view.rerender(<Merchant api={api} role="catalog_editor" />)
  const count = writes.length; finish(); expect(writes).toHaveLength(count)
})
it('handles proposal handoff entries and never replays a saved version', async () => {
  const api = apiFor(), view = await mount(api)
  await act(async () => view.rerender(<Merchant api={api} role="catalog_manager" initialProductId={catalogDraft.product_id} initialProductRequest={1} />))
  finish(); expect(body().scrollTop).toBe(1104)
  fireEvent.change(screen.getByLabelText('商品名称'), { target: { value: '保存更新' } })
  api.mutate.mockResolvedValue({ product: { ...catalogDraft, name: '保存更新', version: 9 }, operation: 'update', replayed: false }); await click('保存草稿')
  body().scrollTop = 210; finish(); expect(body().scrollTop).toBe(210)
  await act(async () => view.rerender(<Merchant api={api} role="catalog_manager" initialProductId={catalogDraft.product_id} initialProductRequest={2} />))
  expect(body().scrollTop).toBe(0); finish(); expect(body().scrollTop).toBe(1104)
})
it('keeps an initially authorized catalog editor entrance available', async () => {
  const api = apiFor()
  await act(async () => { render(<Merchant api={api} role="catalog_editor" />) })
  await click(/管理商品/)
  expect(body().scrollTop).toBe(0)
  finish(); expect(body().scrollTop).toBe(1104)
})
it('cancels an explicit switch when the user scrolls while its product read is pending', async () => {
  const other = { ...catalogDraft, product_id: '11000000-0000-4000-8000-000000000002', name: '第二件商品' }
  const read = deferred<Product>(), api = { ...apiFor(), products: vi.fn().mockResolvedValue({ items: [catalogDraft, other], has_more: false, next_cursor: null }), product: vi.fn().mockResolvedValueOnce(catalogDraft).mockReturnValue(read.promise), published: vi.fn().mockImplementation(id => Promise.resolve({ ...catalogPublished, product_id: id })) }
  await mount(api); await click(/管理商品 · 合成提案耳机/); finish()
  await click(/管理商品 · 第二件商品/)
  body().scrollTop = 170; fireEvent.scroll(body())
  await act(async () => read.resolve(other)); finish()
  expect(body().scrollTop).toBe(170)
})
it.each(['wheel', 'input', 'scroll', 'popstate', 'focusin'])('consumes %s during the initial product detail read', async event => {
  const read = deferred<Product>(), api = { ...apiFor(), product: vi.fn().mockReturnValue(read.promise) }
  await mount(api); await click(/管理商品/)
  fireEvent(window, new Event(event, { bubbles: true }))
  await act(async () => read.resolve(catalogDraft))
  expect(body().scrollTop).toBe(0)
  finish(); expect(body().scrollTop).toBe(0)
})
it('consumes input while switching from a closed editor to another slow product', async () => {
  const other = { ...catalogDraft, product_id: '11000000-0000-4000-8000-000000000002', name: '第二件商品' }
  const read = deferred<Product>(), api = { ...apiFor(), products: vi.fn().mockResolvedValue({ items: [catalogDraft, other], has_more: false, next_cursor: null }), product: vi.fn().mockResolvedValueOnce(catalogDraft).mockReturnValue(read.promise), published: vi.fn().mockImplementation(id => Promise.resolve({ ...catalogPublished, product_id: id })) }
  await mount(api); await click(/管理商品 · 合成提案耳机/); finish(); await click('关闭商品编辑')
  await click(/管理商品 · 第二件商品/)
  fireEvent.input(screen.getByPlaceholderText('名称或 SKU'))
  await act(async () => read.resolve(other))
  expect(body().scrollTop).toBe(0)
  finish(); expect(body().scrollTop).toBe(0)
})
it('detaches detail listeners before intentional native and editor landmark focus', async () => {
  const read = deferred<Product>(), api = { ...apiFor(), product: vi.fn().mockReturnValue(read.promise) }
  await mount(api); await click(/管理商品/)
  await act(async () => read.resolve(catalogDraft))
  expect(body().scrollTop).toBe(0)
  expect(document.activeElement).toHaveClass('aftersale-dialog-close')
  frame(0); expect(document.activeElement).toHaveClass('catalog-editor-content')
  finish(); expect(body().scrollTop).toBe(1104)
})
it.each([false, true])('preserves pending switch entrance after owned reset scroll (queuedNative=%s)', async queuedNative => {
  const other = { ...catalogDraft, product_id: '11000000-0000-4000-8000-000000000002', name: '第二件商品' }
  const read = deferred<Product>(), api = { ...apiFor(), products: vi.fn().mockResolvedValue({ items: [catalogDraft, other], has_more: false, next_cursor: null }), product: vi.fn().mockResolvedValueOnce(catalogDraft).mockReturnValue(read.promise), published: vi.fn().mockImplementation(id => Promise.resolve({ ...catalogPublished, product_id: id })) }
  const view = await mount(api); await click(/管理商品 · 合成提案耳机/); finish()
  const scroller = body()
  scroller.scrollTo = options => {
    const next = typeof options === 'object' ? options.top ?? 0 : Number(options)
    if (scroller.scrollTop !== next) {
      scroller.scrollTop = next
      if (queuedNative) queueMicrotask(() => scroller.dispatchEvent(new Event('scroll')))
    }
  }
  await act(async () => view.rerender(<Merchant api={api} role="catalog_manager" initialProductId={other.product_id} initialProductRequest={1} />))
  await act(async () => read.resolve(other)); finish()
  expect(scroller.scrollTop).toBe(1104)
})
it('ignores a queued native scroll from an unrelated work area during the first detail read', async () => {
  const read = deferred<Product>(), api = { ...apiFor(), product: vi.fn().mockReturnValue(read.promise) }
  const unrelated = document.createElement('div'); unrelated.id = 'commerce-work-area'; unrelated.className = 'workbench-business-content'
  unrelated.textContent = '营销工作台'; document.body.append(unrelated)
  try {
    await mount(api); await click(/管理商品/)
    unrelated.scrollTop = 100; fireEvent.scroll(unrelated)
    await act(async () => read.resolve(catalogDraft)); finish()
    expect(body().scrollTop).toBe(1104)
  } finally { unrelated.remove() }
})
it('consumes a direct scroll on the merchant ancestor during the first detail read', async () => {
  const read = deferred<Product>(), api = { ...apiFor(), product: vi.fn().mockReturnValue(read.promise) }
  const container = document.createElement('div'); container.style.overflowY = 'auto'; document.body.append(container)
  try {
    await act(async () => { render(<Merchant api={api} role="catalog_manager" />, { container }) })
    await click(/管理商品/)
    container.scrollTop = 160; fireEvent.scroll(container)
    await act(async () => read.resolve(catalogDraft)); finish()
    expect(body().scrollTop).toBe(0)
  } finally { container.remove() }
})
it('ignores a queued merchant-ancestor scroll notification with no position change', async () => {
  const read = deferred<Product>(), api = { ...apiFor(), product: vi.fn().mockReturnValue(read.promise) }
  const container = document.createElement('div'); container.id = 'commerce-work-area'; container.style.overflowY = 'auto'; container.scrollTop = 36; document.body.append(container)
  try {
    await act(async () => { render(<Merchant api={api} role="catalog_manager" />, { container }) })
    await click(/管理商品/)
    fireEvent.scroll(container)
    await act(async () => read.resolve(catalogDraft)); finish()
    expect(body().scrollTop).toBe(1104)
    expect(container.scrollTop).toBe(36)
  } finally { container.remove() }
})
