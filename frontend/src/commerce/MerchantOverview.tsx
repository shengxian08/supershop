import { useEffect, useState } from 'react'
import { confirmedAccessDenied } from './api'
import type { AttentionKind, MerchantOverviewApi, Overview } from './merchantOverviewApi'

export type AttentionDestination = 'payment-reviews' | 'merchant-aftersales' | 'refund-reviews' | 'reconciliation-reviews'
const content: Record<AttentionKind, { title: string; description: string; empty: string; action: string; destination: AttentionDestination }> = {
  payment_review: { title: '支付待核查', description: '付款结果尚待核实，请查询原支付记录。', empty: '当前没有待核查支付。', action: '进入支付核查', destination: 'payment-reviews' },
  aftersale_requested: { title: '售后待审核', description: '整单申请由商家人工审核。', empty: '当前没有待审核申请。', action: '审核售后申请', destination: 'merchant-aftersales' },
  return_in_transit: { title: '退货待跟进与验收', description: '提交退货运单后，先核实收货再验收退款。', empty: '当前没有待跟进退货。', action: '跟进退货与验收', destination: 'merchant-aftersales' },
  refund_review: { title: '退款待核查', description: '退款结果待核实，不代表已退款成功。', empty: '当前没有待核查退款。', action: '进入退款核查', destination: 'refund-reviews' },
  bill_attention: { title: '账单待处理', description: '快照中未处理或正在处理的差异条目。', empty: '已有成功快照中没有待处理差异。', action: '处理账单差异', destination: 'reconciliation-reviews' },
}

export function MerchantOverview({ api, onNavigate, onForbidden }: { api: MerchantOverviewApi; onNavigate: (target: AttentionDestination) => void; onForbidden: () => void }) {
  const [view, setView] = useState<Overview | null>(null), [loading, setLoading] = useState(true), [error, setError] = useState(false), [refresh, setRefresh] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    setLoading(true); setError(false); setView(null)
    void api.read(controller.signal).then(value => { if (!controller.signal.aborted) setView(value) })
      .catch(cause => { if (!controller.signal.aborted) { setError(true); if (confirmedAccessDenied(cause)) onForbidden() } })
      .finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [api, onForbidden, refresh])
  return <section className="merchant-overview commerce-main" aria-labelledby="merchant-overview-title" aria-busy={loading}>
    <div className="commerce-heading"><div><p className="eyebrow">商家运营</p><h2 id="merchant-overview-title">需要关注</h2><p>先处理待办，再继续管理商品。</p></div>
      <div className="overview-actions"><button onClick={() => document.getElementById('merchant-product-title')?.focus()}>管理商品</button><button disabled={loading} onClick={() => setRefresh(v => v + 1)}>刷新待办</button></div></div>
    {loading && <p role="status">正在读取商家待办…</p>}
    {error && <p role="alert" className="safe-error">待办暂不可用，请刷新重试。当前数量尚未确认。</p>}
    {view && <><p className="muted overview-time">统计于 <time dateTime={view.snapshot_at}>{new Date(view.snapshot_at).toLocaleString('zh-CN')}</time> · 超过 1,000 条显示 1,000+；进入处理页后请核对最新状态。</p>
      <div className="overview-grid">{view.buckets.map(bucket => {
        const item = content[bucket.kind]
        return <article className={`commerce-card overview-card ${bucket.count ? 'has-attention' : ''}`} key={bucket.kind}>
          <h3>{item.title}</h3><p className="overview-count">{bucket.count.toLocaleString('zh-CN')}{bucket.capped ? '+' : ''}<span>条</span></p>
          <p>{bucket.count ? item.description : item.empty}</p>
          {!bucket.count && bucket.kind === 'return_in_transit' && <p className="muted">{item.description}</p>}
          <button onClick={() => onNavigate(item.destination)}>{item.action}</button>
        </article>
      })}</div><p className="muted overview-footnote">售后入口打开全部人工审核记录；账单数量仅覆盖已有成功快照，不代表所有日期均已对账。</p></>}
  </section>
}
