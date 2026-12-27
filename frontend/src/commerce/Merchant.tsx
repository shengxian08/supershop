import { useCallback, useEffect, useId, useRef, useState } from 'react'
import { usePageContext } from '../context/UiContext'
import type { CommerceApi, Product, PublishedProduct, ProductCategory, Role, Operation, Page, Audit } from './api'
import { CommerceError } from './api'
import { money } from '../components/ResultCards'
import { ProductImages } from './ProductImages'
import { ProductPhoto } from './ProductPhoto'
import { Icon } from '../components/Icon'
import { Inventory } from './Inventory'
import { AftersaleDialog } from './AftersaleDialog'
import { definitivePurchaseFailure } from './purchasingApi'
import { SpecificationEditor, specificationForm, specificationPayload } from './SpecificationEditor'
import { notifyProductPublished } from './productPublication'
import { SuccessNotice } from './SuccessNotice'
import { useProposalAutoReveal } from './useProposalAutoReveal'
import './commerce-layout.css'

type EditorRevealState = { key: string; ready: boolean; enabled: boolean }

const empty = <T,>(): Page<T> => ({ items: [], has_more: false, next_cursor: null })
const labels = { active: '已上架', draft: '草稿 / 未上架', archived: '已归档' }
const operations = { create: '新建草稿', update: '保存草稿', publish: '发布', unpublish: '下架', archive: '归档' }
const categoryLabels: Record<ProductCategory, string> = { digital: '数码', home: '家居', daily: '生活用品', other: '其他' }
const failure = (cause: unknown) => cause instanceof CommerceError ? cause.message : '暂时无法读取，请重试。'
const merge = <T,>(a: T[], b: T[], key: (item: T) => string) => [...new Map([...a, ...b].map(p => [key(p), p])).values()]

// Detail reads can precede the modal and its refs. Consume that same entry's
// entrance intent before handing cancellation ownership to the reveal hook.
function watchPendingEditorEntry(signal: AbortSignal, workspace: HTMLElement | null, consume: () => void) {
  const positions = new Map<Element, { top: number; left: number }>()
  for (let node = workspace; node; node = node.parentElement) positions.set(node, { top: node.scrollTop, left: node.scrollLeft })
  const interact = (event: Event) => {
    if (event.type === 'scroll') {
      const node = event.target === document ? document.scrollingElement : event.target
      if (node instanceof Element) {
        // The reveal hook owns portal-body scrolling, including its initial reset.
        // Other work areas cannot consume this merchant entry's scroll intent.
        if (!workspace || !node.contains(workspace) && !workspace.contains(node)) return
        const initial = positions.get(node)
        // Browsers can deliver a pre-entry scroll notification after loading
        // content reflows. No changed position means no new scroll intent.
        if (initial && node.scrollTop === initial.top && node.scrollLeft === initial.left) return
      }
    }
    consume()
  }
  const events = ['wheel', 'touchstart', 'pointerdown', 'mousedown', 'keydown', 'click', 'focusin', 'input', 'change', 'scroll',
    'resize', 'orientationchange', 'popstate', 'hashchange', 'pagehide', 'blur'] as const
  const options = { capture: true, passive: true }
  const stop = () => {
    events.forEach(event => window.removeEventListener(event, interact, options))
    document.removeEventListener('visibilitychange', hidden)
    signal.removeEventListener('abort', stop)
  }
  const hidden = () => { if (document.visibilityState === 'hidden') consume() }
  events.forEach(event => window.addEventListener(event, interact, options))
  document.addEventListener('visibilitychange', hidden)
  signal.addEventListener('abort', stop, { once: true })
  return stop
}

export function Merchant({ api, role, active = true, initialProductId, initialProductRequest, onPublished, onPublicationComplete }: { api: CommerceApi; role: Exclude<Role, null>; active?: boolean; initialProductId?: string; initialProductRequest?: number; onPublished?: (product: Product) => void; onPublicationComplete?: (product: Product) => void }) {
  const [page, setPage] = useState(empty<Product>)
  const [selected, setSelected] = useState<Product | null | undefined>(undefined)
  const [expanded, setExpanded] = useState(false), editorId = useId()
  const [editorBusy, setEditorBusy] = useState(false)
  const [editorEntry, setEditorEntry] = useState(0), [revealTarget, setRevealTarget] = useState<string | null>(null)
  const [entryRole, setEntryRole] = useState(role)
  const [detailEntranceConsumed, setDetailEntranceConsumed] = useState(false)
  useEffect(() => { if (!active || role !== entryRole) setDetailEntranceConsumed(true) }, [active, role, entryRole])
  const [editorReveal, setEditorReveal] = useState<EditorRevealState | null>(null)
  const workspace = useRef<HTMLElement>(null)
  const editorPanel = useRef<HTMLDivElement>(null), editorOpener = useRef<HTMLElement | null>(null)
  const [loading, setLoading] = useState(false), [error, setError] = useState(''), [filter, setFilter] = useState('')
  const [selecting, setSelecting] = useState(false), [selectionVersion, setSelectionVersion] = useState(0)
  const reader = useRef<AbortController | null>(null), detail = useRef<AbortController | null>(null)
  const canLeave = useRef<(discardConfirmed?: boolean) => boolean>(() => true)
  const removed = useRef(new Set<string>())
  const selectedTarget = useRef<string | null>(null)
  const [publishNotice, setPublishNotice] = useState('')
  const [saveNotice, setSaveNotice] = useState<{ title: string; detail: string } | null>(null)
  const [completedPublication, setCompletedPublication] = useState<Product | null>(null), [focusAfterPublication, setFocusAfterPublication] = useState<string | null>(null)
  const productButtons = useRef(new Map<string, HTMLButtonElement>())
  const publicationCallback = useRef(onPublicationComplete), currentActive = useRef(active)
  const publicationFocusOwner = useRef<{ id: string; node: Element | null } | null>(null)
  useEffect(() => { publicationCallback.current = onPublicationComplete }, [onPublicationComplete])
  useEffect(() => { currentActive.current = active; if (!active) setFocusAfterPublication(null) }, [active])
  function cancelPublicationCompletion() { setCompletedPublication(null); setFocusAfterPublication(null); publicationFocusOwner.current = null }
  type Removal = { product: Product; body: { client_request_id: string; expected_version: number } }
  const [removalTarget, setRemovalTarget] = useState<Product | null>(null)
  const [removalPending, setRemovalPending] = useState<Removal | null>(null)
  const [removing, setRemoving] = useState(false), [removalStale, setRemovalStale] = useState(false)
  const [removalError, setRemovalError] = useState(''), [removalNotice, setRemovalNotice] = useState(''), [removalEvent, setRemovalEvent] = useState('')
  const removalWrite = useRef<AbortController | null>(null), removalRead = useRef<AbortController | null>(null)
  useEffect(() => {
    if (!active || role !== 'catalog_manager') { removalWrite.current?.abort(); removalWrite.current = null; removalRead.current?.abort(); removalRead.current = null; setRemoving(false); setRemovalTarget(null) }
    if (role !== 'catalog_manager') { setRemovalPending(null); setRemovalError(''); setRemovalNotice('') }
    return () => { removalWrite.current?.abort(); removalRead.current?.abort() }
  }, [active, role])
  useEffect(() => {
    const protect = (event: BeforeUnloadEvent) => { if (removalPending) { event.preventDefault(); event.returnValue = '' } }
    window.addEventListener('beforeunload', protect)
    return () => window.removeEventListener('beforeunload', protect)
  }, [removalPending])
  const visibleProducts = page.items.filter(p => `${p.name} ${p.sku}`.toLowerCase().includes(filter.toLowerCase()))
  const selectedMatches = !!selected && visibleProducts.some(p => p.product_id === selected.product_id)
  const displayedProducts = selected && !selectedMatches ? [selected, ...visibleProducts] : visibleProducts
  usePageContext('merchant', { selection: selected ? [{ kind: 'product', id: selected.product_id, label: selected.name }] : [], candidates: visibleProducts.map(item => ({ kind: 'product', id: item.product_id, label: item.name })), truncated: page.has_more, filters: filter ? { query: filter } : {} }, active)
  const load = useCallback(async (cursor?: string | null) => {
    reader.current?.abort(); const control = new AbortController(); reader.current = control
    setLoading(true); setError('')
    try { const next = await api.products(cursor, control.signal)
      if (!control.signal.aborted) setPage(old => ({ ...next, items: (cursor ? merge(old.items, next.items, p => p.product_id) : next.items).filter(p => !removed.current.has(p.product_id.toLowerCase())) }))
    } catch (cause) { if (!control.signal.aborted) setError(failure(cause)) }
    finally { if (!control.signal.aborted) setLoading(false) }
  }, [api])
  useEffect(() => { void load(); return () => { reader.current?.abort(); detail.current?.abort() } }, [load])
  const choose = useCallback(async (id: string | null, discardConfirmed = false) => {
    if (removalPending || removing || id && removed.current.has(id.toLowerCase())) return
    if (!canLeave.current(discardConfirmed)) return
    setEditorEntry(v => v + 1); setRevealTarget(id); setEntryRole(role); setDetailEntranceConsumed(false)
    setCompletedPublication(null); setFocusAfterPublication(null); publicationFocusOwner.current = null
    detail.current?.abort(); const control = new AbortController(); detail.current = control
    setError(''); setPublishNotice(''); setSaveNotice(null)
    if (id === null) { setSelected(null); setExpanded(true); setSelectionVersion(v => v + 1); setSelecting(false); return }
    setSelecting(true)
    const stopEntranceWatch = watchPendingEditorEntry(control.signal, workspace.current, () => setDetailEntranceConsumed(true))
    try { const product = await api.product(id, control.signal)
      // Native showModal and the intentional landmark focus belong to the next phase.
      stopEntranceWatch()
      if (!control.signal.aborted && canLeave.current(true)) { setSelected(product); setExpanded(true); setSelectionVersion(v => v + 1) }
    }
    catch (cause) { if (!control.signal.aborted) setError(failure(cause)) }
    finally { stopEntranceWatch(); if (!control.signal.aborted) setSelecting(false) }
  }, [api, removalPending, removing, role])
  useEffect(() => {
    if (!active || !initialProductId || removalPending || removing) return
    const target = `${initialProductId}:${initialProductRequest ?? ''}`
    if (selectedTarget.current === target) return
    selectedTarget.current = target; editorOpener.current = null; void choose(initialProductId)
  }, [active, initialProductId, initialProductRequest, removalPending, removing, choose])
  function saved(product: Product, operation?: Operation, replayed = false) {
    if (removed.current.has(product.product_id.toLowerCase())) return
    detail.current?.abort(); setSelecting(false)
    cancelPublicationCompletion()
    setSelected(product)
    setPage(old => ({ ...old, items: merge(old.items, [product], p => p.product_id) }))
    const verified = operation === 'publish' && product.status === 'active' && !product.has_unpublished_changes && product.published_revision === product.draft_revision
    setPublishNotice(verified ? '商品修改成功，已发布到商城。' : operation === 'publish' ? '原发布请求已处理，商品已有新的修改，请核对当前状态。' : '')
    const notices = {
      create: { title: '草稿创建成功', detail: '商品已保存为工作草稿，尚未发布到商城。' },
      update: { title: '草稿保存成功', detail: '本次修改已保存为工作草稿，尚未发布到商城。' },
      unpublish: { title: '商品下架成功', detail: '商品已下架，顾客暂时无法继续浏览和购买。' },
      archive: { title: '商品归档成功', detail: '商品已归档，不能再次编辑或上架。' },
    }
    const notice = operation && operation !== 'publish' ? notices[operation] : null
    setSaveNotice(notice && operation ? replayed ? {
      title: `原${{ create: '草稿创建', update: '草稿保存', unpublish: '下架', archive: '归档', publish: '发布' }[operation]}操作已确认`,
      detail: `原${operations[operation]}请求已确认，请以当前商品状态为准。`,
    } : notice : null)
    if (verified) {
      notifyProductPublished(product.product_id)
      setCompletedPublication(product)
      void load()
      onPublished?.(product)
    }
  }
  useEffect(() => {
    if (!completedPublication) return
    const timer = setTimeout(() => {
      setExpanded(false); setPublishNotice(''); setCompletedPublication(null)
      setFocusAfterPublication(currentActive.current ? completedPublication.product_id : null)
      publicationCallback.current?.(completedPublication)
    }, 1500)
    return () => clearTimeout(timer)
  }, [completedPublication])
  useEffect(() => {
    if (!active || expanded || !focusAfterPublication) return
    if (publicationFocusOwner.current?.id !== focusAfterPublication) publicationFocusOwner.current = { id: focusAfterPublication, node: document.activeElement }
    if (loading) return
    const frame = requestAnimationFrame(() => {
      setFocusAfterPublication(null)
      if (document.querySelector('dialog[open], [role="dialog"][aria-modal="true"]')) return
      const focused = document.activeElement
      if (focused?.matches('input,textarea,select,[contenteditable="true"]')) return
      if (focused !== document.body && focused !== publicationFocusOwner.current?.node && focused !== editorOpener.current) return
      const target = productButtons.current.get(focusAfterPublication)
      if (!target?.isConnected) return
      target.scrollIntoView?.({ block: 'center', behavior: 'smooth' }); target.focus({ preventScroll: true })
    })
    return () => cancelAnimationFrame(frame)
  }, [active, expanded, focusAfterPublication, loading, page.items])
  function openRemoval(product: Product) {
    if (role !== 'catalog_manager' || removing || selecting || removalPending || !canLeave.current()) return
    cancelPublicationCompletion()
    setRemovalTarget(product); setRemovalStale(false); setRemovalError(''); setRemovalNotice('')
  }
  async function refreshRemoval() {
    if (!removalTarget || removing || removalPending) return
    const controller = new AbortController(); removalRead.current?.abort(); removalRead.current = controller
    setRemoving(true); setRemovalError('')
    try {
      const current = await api.product(removalTarget.product_id, controller.signal)
      if (!controller.signal.aborted) { setRemovalTarget(current); setRemovalStale(false) }
    } catch (cause) { if (!controller.signal.aborted) setRemovalError(failure(cause)) }
    finally { if (!controller.signal.aborted) setRemoving(false) }
  }
  async function submitRemoval() {
    if (!removalTarget || role !== 'catalog_manager' || !active || removalWrite.current || removing || removalStale) return
    const request = removalPending ?? { product: removalTarget, body: { client_request_id: crypto.randomUUID(), expected_version: removalTarget.version } }
    const controller = new AbortController(); removalWrite.current = controller
    setRemovalPending(request); setRemoving(true); setRemovalError('')
    try {
      await api.removeProduct(request.product.product_id, request.body, controller.signal)
      if (controller.signal.aborted) return
      const id = request.product.product_id.toLowerCase()
      removed.current.add(id); reader.current?.abort(); detail.current?.abort()
      setSelecting(false); setSelected(old => old?.product_id.toLowerCase() === id ? undefined : old)
      setPage(old => ({ ...old, items: old.items.filter(p => p.product_id.toLowerCase() !== id) }))
      setRemovalPending(null); setRemovalTarget(null)
      setRemovalEvent(request.body.client_request_id)
      setRemovalNotice(`商品“${request.product.name}”已删除，历史订单与售后记录已保留。`)
      await load()
      queueMicrotask(() => { if (!document.querySelector('dialog[open]')) document.getElementById('merchant-product-title')?.focus({ preventScroll: true }) })
    } catch (cause) {
      if (!controller.signal.aborted) {
        setRemovalError(failure(cause))
        if (definitivePurchaseFailure(cause)) { setRemovalPending(null); setRemovalStale(true) }
      }
    } finally { if (removalWrite.current === controller) { removalWrite.current = null; if (!controller.signal.aborted) setRemoving(false) } }
  }
  const revealKey = `${selectionVersion}:${selected ? `${selected.product_id}:${selected.version}` : 'new'}`
  const matchingReveal = selected?.product_id === revealTarget && editorReveal?.key === revealKey
  const reveal = useProposalAutoReveal({
    proposalId: selected && expanded && revealTarget ? `editor:${editorEntry}:${revealTarget}` : undefined,
    ready: !detailEntranceConsumed && !selecting && !!matchingReveal && !!editorReveal?.ready,
    enabled: active && expanded && role === entryRole && !error && !editorBusy && !removing && !removalPending && !completedPublication
      && (selected?.product_id !== revealTarget || selected?.status !== 'archived') && (!matchingReveal || !!editorReveal?.enabled),
    entrySelector: '.catalog-editor-content', startAtTop: true,
  })
  const selectionKey = selected === undefined ? 'none' : selected === null ? 'new' : selected.product_id
  useEffect(() => {
    if (!active || !expanded || selectionKey === 'none') return
    const previousFocus = document.activeElement
    const frame = requestAnimationFrame(() => {
      const panel = editorPanel.current
      if (document.activeElement !== previousFocus && document.activeElement !== document.body) return
      if (panel?.contains(document.activeElement) && document.activeElement !== panel) return
      panel?.focus({ preventScroll: true })
    })
    return () => cancelAnimationFrame(frame)
  }, [active, expanded, selectionKey, selectionVersion])
  function closeEditor() {
    if (selecting || removing || removalPending || !canLeave.current(true)) return
    cancelPublicationCompletion()
    setExpanded(false)
    const trigger = editorOpener.current
    queueMicrotask(() => {
      if (!document.querySelector('dialog[open]')) (trigger?.isConnected ? trigger : document.getElementById('merchant-product-title'))?.focus({ preventScroll: true })
    })
  }
  const editor = selected === undefined ? null : <div ref={editorPanel} className="catalog-editor-content" id={`${editorId}-${selectionKey}`} hidden={!expanded} tabIndex={-1}>
    <Editor key={revealKey} revealKey={revealKey} reveal={reveal} onRevealState={setEditorReveal} product={selected} api={api} role={role} saved={saved} onMutationStart={() => setSaveNotice(null)} canLeave={canLeave} selecting={selecting || removing || !!removalPending || !!completedPublication} onActivity={setEditorBusy}
      reload={() => { if (selected) void choose(selected.product_id, true) }} />
  </div>
  return <main ref={workspace} className="commerce-main merchant-workspace">
    {!expanded && publishNotice && <p role="status" className="catalog-notice">{publishNotice}</p>}
    <div className="commerce-heading"><div><h1 id="merchant-product-title" tabIndex={-1}>商品管理</h1><p>保存工作草稿，确认后发布给顾客。</p></div>
      <button className="primary" disabled={removing || !!removalPending} onClick={event => { editorOpener.current = event.currentTarget; if (selected === null && !expanded) setExpanded(true); else void choose(null) }}><span aria-hidden="true">＋</span>新建商品</button></div>
    {!expanded && error && <p role="alert" className="safe-error">{error}</p>}
    {removalNotice && <SuccessNotice eventKey={`catalog-remove:${removalEvent}`} title="商品删除成功" detail={removalNotice} />}
    {removalPending && !removalTarget && <div className="catalog-notice"><p>商品删除结果尚未确认，已保留原请求。</p><button disabled={removing} onClick={() => { setRemovalTarget(removalPending.product); setRemovalStale(false) }}>核对并重试原删除</button></div>}
      <section className="commerce-card catalog-list" aria-label="商家商品列表">
        <div className="card-title"><h2>商品</h2><button className="subtle" disabled={loading} onClick={() => void load()}>刷新</button></div>
        <label className="catalog-filter">筛选已加载商品<input value={filter} onChange={e => setFilter(e.target.value)} placeholder="名称或 SKU" /></label>
        <div className="catalog-rows" aria-busy={loading}>
          {selected === null && !expanded && <button type="button" className="subtle" onClick={event => { editorOpener.current = event.currentTarget; setExpanded(true) }}>继续编辑新商品草稿</button>}
          {selecting && <p role="status" className="commerce-empty">正在读取商品详情…</p>}
          {displayedProducts.map(p =>
            <div key={p.product_id} className="catalog-product-entry"><button ref={node => { if (node) productButtons.current.set(p.product_id, node); else productButtons.current.delete(p.product_id) }} className={`catalog-row ${selected?.product_id === p.product_id ? 'selected' : ''}`}
              disabled={removing || !!removalPending}
              aria-label={`管理商品 · ${p.name} · SKU: ${p.sku}`} aria-haspopup="dialog" aria-pressed={selected?.product_id === p.product_id} aria-expanded={expanded && selected?.product_id === p.product_id} aria-controls={`${editorId}-${p.product_id}`} onClick={event => { editorOpener.current = event.currentTarget; if (selected?.product_id === p.product_id) { if (expanded) closeEditor(); else { cancelPublicationCompletion(); setEditorEntry(v => v + 1); setRevealTarget(p.product_id); setEntryRole(role); setDetailEntranceConsumed(false); setExpanded(true) } } else void choose(p.product_id) }}>
              <span className="catalog-thumbnail">{p.images?.[0] ? <ProductPhoto image={p.images[0]} /> : <Icon name="product" />}</span>
              <span className="catalog-product-copy"><strong>{p.name}</strong><small>SKU: {p.sku} · {categoryLabels[p.category]}</small></span>
              <span className="catalog-row-price">{money(p.price_minor, p.currency)}<small>{p.has_unpublished_changes ? '待发布售价' : '已保存售价'}</small></span>
              <span className={`catalog-badge ${p.status}`}>{labels[p.status]}</span>
            </button>{role === 'catalog_manager' && <button type="button" className="catalog-delete" disabled={loading || selecting || removing || !!removalPending} aria-label={`删除商品 · ${p.name}`} onClick={() => openRemoval(p)}>删除</button>}
              {selected?.product_id === p.product_id && !selectedMatches && <p className="catalog-selection-note">当前编辑的商品已保留在列表中。</p>}
            </div>)}
          {!loading && !page.items.length && <p className="commerce-empty">还没有商品，先创建第一份草稿。</p>}
          {loading && <p role="status" className="commerce-empty">正在读取商品…</p>}
        </div>
        {page.has_more && <button className="subtle" disabled={loading} onClick={() => void load(page.next_cursor)}>加载更多商品</button>}
      </section>
    {selected !== undefined && <AftersaleDialog open={active && expanded} busy={editorBusy || selecting || removing || !!removalPending} heading="商品编辑" onClose={closeEditor}>
      {expanded && saveNotice && <SuccessNotice {...saveNotice} eventKey={`catalog-save:${selected?.product_id}:${selected?.version}:${saveNotice.title}`} />}
      {expanded && publishNotice && (completedPublication ? <SuccessNotice eventKey={`publish:${completedPublication.product_id}:${completedPublication.published_revision}`} title="发布成功" detail={publishNotice} /> : <p role="status" className="catalog-notice">{publishNotice}</p>)}
      {expanded && error && <p role="alert" className="safe-error">{error}</p>}
      {editor}
    </AftersaleDialog>}
    {removalTarget && active && role === 'catalog_manager' && <AftersaleDialog open busy={removing} heading="删除商品" onClose={() => { if (!removing) { removalRead.current?.abort(); setRemovalTarget(null) } }}>
      <h3>确认删除这件商品？</h3>
      <div className="merchant-delete-product">{removalTarget.images?.[0] && <ProductPhoto image={removalTarget.images[0]} />}<div><strong>{removalTarget.name}</strong><p>SKU：{removalTarget.sku}</p><p>{labels[removalTarget.status]} · 当前保存售价 {money(removalTarget.price_minor, removalTarget.currency)}</p></div></div>
      <p>删除后商品会下架并从商品列表移除，不能再次编辑或上架。历史订单、售后、商品图片和库存记录继续保留。</p>
      {removalPending && <p className="catalog-notice">上次删除结果尚未确认，重试将核对原请求，不会重复删除。</p>}
      {removalError && <p role="alert" className="safe-error">{removalError}</p>}
      <div className="editor-actions"><button type="button" disabled={removing} onClick={() => { removalRead.current?.abort(); setRemovalTarget(null) }}>取消</button>
        {removalStale && <button type="button" disabled={removing} onClick={() => void refreshRemoval()}>重新读取商品</button>}
        <button type="button" className="primary" disabled={removing || removalStale} onClick={event => { if (event.detail <= 1) void submitRemoval() }}>{removalPending ? '核对并重试原删除' : '确认删除商品'}</button></div>
    </AftersaleDialog>}
  </main>
}

function Editor({ product, api, role, saved, onMutationStart, canLeave, selecting, reload, onActivity, revealKey, reveal, onRevealState }: { revealKey: string; reveal: ReturnType<typeof useProposalAutoReveal>; onRevealState: (state: EditorRevealState) => void; product: Product | null; api: CommerceApi; role: Exclude<Role, null>
  saved: (product: Product, operation?: Operation, replayed?: boolean) => void; onMutationStart: () => void; canLeave: React.RefObject<(discardConfirmed?: boolean) => boolean>; selecting: boolean; reload: () => void; onActivity: (value: boolean) => void }) {
  const [form, setForm] = useState({ name: product?.name ?? '', sku: product?.sku ?? '', description: product?.description ?? '',
    price: String(product?.price_minor ?? 0), currency: product?.currency ?? 'CNY', category: product?.category ?? 'other' as ProductCategory })
  const [tab, setTab] = useState<'content' | 'audit'>('content'), [error, setError] = useState('')
  const [images, setImages] = useState(product?.images ?? [])
  const [specifications, setSpecifications] = useState(() => specificationForm(product?.specifications))
  const [imageActivity, setImageActivity] = useState(false), imageLock = useRef(false)
  const [inventoryActivity, setInventoryActivity] = useState(false), inventoryLock = useRef(false)
  const onInventoryActivity = useCallback((value: boolean) => { inventoryLock.current = value; setInventoryActivity(value) }, [])
  const onImageActivity = useCallback((value: boolean) => { imageLock.current = value; setImageActivity(value) }, [])
  const [pending, setPending] = useState<{ op: Operation; body: Record<string, unknown> } | null>(null)
  const [busy, setBusy] = useState(false), lock = useRef(false)
  useEffect(() => { onActivity(busy || !!pending || imageActivity || inventoryActivity); return () => onActivity(false) }, [busy, pending, imageActivity, inventoryActivity, onActivity])
  const [published, setPublished] = useState<(PublishedProduct & { description: string }) | null>(null)
  const [publishedError, setPublishedError] = useState('')
  const [conflict, setConflict] = useState(false)
  const dirty = (product ? form.name !== product.name || form.description !== product.description || form.price !== String(product.price_minor) || form.currency !== product.currency || form.category !== product.category
    : !!(form.name || form.sku || form.description || form.price !== '0' || form.category !== 'other')) || JSON.stringify(images) !== JSON.stringify(product?.images ?? [])
    || JSON.stringify(specifications) !== JSON.stringify(specificationForm(product?.specifications))
  useEffect(() => {
    canLeave.current = (discardConfirmed = false) => {
      if (lock.current || imageLock.current || inventoryLock.current || pending) { setError('请先完成当前请求，确认结果后再切换商品。'); return false }
      return discardConfirmed || !dirty || window.confirm('这件商品有未保存的输入，确定放弃并切换吗？')
    }
    return () => { canLeave.current = () => true }
  }, [canLeave, dirty, pending])
  useEffect(() => {
    const control = new AbortController()
    if (product?.status === 'active') void api.published(product.product_id, control.signal)
      .then(p => { if (!control.signal.aborted) setPublished(p) })
      .catch(cause => { if (!control.signal.aborted) setPublishedError(failure(cause)) })
    return () => control.abort()
  }, [api, product])
  useEffect(() => {
    function beforeUnload(event: BeforeUnloadEvent) { if (dirty || pending || imageLock.current || inventoryLock.current) { event.preventDefault(); event.returnValue = '' } }
    window.addEventListener('beforeunload', beforeUnload)
    return () => window.removeEventListener('beforeunload', beforeUnload)
  }, [dirty, pending])
  async function execute(request: { op: Operation; body: Record<string, unknown> }) {
    if (lock.current) return
    lock.current = true; setBusy(true); setPending(request); setError(''); setConflict(false)
    onMutationStart()
    try {
      const result = await api.mutate(request.op, request.body, product?.product_id)
      // A replay is an old receipt; re-read before enabling another versioned edit.
      const current = result.replayed ? await api.product(result.product.product_id) : result.product
      setPending(null)
      saved(current, request.op, result.replayed)
    } catch (cause) {
      setError(failure(cause))
      if (cause instanceof CommerceError && cause.status >= 400 && cause.status < 500) {
        setPending(null); setConflict(cause.code === 'PRODUCT_VERSION_CONFLICT')
      }
    } finally { lock.current = false; setBusy(false) }
  }
  function submit(op: Operation) {
    if (pending || lock.current || imageLock.current || inventoryLock.current || selecting) return
    if (op === 'archive' && !window.confirm('归档后不能再次编辑或上架。确定归档这件商品吗？')) return
    if (op !== 'create' && op !== 'update' && dirty) { setError('请先保存草稿，再执行状态操作。'); return }
    const body: Record<string, unknown> = { client_request_id: crypto.randomUUID(), ...(product ? { expected_version: product.version } : {}) }
    if (op === 'create' || op === 'update') {
      const amount = Number(form.price)
      if (!/^\d+$/.test(form.price) || !Number.isSafeInteger(amount) || amount > 9e12 || !/^[A-Z]{3}$/.test(form.currency)
        || !form.name.trim() || !form.description.trim() || (!product && !form.sku.trim())) { setError('请填写完整商品内容，售价须为非负整数。'); return }
      if (images.some(image => !image.alt.trim())) { setError('请填写每张商品图的说明。'); return }
      try { body.specifications = specificationPayload(specifications) }
      catch (cause) { setError(cause instanceof Error ? cause.message : '请检查商品规格。'); return }
      Object.assign(body, { name: form.name, description: form.description, price_minor: amount, currency: form.currency, category: form.category, images }, !product ? { sku: form.sku } : {})
    }
    void execute({ op, body })
  }
  const revealEnabled = tab === 'content' && !error && !publishedError && !conflict && !busy && !pending && !imageActivity && !inventoryActivity && product?.status !== 'archived'
  const revealReady = !!product && (product.status !== 'active' || published?.product_id === product.product_id)
  useEffect(() => { onRevealState({ key: revealKey, enabled: revealEnabled, ready: revealReady }) }, [onRevealState, revealKey, revealEnabled, revealReady])
  const editable = !selecting && !busy && !pending && !imageActivity && !inventoryActivity && product?.status !== 'archived'
  return <section className="commerce-card product-editor" aria-label="商品编辑">
    <div className="card-title product-editor-heading"><div><h2>{product?.name ?? '新建商品'}</h2><p className="muted">{product ? `版本 ${product.version} · ${labels[product.status]}` : '保存后生成商品标识'}</p></div></div>
    <div className="commerce-tabs"><button disabled={imageActivity} aria-pressed={tab === 'content'} onClick={() => setTab('content')}>商品内容</button>
      {product && <button disabled={imageActivity} aria-pressed={tab === 'audit'} onClick={() => setTab('audit')}>操作记录</button>}</div>
    {tab === 'audit' && product ? <AuditList api={api} id={product.product_id} /> : <>
      {product?.has_unpublished_changes && <p className="catalog-notice">{product.status === 'active' ? '有未发布修改，顾客仍看到上一版内容。' : '商品尚未上架，顾客暂时不可见。'}</p>}
      <form className="product-form" onSubmit={e => { e.preventDefault(); submit(product ? 'update' : 'create') }}>
        <label>商品名称<input value={form.name} disabled={!editable} maxLength={200} required onChange={e => setForm({ ...form, name: e.target.value })} /></label>
        <label>SKU<input value={form.sku} disabled={!!product || !editable} maxLength={64} required onChange={e => setForm({ ...form, sku: e.target.value })} /></label>
        <label>商品品类<select value={form.category} disabled={!editable} onChange={e => setForm({ ...form, category: e.target.value as ProductCategory })}>
          <option value="digital">数码</option><option value="home">家居</option><option value="daily">生活用品</option><option value="other">其他</option>
        </select></label>
        <div className="form-pair"><label>售价（最小货币单位）<input aria-label="售价（最小货币单位）" value={form.price} disabled={!editable} inputMode="numeric" required onChange={e => setForm({ ...form, price: e.target.value })} /><small>CNY 以分计，29900 表示 299 元</small></label>
          <label>币种<input value={form.currency} disabled={!editable} maxLength={3} pattern="[A-Z]{3}" required onChange={e => setForm({ ...form, currency: e.target.value.toUpperCase() })} /></label></div>
        <label>商品描述<textarea value={form.description} disabled={!editable} maxLength={2000} rows={4} required onChange={e => setForm({ ...form, description: e.target.value })} /></label>
        <SpecificationEditor value={specifications} onChange={setSpecifications} disabled={!editable} />
        <section className="catalog-editor-review" ref={reveal.panelRef}>
          <ProductImages api={api} images={images} disabled={!editable} onChange={setImages} onActivity={onImageActivity} />
          {published && <p className="published-price">顾客当前售价 <strong>{money(published.price_minor, published.currency)}</strong> · 顾客当前品类 <strong>{categoryLabels[published.category]}</strong></p>}
          {publishedError && <p className="safe-error">当前发布价格读取失败，请刷新商品后核对。</p>}
          <div className="editor-actions" ref={reveal.actionsRef}><span>待发布售价 <strong>{/^\d+$/.test(form.price) && /^[A-Z]{3}$/.test(form.currency) ? money(Number(form.price), form.currency) : '请检查输入'}</strong> · 待发布品类 <strong>{categoryLabels[form.category]}</strong></span>
            {product?.status !== 'archived' && <button type="submit" className="merchant-product-action" disabled={!editable || (product !== null && !dirty)}>保存草稿</button>}
            {product && role === 'catalog_manager' && product.status !== 'archived' && <>
              <button className="merchant-product-action" type="button" disabled={!editable || dirty || (product.status === 'active' && !product.has_unpublished_changes)} onClick={() => submit('publish')}>{product.status === 'active' ? '发布修改' : '发布商品'}</button>
              {product.status === 'active' && <button type="button" className="merchant-product-action" disabled={!editable || dirty} onClick={() => submit('unpublish')}>下架</button>}
              {product.status === 'draft' && <button type="button" className="subtle" disabled={!editable || dirty} onClick={() => submit('archive')}>归档</button>}
            </>}
          </div>
          <div className="catalog-editor-reveal-space" ref={reveal.revealSpaceRef} aria-hidden="true" />
        </section>
      </form>
    </>}
    {product && <Inventory api={api} productId={product.product_id} role={role} onActivity={onInventoryActivity} disabled={selecting || busy || !!pending || imageActivity} />}
    {error && <p role="alert" className="safe-error">{error}</p>}
    {busy && <p role="status">正在保存，请稍候…</p>}
    {pending && !busy && <button onClick={() => void execute(pending)}>重试原请求</button>}
    {conflict && product && <button disabled={selecting || imageActivity} onClick={reload}>放弃本地输入并读取最新版本</button>}
  </section>
}

function AuditList({ api, id }: { api: CommerceApi; id: string }) {
  const [page, setPage] = useState(empty<Audit>), [busy, setBusy] = useState(false), [error, setError] = useState('')
  const controller = useRef<AbortController | null>(null)
  const load = useCallback(async (cursor?: string | null) => {
    controller.current?.abort(); const control = new AbortController(); controller.current = control
    setBusy(true); setError('')
    try { const next = await api.audit(id, cursor, control.signal)
      if (!control.signal.aborted) setPage(old => ({ ...next, items: cursor ? merge(old.items, next.items, e => e.event_id) : next.items }))
    } catch (cause) { if (!control.signal.aborted) setError(failure(cause)) }
    finally { if (!control.signal.aborted) setBusy(false) }
  }, [api, id])
  useEffect(() => { void load(); return () => controller.current?.abort() }, [load])
  return <div className="catalog-audit" aria-busy={busy}>
    {page.items.map(event => <article key={event.event_id}><h3>{operations[event.operation]} · 版本 {event.version}</h3>
      <p className="muted">{new Date(event.occurred_at).toLocaleString('zh-CN')} · {event.actor_subject}</p>
      <p>{event.before?.name ?? '无商品'} → {event.after.name}</p>
      <p>{event.before ? money(event.before.price_minor, event.before.currency) : '暂无价格'} → {money(event.after.price_minor, event.after.currency)}</p>
      <details><summary>查看变更内容</summary><p>变更前描述：{event.before?.description ?? '无'}</p><p>变更后描述：{event.after.description}</p><p>状态：{event.before ? labels[event.before.status] : '无'} → {labels[event.after.status]}</p>
        <p>图片：{event.before?.images.map(image => image.alt).join('、') || '无'} → {event.after.images.map(image => image.alt).join('、') || '无'}</p></details>
    </article>)}
    {error && <p role="alert" className="safe-error">{error}</p>}
    <button disabled={busy} onClick={() => void load(page.has_more ? page.next_cursor : undefined)}>{page.has_more ? '加载更多操作记录' : '刷新操作记录'}</button>
  </div>
}
