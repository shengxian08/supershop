import { useSuccessFeedback } from './SuccessNotice'
import { useCallback, useEffect, useRef, useState } from 'react'
import { money } from '../components/ResultCards'
import { displayProductName } from '../components/resultFormatting'
import { CommerceError, confirmedAccessDenied } from './api'
import type { CartProposal, CartProposalApi, CartRecovery, ExpiredProposalSummary } from './cartProposalApi'
import { ProductThumbnail } from './ProductPhoto'
import { AftersaleDialog } from './AftersaleDialog'

const labels: Record<CartProposal['status'], string> = { pending: '待确认 · 尚未修改', applied: '已修改购物车', rejected: '已拒绝 · 未执行', expired: '已过期 · 未执行', stale: '购物车或商品已变化 · 未执行，请重新提案' }
const failure = (cause: unknown) => cause instanceof CommerceError ? cause.message : '暂时无法确认结果，请查询并恢复原操作。'

export function CartProposals({ api, recovery, onForbidden, proposalId, openCart, onChanged }: { proposalId?: string; api: CartProposalApi; openCart: () => void; recovery: Map<string, CartRecovery>; onForbidden: () => void; onChanged?: () => void }) {
  const success = useSuccessFeedback()
  const [items, setItems] = useState<CartProposal[]>([]), [error, setError] = useState(''), [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false), [confirm, setConfirm] = useState<string | null>(null), [now, setNow] = useState(Date.now)
  const [notice, setNotice] = useState('')
  const [deleteTarget, setDeleteTarget] = useState<CartProposal | 'expired' | null>(null)
  const [expiredSummary, setExpiredSummary] = useState<ExpiredProposalSummary | null>(null)
  const [clearPreview, setClearPreview] = useState<ExpiredProposalSummary | null>(null)
  const [previewBusy, setPreviewBusy] = useState(false), [previewError, setPreviewError] = useState('')
  const [pending, setPending] = useState(() => [...recovery.values()])
  const listRead = useRef<AbortController | null>(null), write = useRef<AbortController | null>(null)
  const previewRead = useRef<AbortController | null>(null)
  const previewOrigin = useRef<HTMLElement | null>(null), refreshButton = useRef<HTMLButtonElement>(null)
  const denied = useRef(false)
  const closeDelete = useCallback(() => {
    const origin = previewOrigin.current; previewOrigin.current = null
    previewRead.current?.abort(); previewRead.current = null
    setPreviewBusy(false); setClearPreview(null); setPreviewError(''); setDeleteTarget(null)
    if (origin) queueMicrotask(() => {
      if (!origin.isConnected || document.querySelector('dialog[open]')) return
      const target = origin.hasAttribute('disabled') ? refreshButton.current : origin
      target?.focus({ preventScroll: true })
    })
  }, [])
  const fail = useCallback((cause: unknown) => {
    setError(failure(cause))
    if (confirmedAccessDenied(cause)) {
      denied.current = true; listRead.current?.abort(); write.current?.abort()
      closeDelete(); setExpiredSummary(null)
      setItems([]); setConfirm(null); recovery.clear(); setPending([]); onForbidden()
    }
  }, [onForbidden, recovery, closeDelete])
  const load = useCallback(async () => {
    if (denied.current) return
    listRead.current?.abort(); const controller = new AbortController(); listRead.current = controller
    setLoading(true); setError(''); setNotice(''); setConfirm(null); closeDelete(); setExpiredSummary(null)
    try {
      const [result, summary] = await Promise.allSettled([
        proposalId ? api.get(proposalId, controller.signal).then(value => [value]) : api.list(controller.signal),
        proposalId ? Promise.resolve(null) : api.expiredSummary(controller.signal),
      ])
      if (!controller.signal.aborted) {
        if (result.status === 'fulfilled') {
          setItems(result.value.filter(item => item.status !== 'rejected'))
          for (const p of result.value) {
            const saved = recovery.get(p.proposal_id)
            if (saved?.digest === p.digest && (p.status === 'applied' || p.status === 'rejected' || saved.action === 'confirm' && p.status !== 'pending')) recovery.delete(p.proposal_id)
          }
          setPending([...recovery.values()])
        } else fail(result.reason)
        if (!controller.signal.aborted) {
          if (summary.status === 'fulfilled') setExpiredSummary(summary.value)
          else fail(summary.reason)
        }
        return result.status === 'fulfilled'
      }
    } catch (cause) { if (!controller.signal.aborted) fail(cause) }
    finally { if (!controller.signal.aborted) setLoading(false) }
    return false
  }, [api, fail, recovery, proposalId, closeDelete])
  useEffect(() => {
    void load()
    const timer = setInterval(() => setNow(Date.now()), 1000)
    const protect = (event: BeforeUnloadEvent) => { if (recovery.size) { event.preventDefault(); event.returnValue = '' } }
    window.addEventListener('beforeunload', protect)
    return () => { listRead.current?.abort(); write.current?.abort(); previewRead.current?.abort(); clearInterval(timer); window.removeEventListener('beforeunload', protect) }
  }, [load, recovery])
  async function execute(value: CartRecovery, recover = false) {
    if (denied.current || write.current || (!recover && recovery.size)) return
    const controller = new AbortController(); write.current = controller; listRead.current?.abort()
    recovery.set(value.id, value); setPending([...recovery.values()]); setBusy(true); setLoading(false); setError(''); setNotice(''); setConfirm(null)
    try {
      let result: CartProposal | null = null
      if (recover) {
        const current = await api.get(value.id, controller.signal)
        if (controller.signal.aborted) return
        if (current.digest !== value.digest) throw new CommerceError(0, 'invalid')
        if (current.status === 'applied' || current.status === 'rejected' || value.action === 'confirm' && current.status !== 'pending') result = current
      }
      if (controller.signal.aborted) return
      result ??= value.action === 'confirm' ? await api.confirm(value.id, value.digest, controller.signal) : await api.reject(value.id, controller.signal)
      if (result.proposal_id !== value.id || result.digest !== value.digest || result.status === 'pending') throw new CommerceError(0, 'invalid')
      if (value.action === 'reject' && result.status !== 'rejected' && result.status !== 'applied') throw new CommerceError(0, 'invalid')
      if (!controller.signal.aborted) {
        recovery.delete(value.id); setPending([...recovery.values()])
        setItems(old => [result!, ...old.filter(p => p.proposal_id !== result!.proposal_id)].filter(p => p.status !== 'rejected').slice(0, 20))
        if (value.action === 'reject' && result.status === 'rejected') success({ eventKey: `cart-proposal:${value.id}:rejected`, title: '提案删除成功', detail: '提案已删除，未修改购物车。' })
        else if (value.action === 'confirm' && result.status === 'applied') success({ eventKey: `cart-proposal:${value.id}:applied`, title: '购物车修改成功', detail: '本次提案已执行，购物车尚未下单或付款。' })
        else if (value.action === 'reject' && result.status === 'applied') setError('该提案已经执行，已保留执行结果，请前往购物车核对。')
        onChanged?.()
        if (!proposalId) {
          setExpiredSummary(null)
          const summary = await api.expiredSummary(controller.signal)
          if (!controller.signal.aborted) setExpiredSummary(summary)
        }
      }
    } catch (cause) { if (!controller.signal.aborted) fail(cause) }
    finally { if (write.current === controller) { write.current = null; if (!controller.signal.aborted) setBusy(false) } }
  }
  async function previewExpired() {
    if (denied.current || write.current || recovery.size || previewRead.current) return
    const controller = new AbortController(); previewRead.current = controller
    previewOrigin.current ??= document.activeElement instanceof HTMLElement ? document.activeElement : null
    setConfirm(null); setDeleteTarget('expired'); setClearPreview(null); setPreviewError(''); setPreviewBusy(true)
    try {
      const summary = await api.expiredSummary(controller.signal)
      if (!controller.signal.aborted) { setClearPreview(summary); setExpiredSummary(summary) }
    } catch (cause) {
      if (!controller.signal.aborted) {
        setExpiredSummary(null)
        if (confirmedAccessDenied(cause)) fail(cause)
        else setPreviewError('暂时无法统计过期提案，请重新统计后再确认。')
      }
    } finally {
      if (previewRead.current === controller) { previewRead.current = null; if (!controller.signal.aborted) setPreviewBusy(false) }
    }
  }
  async function clearExpired(cutoff: string) {
    if (denied.current || write.current || recovery.size) return
    const controller = new AbortController(); write.current = controller; listRead.current?.abort()
    setBusy(true); setLoading(false); setError(''); setNotice(''); setConfirm(null)
    try {
      const result = await api.clearExpired(controller.signal, cutoff)
      if (controller.signal.aborted) return
      if (result.cleared_count > 0) success({ eventKey: `clear-expired:${cutoff}`, title: '过期提案清理成功', detail: `已清空 ${result.cleared_count} 条过期提案。` })
      const refreshed = await load()
      if (!controller.signal.aborted) {
        setNotice(refreshed
          ? result.cleared_count ? '' : '暂无需要清空的过期提案。'
          : `已清空 ${result.cleared_count} 条过期提案，但列表刷新失败，请刷新后核对。`)
        onChanged?.()
      }
    } catch (cause) {
      if (!controller.signal.aborted) {
        fail(cause)
        if (!confirmedAccessDenied(cause)) setError('清空结果暂未确认，请刷新列表核对。' + failure(cause))
      }
    } finally { if (write.current === controller) { write.current = null; if (!controller.signal.aborted) setBusy(false) } }
  }
  const blocked = busy || loading || pending.length > 0
  const active = items.find(p => p.proposal_id === confirm)
  const activeExpired = !!active && now >= Date.parse(active.expires_at)
  return <section className="proposal-panel cart-proposals" aria-label="Agent 购物车修改提案">
    <div className="card-title"><div><h2>核对购物车修改</h2><p className="muted">{proposalId ? '选中运行的购物车提案' : '当前身份最近 20 条提案'}，有效期 15 分钟。</p></div><div className="proposal-list-actions">{!proposalId && <button type="button" disabled={blocked || !expiredSummary?.expired_count} onClick={() => void previewExpired()}>一键清空过期提案</button>}<button ref={refreshButton} disabled={busy || previewBusy} onClick={() => { void load(); onChanged?.() }}>刷新购物车提案</button></div></div>
    <p className="catalog-notice">准备提案尚未修改购物车。数量表示修改后的总数量；对话中的“确认”不会执行。此操作不预留库存、下单或支付。</p>
    {error && <p className="safe-error" role="alert">{error}</p>}
    {notice && <p role="status" className="purchase-notice">{notice}</p>}
    {pending.map(value => <div className="catalog-notice" key={value.id}><p>购物车操作结果尚未确认，已保留原提案和动作。恢复时先读取服务器状态，只有仍待确认才重试原动作。</p><small>{value.id}</small><p><button disabled={busy} onClick={() => void execute(value, true)}>查询并恢复原操作</button></p></div>)}
    {loading && <p role="status">正在读取购物车提案…</p>}
    {!loading && !items.length && !error && <p>还没有购物车修改方案。在 Agent 中提供商品和目标数量即可准备提案。</p>}
    <div className="proposal-list">{items.map(p => {
      const expired = now >= Date.parse(p.expires_at), product = p.snapshot.product
      return <article className="proposal-card" data-proposal-id={p.proposal_id} key={p.proposal_id}>
        {proposalId && p.proposal_id !== proposalId && <p className="catalog-notice">已恢复的原操作结果</p>}
        <div className="card-title"><div className="cart-proposal-product"><ProductThumbnail product={product} /><h3>{displayProductName(product.name)}</h3></div><strong role="status">{p.status === 'pending' && expired ? '确认期限已到，请刷新状态' : labels[p.status]}</strong></div>
        <p className="muted">{product.sku} · {p.input.quantity === 0 ? '从购物车移除' : p.snapshot.before_quantity === 0 ? '加入购物车' : '修改购物车数量'}</p>
        <p className="cart-quantity-change"><strong>{p.snapshot.before_quantity} 件 → {p.input.quantity} 件</strong></p>
        <p>核对时单价 <strong>{money(product.unit_price_minor, product.currency)}</strong></p>
        <p>此商品小计 {money(product.unit_price_minor * p.snapshot.before_quantity, product.currency)} → <strong>{money(product.unit_price_minor * p.input.quantity, product.currency)}</strong></p>
        {p.input.quantity > p.snapshot.available_quantity && <p className="catalog-notice">核对时库存不足，当前可用 {p.snapshot.available_quantity} 件。可保存到购物车；能否购买以结算时检查为准。</p>}
        {!product.purchasable && <p className="catalog-notice">此商品当前不可购买，本提案仅将它从购物车移除。</p>}
        <p className="muted">确认截止 {new Date(p.expires_at).toLocaleString('zh-CN')}。购物车版本或商品事实变化后需要重新提案。</p>
        <div className="proposal-actions">{p.status === 'pending' && !expired && <button className="primary" disabled={blocked} onClick={() => setConfirm(p.proposal_id)}>核对购物车修改</button>}{p.status !== 'applied' && <button type="button" disabled={blocked} onClick={() => { setConfirm(null); setDeleteTarget(p) }}>删除提案</button>}</div>
        {p.result && <div className="proposal-job"><h4>本次执行结果</h4><p>{displayProductName(product.name)} 的数量已设为 {p.result.quantity} 件。此处保留确认时结果，当前购物车请重新核对。</p><button onClick={openCart}>前往购物车核对</button></div>}
        <details><summary>提案标识与时间</summary><p>{p.proposal_id}</p><p>创建于 {new Date(p.created_at).toLocaleString('zh-CN')}</p>{p.finished_at && <p>处理于 {new Date(p.finished_at).toLocaleString('zh-CN')}</p>}</details>
      </article>
    })}</div>
    {active && <AftersaleDialog open busy={busy} heading="确认修改购物车" onClose={() => setConfirm(null)}>
      <div className="cart-change-confirmation">
        <div className="cart-proposal-product"><ProductThumbnail product={active.snapshot.product} /><h3>{displayProductName(active.snapshot.product.name)}</h3></div>
        <p className="muted">{active.snapshot.product.sku}</p>
        <h4>确定按此方案修改购物车？</h4>
        <p className="cart-quantity-change"><strong>{active.snapshot.before_quantity} 件 → {active.input.quantity} 件</strong></p>
        <p>{active.input.quantity === 0 ? '此商品将从购物车移除。' : '这是修改后的总数量。'}</p>
        <p>核对时单价 <strong>{money(active.snapshot.product.unit_price_minor, active.snapshot.product.currency)}</strong></p>
        <p>此商品小计 {money(active.snapshot.product.unit_price_minor * active.snapshot.before_quantity, active.snapshot.product.currency)} → <strong>{money(active.snapshot.product.unit_price_minor * active.input.quantity, active.snapshot.product.currency)}</strong></p>
        {active.input.quantity > active.snapshot.available_quantity && <p className="catalog-notice">核对时库存不足，当前可用 {active.snapshot.available_quantity} 件。可保存到购物车；能否购买以结算时检查为准。</p>}
        {activeExpired && <p role="status">确认期限已到，请刷新状态</p>}
        <div className="cart-change-confirmation-actions">
          <button disabled={busy} onClick={() => setConfirm(null)}>暂不执行</button>
          <button className="primary" disabled={blocked || active.status !== 'pending' || activeExpired} onClick={() => void execute({ id: active.proposal_id, digest: active.digest, action: 'confirm' })}>已核对，确认修改购物车</button>
        </div>
      </div>
    </AftersaleDialog>}
    {deleteTarget && <AftersaleDialog open busy={false} heading={deleteTarget === 'expired' ? '清空过期提案' : '删除提案'} onClose={closeDelete}>
      <div className="proposal-delete-confirmation">
        {deleteTarget === 'expired' ? <>
          <h3>确认清空全部过期购物车提案？</h3>
          {previewBusy ? <p role="status">正在统计过期提案…</p> : clearPreview && <p><strong>{clearPreview.expired_count ? `本次将清理 ${clearPreview.expired_count} 条过期提案` : '当前没有需要清空的过期提案。'}</strong></p>}
          {previewError && <div><p role="alert">{previewError}</p><button type="button" onClick={() => void previewExpired()}>重新统计</button></div>}
          <p>将清理当前账号的全部过期提案，包括列表未显示的历史提案。</p>
          <p>待确认、已执行和已失效的提案会保留，不会修改购物车。</p>
        </> : <>
          <h3>确认删除这条提案？</h3>
          <p><strong>{displayProductName(deleteTarget.snapshot.product.name)}</strong></p>
          <p>数量修改：{deleteTarget.snapshot.before_quantity} 件 → {deleteTarget.input.quantity} 件</p>
          <p>删除后将从提案列表移除，不会修改购物车。</p>
        </>}
        <div className="proposal-delete-actions">
          <button type="button" onClick={closeDelete}>取消</button>
          <button type="button" className="proposal-delete-submit" disabled={blocked || deleteTarget === 'expired' && (previewBusy || !clearPreview?.expired_count)} onClick={() => {
            const target = deleteTarget
            const snapshot = clearPreview
            closeDelete()
            if (target === 'expired' && snapshot?.expired_count) void clearExpired(snapshot.cutoff)
            else if (target === 'expired') return
            else void execute({ id: target.proposal_id, digest: target.digest, action: 'reject' })
          }}>{deleteTarget === 'expired' ? '确认清空' : '确认删除'}</button>
        </div>
      </div>
    </AftersaleDialog>}
  </section>
}
