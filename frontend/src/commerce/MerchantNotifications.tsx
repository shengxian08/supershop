import { useCallback, useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { Icon } from '../components/Icon'
import { ResponsivePanel } from '../components/ResponsivePanel'
import { confirmedAccessDenied } from './api'
import { OrderProductLine } from './OrderProductLine'
import type { MerchantNotification, MerchantNotificationApi, MerchantNotificationPage } from './merchantNotificationApi'
import './merchant-notifications.css'

const empty: MerchantNotificationPage = { items: [], unread_count: 0, pending_dispatch_count: 0, has_more: false, next_cursor: null }
const awaitingDispatch = (item: MerchantNotification) => ['paid','processing'].includes(item.order.status)
const stateLabels = { paid:'待发货', processing:'待发货', shipped:'已发货', delivered:'已收货', refund_pending:'退款处理中', refunded:'已退款' }
const ordered = (items: MerchantNotification[]) => [...items].sort((a,b) => Number(awaitingDispatch(b)) - Number(awaitingDispatch(a)) || Date.parse(b.occurred_at) - Date.parse(a.occurred_at) || b.notification_id.localeCompare(a.notification_id))
export function MerchantNotifications({ api, active, refresh = 0, onOpenOrder, onOrdersChanged, onForbidden }: {
  api: MerchantNotificationApi; active: boolean; refresh?: number; onOpenOrder: (id: string) => void; onOrdersChanged: () => void; onForbidden: () => void
}) {
  const [page, setPage] = useState(empty), [open, setOpen] = useState(false), [loading, setLoading] = useState(false)
  const [error, setError] = useState(''), [toast, setToast] = useState<number | null>(null)
  const head = useRef<AbortController | null>(null), headSignature = useRef(''), newestOccurrence = useRef(0)
  const seen = useRef(new Set<string>()), initialized = useRef(false), stopped = useRef(false)
  const deny = useCallback(() => {
    stopped.current = true; head.current?.abort()
    setPage(empty); setToast(null); setOpen(false); onForbidden()
  }, [onForbidden])
  const load = useCallback(async (cursor?: string | null) => {
    if (head.current || stopped.current) return
    const control = new AbortController(); head.current = control; setLoading(true)
    try {
      const result = await api.list(cursor, control.signal)
      if (control.signal.aborted) return
      const fresh = cursor || !initialized.current ? [] : result.items.filter(item => awaitingDispatch(item) && !seen.current.has(item.notification_id) && Date.parse(item.occurred_at) > newestOccurrence.current)
      const ids = result.items.map(item => item.notification_id)
      if (!cursor) for (const id of ids) seen.current.add(id)
      while (seen.current.size > 1000) seen.current.delete(seen.current.values().next().value!)
      if (!cursor) initialized.current = true
      const signature = JSON.stringify([result.pending_dispatch_count,result.items.map(item=>[item.notification_id,item.order.status])])
      const queueChanged = !cursor && !!headSignature.current && signature !== headSignature.current
      const unchangedHead = !cursor && signature === headSignature.current
      if (!cursor) { headSignature.current = signature; newestOccurrence.current = Math.max(newestOccurrence.current,...result.items.map(item=>Date.parse(item.occurred_at))) }
      setPage(old => {
        if (cursor) return { ...result, items: ordered([...new Map([...old.items, ...result.items].map(item => [item.notification_id, item])).values()]) }
        // Status/count changes invalidate the old queue, including rows which
        // have moved from a loaded pending page into dispatched history.
        if (unchangedHead && old.items.length > 20) {
          const current = new Map(result.items.map(item => [item.notification_id, item]))
          return { ...old, unread_count: result.unread_count, pending_dispatch_count:result.pending_dispatch_count, items: ordered(old.items.map(item => current.get(item.notification_id) ?? item)) }
        }
        return {...result,items:ordered(result.items)}
      })
      setError('')
      if (fresh.length) setToast(fresh.length)
      if (queueChanged) onOrdersChanged()
    } catch (cause) {
      if (control.signal.aborted) return
      if (confirmedAccessDenied(cause)) deny()
      else setError('消息暂时无法更新，连接恢复后会自动重试。')
    } finally {
      if (head.current === control) { head.current = null; setLoading(false) }
    }
  }, [api, deny, onOrdersChanged])
  useEffect(() => {
    if (!active) return
    stopped.current = false
    void load()
    const refresh = () => { if (document.visibilityState !== 'hidden' && navigator.onLine !== false) void load() }
    const timer = setInterval(refresh, 5000)
    document.addEventListener('visibilitychange', refresh); window.addEventListener('focus', refresh); window.addEventListener('online', refresh)
    return () => {
      clearInterval(timer); document.removeEventListener('visibilitychange', refresh); window.removeEventListener('focus', refresh); window.removeEventListener('online', refresh)
      head.current?.abort(); head.current = null
    }
  }, [active, load])
  useEffect(() => {
    if (!active || !refresh) return
    head.current?.abort(); head.current = null; void load()
  }, [active, refresh, load])
  function visit(item: MerchantNotification) {
    setOpen(false); setToast(null); onOpenOrder(item.order.order_id)
  }
  if (!active) return null
  return <>
    <button className="workbench-notifications merchant-message-bell" aria-label={page.pending_dispatch_count ? `商家消息，${page.pending_dispatch_count} 笔待发货` : '商家消息，无待发货'} aria-expanded={open} onClick={() => { setOpen(value => !value); setToast(null); void load() }}>
      <Icon name="bell" />{page.pending_dispatch_count > 0 && <span className="merchant-message-badge" aria-hidden="true">{page.pending_dispatch_count > 99 ? '99+' : page.pending_dispatch_count}</span>}
      {error && <span className="merchant-message-offline" title="消息更新暂时中断" aria-label="消息更新暂时中断" />}
    </button>
    {toast !== null && createPortal(<div className="merchant-message-toast" role="status"><strong>收到 {toast} 笔已付款订单</strong><span>已加入履约列表</span><div><button onClick={() => { setOpen(true); setToast(null) }}>查看消息</button><button aria-label="关闭新订单提醒" onClick={() => setToast(null)}>关闭</button></div></div>, document.body)}
    {open && createPortal(<div className="merchant-messages-overlay"><ResponsivePanel label="商家消息" modal side="right" close={() => setOpen(false)}><div className="merchant-message-panel">
      <div className="merchant-message-toolbar">
        <p className="muted">{page.pending_dispatch_count} 笔待发货 · 订单发货提醒</p>
        <button className="merchant-message-refresh" aria-label="刷新消息" title={loading ? '正在刷新消息' : '刷新消息'} aria-busy={loading} disabled={loading} onClick={() => void load()}><Icon name="refresh" /></button>
      </div>
      {error && <p role="alert" className="safe-error">{error}</p>}
      {!page.items.length && <p className="commerce-empty">{loading ? '正在读取消息…' : '暂无已付款订单消息。'}</p>}
      <div className="merchant-message-list">{page.items.map(item => <article className={`merchant-message${awaitingDispatch(item) ? ' unread' : ''}`} key={item.notification_id}>
        <div className="card-title"><h3>{item.order.order_no}</h3><span className="merchant-message-state"><span className="catalog-badge">{stateLabels[item.order.status]}</span></span></div>
        <p>{awaitingDispatch(item) ? '顾客已付款，请安排发货。' : item.order.status === 'shipped' ? '商品已发货，可查看物流进度。' : item.order.status === 'delivered' ? '顾客已确认收货。' : '查看当前订单及售后进度。'}</p>
        {item.order.items?.map(line => <OrderProductLine line={line} key={line.product_id} />)}
        <small className="muted">{new Date(item.occurred_at).toLocaleString('zh-CN')}</small>
        <button className="merchant-message-open" onClick={() => visit(item)}><span>查看订单 · {item.order.order_no}</span>{awaitingDispatch(item) && <span className="merchant-message-unread-count" aria-label="1 笔待发货订单">1</span>}</button>
      </article>)}</div>
      {page.has_more && <button disabled={loading} onClick={() => void load(page.next_cursor)}>加载更多订单消息</button>}
    </div></ResponsivePanel></div>, document.body)}
  </>
}
