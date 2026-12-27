import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { parseUiContext } from '../api/interaction'
import type { ContextPage, UiContext, UiEntity } from '../api/interaction'
import type { ProductImage } from '../commerce/api'

export interface DiscussionPreview {
  kind: UiEntity['kind']; id: string
  products: { product_id: string; name: string; sku: string; quantity: number; images?: ProductImage[]; unit_price_minor?: number; currency?: string }[]
  amount_minor?: number; currency?: string; amount_label?: string; status?: string
}
export interface PageHints { selection?: UiEntity[]; candidates?: UiEntity[]; truncated?: boolean; filters?: Record<string, string>; previews?: DiscussionPreview[] }
interface ContextValue {
  context: UiContext | null; activePage: ContextPage; activate: (page: ContextPage) => void
  previews: Readonly<Record<string, DiscussionPreview>>
  invalidatePreviews: () => void
  publish: (page: ContextPage, hints: PageHints) => void; clear: () => void
  bind: (page: ContextPage, entity: UiEntity) => void; snapshot: () => UiContext | undefined
  replaceSelection: (page: ContextPage, selection: UiEntity[]) => void
}
const empty: ContextValue = { context: null, activePage: 'agent', previews: {}, invalidatePreviews: () => {}, activate: () => {}, publish: () => {}, clear: () => {}, bind: () => {}, snapshot: () => undefined, replaceSelection: () => {} }
const Context = createContext<ContextValue>(empty)
const selectionKey = (items: UiEntity[]) => JSON.stringify(items.map(item => `${item.kind}:${item.id.toLowerCase()}`))
const clean = (value: string, max: number) => Array.from(value.replace(/\p{C}/gu, '')).slice(0, max).join('')
function bounded(page: ContextPage, hints: PageHints): UiContext {
  const unique = (items: UiEntity[] = []) => [...new Map(items.map(item => [`${item.kind}:${item.id.toLowerCase()}`, { ...item, ...(item.label ? { label: clean(item.label, 200) } : {}) }])).values()]
  const selection = unique(hints.selection), candidates = unique(hints.candidates)
  const filters = Object.fromEntries(Object.entries(hints.filters ?? {}).filter(([key]) => ['query', 'category', 'status', 'currency', 'min_price', 'max_price'].includes(key)).map(([key, value]) => [key, clean(value, 128)]))
  const context: UiContext = { version: 1, page, selection: selection.slice(0, 8), candidates: candidates.slice(0, 20), candidates_prefix: true, filters, truncated: !!hints.truncated || selection.length > 8 || candidates.length > 20 }
  while (new TextEncoder().encode(JSON.stringify(context)).length > 7750) {
    context.truncated = true
    if (context.candidates.length) context.candidates.pop()
    else if (Object.keys(context.filters).length) delete context.filters[Object.keys(context.filters).at(-1)!]
    else { for (const entity of context.selection) if (entity.label) entity.label = clean(entity.label, Math.floor(Array.from(entity.label).length / 2)) }
  }
  return parseUiContext(context)
}
function freezeSnapshot(context: UiContext): UiContext {
  const copy = structuredClone(context)
  copy.selection.forEach(Object.freeze); copy.candidates.forEach(Object.freeze)
  Object.freeze(copy.selection); Object.freeze(copy.candidates); Object.freeze(copy.filters)
  return Object.freeze(copy)
}

/** Owned by the authenticated workspace. Business hints stay in memory only. */
export function UiContextProvider({ children, initialPage = 'agent' }: { children: ReactNode; initialPage?: ContextPage }) {
  const [activePage, setActivePage] = useState(initialPage), [context, setContext] = useState<UiContext | null>(null)
  const [previews, setPreviews] = useState<Record<string, DiscussionPreview>>({})
  const invalidatePreviews = useCallback(() => setPreviews({}), [])
  const active = useRef(initialPage), latest = useRef<UiContext | null>(null)
  const publishedSelections = useRef(new Map<ContextPage, string>())
  const selectionEdits = useRef(new Map<ContextPage, { source: string; selection: UiEntity[] }>())
  const activate = useCallback((page: ContextPage) => { active.current = page; setActivePage(page) }, [])
  const update = useCallback((value: UiContext | null) => {
    if (JSON.stringify(latest.current) === JSON.stringify(value)) return
    latest.current = value; setContext(value)
  }, [])
  const publish = useCallback((page: ContextPage, hints: PageHints) => {
    if (active.current !== page || page === 'agent' || document.visibilityState === 'hidden') return
    // Browsing does not attach a page list or its filters to the assistant.
    let next = bounded(page, { selection: hints.selection })
    const source = selectionKey(next.selection), edit = selectionEdits.current.get(page)
    publishedSelections.current.set(page, source)
    // Navigation or a price refresh must not undo an explicit composer edit.
    // A genuinely different source selection is a new user action and wins.
    if (edit?.source === source) next = bounded(page, { ...next, selection: edit.selection })
    else selectionEdits.current.delete(page)
    if (!next.selection.length && !next.candidates.length && !Object.keys(next.filters).length && latest.current?.selection.length) return
    const selected = next.selection
    setPreviews(old => {
      const supplied = new Map((hints.previews ?? []).map(value => [`${value.kind}:${value.id.toLowerCase()}`, value]))
      const details = Object.fromEntries(selected.flatMap(entity => {
        const key = `${entity.kind}:${entity.id.toLowerCase()}`, value = hints.previews !== undefined ? supplied.get(key) : old[key]
        return value ? [[key, { ...value, products: value.products.slice(0, 50) }]] : []
      }))
      return JSON.stringify(old) === JSON.stringify(details) ? old : details
    })
    update(next)
  }, [update])
  const replaceSelection = useCallback((page: ContextPage, selection: UiEntity[]) => {
    const current = latest.current?.page === page ? latest.current : bounded(page, {})
    const next = bounded(page, { ...current, selection })
    selectionEdits.current.set(page, { source: publishedSelections.current.get(page) ?? '[]', selection: next.selection })
    update(next)
  }, [update])
  const bind = useCallback((page: ContextPage, entity: UiEntity) => {
    const next = bounded(page, { selection: [entity] })
    selectionEdits.current.set(page, { source: publishedSelections.current.get(page) ?? '[]', selection: next.selection })
    update(next)
  }, [update])
  const clear = useCallback(() => {
    // Hidden business pages retain their source selection. Suppress each one so
    // returning to a page cannot reattach objects cleared in the composer.
    const pages = new Set([...publishedSelections.current.keys(), ...selectionEdits.current.keys()])
    if (latest.current) pages.add(latest.current.page)
    for (const page of pages) selectionEdits.current.set(page, {
      source: publishedSelections.current.get(page) ?? selectionEdits.current.get(page)?.source ?? '[]', selection: [],
    })
    update(null)
    setPreviews({})
  }, [update])
  const snapshot = useCallback(() => latest.current?.selection.length ? freezeSnapshot(latest.current) : undefined, [])
  const value = useMemo(() => ({ activePage, context, previews, invalidatePreviews, activate, publish, bind, clear, snapshot, replaceSelection }), [activePage, context, previews, invalidatePreviews, activate, publish, bind, clear, snapshot, replaceSelection])
  return <Context.Provider value={value}>{children}</Context.Provider>
}
export function useUiContext() { return useContext(Context) }
export function usePageContext(page: ContextPage, hints: PageHints, enabled = true) {
  const { activePage, publish } = useUiContext()
  const serialized = JSON.stringify(hints)
  useEffect(() => { if (enabled && activePage === page) publish(page, JSON.parse(serialized) as PageHints) }, [enabled, page, activePage, publish, serialized])
}
