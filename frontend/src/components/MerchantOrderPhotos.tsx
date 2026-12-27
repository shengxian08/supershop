import { Children, cloneElement, createContext, isValidElement, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import type { ComponentPropsWithoutRef, ReactElement, ReactNode } from 'react'
import type { ExtraProps } from 'react-markdown'
import type { FulfillmentApi, MerchantOrderSummary } from '../commerce/fulfillmentApi'
import { ProductThumbnail } from '../commerce/ProductPhoto'
import { confirmedAccessDenied } from '../commerce/api'
import { displayProductName } from './resultFormatting'

type OrdersApi = Pick<FulfillmentApi, 'orders'>
type OrderPhotos = ReadonlyMap<string, MerchantOrderSummary>
type PhotoSource = { load: (orderNos: string[]) => Promise<OrderPhotos>; abort: () => void }
type AstNode = { type: string; value?: string; tagName?: string; children?: AstNode[] }
const SourceContext = createContext<PhotoSource | null>(null)
const RowsContext = createContext<{ orderColumn: number; productColumn: number; orders: OrderPhotos } | null>(null)
const emptyOrders: OrderPhotos = new Map()

/** Shared actor-scoped queue summaries, without addresses or private detail reads. */
export function useMerchantOrders(orderNos: string[]): OrderPhotos {
  const source = useContext(SourceContext), referenceKey = JSON.stringify(orderNos)
  const [result, setResult] = useState<{ source: PhotoSource; key: string; orders: OrderPhotos } | null>(null)
  useEffect(() => {
    if (!source || referenceKey === '[]') return
    let live = true
    void source.load(JSON.parse(referenceKey) as string[]).then(orders => {
      if (live) setResult({ source, key: referenceKey, orders })
    }).catch(() => { /* Retain server-owned candidate identity if summaries cannot be read. */ })
    return () => { live = false }
  }, [source, referenceKey])
  return source && result?.source === source && result.key === referenceKey ? result.orders : emptyOrders
}

async function findOrders(api: OrdersApi, orderNos: string[], signal: AbortSignal): Promise<OrderPhotos> {
  const wanted = new Set(orderNos), result = new Map<string, MerchantOrderSummary>(), ambiguous = new Set<string>()
  const cursors = new Set<string>()
  let cursor: string | null = null
  for (let page = 0; page < 5; page++) {
    if (signal.aborted) throw new DOMException('Aborted', 'AbortError')
    const value = await api.orders(cursor, signal)
    if (signal.aborted) throw new DOMException('Aborted', 'AbortError')
    for (const order of value.items) if (wanted.has(order.order_no) && !ambiguous.has(order.order_no)) {
      const previous = result.get(order.order_no)
      if (previous && previous.order_id !== order.order_id) { result.delete(order.order_no); ambiguous.add(order.order_no) }
      else result.set(order.order_no, order)
    }
    if ([...wanted].every(no => result.has(no) || ambiguous.has(no)) || !value.has_more || !value.next_cursor || cursors.has(value.next_cursor)) break
    cursors.add(value.next_cursor); cursor = value.next_cursor
  }
  return result
}

function photoSource(api: OrdersApi, denied: () => void): PhotoSource {
  const batches = new Map<string, Promise<OrderPhotos>>(), controllers = new Set<AbortController>()
  let revoked = false
  return {
    load(orderNos) {
      if (revoked) return Promise.resolve(emptyOrders)
      const references = [...new Set(orderNos)].sort(), key = JSON.stringify(references)
      const cached = batches.get(key)
      if (cached) return cached
      if (batches.size >= 32) { const first = batches.keys().next().value; if (first !== undefined) batches.delete(first) }
      const controller = new AbortController(); controllers.add(controller)
      const pending = findOrders(api, references, controller.signal).catch(cause => {
        if (!controller.signal.aborted && !revoked && confirmedAccessDenied(cause)) {
          revoked = true; controllers.forEach(value => value.abort()); batches.clear(); denied()
        }
        throw cause
      }).finally(() => controllers.delete(controller))
      batches.set(key, pending)
      return pending
    },
    abort() { controllers.forEach(controller => controller.abort()); controllers.clear(); batches.clear() },
  }
}

/** Images are available only inside the current, verified merchant workspace. */
export function MerchantOrderPhotosProvider({ api, enabled, children, onForbidden }: { api: OrdersApi; enabled: boolean; children: ReactNode; onForbidden?: () => void }) {
  const current = useRef<PhotoSource | null>(null), [denied, setDenied] = useState<PhotoSource | null>(null)
  const source = useMemo(() => {
    if (!enabled) return null
    const scope: PhotoSource = photoSource(api, () => {
      if (current.current !== scope) return
      setDenied(scope); onForbidden?.()
    })
    return scope
  }, [api, enabled, onForbidden])
  useLayoutEffect(() => {
    current.current = source
    return () => { if (current.current === source) current.current = null; source?.abort() }
  }, [source])
  return <SourceContext.Provider value={denied === source ? null : source}>{children}</SourceContext.Provider>
}

const elements = (node?: AstNode) => (node?.children ?? []).filter(child => child.type === 'element')
const plainText = (node?: AstNode): string => node?.type === 'text' ? node.value ?? '' : (node?.children ?? []).map(plainText).join('')
function columns(node?: AstNode) {
  const head = elements(node).find(child => child.tagName === 'thead')
  const headers = elements(elements(head).find(child => child.tagName === 'tr')).map(cell => plainText(cell).trim())
  const orderColumns = headers.flatMap((header, i) => ['订单号', '订单编号'].includes(header) ? [i] : [])
  const productColumns = headers.flatMap((header, i) => ['商品', '商品信息', '商品明细', '商品及数量'].includes(header) ? [i] : [])
  if (orderColumns.length !== 1 || productColumns.length !== 1) return null
  const orderColumn = orderColumns[0], productColumn = productColumns[0]
  const orderNos = [...new Set(elements(node).filter(child => child.tagName === 'tbody').flatMap(body => elements(body)
    .filter(row => row.tagName === 'tr').map(row => plainText(elements(row)[orderColumn]).trim())))]
    .filter(no => no.length > 0 && no.length <= 100).slice(0, 100)
  return orderNos.length ? { orderColumn, productColumn, orderNos } : null
}

export function matchesDispatchCandidateTable(node: unknown, orderNos: string[]) {
  const table = node as AstNode | undefined, head = elements(table).find(child => child.tagName === 'thead')
  const headers = elements(elements(head).find(child => child.tagName === 'tr')).map(cell => plainText(cell).trim())
  const orderColumn = headers.findIndex(header => ['订单号', '订单编号'].includes(header))
  if (orderColumn < 0 || headers.some(header => /错误|失败|原因|异常/.test(header))) return false
  const references = elements(table).filter(child => child.tagName === 'tbody').flatMap(body => elements(body).filter(row => row.tagName === 'tr').map(row => plainText(elements(row)[orderColumn]).trim()))
  return orderNos.length > 0 && references.length === orderNos.length && new Set(references).size === references.length && references.every(no => orderNos.includes(no))
}

export function MerchantOrderPhotoTable({ node, children, ...props }: ExtraProps & ComponentPropsWithoutRef<'table'>) {
  const source = useContext(SourceContext), table = useRef<HTMLTableElement>(null)
  const descriptor = columns(node)
  const referenceKey = JSON.stringify(descriptor?.orderNos ?? [])
  const orderNos = useMemo<string[]>(() => JSON.parse(referenceKey) as string[], [referenceKey])
  const [result, setResult] = useState<{ source: PhotoSource; referenceKey: string; orders: OrderPhotos } | null>(null)
  useEffect(() => {
    if (!source || !orderNos.length) return
    let live = true, requested = false
    const disclosure = table.current?.closest('details')
    const load = () => {
      if (requested || disclosure && !disclosure.open) return
      requested = true
      void source.load(orderNos).then(orders => { if (live) setResult({ source, referenceKey, orders }) }).catch(() => { /* Keep original text when images cannot be verified. */ })
    }
    load(); disclosure?.addEventListener('toggle', load)
    return () => { live = false; disclosure?.removeEventListener('toggle', load) }
  }, [source, orderNos, referenceKey])
  const orders = source && result?.source === source && result.referenceKey === referenceKey ? result.orders : emptyOrders
  const orderColumn = descriptor?.orderColumn, productColumn = descriptor?.productColumn
  const rows = useMemo(() => orderColumn !== undefined && productColumn !== undefined ? { orderColumn, productColumn, orders } : null, [orderColumn, productColumn, orders])
  return <div className="answer-table-scroll" tabIndex={0} role="region" aria-label="回答表格，可横向滚动">
    <RowsContext.Provider value={rows}><table {...props} ref={table}>{children}</table></RowsContext.Provider>
  </div>
}

export function MerchantOrderPhotoRow({ node, children, ...props }: ExtraProps & ComponentPropsWithoutRef<'tr'>) {
  const source = useContext(SourceContext), context = useContext(RowsContext)
  const cells = elements(node), orderNo = context ? plainText(cells[context.orderColumn]).trim() : ''
  const order = source && cells.every(cell => cell.tagName === 'td') ? context?.orders.get(orderNo) : undefined
  const lines = order?.items
  if (!lines?.length || !context) return <tr {...props}>{children}</tr>
  let column = -1
  return <tr {...props}>{Children.map(children, child => {
    if (!isValidElement(child) || child.type !== 'td') return child
    column++
    if (column !== context.productColumn) return child
    return cloneElement(child as ReactElement<{ children?: ReactNode }>, {}, <ul className="merchant-order-products">{lines.map((line, index) =>
      <li key={`${line.product_id}:${index}`}><ProductThumbnail product={line} className="merchant-order-thumbnail" /><span>{displayProductName(line.name)} × {line.quantity}</span></li>)}</ul>)
  })}</tr>
}
