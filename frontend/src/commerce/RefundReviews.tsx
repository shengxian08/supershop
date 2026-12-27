import { useSuccessFeedback } from './SuccessNotice'
import { AftersaleDialog } from './AftersaleDialog'
import { useCallback, useEffect, useRef, useState } from 'react'
import './commerce-layout.css'
import './refund-review-products.css'
import { usePageContext } from '../context/UiContext'
import { money } from '../components/ResultCards'
import { displayProductName } from '../components/resultFormatting'
import { ProductThumbnail } from './ProductPhoto'
import { CommerceError, confirmedAccessDenied } from './api'
import { definiteAdmissionFailure, missingRecovery } from './recoveryErrors'
import type { Page } from './api'
import { normalizeRecheckReason } from './refundReviewApi'
import type { ManagedRefund, RefundFilter, RefundRecheck, RefundReviewApi, RefundReviewDetail, RefundReviewRecovery, RefundState } from './refundReviewApi'

const states: Record<RefundState, string> = { review: '待核实', queued: '已排队', processing: '渠道处理中', succeeded: '已确认退款' }
const orderLabels: Record<string, string> = { pending_payment: '待付款', cancelled: '已取消', refund_pending: '退款处理中', refunded: '已退款', paid: '已付款', processing: '处理中', shipped: '已发货', delivered: '已送达' }
const refundOrderLabels: Record<RefundState, string> = { queued: '退款已排队', processing: '渠道退款处理中', review: '退款异常待处理', succeeded: '已退款' }
const observedLabels = { missing: '未找到原退款', processing: '渠道处理中', succeeded: '渠道报告退款成功', closed: '已关闭', abnormal: '异常' }
const results = { refunded: '核查已确认退款', unresolved: '核查后仍未解决', failed: '本次核查失败', cancelled: '本次核查已取消', superseded: '退款状态已由其他流程更新' }
const explanations = {
  refunded: '经认证的渠道查询已通过原退款校验，请以最新本地退款与订单状态为准。',
  unresolved: '本次查询未确认退款成功，未重新提交退款，也未人工改写资金状态。',
  failed: '本次未获得可用查询结果。核对失败信息后，可在允许时间再次提出核查。',
  cancelled: '权限或执行条件不再满足，本次人工核查已取消。已批准的自动退款任务独立继续。',
  superseded: '其他通知或任务已更新退款，本次核查未覆盖该结果。请以最新退款详情为准。',
}
const message = (cause: unknown) => cause instanceof CommerceError ? cause.message : '暂时无法确认核查结果，请恢复原请求或刷新记录。'
const merchantFailure = (code: NonNullable<ManagedRefund['failure_code']>) => code === 'REFUND_REVIEW_REQUIRED' ? '原退款仍需核实，请核对原退款与订单状态。'
  : code === 'REFUND_VERIFICATION_FAILED' ? '渠道结果校验未通过，请核对商户配置及原交易信息。' : new CommerceError(0, code).message
const activeOperation = (p: RefundRecheck) => p.status === 'queued' || p.status === 'running'
const emptyPage: Page<ManagedRefund> = { items: [], has_more: false, next_cursor: null }

function RefundProducts({ products, detail = false }: { products: ManagedRefund['products']; detail?: boolean }) {
  if (!products?.length) return null
  return <div className={`refund-products${detail ? ' refund-products-detail' : ''}`} aria-label="退款商品">
    {products.map(product => <div className="refund-product" key={product.product_id}>
      <ProductThumbnail product={product} />
      <div className="refund-product-copy"><strong>{displayProductName(product.name)}</strong><span>数量 × {product.quantity}</span></div>
    </div>)}
  </div>
}

export function RefundReviews({ api, recovery, onForbidden, initialId }: { api: RefundReviewApi; recovery: Map<string, RefundReviewRecovery>; onForbidden: () => void; initialId?: string | null }) {
  const success = useSuccessFeedback()
  const [filter, setFilter] = useState<RefundFilter>('all'), [cursors, setCursors] = useState<(string | null)[]>([null])
  const [page, setPage] = useState<Page<ManagedRefund>>(emptyPage), [refresh, setRefresh] = useState(0), [loading, setLoading] = useState(true)
  const [selected, setSelected] = useState<string | null>(initialId ?? null), [detail, setDetail] = useState<RefundReviewDetail | null>(null), [detailRefresh, setDetailRefresh] = useState(0), [detailLoading, setDetailLoading] = useState(false)
  usePageContext('refund-reviews', { selection: selected ? [{ kind: 'refund', id: selected, label: `退款 · ${detail?.refund.order_no ?? page.items.find(item => item.refund_id === selected)?.order_no ?? selected.slice(0, 8)}` }] : [], candidates: page.items.map(item => ({ kind: 'refund', id: item.refund_id, label: `退款 · ${item.order_no}` })), truncated: page.has_more, filters: { status: filter } })
  const [reason, setReason] = useState(''), [error, setError] = useState(''), [busy, setBusy] = useState(false), [record, setRecord] = useState<RefundRecheck | null>(null)
  const [notice, setNotice] = useState('')
  const drafts = useRef(new Map<string, string>())
  const [pending, setPending] = useState(() => [...recovery.values()]), [now, setNow] = useState(Date.now), [visible, setVisible] = useState(() => document.visibilityState !== 'hidden')
  const read = useRef<AbortController | null>(null), detailRead = useRef<AbortController | null>(null), write = useRef<AbortController | null>(null), denied = useRef(false)
  const fail = useCallback((cause: unknown) => {
    setError(message(cause))
    if (confirmedAccessDenied(cause)) {
      denied.current = true; read.current?.abort(); detailRead.current?.abort(); write.current?.abort()
      recovery.clear(); drafts.current.clear(); setPending([]); setPage(emptyPage); setSelected(null); setDetail(null); setRecord(null); setReason(''); onForbidden()
    }
  }, [onForbidden, recovery])
  useEffect(() => {
    const change = () => { setVisible(document.visibilityState !== 'hidden'); setNow(Date.now()) }
    const protect = (event: BeforeUnloadEvent) => { if (recovery.size) { event.preventDefault(); event.returnValue = '' } }
    document.addEventListener('visibilitychange', change); window.addEventListener('beforeunload', protect)
    return () => { read.current?.abort(); detailRead.current?.abort(); write.current?.abort(); document.removeEventListener('visibilitychange', change); window.removeEventListener('beforeunload', protect) }
  }, [recovery])
  useEffect(() => {
    if (!visible) return
    const timer = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(timer)
  }, [visible])
  const cursor = cursors.at(-1)
  useEffect(() => {
    if (denied.current || !visible) return
    const controller = new AbortController(); read.current = controller
    async function load() {
      setLoading(true); setError('')
      try { const value = await api.list(filter, cursor, controller.signal); if (!controller.signal.aborted) setPage(value) }
      catch (cause) { if (!controller.signal.aborted) { setPage(emptyPage); fail(cause) } }
      finally { if (!controller.signal.aborted) setLoading(false) }
    }
    void load()
    return () => controller.abort()
  }, [api, filter, cursor, refresh, fail, visible])
  useEffect(() => {
    if (!selected || !visible || busy || denied.current) return
    const controller = new AbortController(); detailRead.current = controller
    let timer: ReturnType<typeof setTimeout> | undefined
    async function poll(initial = false) {
      if (initial) setDetailLoading(true)
      try {
        const value = await api.detail(selected!, controller.signal)
        if (controller.signal.aborted) return
        setDetail(value)
        setRecord(old => old ? value.rechecks.find(p => p.operation_id === old.operation_id) ?? old : null)
        if (value.refund.recheck_pending || value.rechecks.some(activeOperation)) timer = setTimeout(() => void poll(), 2000)
      } catch (cause) { if (!controller.signal.aborted) { setDetail(null); fail(cause) } }
      finally { if (!controller.signal.aborted) setDetailLoading(false) }
    }
    void poll(true)
    return () => { controller.abort(); clearTimeout(timer) }
  }, [api, selected, detailRefresh, visible, busy, fail])
  function select(id: string) { setSelected(id); setDetail(null); setReason(drafts.current.get(id) ?? ''); setRecord(null); setError(''); setDetailRefresh(v => v + 1) }
  function closeDetail() { if (busy) return; detailRead.current?.abort(); setSelected(null); setDetail(null); setRecord(null); setDetailLoading(false) }
  function navigate(next: (string | null)[]) { setCursors(next); setSelected(null); setDetail(null); setReason(''); setRecord(null) }
  async function execute(value: RefundReviewRecovery, recover = false) {
    if (denied.current || write.current || !visible || (!recover && recovery.size)) return
    const controller = new AbortController(); write.current = controller; detailRead.current?.abort()
    recovery.set(value.refundId, value); setPending([...recovery.values()]); setBusy(true); setError(''); setNotice('')
    let stage: 'read' | 'submit' = recover ? 'read' : 'submit'
    try {
      let result: RefundRecheck | null = null
      if (recover) {
        try { result = await api.recheck(value.refundId, value.input.client_request_id, controller.signal) }
        catch (cause) { if (!missingRecovery(cause, 'PURCHASE_NOT_FOUND')) throw cause }
      }
      if (controller.signal.aborted) return
      if (!result) { stage = 'submit'; result = await api.submit(value.refundId, value.input, controller.signal) }
      if (controller.signal.aborted) return
      if (result.refund_id !== value.refundId || result.client_request_id !== value.input.client_request_id || result.reason !== value.input.reason) throw new CommerceError(0, 'invalid')
      success({ eventKey: `refund-recheck:${value.input.client_request_id}`, title: recover ? '原退款核查请求已确认' : '退款核查请求提交成功', detail: '核查请求已记录，不代表退款到账；请以最新核查状态为准。' })
      recovery.delete(value.refundId); setPending([...recovery.values()]); setRecord(result); setDetail(null); setSelected(value.refundId); if (!recover) drafts.current.delete(value.refundId); setReason(drafts.current.get(value.refundId) ?? ''); setDetailRefresh(v => v + 1)
    } catch (cause) { if (!controller.signal.aborted) {
      // A definitive admission rejection proves this POST did not create work.
      // GET failures and ambiguous writes must retain the original identity.
      if (stage === 'submit' && definiteAdmissionFailure(cause)) {
        recovery.delete(value.refundId); setPending([...recovery.values()]); setDetail(null)
        setRefresh(v => v + 1); setDetailRefresh(v => v + 1)
        setNotice('核查请求未被受理，已重新读取退款状态。请核对当前条件后再操作。')
      }
      fail(cause)
    } }
    finally { if (write.current === controller) { write.current = null; if (!controller.signal.aborted) setBusy(false) } }
  }
  const refund = detail?.refund, normalized = normalizeRecheckReason(reason)
  const cooldown = refund?.next_recheck_at ? Math.max(0, Math.ceil((Date.parse(refund.next_recheck_at) - now) / 1000)) : 0
  const eligible = !!refund && refund.submitted && ['queued', 'processing', 'review'].includes(refund.state) && refund.provider_matches && !refund.recheck_pending && !detail.rechecks.some(activeOperation) && cooldown === 0
  const blocked = busy || pending.length > 0
  const feedback = <>
    {error && <p role="alert" className="safe-error">{error}</p>}
    {notice && <p role="status" className="catalog-notice">{notice}</p>}
    {pending.map(p => <section className="catalog-notice payment-recovery" key={p.refundId} aria-label="待恢复退款核查"><p>核查请求结果尚未确认，已保留原请求编号与原因。请先查询原记录；仅确认记录不存在时重试同一请求。</p><p>退款编号 {p.refundId}</p><p>原核查原因：{p.input.reason}</p><button disabled={busy} onClick={() => void execute(p, true)}>查询并恢复原核查请求</button></section>)}
  </>
  return <main className="commerce-main payment-review-workspace refund-review-workspace commerce-layout">
    <div className="commerce-heading"><div><p className="eyebrow">售后运营</p><h1>退款核查</h1><p>核对原退款、本地处理结果与通知状态。</p></div></div>
    <div className="catalog-notice commerce-list-toolbar"><p>只查询原退款，不发起新的退款，不人工标记成功。已批准的自动退款任务继续原流程。</p><button disabled={busy || loading} onClick={() => setRefresh(v => v + 1)}>刷新退款列表</button></div>
    {!selected && feedback}
    <div className="payment-review-grid commerce-split review-list-layout"><section className="commerce-card purchase-panel commerce-panel" aria-label="退款核查列表">
      <div className="card-title commerce-panel-header"><h2>退款记录</h2><label className="payment-review-filter">退款状态<select aria-label="筛选退款状态" value={filter} disabled={busy} onChange={e => { setFilter(e.target.value as RefundFilter); navigate([null]) }}><option value="attention">需要关注</option><option value="all">全部状态</option>{(['queued', 'processing', 'succeeded', 'review'] as const).map(s => <option key={s} value={s}>{states[s]}</option>)}</select></label></div>
      <div className={`commerce-panel-body${!page.items.length ? ' commerce-panel-empty' : ''}`}>
      <p className="muted">可按退款状态筛选记录。</p>
      {loading && <p role="status">正在读取退款记录…</p>}
      {!loading && !page.items.length && <p className="commerce-empty">当前筛选下暂无退款记录。</p>}
      {page.items.map(p => <article className={`merchant-order-summary${selected === p.refund_id ? ' commerce-record-selected' : ''}`} key={p.refund_id}><div className="card-title"><h3 className="commerce-record-title" title={p.order_no}>{p.order_no}</h3><span className={`catalog-badge${p.needs_attention ? ' payment-review-badge' : ''}`}>{states[p.state]}</span></div><RefundProducts products={p.products} /><p className="payment-review-total">{money(p.amount_minor, p.currency)}</p><p>待处理通知 {p.notification_pending} · 失败通知 {p.notification_failed}</p>{p.state === 'succeeded' && p.notification_failed > 0 && <p className="muted">退款已确认，历史通知处理失败</p>}<p className="muted">更新于 {time(p.updated_at)}</p>{!p.provider_matches && <p className="safe-error">退款渠道配置不匹配或未启用</p>}{p.recheck_pending && <p role="status">已有核查正在排队或执行</p>}<button disabled={busy || loading} aria-label={`查看核查详情 · ${p.order_no}`} aria-pressed={selected === p.refund_id} onClick={() => select(p.refund_id)}>查看核查详情</button></article>)}
      </div>
      <nav className="payment-review-pagination commerce-panel-footer" aria-label="退款记录分页"><button disabled={busy || loading || cursors.length === 1} onClick={() => navigate(cursors.slice(0, -1))}>上一页退款</button><span>第 {cursors.length} 页</span><button disabled={busy || loading || !page.has_more} onClick={() => navigate([...cursors, page.next_cursor])}>下一页退款</button></nav>
    </section></div>
    {selected && <AftersaleDialog open busy={busy} heading="退款详情与核查记录" onClose={closeDetail}
      actions={<button disabled={busy || detailLoading} onClick={() => { setError(''); setDetailRefresh(v => v + 1) }}>刷新退款详情</button>}>
      <section className="review-detail-content" aria-label="退款核查详情">
      {feedback}
      {detailLoading && <p role="status">正在读取退款详情…</p>}
      {record && <section className="payment-review-current" aria-label="本次核查请求"><h3>本次核查请求</h3><RecheckRecord record={record} /></section>}
      {refund && <><h3 className="commerce-detail-id">{refund.order_no}</h3><RefundProducts products={refund.products} detail /><p className="payment-review-total">{money(refund.amount_minor, refund.currency)}</p>
        <p className="refund-local-state" role="status">本地退款结果：{states[refund.state]}{refund.state !== 'succeeded' ? '，尚未确认退款成功' : ''}</p>
        <p className="muted">通知计数包含全部历史记录。</p><dl className="shipment-facts"><div><dt>订单状态</dt><dd>{refund.order_status === 'refund_pending' ? refundOrderLabels[refund.state] : orderLabels[refund.order_status] ?? refund.order_status}</dd></div><div><dt>原退款已提交</dt><dd>{refund.submitted ? '是' : '否'}</dd></div><div><dt>待处理通知数</dt><dd>{refund.notification_pending}</dd></div><div><dt>失败通知数</dt><dd>{refund.notification_failed}</dd></div><div><dt>最近通知时间</dt><dd>{refund.last_notification_at ? time(refund.last_notification_at) : '暂无通知'}</dd></div></dl>
        {refund.state === 'succeeded' && refund.notification_failed > 0 && <p className="catalog-notice">退款已确认，历史通知处理失败</p>}
        {refund.failure_code && <p className="safe-error">{merchantFailure(refund.failure_code)}</p>}
        {!refund.provider_matches && <p className="catalog-notice">退款渠道配置不匹配或未启用。可查看历史记录，当前不能提交核查。</p>}
        {(!refund.submitted || refund.state === 'succeeded') && <p className="muted">仅已提交且处于排队、处理中或待核实的原退款可提交核查。</p>}
        {(refund.recheck_pending || detail.rechecks.some(activeOperation)) && <p role="status" className="catalog-notice">已有核查排队或执行中，当前可见详情每 2 秒刷新。</p>}
        {cooldown > 0 && <p role="status">下次可提交核查：{time(refund.next_recheck_at!)}（约 {cooldown} 秒后）</p>}
        {eligible && <form className="product-form payment-recheck-form" onSubmit={event => { event.preventDefault(); if (!blocked && !detailLoading && normalized) void execute({ refundId: refund.refund_id, input: { client_request_id: crypto.randomUUID(), reason: normalized } }) }}><h3>只查询原退款</h3><label>核查原因<textarea aria-label="核查原因" maxLength={200} value={reason} disabled={blocked || detailLoading} onChange={event => { setReason(event.target.value); drafts.current.set(refund.refund_id, event.target.value) }} placeholder="说明本次需要核实的退款问题" required /></label><p className="muted">1–200 字；请填写业务原因，勿输入顾客地址、联系电话或密钥。空白将规范为单个空格，不允许控制字符。</p>{reason && !normalized && <p className="safe-error">请填写有效核查原因，不得包含换行或隐藏控制字符。</p>}<button className="primary" disabled={blocked || detailLoading || !normalized}>提交退款核查</button></form>}
        <h3 className="payment-review-history-title">最近核查记录</h3><p className="muted">仅最近 20 条核查记录。{detail.rechecks_has_more ? '还有更早的核查记录未展示。' : '当前已展示全部核查记录。'}</p>
        {!detail.rechecks.length && <p className="muted">尚无核查记录。</p>}
        <div className="payment-review-history">{detail.rechecks.map(r => <RecheckRecord key={r.operation_id} record={r} />)}</div>
        <h3 className="payment-review-history-title">通知处理记录</h3><p className="catalog-notice">通知提示是渠道送达的信息，不等于本地已退款；“已处理”仅表示本条通知处理完成。请以上方本地退款结果为准。</p>
        <p className="muted">仅最近 20 条通知记录。{detail.notifications_has_more ? '还有更早的通知记录未展示；上方计数包含全部记录。' : '当前已展示全部通知记录。'}</p>
        {!detail.notifications.length && <p className="muted">尚无通知记录。</p>}
        {detail.notifications.map(n => <article className="payment-review-operation refund-notification" key={n.notification_id}><h4>通知处理：{{ pending: '待处理', done: '已处理', failed: '处理失败' }[n.status]}</h4><p>通知提示：{{ succeeded: '退款成功', closed: '退款关闭', abnormal: '退款异常' }[n.hint]}</p><p>已尝试 {n.attempts} 次（最多 3 次）</p>{n.failure_code && <p className="safe-error">{merchantFailure(n.failure_code)}</p>}<p className="muted">接收 {time(n.created_at)} · 更新 {time(n.updated_at)}</p>{n.next_attempt_at && <p>下次处理 {time(n.next_attempt_at)}</p>}</article>)}
        <details><summary>退款、售后与订单标识</summary><p>退款：{refund.refund_id}</p><p>售后：{refund.case_id}</p><p>订单：{refund.order_id}</p><p>创建于 {time(refund.created_at)}</p><p>更新于 {time(refund.updated_at)}</p></details>
      </>}
      </section>
    </AftersaleDialog>}
  </main>
}

function time(value: string) { return new Date(value).toLocaleString('zh-CN') }
function RecheckRecord({ record }: { record: RefundRecheck }) {
  return <article className="payment-review-operation"><h4 role="status">{record.outcome ? results[record.outcome] : record.status === 'running' ? '正在查询原退款' : '核查请求已排队'}</h4><p>原因：{record.reason}</p>{record.outcome && <p className="muted">{explanations[record.outcome]}</p>}{record.observed_state && <p>本次查询观察：{observedLabels[record.observed_state]}</p>}{record.refund_state && <p>本次处理后的退款状态：{states[record.refund_state]}</p>}{record.failure_code && <p className="safe-error">{merchantFailure(record.failure_code)}</p>}<p className="muted">提交 {time(record.created_at)}{record.started_at && ` · 开始 ${time(record.started_at)}`}{record.finished_at && ` · 结束 ${time(record.finished_at)}`}</p><details><summary>核查请求标识</summary><p>{record.client_request_id}</p><p>{record.operation_id}</p></details></article>
}
