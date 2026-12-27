import { useCallback, useEffect, useRef, useState } from 'react'
import type { CommerceApi, Page, ProductCategory, PublishedProduct } from './api'
import { CommerceError } from './api'
import { PurchaseFeedback } from './Purchasing'
import type { PurchaseWorkspace } from './Purchasing'
import { SuccessNotice } from './SuccessNotice'
import { ShopProductCard } from './ShopProductCard'
import { ShopProductDialog } from './ShopProductDialog'
import './shop.css'
import { usePageContext, useUiContext } from '../context/UiContext'
import type { UiEntity } from '../api/interaction'

const emptyPage = (): Page<PublishedProduct> => ({ items: [], has_more: false, next_cursor: null })
const categories: { id: ProductCategory; label: string }[] = [
  { id: 'digital', label: '数码' }, { id: 'home', label: '家居' }, { id: 'daily', label: '生活用品' },
]

export function Shop({ api, ask, purchasing, active = true, workbench = false }: { api: CommerceApi; ask: (product: PublishedProduct) => void; purchasing?: PurchaseWorkspace; active?: boolean; workbench?: boolean }) {
  const [page, setPage] = useState<Page<PublishedProduct>>(emptyPage)
  const [input, setInput] = useState(''), [query, setQuery] = useState(''), [category, setCategory] = useState<ProductCategory | null>(null)
  const [error, setError] = useState(''), [busy, setBusy] = useState(false)
  const [detailId, setDetailId] = useState<string | null>(null)
  const [sourceDiscussion, setDiscussion] = useState<UiEntity[]>([])
  const uiContext = useUiContext()
  const discussion = uiContext.context?.page === 'shop' ? uiContext.context.selection
    : uiContext.activePage === 'shop' ? [] : sourceDiscussion
  usePageContext('shop', { selection: sourceDiscussion, candidates: page.items.map(item => ({ kind: 'product', id: item.product_id, label: item.name })), truncated: page.has_more, filters: { ...(query ? { query } : {}), ...(category ? { category } : {}) } }, active)
  const [detail, setDetail] = useState<(PublishedProduct & { description: string }) | null>(null)
  const [detailError, setDetailError] = useState(''), [detailBusy, setDetailBusy] = useState(false)
  const [adding, setAdding] = useState(false)
  const [addFeedback, setAddFeedback] = useState<{ id: string; surface: 'card' | 'dialog'; success: boolean; eventKey: string; retried?: boolean } | null>(null)
  const addLock = useRef(false), addLifetime = useRef(0)
  const addAttempt = useRef<{ id: string; surface: 'card' | 'dialog'; lifetime: number; requestId?: string } | null>(null)
  const hasPurchasing = !!purchasing
  const controller = useRef<AbortController | null>(null), detailController = useRef<AbortController | null>(null)
  const trigger = useRef<HTMLElement | null>(null)
  const products = useRef<HTMLElement | null>(null)

  useEffect(() => {
    // An acknowledgement belongs to the authenticated, active shop lifetime.
    // Closing and reopening a detail also starts a separate feedback lifetime.
    const lifetime = addLifetime
    lifetime.current++
    setAddFeedback(null)
    return () => { lifetime.current++ }
  }, [active, hasPurchasing])

  const load = useCallback(async (search: string, chosen: ProductCategory | null, cursor: string | null = null) => {
    controller.current?.abort()
    const control = new AbortController(); controller.current = control
    if (!cursor) setPage(emptyPage())
    setBusy(true); setError('')
    try {
      const next = await api.browse({ query: search, category: chosen, cursor }, control.signal)
      if (!control.signal.aborted) setPage(old => ({ ...next,
        items: cursor ? [...new Map([...old.items, ...next.items].map(item => [item.product_id, item])).values()] : next.items }))
    } catch (cause) {
      if (!control.signal.aborted) setError(cause instanceof CommerceError ? cause.message : '无法读取商品，请重试。')
    } finally { if (!control.signal.aborted) setBusy(false) }
  }, [api])

  useEffect(() => {
    if (active) void load(query, category)
    else { controller.current?.abort(); detailController.current?.abort(); setDetailId(null); setDetail(null) }
    return () => { controller.current?.abort(); detailController.current?.abort() }
  }, [active, category, load, query])

  const view = useCallback(async (id: string) => {
    detailController.current?.abort()
    const control = new AbortController(); detailController.current = control
    setDetail(null); setDetailError(''); setDetailBusy(true)
    try { const item = await api.published(id, control.signal); if (!control.signal.aborted) setDetail(item) }
    catch (cause) { if (!control.signal.aborted) setDetailError(cause instanceof CommerceError ? cause.message : '无法读取商品详情，请重试。') }
    finally { if (!control.signal.aborted) setDetailBusy(false) }
  }, [api])

  function openDetail(id: string, button: HTMLElement) { addLifetime.current++; setAddFeedback(null); trigger.current = button; setDetailId(id); void view(id) }
  function discuss(id: string) {
    const product = page.items.find(item => item.product_id === id)
    const next = discussion.some(item => item.id === id) ? discussion.filter(item => item.id !== id)
      : discussion.length < 8 ? [...discussion, { kind: 'product' as const, id, ...(product ? { label: product.name } : {}) }] : discussion
    setDiscussion(next); uiContext.replaceSelection('shop', next)
  }
  const closeDetail = useCallback(() => {
    addLifetime.current++; addAttempt.current = null; setAddFeedback(null)
    detailController.current?.abort(); setDetailId(null); setDetail(null); setDetailError('')
  }, [])
  const completeAdd = useCallback((id: string, surface: 'card' | 'dialog', eventKey: string) => {
    addAttempt.current = null
    if (surface === 'dialog') closeDetail()
    setAddFeedback({ id, surface, success: true, eventKey })
  }, [closeDetail])
  useEffect(() => {
    const attempt = addAttempt.current
    if (!active || !purchasing || !attempt || attempt.lifetime !== addLifetime.current) return
    const pending = purchasing.pending
    if (pending?.kind === 'cart' && pending.body.product_id === attempt.id && pending.body.quantity > 0) attempt.requestId = pending.body.client_request_id
    // Return on the matching write receipt, without waiting for a cart refresh.
    // A GET, old receipt or another product's request cannot close this detail.
    if (attempt.requestId && purchasing.noticeEvent?.key === attempt.requestId) completeAdd(attempt.id, attempt.surface, attempt.requestId)
  }, [active, purchasing, completeAdd])
  const addPending = adding || (!!purchasing && (purchasing.busy || !!purchasing.pending))
  async function add(id: string, surface: 'card' | 'dialog') {
    if (!active || !purchasing || addPending || addLock.current) return
    const lifetime = addLifetime.current
    const attempt = { id, surface, lifetime }
    addAttempt.current = attempt
    addLock.current = true; setAdding(true); setAddFeedback(null)
    let success = false
    try { success = await purchasing.add(id) === true }
    catch { /* Unexpected failures still need visible recovery, never success. */ }
    finally { addLock.current = false; setAdding(false) }
    if (lifetime === addLifetime.current && addAttempt.current === attempt) {
      if (success) completeAdd(id, surface, crypto.randomUUID())
      else {
        if (addAttempt.current === attempt) addAttempt.current = null
        setAddFeedback({ id, surface, success: false, eventKey: crypto.randomUUID() })
      }
    }
  }
  function feedback(id: string, surface: 'card' | 'dialog') {
    if (!purchasing || !addFeedback || addFeedback.id !== id || addFeedback.surface !== surface) return null
    if (addFeedback.success) return null
    // The shared feedback owns exact-request retries and their eventual result.
    // Its receipt stays generic so another product's recovery cannot be mislabeled.
    if (purchasing.error || purchasing.pending || addFeedback.retried && purchasing.notice) return <PurchaseFeedback model={{ ...purchasing,
      notice: addFeedback.retried ? purchasing.notice : '',
      retry: async () => {
        const pending = purchasing.pending
        if (pending?.kind === 'cart' && pending.body.product_id === id && pending.body.quantity > 0) addAttempt.current = { id, surface, lifetime: addLifetime.current, requestId: pending.body.client_request_id }
        setAddFeedback(current => current?.id === id && current.surface === surface ? { ...current, retried: true } : current)
        await purchasing.retry()
      },
    }} />
    return <p role="alert" className="shop-add-feedback shop-add-feedback-error">未能确认加入购物车，请查看购物车或重试原请求。</p>
  }

  return <main className="commerce-main storefront">
    <div className="shop-content">
      {workbench ? <div className="commerce-heading"><div><h1>好物挑选</h1><p>数码、家居与生活用品，挑选适合自己的日常好物。</p></div></div> : <section className={`shop-hero${query || category ? ' shop-hero-condensed' : ''}`} aria-label="日常好物">
        <div className="shop-hero-copy"><h1>为日常挑一件真正喜欢的</h1><p>数码、家居与生活好物</p>
          <button type="button" onClick={() => products.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })}>浏览商品</button></div>
        <img src="/assets/shop-lifestyle.png" alt="温暖的家居生活场景" />
      </section>}
      <nav className="shop-categories" aria-label="商品品类">
        <button type="button" aria-pressed={category === null} onClick={() => setCategory(null)}>全部商品</button>
        {categories.map(item => <button key={item.id} type="button" aria-pressed={category === item.id} onClick={() => setCategory(old => old === item.id ? null : item.id)}>{item.label}</button>)}
      </nav>
      <section ref={products} className="shop-products" aria-label="商品列表">
        <div className="shop-products-heading"><h2>{categories.find(item => item.id === category)?.label ?? '全部商品'}</h2><span>已加载 {page.items.length} 件商品</span></div>
        <form className="shop-search" role="search" onSubmit={event => { event.preventDefault(); const next = input.trim(); if (next === query) void load(next, category); else setQuery(next) }}>
          <label htmlFor="product-search">搜索商品</label><input id="product-search" type="search" value={input} maxLength={200} placeholder="输入名称或 SKU" onChange={event => setInput(event.target.value)} />
          <button type="submit">搜索</button><button type="button" onClick={() => void load(query, category)}>刷新</button>
        </form>
        {error && <p role="alert" className="safe-error">{error}</p>}
        {purchasing && <PurchaseFeedback model={addFeedback?.success ? { ...purchasing, busy: false } : purchasing} />}
        <div className="shop-grid" aria-busy={busy}>
          {page.items.map(item => <ShopProductCard key={item.product_id} product={item} onOpen={openDetail} onAdd={purchasing ? id => { void add(id, 'card') } : undefined} addPending={addPending} addFeedback={feedback(item.product_id, 'card')} onDiscuss={discuss} discussionSelected={discussion.some(entity => entity.id === item.product_id)} discussionDisabled={discussion.length >= 8} />)}
        </div>
        {!busy && !error && !page.items.length && <p className="shop-empty">{query || category ? '没有匹配的上架商品，试试其他关键词或品类。' : '暂时没有上架商品。'}</p>}
        {busy && <p role="status" className="shop-status">正在读取商品…</p>}
        {page.has_more && <button className="shop-more" type="button" disabled={busy} onClick={() => void load(query, category, page.next_cursor)}>加载更多商品</button>}
      </section>
    </div>
    {purchasing && addFeedback?.success && <SuccessNotice eventKey={`shop-add:${addFeedback.eventKey}`} title="加入购物车成功" detail="已加入购物车，可在购物车中查看。" />}
    {detailId && <ShopProductDialog product={detail} loading={detailBusy} error={detailError} onClose={closeDetail} onRetry={() => void view(detailId)}
      onAsk={id => { if (!detail || detail.product_id !== id) return; const product = detail; closeDetail(); ask(product) }} onAdd={purchasing ? id => { void add(id, 'dialog') } : undefined} addPending={addPending}
      addFeedback={feedback(detailId, 'dialog') ?? (purchasing?.pending ? <PurchaseFeedback model={purchasing} /> : null)} returnFocus={trigger.current} />}
  </main>
}
