import { useSuccessFeedback } from './SuccessNotice'
import { AftersaleDialog } from './AftersaleDialog'
import { ProductThumbnail } from './ProductPhoto'
import { displayProductName } from '../components/resultFormatting'
import './refund-review-products.css'
import { useCallback, useEffect, useRef, useState } from 'react'
import { usePageContext } from '../context/UiContext'
import './commerce-layout.css'
import { money } from '../components/ResultCards'
import { CommerceError, confirmedAccessDenied } from './api'
import { definiteAdmissionFailure, missingRecovery } from './recoveryErrors'
import type { Page } from './api'
import { normalizeRecheckReason } from './paymentReviewApi'
import type { ManagedPayment, PaymentFilter, PaymentRecheck, PaymentReviewApi, PaymentReviewDetail, PaymentReviewRecovery, PaymentState } from './paymentReviewApi'

const states: Record<PaymentState, string> = { review: '待核实', creating: '创建中', open: '待付款', processing: '渠道处理中', paid: '已到账', expired: '已关闭' }
const orderLabels: Record<string, string> = { pending_payment: '待付款', cancelled: '已取消', refund_pending: '退款处理中', refunded: '已退款', paid: '已付款', processing: '处理中', shipped: '已发货', delivered: '已送达' }
const observedLabels = { missing: '未找到', open: '未支付', processing: '处理中', paid: '已支付', closed: '已关闭', review: '需核实' }
const results = { paid: '核查已确认到账', closed: '核查已确认关闭', unresolved: '核查后仍未解决', failed: '本次核查失败', cancelled: '本次核查已取消', superseded: '支付状态已由其他流程更新' }
const explanations = {
  paid: '经渠道认证的结果已交由原支付流程校验处理。请核对下方最新订单与库存状态。',
  closed: '渠道已确认交易关闭。此结果不代表退款，请核对最新订单与库存状态。',
  unresolved: '本次查询没有获得可安全结算的结果，支付仍需核实；未人工改写到账或释放库存。',
  failed: '本次未获得可用查询结果。核对失败信息后，可在允许时间再次提出核查。',
  cancelled: '权限或执行条件不再满足，核查已取消。请由有权限的管理员检查。',
  superseded: '其他通知或任务已更新支付，本次核查未覆盖该结果。请以最新支付详情为准。',
}
const message = (cause: unknown) => cause instanceof CommerceError ? cause.message : '暂时无法确认核查结果，请恢复原请求或刷新记录。'
const merchantFailure = (code: NonNullable<ManagedPayment['failure_code']>) => code === 'PAYMENT_REVIEW_REQUIRED' ? '原支付仍需核实，请核对渠道交易、订单与库存状态。'
  : code === 'PAYMENT_VERIFICATION_FAILED' ? '渠道结果校验未通过，请核对商户配置及原交易信息。' : new CommerceError(0, code).message
const activeOperation = (p: PaymentRecheck) => p.status === 'queued' || p.status === 'running'
const emptyPage: Page<ManagedPayment> = { items: [], has_more: false, next_cursor: null }

function PaymentProducts({ products, detail = false }: { products: ManagedPayment['products']; detail?: boolean }) {
  if (!products?.length) return null
  return <div className={`refund-products${detail ? ' refund-products-detail' : ''}`} aria-label="支付订单商品">
    {products.map(product => <div className="refund-product" key={product.product_id}>
      <ProductThumbnail product={product} />
      <div className="refund-product-copy"><strong>{displayProductName(product.name)}</strong><span>数量 × {product.quantity}</span></div>
    </div>)}
  </div>
}

export function PaymentReviews({ api, recovery, onForbidden, initialId }: { api: PaymentReviewApi; recovery: Map<string, PaymentReviewRecovery>; onForbidden: () => void; initialId?: string | null }) {
  const success = useSuccessFeedback()
  const [filter, setFilter] = useState<PaymentFilter>('all'), [cursors, setCursors] = useState<(string | null)[]>([null])
  const [page, setPage] = useState<Page<ManagedPayment>>(emptyPage), [refresh, setRefresh] = useState(0), [loading, setLoading] = useState(true)
  const [selected, setSelected] = useState<string | null>(initialId ?? null), [detail, setDetail] = useState<PaymentReviewDetail | null>(null), [detailRefresh, setDetailRefresh] = useState(0), [detailLoading, setDetailLoading] = useState(false)
  const selectedPayment = detail?.payment ?? page.items.find(item => item.payment_id === selected)
  usePageContext('payment-reviews', { selection: selectedPayment ? [{ kind: 'order', id: selectedPayment.order_id, label: selectedPayment.order_no }] : [], candidates: page.items.map(item => ({ kind: 'order', id: item.order_id, label: item.order_no })), truncated: page.has_more, filters: { status: filter } })
  const [reason, setReason] = useState(''), [error, setError] = useState(''), [busy, setBusy] = useState(false), [record, setRecord] = useState<PaymentRecheck | null>(null)
  const [notice, setNotice] = useState('')
  const [pending, setPending] = useState(() => [...recovery.values()]), [now, setNow] = useState(Date.now), [visible, setVisible] = useState(() => document.visibilityState !== 'hidden')
  const read = useRef<AbortController | null>(null), detailRead = useRef<AbortController | null>(null), write = useRef<AbortController | null>(null), denied = useRef(false)
  const fail = useCallback((cause: unknown) => {
    setError(message(cause))
    if (confirmedAccessDenied(cause)) {
      denied.current = true; read.current?.abort(); detailRead.current?.abort(); write.current?.abort()
      recovery.clear(); setPending([]); setPage(emptyPage); setSelected(null); setDetail(null); setRecord(null); setReason(''); onForbidden()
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
        setDetail(value); setError('')
        setRecord(old => old ? value.rechecks.find(p => p.operation_id === old.operation_id) ?? old : null)
        if (value.payment.recheck_pending || value.rechecks.some(activeOperation)) timer = setTimeout(() => void poll(), 2000)
      } catch (cause) { if (!controller.signal.aborted) { setDetail(null); fail(cause) } }
      finally { if (!controller.signal.aborted) setDetailLoading(false) }
    }
    void poll(true)
    return () => { controller.abort(); clearTimeout(timer) }
  }, [api, selected, detailRefresh, visible, busy, fail])
  function select(id: string) { setSelected(id); setDetail(null); setReason(''); setRecord(null); setError(''); setDetailRefresh(v => v + 1) }
  function closeDetail() { if (busy) return; detailRead.current?.abort(); setSelected(null); setDetail(null); setRecord(null); setDetailLoading(false) }
  function navigate(next: (string | null)[]) { setCursors(next); setSelected(null); setDetail(null); setReason(''); setRecord(null) }
  async function execute(value: PaymentReviewRecovery, recover = false) {
    if (denied.current || write.current || !visible || (!recover && recovery.size)) return
    const controller = new AbortController(); write.current = controller
    recovery.set(value.paymentId, value); setPending([...recovery.values()]); setBusy(true); setError(''); setNotice('')
    let stage: 'read' | 'submit' = recover ? 'read' : 'submit'
    try {
      let result: PaymentRecheck | null = null
      if (recover) {
        try { result = await api.recheck(value.paymentId, value.input.client_request_id, controller.signal) }
        catch (cause) { if (!missingRecovery(cause, 'PAYMENT_NOT_FOUND')) throw cause }
      }
      if (controller.signal.aborted) return
      if (!result) { stage = 'submit'; result = await api.submit(value.paymentId, value.input, controller.signal) }
      if (controller.signal.aborted) return
      if (result.payment_id !== value.paymentId || result.client_request_id !== value.input.client_request_id || result.reason !== value.input.reason) throw new CommerceError(0, 'invalid')
      success({ eventKey: `payment-recheck:${value.input.client_request_id}`, title: recover ? '原支付核查请求已确认' : '支付核查请求提交成功', detail: '核查请求已记录，付款结果请以最新核查状态为准。' })
      recovery.delete(value.paymentId); setPending([...recovery.values()]); setRecord(result); setSelected(value.paymentId); setReason(''); setDetailRefresh(v => v + 1)
    } catch (cause) { if (!controller.signal.aborted) {
      // A definitive admission rejection proves this POST did not create work.
      // GET failures and ambiguous writes must retain the original identity.
      if (stage === 'submit' && definiteAdmissionFailure(cause)) {
        recovery.delete(value.paymentId); setPending([...recovery.values()]); setDetail(null)
        setRefresh(v => v + 1); setDetailRefresh(v => v + 1)
        setNotice('核查请求未被受理，已重新读取支付状态。请核对当前条件后再操作。')
      }
      fail(cause)
    } }
    finally { if (write.current === controller) { write.current = null; if (!controller.signal.aborted) setBusy(false) } }
  }
  const payment = detail?.payment, normalized = normalizeRecheckReason(reason)
  const cooldown = payment?.next_recheck_at ? Math.max(0, Math.ceil((Date.parse(payment.next_recheck_at) - now) / 1000)) : 0
  const eligible = !!payment && payment.state === 'review' && payment.provider_matches && !payment.recheck_pending && !detail.rechecks.some(activeOperation) && cooldown === 0
  const blocked = busy || pending.length > 0
  const feedback = <>
    {error && <p role="alert" className="safe-error">{error}</p>}
    {notice && <p role="status" className="catalog-notice">{notice}</p>}
    {pending.map(p => <section className="catalog-notice payment-recovery" key={p.paymentId} aria-label="待恢复支付核查"><p>核查请求结果尚未确认，已保留原请求编号与原因。请先查询原记录；仅记录不存在时重试同一请求。</p><p>支付编号 {p.paymentId}</p><p>原核查原因：{p.input.reason}</p><button disabled={busy} onClick={() => void execute(p, true)}>查询并恢复原核查请求</button></section>)}
  </>
  return <main className="commerce-main payment-review-workspace commerce-layout">
    <div className="commerce-heading"><div><p className="eyebrow">支付运营</p><h1>支付核查</h1><p>审阅异常支付，向微信渠道查询原交易结果，并保留核查原因与处理记录。</p></div></div>
    <div className="catalog-notice commerce-list-toolbar"><p>此操作仅查询原交易，由服务器核验渠道结果后处理。不会创建付款码、主动关单、人工标记到账或退款。</p><button disabled={busy || loading} onClick={() => setRefresh(v => v + 1)}>刷新支付列表</button></div>
    {!selected && feedback}
    <div className="payment-review-grid commerce-split review-list-layout"><section className="commerce-card purchase-panel commerce-panel" aria-label="支付核查列表">
      <div className="card-title commerce-panel-header"><h2>支付记录</h2><label className="payment-review-filter">支付状态<select aria-label="筛选支付状态" value={filter} disabled={busy} onChange={e => { setFilter(e.target.value as PaymentFilter); navigate([null]) }}><option value="review">待核实</option><option value="all">全部状态</option>{(['creating', 'open', 'processing', 'paid', 'expired'] as const).map(s => <option key={s} value={s}>{states[s]}</option>)}</select></label></div>
      <div className={`commerce-panel-body${!page.items.length ? ' commerce-panel-empty' : ''}`}>
      {loading && <p role="status">正在读取支付记录…</p>}
      {!loading && !page.items.length && <p className="commerce-empty">当前筛选下暂无支付记录。</p>}
      {page.items.map(p => <article className={`merchant-order-summary${selected === p.payment_id ? ' commerce-record-selected' : ''}`} key={p.payment_id}><div className="card-title"><h3 className="commerce-record-title" title={p.order_no}>{p.order_no}</h3><span className={`catalog-badge${p.state === 'review' ? ' payment-review-badge' : ''}`}>{states[p.state]}</span></div><PaymentProducts products={p.products} /><p className="payment-review-total">{money(p.amount_minor, p.currency)}</p><p className="muted">更新于 {new Date(p.updated_at).toLocaleString('zh-CN')}</p>{!p.provider_matches && <p className="safe-error">支付渠道配置不匹配或未启用</p>}{p.recheck_pending && <p role="status">已有核查正在排队或执行</p>}<button disabled={busy || loading} aria-label={`查看核查详情 · ${p.order_no}`} aria-pressed={selected === p.payment_id} onClick={() => select(p.payment_id)}>查看核查详情</button></article>)}
      </div>
      <nav className="payment-review-pagination commerce-panel-footer" aria-label="支付记录分页"><button disabled={busy || loading || cursors.length === 1} onClick={() => navigate(cursors.slice(0, -1))}>上一页支付</button><span>第 {cursors.length} 页</span><button disabled={busy || loading || !page.has_more} onClick={() => navigate([...cursors, page.next_cursor])}>下一页支付</button></nav>
    </section></div>
    {selected && <AftersaleDialog open busy={busy} heading="支付详情与核查记录" onClose={closeDetail}
      actions={<button disabled={busy || detailLoading} onClick={() => { setError(''); setDetailRefresh(v => v + 1) }}>刷新支付详情</button>}>
      <section className="review-detail-content" aria-label="支付核查详情">
      {feedback}
      {detailLoading && <p role="status">正在读取支付详情…</p>}
      {record && <section className="payment-review-current" aria-label="本次核查请求"><h3>本次核查请求</h3><RecheckRecord record={record} /></section>}
      {payment && <><h3 className="commerce-detail-id">{payment.order_no}</h3><PaymentProducts products={payment.products} detail /><p className="payment-review-total">{money(payment.amount_minor, payment.currency)} <span className="catalog-badge">{states[payment.state]}</span></p>
        <dl className="shipment-facts"><div><dt>订单状态</dt><dd>{orderLabels[payment.order_status] ?? payment.order_status}</dd></div><div><dt>库存预留</dt><dd>{{ held: '仍在预留', released: '已释放', consumed: '已消费' }[payment.reservation_status]}</dd></div><div><dt>原交易已提交</dt><dd>{payment.submitted ? '是' : '否'}</dd></div><div><dt>顾客取消请求</dt><dd>{payment.cancel_requested ? '已提出' : '未提出'}</dd></div><div><dt>渠道交易号</dt><dd>{payment.transaction_id ?? '尚无记录'}</dd></div><div><dt>支付有效期</dt><dd>{new Date(payment.expires_at).toLocaleString('zh-CN')}</dd></div></dl>
        {payment.failure_code && <p className="safe-error">{merchantFailure(payment.failure_code)}</p>}
        {!payment.provider_matches && <p className="catalog-notice">支付渠道配置不匹配或未启用。可查看历史记录，当前不能提交核查。</p>}
        {payment.state !== 'review' && <p className="muted">仅“待核实”的支付可提交核查。</p>}
        {(payment.recheck_pending || detail.rechecks.some(activeOperation)) && <p role="status" className="catalog-notice">已有核查排队或执行中，当前可见详情每 2 秒刷新。</p>}
        {cooldown > 0 && <p role="status">下次可提交核查：{new Date(payment.next_recheck_at!).toLocaleString('zh-CN')}（约 {cooldown} 秒后）</p>}
        {eligible && <form className="product-form payment-recheck-form" onSubmit={event => { event.preventDefault(); if (!blocked && !detailLoading && normalized) void execute({ paymentId: payment.payment_id, input: { client_request_id: crypto.randomUUID(), reason: normalized } }) }}><label>核查原因<textarea aria-label="核查原因" maxLength={200} value={reason} disabled={blocked || detailLoading} onChange={event => setReason(event.target.value)} placeholder="说明本次需要核实的支付问题" required /></label><p className="muted">1–200 字；请填写业务原因，勿输入顾客地址、联系电话或密钥。空白将规范为单个空格，不允许控制字符。</p>{reason && !normalized && <p className="safe-error">请填写有效核查原因，不得包含换行或隐藏控制字符。</p>}<button className="primary" disabled={blocked || detailLoading || !normalized}>提交支付核查</button></form>}
        <h3 className="payment-review-history-title">最近 20 条核查记录</h3>{!detail.rechecks.length && <p className="muted">尚无核查记录。</p>}
        <div className="payment-review-history">{detail.rechecks.map(r => <RecheckRecord key={r.operation_id} record={r} />)}</div>
        <details><summary>支付与订单标识</summary><p>支付：{payment.payment_id}</p><p>订单：{payment.order_id}</p><p>创建于 {new Date(payment.created_at).toLocaleString('zh-CN')}</p><p>更新于 {new Date(payment.updated_at).toLocaleString('zh-CN')}</p></details>
      </>}
      </section>
    </AftersaleDialog>}
  </main>
}

function RecheckRecord({ record }: { record: PaymentRecheck }) {
  return <article className="payment-review-operation"><h4 role="status">{record.outcome ? results[record.outcome] : record.status === 'running' ? '正在查询原交易' : '核查请求已排队'}</h4><p>原因：{record.reason}</p>{record.outcome && <p className="muted">{explanations[record.outcome]}</p>}{record.observed_state && <p>本次渠道查询结果：{observedLabels[record.observed_state]}</p>}{record.payment_state && <p>本次处理后的支付状态：{states[record.payment_state]}</p>}{record.failure_code && <p className="safe-error">{merchantFailure(record.failure_code)}</p>}<p className="muted">提交 {new Date(record.created_at).toLocaleString('zh-CN')}{record.started_at && ` · 开始 ${new Date(record.started_at).toLocaleString('zh-CN')}`}{record.finished_at && ` · 结束 ${new Date(record.finished_at).toLocaleString('zh-CN')}`}</p><details><summary>核查请求标识</summary><p>{record.client_request_id}</p><p>{record.operation_id}</p></details></article>
}
