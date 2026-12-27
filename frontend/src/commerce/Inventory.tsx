import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { CommerceApi, Role } from './api'
import { createPurchasingApi, definitivePurchaseFailure, purchaseFailure } from './purchasingApi'
import type { InventoryAdjustment, InventoryEvent, InventoryView } from './purchasingApi'
import { SuccessNotice } from './SuccessNotice'

export function Inventory({ api, productId, role, onActivity, disabled = false }: { api: CommerceApi; productId: string; role: Role; onActivity: (value: boolean) => void; disabled?: boolean }) {
  const purchase = useMemo(() => createPurchasingApi(api), [api])
  const [open, setOpen] = useState(false), [stock, setStock] = useState<InventoryView | null>(null), [events, setEvents] = useState<InventoryEvent[]>([])
  const [delta, setDelta] = useState(''), [reason, setReason] = useState(''), [pending, setPending] = useState<InventoryAdjustment | null>(null)
  const [busy, setBusy] = useState(false), [error, setError] = useState('')
  const [adjusted, setAdjusted] = useState<string | null>(null)
  const lock = useRef(false), read = useRef<AbortController | null>(null)
  useEffect(() => () => read.current?.abort(), [])
  const load = useCallback(async () => {
    if (lock.current) return
    read.current?.abort(); const control = new AbortController(); read.current = control
    setBusy(true); setError('')
    try {
      const [inventory, history] = await Promise.all([purchase.inventory(productId, control.signal), purchase.inventoryEvents(productId, control.signal)])
      if (!control.signal.aborted) { setStock(inventory); setEvents(history) }
    } catch (cause) { if (!control.signal.aborted) { setStock(null); setError(purchaseFailure(cause)) } }
    finally { if (!control.signal.aborted) setBusy(false) }
  }, [productId, purchase])
  async function execute(body: InventoryAdjustment) {
    if (lock.current || disabled) return
    lock.current = true; read.current?.abort(); onActivity(true); setBusy(true); setPending(body); setError('')
    setAdjusted(null)
    let acknowledged = false
    try {
      await purchase.adjustInventory(productId, body)
      acknowledged = true
      setAdjusted(body.client_request_id)
      setPending(null); setDelta(''); setReason(''); setStock(null)
      // Replayed inventory is a receipt; current stock and ledger must be re-read.
      const [inventory, history] = await Promise.all([purchase.inventory(productId), purchase.inventoryEvents(productId)])
      setStock(inventory); setEvents(history); onActivity(false)
    } catch (cause) {
      setError(acknowledged ? '库存调整已保存，最新库存读取失败，请刷新核对。' : purchaseFailure(cause))
      // A confirmed write followed by failed re-read does not need command retry.
      if (acknowledged) onActivity(false)
      else if (definitivePurchaseFailure(cause)) { setPending(null); setStock(null); onActivity(false) }
    } finally { lock.current = false; setBusy(false) }
  }
  function submit() {
    if (pending || !stock || lock.current || disabled || role !== 'catalog_manager') return
    const amount = Number(delta)
    if (!/^-?\d+$/.test(delta) || !Number.isInteger(amount) || amount === 0 || Math.abs(amount) > 1e6 || !reason.trim() || /\p{C}/u.test(reason)) { setError('调整量须为非零整数（最多增减 1000000），并填写调整原因。'); return }
    void execute({ client_request_id: crypto.randomUUID(), expected_version: stock.version, delta: amount, reason: reason.trim() })
  }
  return <section className="inventory" aria-label="商品库存">
    <button type="button" aria-expanded={open} onClick={() => { setOpen(!open); if (!open && !stock) void load() }}>库存与台账</button>
    <div hidden={!open}>
      <div className="card-title"><h3>库存</h3><button type="button" disabled={busy} onClick={() => void load()}>刷新库存</button></div>
      {error && <p role="alert" className="safe-error">{error}</p>}
      {adjusted && <SuccessNotice eventKey={`inventory:${adjusted}`} title="库存调整成功" detail={stock ? '库存调整已保存，请以下方最新库存与台账为准。' : busy ? '库存调整已保存，正在读取最新库存与台账。' : '本次调整已保存，请刷新核对最新库存与台账。'} />}
      {stock && <><dl className="stock-counters"><div><dt>可售</dt><dd>{stock.available}</dd></div><div><dt>已预留</dt><dd>{stock.reserved}</dd></div><div><dt>实物库存</dt><dd>{stock.on_hand}</dd></div></dl><p className="muted">库存版本 {stock.version} · 可售 = 实物库存 − 已预留</p></>}
      {role === 'catalog_manager' ? <form className="product-form inventory-form" onSubmit={e => { e.preventDefault(); submit() }}>
        <label>调整数量<input inputMode="numeric" placeholder="例如 20 或 -5" value={delta} disabled={disabled || busy || !!pending || !stock} onChange={e => setDelta(e.target.value)} required /></label>
        <label>调整原因<input value={reason} maxLength={200} disabled={disabled || busy || !!pending || !stock} onChange={e => setReason(e.target.value)} required /></label>
        <button type="submit" disabled={disabled || busy || !!pending || !stock}>确认调整库存</button>
      </form> : <p className="muted">编辑员可查看库存；仅商家管理员可以调整。</p>}
      {pending && !busy && <div className="catalog-notice"><p>库存调整结果未知。请确认原请求后再调整或切换商品。</p><button onClick={() => void execute(pending)}>重试原库存请求</button></div>}
      {busy && <p role="status">正在读取或确认库存…</p>}
      <h3>最近 20 条台账</h3>
      {events.map(event => <article className="inventory-event" key={event.event_id}>
        <p><strong>{{ adjust: '人工调整', reserve: '订单预留', release: '释放预留', consume: '付款扣减库存', return: '售后恢复库存' }[event.operation]}</strong> · 版本 {event.version}</p>
        <p>实物 {event.delta_on_hand >= 0 ? '+' : ''}{event.delta_on_hand} · 预留 {event.delta_reserved >= 0 ? '+' : ''}{event.delta_reserved} · 结余 {event.on_hand} / 预留 {event.reserved}</p>
        {event.reason && <p>{event.reason}</p>}{event.order_no && <p>订单 {event.order_no}</p>}<time className="muted">{new Date(event.occurred_at).toLocaleString('zh-CN')}</time>
      </article>)}
      {!events.length && <p className="muted">暂无已读取的台账记录。</p>}
    </div>
  </section>
}
