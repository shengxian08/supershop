import { useEffect, useState } from 'react'
import type { ReactNode } from 'react'
import type { CommerceApi, Role } from './api'
import { confirmedAccessDenied } from './api'
import type { MerchantOverviewApi } from './merchantOverviewApi'
import type { CartProposalApi } from './cartProposalApi'
import type { DispatchProposalApi } from './dispatchProposalApi'
import { Icon } from '../components/Icon'

export type WorkspaceTab = 'shop' | 'merchant' | 'agent' | 'catalog-proposals' | 'marketing' | 'purchases' | 'fulfillment' | 'payment-reviews' | 'aftersales' | 'merchant-aftersales' | 'refund-reviews' | 'reconciliations' | 'reconciliation-reviews'
export function AgentWorkspaceHeader({ role, accountName, storeName, portfolio, leaving, tab = 'agent', navigate, ask, tasks, logout, notifications }: {
  role: Role; accountName: string; storeName: string; portfolio: boolean; leaving: boolean; tab?: WorkspaceTab; navigate: (tab: WorkspaceTab) => void; ask: (message: string) => void; tasks: () => void; logout: () => void; notifications?: ReactNode
}) {
  const [query, setQuery] = useState('')
  const home: WorkspaceTab = role ? 'merchant' : 'agent'
  const selected = (tabs: WorkspaceTab[]) => ({ className: tabs.includes(tab) ? 'active' : undefined, 'aria-current': tabs.includes(tab) ? 'page' as const : undefined })
  return <header className="commerce-header agent-workspace-header">
    <a className="brand workbench-wordmark" aria-label={role ? '商枢商家首页' : '商枢购物助手'} href={`${portfolio ? '/demo/app' : '/app'}#${home}`} onClick={event => { if (event.button === 0 && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey) { event.preventDefault(); navigate(home) } }}><img className="workbench-brand-mark" src="/assets/shangshu-mark.svg" width="32" height="32" alt="" aria-hidden="true" /><strong>商枢</strong><span><b>{role ? '商家工作台' : '顾客工作台'}</b><small>{role ? '经营有序，增长有据' : '好商品 · 更大的可能'}</small></span></a>
    <nav aria-label="商城导航">
      <button {...selected(role ? ['merchant'] : [])} aria-label={role ? '商家工作台' : '商品浏览'} onClick={() => navigate(role ? 'merchant' : 'shop')}>首页</button>
      <button {...selected(['agent', 'catalog-proposals'])} aria-label="Agent" onClick={() => navigate('agent')}>{role ? '店铺助手' : '购物助手'}</button>
      <button {...selected(['shop'])} aria-label={role ? '商品浏览' : '商品目录'} onClick={() => navigate('shop')}>商品</button>
      <button {...selected(['purchases', 'fulfillment'])} aria-label={role === 'catalog_manager' ? '发货与履约' : '购物车与订单'} onClick={() => navigate(role === 'catalog_manager' ? 'fulfillment' : 'purchases')}>订单</button>
      {role === 'catalog_manager' && <button {...selected(['payment-reviews', 'reconciliations', 'reconciliation-reviews'])} aria-label="支付核查" onClick={() => navigate('payment-reviews')}>数据</button>}
      {role && <button {...selected(['marketing'])} onClick={() => navigate('marketing')}>营销</button>}
      <button {...selected(['aftersales', 'merchant-aftersales', 'refund-reviews'])} aria-label={role === 'catalog_manager' ? '售后审核' : '我的售后'} onClick={() => navigate(role === 'catalog_manager' ? 'merchant-aftersales' : 'aftersales')}>服务</button>
      {portfolio && <a href="/demo/learn?mode=live" target="_blank" rel="noreferrer" className="workbench-learning-link">实时链路 ↗</a>}
    </nav>
    <form className="workbench-global-search" role="search" onSubmit={event => { event.preventDefault(); if (query.trim()) { ask(query.trim()); setQuery('') } }}><Icon name="search" /><input aria-label="搜索商品、订单或问题" value={query} maxLength={500} onChange={event => setQuery(event.target.value)} placeholder="搜索商品、订单或问题…" /></form>
    {notifications ?? <button className="workbench-notifications" aria-label="查看待审批任务" onClick={tasks}><Icon name="bell" /></button>}
    <details className="workbench-account"><summary aria-label="打开账户菜单"><span className="commerce-account-avatar" aria-hidden="true">{accountName.slice(0, 1)}</span><span><strong>{accountName}</strong><small>{storeName}</small></span><Icon name="down" /></summary><div className="workbench-account-menu"><button disabled={leaving} onClick={logout}>退出本站</button>{portfolio && <button disabled={leaving} onClick={logout}>切换身份</button>}{role && <button onClick={() => navigate('purchases')}>购物车与订单</button>}</div></details>
  </header>
}

type Counts = { catalog: number | null; refunds: number | null; payments: number | null; bills: number | null; dispatch: number | null; cart: number | null; capped: boolean }
const unknown: Counts = { catalog: null, refunds: null, payments: null, bills: null, dispatch: null, cart: null, capped: false }
export function AgentApprovalBar({ api, cart, dispatch, overview, role, refresh, open, openList, navigate, onForbidden, billingAvailable = true }: {
  api: CommerceApi; cart: CartProposalApi; dispatch: DispatchProposalApi; overview: MerchantOverviewApi; role: Role; refresh: number; open: () => void; openList?: (kind: 'catalog' | 'dispatch' | 'cart') => void; navigate?: (tab: WorkspaceTab) => void; onForbidden: () => void; billingAvailable?: boolean
}) {
  const [counts, setCounts] = useState<Counts>(unknown), [error, setError] = useState(false), [loading, setLoading] = useState(true)
  useEffect(() => {
    const controller = new AbortController()
    setLoading(true); setError(false); setCounts(unknown)
    const tasks = role ? [api.proposals(controller.signal), role === 'catalog_manager' ? dispatch.list(controller.signal) : Promise.resolve([]), role === 'catalog_manager' ? overview.read(controller.signal) : Promise.resolve(null)] : [cart.list(controller.signal)]
    void Promise.allSettled(tasks).then(results => {
      if (controller.signal.aborted) return
      const forbidden = results.some(result => result.status === 'rejected' && confirmedAccessDenied(result.reason))
      if (forbidden) { onForbidden(); return }
      setError(results.some(result => result.status === 'rejected'))
      const pending = (items: { status: string; expires_at: string }[]) => items.filter(item => item.status === 'pending' && Date.parse(item.expires_at) > Date.now()).length
      if (!role) {
        const result = results[0]
        if (result.status === 'fulfilled' && Array.isArray(result.value)) setCounts({ ...unknown, cart: pending(result.value), capped: result.value.length === 20 })
      } else {
        const catalog = results[0], shipments = results[1], attention = results[2]
        const buckets = attention.status === 'fulfilled' && attention.value && !Array.isArray(attention.value) ? attention.value.buckets : null
        setCounts({ ...unknown,
          catalog: catalog.status === 'fulfilled' && Array.isArray(catalog.value) ? pending(catalog.value) : null,
          dispatch: shipments.status === 'fulfilled' && Array.isArray(shipments.value) ? pending(shipments.value) : null,
          refunds: role !== 'catalog_manager' ? 0 : buckets?.find(bucket => bucket.kind === 'refund_review')?.count ?? null,
          payments: role !== 'catalog_manager' ? 0 : buckets?.find(bucket => bucket.kind === 'payment_review')?.count ?? null,
          bills: role !== 'catalog_manager' ? 0 : buckets?.find(bucket => bucket.kind === 'bill_attention')?.count ?? null,
          capped: catalog.status === 'fulfilled' && Array.isArray(catalog.value) && catalog.value.length === 20 || shipments.status === 'fulfilled' && Array.isArray(shipments.value) && shipments.value.length === 20 || !!buckets?.some(bucket => bucket.capped),
        })
      }
    }).finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [api, cart, dispatch, overview, role, refresh, onForbidden])
  const numbers = role ? [counts.catalog, counts.refunds, counts.payments, ...(billingAvailable ? [counts.bills] : []), counts.dispatch] : [counts.cart]
  const total = numbers.every(value => value !== null) ? numbers.reduce<number>((sum, value) => sum + (value ?? 0), 0) : null
  const needsAttention = !loading && !!role && (role === 'catalog_editor' ? (counts.catalog ?? 0) > 0 : numbers.some(value => value !== null && value > 0))
  const text = (value: number | null) => loading || value === null ? '—' : value
  return <section className="workbench-approval-bar" aria-label="待处理任务概览" aria-busy={loading}>
    <button className="approval-total" aria-label="待确认操作" aria-description={needsAttention ? '有待处理审批' : undefined} title={needsAttention ? '有待处理审批' : undefined} onClick={open}><span className="approval-clock"><Icon name="clock" /></span><strong>{role ? '待我审批' : '待我确认'} <em>{text(total)}</em> 项{needsAttention && <span className="approval-attention-dot" aria-hidden="true" />}</strong></button>
    <div className="approval-counts">{role ? <><span><button onClick={() => openList ? openList('catalog') : open()}><b>{text(counts.catalog)}</b> 个商品变更待审核</button></span><span><button disabled={role !== 'catalog_manager'} onClick={() => navigate?.('refund-reviews')}><b>{text(counts.refunds)}</b> 个退款核查待处理</button></span><span><button disabled={role !== 'catalog_manager'} onClick={() => navigate?.('payment-reviews')}><b>{text(counts.payments)}</b> 个支付记录待核查</button></span>{billingAvailable && counts.bills !== 0 && <span><button disabled={role !== 'catalog_manager'} onClick={() => navigate?.('reconciliation-reviews')}><b>{text(counts.bills)}</b> 个账单差异待处理</button></span>}{!!counts.dispatch && <span><button onClick={() => openList ? openList('dispatch') : open()}><b>{counts.dispatch}</b> 个发货方案待确认</button></span>}</> : <span><button onClick={() => openList ? openList('cart') : open()}><b>{text(counts.cart)}</b> 个购物车方案待确认</button></span>}</div>
    <button className="approval-view-all" onClick={open}>查看全部<Icon name="arrow" /></button>
    {(error || counts.capped) && <span className="approval-data-note" title={error ? '部分待办读取失败，未知数量以 — 显示，可打开列表重新核对。' : '提案数量基于当前身份最近 20 条记录；部分运营数量达到接口上限。'}>{error ? '部分数据待核对' : '最近记录'}</span>}
  </section>
}
