import { AgentAftersaleProposal } from './AgentAftersaleProposal'
import { SuccessFeedbackProvider } from './SuccessNotice'
import { createAgentAftersaleApi } from './agentAftersaleApi'
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { createCommerceApi, CommerceError, confirmedAccessDenied, confirmedSessionExpired } from './api'
import type { Product, Proposal, Role, Session, SignedIn } from './api'
import { createApiClient } from '../api/client'
import { isUuid } from '../api/contracts'
import { App } from '../App'
import { MerchantOrderPhotosProvider } from '../components/MerchantOrderPhotos'
import type { ChatHandle, RunSummaryContext } from '../App'
import { Merchant } from './Merchant'
import { MerchantOverview } from './MerchantOverview'
import { createMerchantOverviewApi } from './merchantOverviewApi'
import { Shop } from './Shop'
import { MarketingWorkspace } from './MarketingWorkspace'
import { Proposals } from './Proposals'
import { RunProposals } from './RunProposals'
import { ExecutionSteps } from './ExecutionSteps'
import { createExecutionApi, type StepLink } from './executionApi'
import { createRunProposalApi, type RunProposal } from './runProposalApi'
import { ImageProposals } from './ImageProposals'
import { CartProposals } from './CartProposals'
import { createCartProposalApi, type CartRecovery } from './cartProposalApi'
import { DispatchProposals } from './DispatchProposals'
import { BatchDispatchProposals } from './BatchDispatchProposals'
import { DispatchCompletionReply } from './DispatchCompletionReply'
import { readDispatchReceipts } from './dispatchPresentation'
import type { DispatchCompletionEvent } from './RunProposalSummary'
import type { DispatchBatchSource } from './BatchDispatchProposals'
import type { DispatchProposal } from './dispatchProposalApi'
import type { DispatchSourceEvent } from './RunProposalSummary'
import { createDispatchProposalApi } from './dispatchProposalApi'
import type { DispatchRecovery } from './dispatchProposalApi'
import { createPurchasingApi } from './purchasingApi'
import { createAddressBookApi } from './addressBookApi'
import { createPaymentApi } from './paymentApi'
import { RefundReviews } from './RefundReviews'
import { createRefundReviewApi } from './refundReviewApi'
import type { RefundReviewRecovery } from './refundReviewApi'
import { PaymentReviews } from './PaymentReviews'
import { createPaymentReviewApi } from './paymentReviewApi'
import type { PaymentReviewRecovery } from './paymentReviewApi'
import { createFulfillmentApi } from './fulfillmentApi'
import { MerchantFulfillment } from './Fulfillment'
import { MerchantNotifications } from './MerchantNotifications'
import { createMerchantNotificationApi } from './merchantNotificationApi'
import { Purchasing, usePurchasing } from './Purchasing'
import type { CheckoutPaymentMode } from './Purchasing'
import type { PurchaseActivity } from './PurchaseProgress'
import { PaymentProgressDialog } from './PaymentProgressDialog'
import { useOrderStatusSync } from './useOrderStatusSync'
import type { OrderReference } from './purchaseState'
import { Aftersales } from './Aftersales'
import { AftersaleRequestDialog } from './AftersaleRequestDialog'
import { businessDestination } from './businessActions'
import { ProductDetails } from './ProductDetails'
import { OrderDetails } from './OrderDetails'
import { createAftersalesApi } from './aftersalesApi'
import type { AfterSaleDetail, AfterSaleRecovery } from './aftersalesApi'
import type { PurchaseOrder } from './purchasingApi'
import './commerce.css'
import './agent-workspace.css'
import { Reconciliations } from './Reconciliations'
import { createReconciliationApi } from './reconciliationApi'
import type { ReconciliationInput } from './reconciliationApi'
import { ReconciliationReviews } from './ReconciliationReviews'
import { createReconciliationReviewApi } from './reconciliationReviewApi'
import type { BillReviewPending, BillReviewTarget } from './reconciliationReviewApi'
import { AgentApprovalBar, AgentWorkspaceHeader } from './AgentWorkspaceChrome'
import type { WorkspaceTab } from './AgentWorkspaceChrome'
import { RunProposalSummary } from './RunProposalSummary'
import type { CatalogReadyEvent, CatalogSourceEvent, CatalogCompletionEvent } from './RunProposalSummary'
import type { CatalogPublicationFact } from './catalogPublication'
import { catalogRunKey, readCatalogConfirmation } from './catalogCompletion'
import type { CatalogRunCompletion } from './catalogCompletion'
import { CatalogCompletionReply } from './CatalogCompletionReply'
import { CatalogProposalProgress } from './CatalogProposalProgress'
import { ResponsivePanel } from '../components/ResponsivePanel'
import { Icon } from '../components/Icon'
import type { IconName } from '../components/Icon'
import './agent-workbench.css'
import './assistant-codex.css'
import './commerce-light.css'
import { UiContextProvider, useUiContext } from '../context/UiContext'
import { displayProductName } from '../components/resultFormatting'
import type { WorkflowAction } from '../api/interaction'
import { WorkflowTasks } from '../components/WorkflowTasks'
import type { WorkflowActionHandler } from '../components/WorkflowTasks'
import { watchOrderChanges } from './orderChanges'

const anonymousApi = createCommerceApi()
export function CommerceApp() {
  const portfolio = window.location.pathname.startsWith('/demo/app')
  const [session, setSession] = useState<Session | null>(null), [error, setError] = useState(''), [check, setCheck] = useState(0)
  const expired = useCallback(() => {
    setSession({ authenticated: false, login_available: true })
    setError(portfolio ? '登录已失效，请重新登录。' : '登录已过期，请重新登录。')
    window.history.replaceState(null, '', portfolio ? '/demo/app' : '/app')
  }, [portfolio])
  useEffect(() => {
    const controller = new AbortController()
    void anonymousApi.session(controller.signal).then(value => {
      if (!controller.signal.aborted) { setSession(value); setError('') }
    }).catch(cause => { if (!controller.signal.aborted) {
      if (confirmedSessionExpired(cause)) expired()
      else setError('暂时无法读取登录状态，请重试。')
    } })
    return () => controller.abort()
  }, [check, expired])
  if (session?.authenticated) return <UiContextProvider key={`${session.tenant_id}:${session.customer_id}:${session.subject}:${session.csrf_token}`}><SuccessFeedbackProvider><Workspace
    session={session} expired={expired} portfolio={portfolio} signedOut={() => { if (portfolio) { window.location.assign('/demo'); return }; setSession({ authenticated: false, login_available: true }); setError(''); window.history.replaceState(null, '', '/app') }} /></SuccessFeedbackProvider></UiContextProvider>
  return <div className="commerce-shell"><BrandHeader portfolio={portfolio} /><main className="commerce-login commerce-card"><p className="eyebrow">自营商城</p>
    <h1>登录电商工作空间</h1><p>浏览商品、管理自己的会话，商家可按授权管理和发布商品。</p>
    {error && <p role="alert" className="safe-error">{error}</p>}
    {!session && !error && <p role="status">正在检查登录状态…</p>}
    {session && (session.login_available ? (portfolio ? <a className="primary" href="/demo">重新登录</a>
      : <form method="post" action="/auth/login"><button className="primary" type="submit">安全登录</button></form>)
      : <p>本站尚未配置登录服务，请由管理员完成身份提供方配置。</p>)}
    {error && <button onClick={() => setCheck(v => v + 1)}>重新检查</button>}
  </main></div>
}
function BrandHeader({ children, portfolio = false }: { children?: React.ReactNode; portfolio?: boolean }) {
  return <header className="commerce-header"><a className="brand" href={portfolio ? '/demo/app' : '/app'}><img src="/assets/shangshu-mark.svg" width="28" height="28" alt="" />商枢</a>{children}</header>
}
interface CatalogOrigin { sessionId: string; runId: string; accessEpoch: number; digest?: string; productId?: string | null; completeSet?: boolean; proposal?: Proposal }
interface CatalogPublicationSource { origin: CatalogOrigin; proposalId: string; productId: string; revision: number }
function originalDispatchRecovery(recovery: Map<string, DispatchRecovery>) {
  const value = [...recovery.values()].find(value => value.batchSource || !value.batch)
  return value ? { batch: value.batchSource ?? null, proposalId: value.batchSource?.proposalIds[0] ?? value.id } : null
}

function Workspace({ session, expired, signedOut, portfolio }: { session: SignedIn; expired: () => void; signedOut: () => void; portfolio: boolean }) {
  const uiContext = useUiContext()
  const { activate: activateContext, invalidatePreviews } = uiContext
  const [portfolioModel, setPortfolioModel] = useState<'deterministic' | 'deepseek'>('deterministic')
  const [checkoutPaymentMode, setCheckoutPaymentMode] = useState<CheckoutPaymentMode>(portfolio ? 'unavailable' : 'manual')
  useEffect(() => {
    if (!portfolio) return
    const controller = new AbortController()
    void fetch('/demo/meta', { signal: controller.signal, credentials: 'same-origin', cache: 'no-store' })
      .then(response => response.ok ? response.json() as Promise<unknown> : null)
      .then(value => {
        if (controller.signal.aborted || !value || typeof value !== 'object') return
        if ('model_provider' in value && value.model_provider === 'deepseek') setPortfolioModel('deepseek')
        if ('checkout_payment_mode' in value && value.checkout_payment_mode === 'synthetic_auto') setCheckoutPaymentMode('synthetic_auto')
      }).catch(() => {})
    return () => controller.abort()
  }, [portfolio])
  const [role, setRole] = useState<Role>(null), [accessError, setAccessError] = useState(''), [accessCheck, setAccessCheck] = useState(0)
  const previousAccessRole = useRef<Role>(null)
  const [requestedTab, setTab] = useState<WorkspaceTab | null>(() => {
    const requested = window.location.hash.slice(1)
    const tabs: WorkspaceTab[] = ['shop', 'merchant', 'agent', 'catalog-proposals', 'marketing', 'purchases', 'fulfillment', 'payment-reviews', 'aftersales', 'merchant-aftersales', 'refund-reviews', 'reconciliations', 'reconciliation-reviews']
    if (tabs.includes(requested as WorkspaceTab)) return requested as WorkspaceTab
    const recovery = new URLSearchParams(window.location.search)
    return recovery.get('session') || recovery.get('request') ? 'agent' : null
  })
  const tab: WorkspaceTab = requestedTab ?? (role ? 'merchant' : 'agent')
  const [logoutError, setLogoutError] = useState(''), [leaving, setLeaving] = useState(false)
  const [proposalTarget, setProposalTarget] = useState<Pick<RunProposal, 'kind' | 'proposal_id'> | null>(null)
  const proposalFocus = useRef<HTMLDivElement>(null)
  const [showProposals, setShowProposals] = useState(false)
  const [catalogProgress, setCatalogProgress] = useState<CatalogReadyEvent | null>(null)
  const [catalogCompletions, setCatalogCompletions] = useState<Record<string, CatalogRunCompletion>>({})
  const catalogOrigins = useRef(new Map<string, CatalogOrigin>()).current
  const catalogNavigationAllowed = useRef(false)
  const catalogAccessEpoch = useRef(0), catalogVerifiedRole = useRef<Role>(null)
  const [catalogReturn, setCatalogReturn] = useState<{ source: CatalogPublicationSource; request: number; mode: 'confirmation' | 'publication' } | null>(null)
  const pendingPublicationFocus = useRef<(CatalogPublicationSource & { restoring: boolean; mode: 'confirmation' | 'publication' }) | null>(null)
  const pendingDispatchFocus = useRef<{ sessionId: string; runId: string; request: number; accessEpoch: number } | null>(null)
  const publicationPosition = useRef(0)
  const [catalogReplyFocus, setCatalogReplyFocus] = useState<{ runId: string; request: number } | null>(null)
  const catalogSeen = useRef(new Set<string>()).current
  const catalogConversation = useRef<{ sessionId: string | null; selectionVersion: number }>({ sessionId: null, selectionVersion: 0 })
  const [merchantProductTarget, setMerchantProductTarget] = useState<{ id: string; request: number; source: CatalogPublicationSource | null } | null>(null)
  const catalogPage = useRef<HTMLElement>(null)
  const [showWorkflows, setShowWorkflows] = useState(false)
  const [aftersaleTarget, setAftersaleTarget] = useState<{ id: string; request: number } | null>(null)
  useLayoutEffect(() => { activateContext(tab === 'catalog-proposals' ? 'agent' : tab) }, [activateContext, tab])
  const [approvalRefresh, setApprovalRefresh] = useState(0)
  const refreshActivity = useCallback(() => setApprovalRefresh(value => value + 1), [])
  const [proposalAccessDenied, setProposalAccessDenied] = useState(false)
  const [approvalsVisible, setApprovalsVisible] = useState(() => document.visibilityState !== 'hidden')
  const [proposalKind, setProposalKind] = useState<'catalog' | 'image' | 'dispatch' | 'cart' | 'aftersale'>('catalog')
  const [cartRecovery] = useState(() => new Map<string, CartRecovery>())
  useEffect(() => {
    const protect = (event: BeforeUnloadEvent) => { if (cartRecovery.size) { event.preventDefault(); event.returnValue = '' } }
    window.addEventListener('beforeunload', protect)
    return () => window.removeEventListener('beforeunload', protect)
  }, [cartRecovery])
  const [dispatchRecovery] = useState(() => new Map<string, DispatchRecovery>())
  const [dispatchBatch, setDispatchBatch] = useState<DispatchBatchSource | null>(null)
  const dispatchOrigins = useRef(new Map<string, DispatchBatchSource>()).current
  const dispatchSeen = useRef(new Set<string>()).current
  const [dispatchReceipts, setDispatchReceipts] = useState<Record<string, DispatchProposal[]>>({})
  const [dispatchConfirmations, setDispatchConfirmations] = useState<Record<string, DispatchProposal[]>>({})
  const [aftersaleRecovery] = useState(() => new Map<string, AfterSaleRecovery>())
  const [aftersaleOrder, setAftersaleOrder] = useState<PurchaseOrder | null>(null)
  const [aftersaleDialog, setAftersaleDialog] = useState<{ id: string; merchant: boolean } | null>(null)
  const [productDialog, setProductDialog] = useState<string | null>(null)
  const [orderDialog, setOrderDialog] = useState<string | null>(null)
  const [chatOrderReferences, setChatOrderReferences] = useState<OrderReference[]>([])
  const [focusedOrder, setFocusedOrder] = useState<{ id: string; request: number } | null>(null)
  const [cartEntryRequest, setCartEntryRequest] = useState(0)
  const orderPositionSequence = useRef(0)
  useEffect(() => {
    const protect = (event: BeforeUnloadEvent) => { if (aftersaleRecovery.size) { event.preventDefault(); event.returnValue = '' } }
    window.addEventListener('beforeunload', protect)
    return () => window.removeEventListener('beforeunload', protect)
  }, [aftersaleRecovery])
  const [refundReviewRecovery] = useState(() => new Map<string, RefundReviewRecovery>())
  const [paymentReviewRecovery] = useState(() => new Map<string, PaymentReviewRecovery>())
  const [billReviewRecovery] = useState(() => new Map<string, BillReviewPending>())
  const [billReviewTarget, setBillReviewTarget] = useState<BillReviewTarget | null>(null)
  const [billRecovery] = useState(() => new Map<string, ReconciliationInput>())
  const [paymentTarget, setPaymentTarget] = useState<string | null>(null), [refundTarget, setRefundTarget] = useState<string | null>(null)
  const [autoPurchaseOrderId, setAutoPurchaseOrderId] = useState<string | null>(null)
  const [purchaseActivity, setPurchaseActivity] = useState<PurchaseActivity | null>(null)
  const [paymentDialogRequest, setPaymentDialogRequest] = useState<string | null>(null)
  const activePurchaseRequest = useRef<string | null>(null)
  const [merchantOrderRefresh, setMerchantOrderRefresh] = useState(0)
  const [merchantMessageRefresh, setMerchantMessageRefresh] = useState(0)
  const merchantDispatchChanged = useCallback(() => setMerchantMessageRefresh(value => value + 1), [])
  const [fulfillmentTarget, setFulfillmentTarget] = useState<{ id: string; request: number } | null>(null)
  const merchantOrdersChanged = useCallback(() => setMerchantOrderRefresh(value => value + 1), [])
  const [accessPending, setAccessPending] = useState(true)
  useEffect(() => {
    if (role !== 'catalog_manager' || accessPending || leaving) return
    return watchOrderChanges(() => {
      setMerchantOrderRefresh(value => value + 1)
      setMerchantMessageRefresh(value => value + 1)
    })
  }, [role, accessPending, leaving])
  const chat = useRef<ChatHandle>(null)
  const lifetime = useRef(new AbortController())
  const api = useMemo(() => createCommerceApi({ csrf: session.csrf_token, signal: () => lifetime.current.signal, onExpired: expired }), [expired, session.csrf_token])
  const cartProposals = useMemo(() => createCartProposalApi(api), [api])
  const executionApi = useMemo(() => createExecutionApi(api), [api])
  const runProposals = useMemo(() => createRunProposalApi(api), [api])
  const overview = useMemo(() => createMerchantOverviewApi(api), [api])
  const purchasingApi = useMemo(() => createPurchasingApi(api), [api])
  const addresses = useMemo(() => createAddressBookApi(api), [api])
  const payments = useMemo(() => createPaymentApi(api), [api])
  const merchantMessages = useMemo(() => createMerchantNotificationApi(api), [api])
  const agentAftersales = useMemo(() => createAgentAftersaleApi(api), [api])
  const aftersales = useMemo(() => createAftersalesApi(api), [api])
  const proposalForbidden = useCallback(() => { invalidatePreviews(); setCatalogProgress(null); setCatalogCompletions({}); setProposalAccessDenied(true); setAccessPending(true); setAccessCheck(v => v + 1) }, [invalidatePreviews])
  const aftersaleForbidden = useCallback(() => { invalidatePreviews(); setAccessPending(true); setAccessCheck(v => v + 1) }, [invalidatePreviews])
  const refundReviews = useMemo(() => createRefundReviewApi(api), [api])
  const refundReviewForbidden = useCallback(() => { setAccessPending(true); setAccessCheck(v => v + 1) }, [])
  const paymentReviews = useMemo(() => createPaymentReviewApi(api), [api])
  const reconciliationReviews = useMemo(() => createReconciliationReviewApi(api), [api])
  const reconciliations = useMemo(() => createReconciliationApi(api), [api])
  const fulfillments = useMemo(() => createFulfillmentApi(api), [api])
  const dispatchProposals = useMemo(() => createDispatchProposalApi(api), [api])
  const fulfillmentForbidden = useCallback(() => { invalidatePreviews(); dispatchRecovery.clear(); dispatchOrigins.clear(); setDispatchBatch(null); setDispatchReceipts({}); setDispatchConfirmations({}); paymentReviewRecovery.clear(); billRecovery.clear(); billReviewRecovery.clear(); for (const [key, pending] of aftersaleRecovery) if (pending.merchant) aftersaleRecovery.delete(key); setRole(null); setAccessError('履约权限已失效，已清除收货信息。请重新检查权限。') }, [dispatchRecovery, dispatchOrigins, paymentReviewRecovery, aftersaleRecovery, billRecovery, billReviewRecovery, invalidatePreviews])
  const paymentReviewForbidden = useCallback(() => { invalidatePreviews(); dispatchRecovery.clear(); dispatchOrigins.clear(); setDispatchBatch(null); setDispatchReceipts({}); setDispatchConfirmations({}); paymentReviewRecovery.clear(); billRecovery.clear(); billReviewRecovery.clear(); for (const [key, pending] of aftersaleRecovery) if (pending.merchant) aftersaleRecovery.delete(key); setRole(null); setAccessError('支付核查权限已失效，请重新检查权限。') }, [dispatchRecovery, dispatchOrigins, paymentReviewRecovery, aftersaleRecovery, billRecovery, billReviewRecovery, invalidatePreviews])
  const purchasing = usePurchasing(purchasingApi, fulfillments, checkoutPaymentMode)
  const orderDetailsApi = useMemo(() => ({ order: purchasing.readOrderDetails }), [purchasing.readOrderDetails])
  const recordOrderAftersale = purchasing.recordAftersale
  const recordAftersale = useCallback((value: AfterSaleDetail) => {
    const c = value.case
    recordOrderAftersale(c.order_id, { case_id: c.case_id, status: c.status, version: c.version, created_at: c.created_at, ...(c.cancelled_before_dispatch === undefined ? {} : { cancelled_before_dispatch: c.cancelled_before_dispatch }) }, c.order_status)
  }, [recordOrderAftersale])
  const agentApi = useMemo(() => createApiClient({ csrfToken: session.csrf_token, onExpired: expired }), [expired, session.csrf_token])
  useLayoutEffect(() => {
    const controller = new AbortController(); lifetime.current = controller
    return () => controller.abort()
  }, [])
  // The identity key remounts every workspace on account or session change.
  useEffect(() => {
    const remaining = Math.max(0, Date.parse(session.expires_at) - Date.now())
    const deadline = setTimeout(expired, Math.min(remaining, 2147483647))
    function onFocus() { setAccessPending(true); setAccessCheck(value => value + 1); void api.session().then(current => {
      if (!current.authenticated || current.csrf_token !== session.csrf_token) expired()
    }).catch(cause => { if (confirmedSessionExpired(cause)) expired() }) }
    const visibility = () => {
      const visible = document.visibilityState !== 'hidden'
      setApprovalsVisible(visible)
      if (visible) onFocus()
    }
    window.addEventListener('focus', onFocus); document.addEventListener('visibilitychange', visibility)
    return () => { clearTimeout(deadline); window.removeEventListener('focus', onFocus); document.removeEventListener('visibilitychange', visibility) }
  }, [api, expired, session])
  useEffect(() => {
    const controller = new AbortController()
    void api.access(controller.signal).then(value => { if (!controller.signal.aborted) {
      if (previousAccessRole.current && previousAccessRole.current !== value) invalidatePreviews()
      previousAccessRole.current = value
      setRole(value); setAccessPending(false); setAccessError(''); if (value !== 'catalog_manager') { dispatchRecovery.clear(); dispatchOrigins.clear(); setDispatchBatch(null); setDispatchReceipts({}); setDispatchConfirmations({}); paymentReviewRecovery.clear(); refundReviewRecovery.clear(); billRecovery.clear(); billReviewRecovery.clear(); for (const [key, pending] of aftersaleRecovery) if (pending.merchant) aftersaleRecovery.delete(key) } } })
      .catch(cause => { if (!controller.signal.aborted) {
        if (previousAccessRole.current) invalidatePreviews()
        previousAccessRole.current = null
        setRole(null); setAccessPending(false)
        // A failed role read hides sensitive UI but does not prove revocation.
        // Keep original uncertain actions only in identity memory until access
        // can be checked; the merchant screens remain unmounted meanwhile.
        if (confirmedAccessDenied(cause)) {
          ++catalogAccessEpoch.current; catalogOrigins.clear(); pendingPublicationFocus.current = null
          setCatalogReturn(null); setCatalogReplyFocus(null)
          dispatchRecovery.clear(); dispatchOrigins.clear(); setDispatchBatch(null); setDispatchReceipts({}); setDispatchConfirmations({}); paymentReviewRecovery.clear(); refundReviewRecovery.clear(); billRecovery.clear(); billReviewRecovery.clear(); for (const [key, pending] of aftersaleRecovery) if (pending.merchant) aftersaleRecovery.delete(key)
        }
        setAccessError('无法确认商家权限，请重试。')
      } })
    return () => controller.abort()
  }, [api, accessCheck, dispatchRecovery, dispatchOrigins, paymentReviewRecovery, refundReviewRecovery, aftersaleRecovery, billRecovery, billReviewRecovery, invalidatePreviews, catalogOrigins])
  const choose = useCallback((next: WorkspaceTab) => { activateContext(next === 'catalog-proposals' ? 'agent' : next); setShowWorkflows(false); if (next !== 'fulfillment') setFulfillmentTarget(null); setTab(next); const u = new URL(window.location.href); u.hash = next; window.history.replaceState(null, '', u.pathname + u.search + u.hash) }, [activateContext])
  const navigate = useCallback((next: WorkspaceTab) => {
    if (next === 'purchases') { setFocusedOrder(null); setCartEntryRequest(value => value + 1) }
    choose(next)
  }, [choose])
  const purchaseActivityChanged = useCallback((activity: PurchaseActivity | null) => {
    if (activity && activePurchaseRequest.current !== activity.requestId) {
      activePurchaseRequest.current = activity.requestId
      setFocusedOrder(null)
      setAutoPurchaseOrderId(activity.orderId ?? null)
      setPaymentDialogRequest(activity.restored ? null : activity.requestId)
    }
    if (!activity) { activePurchaseRequest.current = null; setPaymentDialogRequest(null) }
    setPurchaseActivity(activity)
  }, [])
  async function logout() {
    if (leaving) return
    setLeaving(true); setLogoutError('')
    try { await api.logout(); lifetime.current.abort(); signedOut() }
    catch (cause) { setLogoutError(cause instanceof CommerceError ? cause.message : '退出失败，请重试。') }
    finally { setLeaving(false) }
  }
  const accessUncertain = accessPending || !!accessError
  const livePurchaseOrder = purchasing.orders.items.find(order => order.order_id === autoPurchaseOrderId)
    ?? (purchasing.latest?.order_id === autoPurchaseOrderId ? purchasing.latest : null)
  const purchaseOrderStatus = livePurchaseOrder?.status
  const trackedPurchaseOrderId = purchaseActivity?.orderId
  useEffect(() => {
    // Refresh the server-projected task after an observed order transition.
    // This is a read, never a resume or a second model submission.
    if (autoPurchaseOrderId && trackedPurchaseOrderId === autoPurchaseOrderId && purchaseOrderStatus) refreshActivity()
  }, [autoPurchaseOrderId, trackedPurchaseOrderId, purchaseOrderStatus, refreshActivity])
  const hiddenFocusedOrder = tab === 'purchases' && focusedOrder && purchasing.verifiedOrders[focusedOrder.id]?.hidden_from_customer ? focusedOrder.id : null
  const visibleOrderDialog = orderDialog ?? hiddenFocusedOrder
  const orderSyncUnavailable = useOrderStatusSync(purchasing.refreshOrderStates, [
    ...(autoPurchaseOrderId ? [{ id: autoPurchaseOrderId }] : []),
    ...(visibleOrderDialog ? [{ id: visibleOrderDialog }] : []),
    ...(focusedOrder ? [{ id: focusedOrder.id }] : []),
    ...chatOrderReferences,
    ...purchasing.orders.items.map(order => ({ id: order.order_id })),
  ], !leaving && !accessUncertain && !role && (tab === 'agent' || tab === 'purchases'), purchaseOrderStatus === 'pending_payment' ? 2000 : 5000)
  const proposalPanelActive = (proposalKind === 'cart' || proposalKind === 'aftersale' || !!role) && showProposals && tab === 'agent' && approvalsVisible && !proposalAccessDenied && !leaving && !accessUncertain
  useEffect(() => {
    if (!proposalPanelActive || !proposalTarget) return
    const frame = requestAnimationFrame(() => { proposalFocus.current?.focus(); proposalFocus.current?.scrollIntoView?.({ block: 'start' }) })
    return () => cancelAnimationFrame(frame)
  }, [proposalPanelActive, proposalTarget])
  const permissionLabel = tab === 'catalog-proposals' ? '商品提案' : tab === 'merchant-aftersales' || tab === 'refund-reviews' ? '售后审核' : tab === 'fulfillment' ? '订单履约' : (tab === 'payment-reviews' || tab === 'reconciliations' || tab === 'reconciliation-reviews') ? '支付核查' : tab === 'merchant' ? '商品管理' : tab === 'marketing' ? '营销文案' : tab === 'agent' && showProposals && proposalKind !== 'cart' && proposalKind !== 'aftersale' ? 'Agent 提案' : null
  const permissionAllowed = tab === 'catalog-proposals' || tab === 'merchant' || tab === 'marketing' || tab === 'agent' && proposalKind !== 'dispatch' ? !!role : role === 'catalog_manager'
  const accountName = accessUncertain ? '当前账户' : portfolio ? role ? '周宁' : '林晓' : '当前账户'
  const storeName = accessUncertain ? '正在确认身份' : role ? portfolio ? '商枢旗舰店' : '当前店铺' : '商枢顾客中心'
  function toggleTasks() { choose('agent'); setProposalTarget(null); if (!role) setProposalKind('cart'); setShowProposals(value => tab === 'agent' ? !value : true); refreshActivity() }
  function toggleWorkflows() { const open = !showWorkflows; choose('agent'); setShowProposals(false); setShowWorkflows(open); refreshActivity() }
  function openTaskList(kind: 'catalog' | 'dispatch' | 'cart') { choose(kind === 'catalog' ? 'catalog-proposals' : 'agent'); setProposalTarget(null); if (kind === 'dispatch') setDispatchBatch(null); setProposalKind(kind); setShowProposals(kind !== 'catalog'); refreshActivity() }
  const openDispatchRecovery = useCallback(() => {
    if (role !== 'catalog_manager' || leaving || accessUncertain) return
    const original = originalDispatchRecovery(dispatchRecovery)
    if (!original) return
    choose('agent'); setDispatchBatch(original.batch); setProposalTarget({ kind: 'dispatch', proposal_id: original.proposalId }); setProposalKind('dispatch'); setShowProposals(true)
  }, [role, leaving, accessUncertain, dispatchRecovery, choose])
  function taskDestination(next: WorkspaceTab) { setShowProposals(false); setPaymentTarget(null); setRefundTarget(null); setBillReviewTarget(null); navigate(next) }
  function ask(message: string) { choose('agent'); requestAnimationFrame(() => chat.current?.fill(message)) }
  const openProposal = useCallback((item: StepLink, origin?: Pick<CatalogOrigin, 'sessionId' | 'runId'>) => {
    if (leaving || accessUncertain) return
    if (item.kind !== 'cart' && item.kind !== 'aftersale' && !role || item.kind === 'dispatch' && role !== 'catalog_manager') return
    const original = item.kind === 'dispatch' ? originalDispatchRecovery(dispatchRecovery) : null
    if (item.kind === 'dispatch') {
      const matches = [...dispatchOrigins.values()].filter(source => source.proposalIds.includes(item.proposal_id))
      const clicked = origin ? dispatchOrigins.get(catalogRunKey(origin.sessionId, origin.runId)) : matches.length === 1 ? matches[0] : null
      const verified = clicked?.proposalIds.includes(item.proposal_id) ? clicked : null
      setDispatchBatch(original ? original.batch : verified)
    }
    if (item.kind === 'catalog' && origin?.sessionId && origin.sessionId === catalogConversation.current.sessionId) {
      const known = catalogOrigins.get(item.proposal_id)
      if (!known || known.sessionId !== origin.sessionId || known.runId !== origin.runId) catalogOrigins.set(item.proposal_id, { ...origin, accessEpoch: catalogAccessEpoch.current })
    }
    choose(item.kind === 'catalog' ? 'catalog-proposals' : 'agent'); setProposalKind(item.kind); setProposalTarget(original ? { kind: 'dispatch', proposal_id: original.proposalId } : item); setShowProposals(item.kind !== 'catalog')
  }, [choose, role, leaving, accessUncertain, catalogOrigins, dispatchOrigins, dispatchRecovery])
  const dispatchSource = useCallback((event: DispatchSourceEvent) => {
    if (event.role !== 'catalog_manager' || role !== 'catalog_manager' || accessUncertain || leaving || !event.complete || !event.items.length || event.items.length > 8) return
    const source = { proposalIds: event.items.map(item => item.proposal_id), sessionId: event.source.sessionId, runId: event.runId }
    dispatchOrigins.set(catalogRunKey(source.sessionId, source.runId), source)
    const key = event.source.requestId + ':' + event.runId
    if (!event.source.fresh || !event.source.requestId || dispatchSeen.has(key) || catalogConversation.current.sessionId !== source.sessionId || catalogConversation.current.selectionVersion !== event.source.selectionVersion || !event.items.some(item => item.status === 'pending')) return
    const original = originalDispatchRecovery(dispatchRecovery)
    dispatchSeen.add(key); setDispatchBatch(original ? original.batch : source); setProposalKind('dispatch'); setProposalTarget({ kind: 'dispatch', proposal_id: original?.proposalId ?? source.proposalIds[0] }); setShowProposals(true)
  }, [role, accessUncertain, leaving, dispatchOrigins, dispatchSeen, dispatchRecovery])
  const dispatchCompleted = useCallback((source: DispatchBatchSource, receipts: DispatchProposal[]) => {
    if (role !== 'catalog_manager' || accessUncertain || leaving || !catalogNavigationAllowed.current || catalogVerifiedRole.current !== 'catalog_manager') return
    if (!readDispatchReceipts(receipts, source.proposalIds)) return
    if (source.sessionId && source.runId) {
      setDispatchReceipts(old => ({ ...old, [catalogRunKey(source.sessionId, source.runId)]: receipts }))
      setDispatchConfirmations(old => ({ ...old, [catalogRunKey(source.sessionId, source.runId)]: receipts }))
      const focus = { runId: source.runId, request: ++publicationPosition.current }
      pendingDispatchFocus.current = catalogConversation.current.sessionId !== source.sessionId ? { ...focus, sessionId: source.sessionId, accessEpoch: catalogAccessEpoch.current } : null
      setCatalogReplyFocus(pendingDispatchFocus.current ? null : focus)
      chat.current?.openConversation(source.sessionId, source.runId)
    }
    setDispatchBatch(null); setProposalTarget(null); setShowProposals(false); refreshActivity()
  }, [role, accessUncertain, leaving, refreshActivity])
  const dispatchRestored = useCallback((event: DispatchCompletionEvent) => {
    if (event.role !== 'catalog_manager' || role !== 'catalog_manager' || accessUncertain || leaving || !catalogNavigationAllowed.current || catalogVerifiedRole.current !== 'catalog_manager') return
    const key = catalogRunKey(event.source.sessionId, event.runId), origin = dispatchOrigins.get(key)
    if (!origin || !readDispatchReceipts(event.receipts, origin.proposalIds)) return
    setDispatchConfirmations(old => ({ ...old, [key]: event.receipts }))
  }, [role, accessUncertain, leaving, dispatchOrigins])
  const catalogConversationChanged = useCallback((sessionId: string | null, selectionVersion: number) => {
    const previous = catalogConversation.current
    if (previous.sessionId !== sessionId || previous.selectionVersion !== selectionVersion) {
      catalogConversation.current = { sessionId, selectionVersion }; setCatalogProgress(null)
      const target = pendingPublicationFocus.current
      if (target?.restoring && target.origin.sessionId === sessionId) target.restoring = false
      else pendingPublicationFocus.current = null
      const dispatch = pendingDispatchFocus.current
      pendingDispatchFocus.current = null
      setCatalogReplyFocus(dispatch && dispatch.sessionId === sessionId && dispatch.accessEpoch === catalogAccessEpoch.current && catalogNavigationAllowed.current && catalogVerifiedRole.current === 'catalog_manager' ? { runId: dispatch.runId, request: dispatch.request } : null)
    }
  }, [])
  const catalogReady = useCallback((event: CatalogReadyEvent) => {
    const current = catalogConversation.current, source = event.source
    if (tab !== 'agent' || !role || accessUncertain || leaving || !source.fresh
      || current.sessionId !== source.sessionId || current.selectionVersion !== source.selectionVersion) return
    const key = `${source.requestId}:${event.runId}`
    if (catalogSeen.has(key)) return
    catalogSeen.add(key); catalogOrigins.set(event.item.proposal_id, { sessionId: source.sessionId, runId: event.runId, accessEpoch: catalogAccessEpoch.current,
      digest: event.proposal.digest, productId: event.proposal.input.product_id, proposal: event.proposal, completeSet: true }); setCatalogProgress(event)
  }, [tab, role, accessUncertain, leaving, catalogSeen, catalogOrigins])
  const catalogSource = useCallback((event: CatalogSourceEvent) => {
    if (!catalogNavigationAllowed.current || event.role !== role || event.source.sessionId !== catalogConversation.current.sessionId
      || event.proposal.proposal_id !== event.item.proposal_id) return
    catalogOrigins.set(event.proposal.proposal_id, { sessionId: event.source.sessionId, runId: event.runId, accessEpoch: catalogAccessEpoch.current,
      digest: event.proposal.digest, productId: event.proposal.input.product_id, completeSet: event.completeSet, proposal: event.proposal })
  }, [catalogOrigins, role])
  const catalogCompleted = useCallback((event: CatalogCompletionEvent) => {
    if (!catalogNavigationAllowed.current || event.role !== role || event.source.sessionId !== catalogConversation.current.sessionId) return
    const key = catalogRunKey(event.source.sessionId, event.runId), completion = event.completion
    const origin = completion ? catalogOrigins.get(completion.proposalId) : null
    if (completion && (!origin?.completeSet || origin.accessEpoch !== catalogAccessEpoch.current || origin.runId !== event.runId
      || origin.sessionId !== event.source.sessionId || origin.digest !== completion.digest || origin.productId !== completion.productId
      || origin.proposal?.result?.draft_revision !== completion.draftRevision)) return
    setCatalogCompletions(old => {
      if (!completion) { if (!old[key]) return old; const next = { ...old }; delete next[key]; return next }
      if (JSON.stringify(old[key]) === JSON.stringify(completion)) return old
      return { ...old, [key]: completion }
    })
    const target = pendingPublicationFocus.current
    if (completion && target?.mode === 'confirmation' && target.origin.accessEpoch === catalogAccessEpoch.current
      && target.proposalId === completion.proposalId && target.productId === completion.productId && target.revision === completion.draftRevision
      && target.origin.runId === event.runId && target.origin.sessionId === event.source.sessionId) {
      pendingPublicationFocus.current = null; setCatalogReplyFocus({ runId: event.runId, request: ++publicationPosition.current })
    }
  }, [catalogOrigins, role])
  const catalogPublished = useCallback((runId: string, fact: CatalogPublicationFact, source?: RunSummaryContext) => {
    const target = pendingPublicationFocus.current
    if (catalogNavigationAllowed.current && target?.mode === 'publication' && target.origin.accessEpoch === catalogAccessEpoch.current
      && target.productId === fact.productId && target.revision === fact.draftRevision
      && target.proposalId === fact.proposalId && target.origin.runId === runId
      && target.origin.sessionId === source?.sessionId && target.origin.sessionId === catalogConversation.current.sessionId) {
      pendingPublicationFocus.current = null; setCatalogReplyFocus({ runId, request: ++publicationPosition.current })
    }
  }, [])
  const merchantPublished = useCallback((product: Product) => {
    const source = merchantProductTarget?.source
    if (source && lifetime.current && !lifetime.current.signal.aborted && source.origin.accessEpoch === catalogAccessEpoch.current && product.product_id === source.productId
      && product.published_revision === source.revision && !product.has_unpublished_changes && product.status === 'active') {
      setCatalogReturn({ source, request: merchantProductTarget.request, mode: 'publication' })
    }
  }, [merchantProductTarget])
  useLayoutEffect(() => {
    catalogNavigationAllowed.current = !leaving && !accessUncertain && !!role && !proposalAccessDenied
    if (leaving || accessUncertain || !role || proposalAccessDenied) {
      setCatalogProgress(null)
      setCatalogCompletions(old => Object.keys(old).length ? {} : old)
      pendingDispatchFocus.current = null
      setCatalogReplyFocus(null)
    }
    if (leaving || proposalAccessDenied || !accessUncertain && (!role || catalogVerifiedRole.current !== null && catalogVerifiedRole.current !== role)) {
      ++catalogAccessEpoch.current; catalogOrigins.clear(); pendingPublicationFocus.current = null; setCatalogReturn(null)
    }
    if (!accessUncertain) catalogVerifiedRole.current = role
  }, [leaving, accessUncertain, role, proposalAccessDenied, catalogOrigins])
  useLayoutEffect(() => () => {
    catalogNavigationAllowed.current = false; ++catalogAccessEpoch.current
    catalogOrigins.clear(); pendingPublicationFocus.current = null; pendingDispatchFocus.current = null
  }, [catalogOrigins])
  useEffect(() => {
    if (!catalogReturn || accessUncertain) return
    const { source, request, mode } = catalogReturn
    setCatalogReturn(null)
    if (!catalogNavigationAllowed.current || source.origin.accessEpoch !== catalogAccessEpoch.current) return
    pendingPublicationFocus.current = { ...source, mode, restoring: catalogConversation.current.sessionId !== source.origin.sessionId }
    setCatalogReplyFocus(null)
    if (mode === 'publication') setMerchantProductTarget(old => old?.request === request ? { ...old, source: null } : old)
    choose('agent'); chat.current?.openConversation(source.origin.sessionId, source.origin.runId)
    if (mode === 'confirmation' && catalogConversation.current.sessionId === source.origin.sessionId) {
      pendingPublicationFocus.current = null; setCatalogReplyFocus({ runId: source.origin.runId, request: ++publicationPosition.current })
    }
  }, [catalogReturn, accessUncertain, role, leaving, proposalAccessDenied, choose])
  const continueCatalog = useCallback(() => {
    if (!catalogProgress) return
    const source = catalogProgress.source, current = catalogConversation.current
    setCatalogProgress(null)
    if (source.sessionId === current.sessionId && source.selectionVersion === current.selectionVersion) openProposal(catalogProgress.item)
  }, [catalogProgress, openProposal])
  useEffect(() => {
    if (!catalogProgress) return
    if (leaving || accessUncertain || !role || tab !== 'agent') { setCatalogProgress(null); return }
    const timer = setTimeout(continueCatalog, 2000)
    return () => clearTimeout(timer)
  }, [catalogProgress, continueCatalog, leaving, accessUncertain, role, tab])
  useLayoutEffect(() => {
    if (tab === 'catalog-proposals' && !accessUncertain) catalogPage.current?.focus({ preventScroll: true })
  }, [tab, accessUncertain, proposalTarget])
  function confirmedCatalog(proposal: Proposal) {
    const origin = catalogOrigins.get(proposal.proposal_id), confirmation = readCatalogConfirmation(proposal)
    if (!catalogNavigationAllowed.current || !origin || origin.accessEpoch !== catalogAccessEpoch.current || !confirmation
      || origin.digest !== confirmation.digest || origin.productId !== confirmation.productId) return
    catalogOrigins.set(proposal.proposal_id, { ...origin, proposal })
    if (origin.completeSet) setCatalogCompletions(old => ({ ...old, [catalogRunKey(origin.sessionId, origin.runId)]: { ...confirmation, publication: null } }))
  }
  function deferCatalogPublication(proposal: Proposal) {
    const origin = catalogOrigins.get(proposal.proposal_id), confirmation = readCatalogConfirmation(proposal)
    if (!catalogNavigationAllowed.current || !origin || origin.accessEpoch !== catalogAccessEpoch.current || !confirmation
      || origin.digest !== confirmation.digest || origin.productId !== confirmation.productId) return
    setCatalogReturn({ source: { origin, proposalId: proposal.proposal_id, productId: confirmation.productId, revision: confirmation.draftRevision }, request: ++publicationPosition.current, mode: 'confirmation' })
  }
  function editProposalProduct(id: string, proposal: Proposal) {
    if (!catalogNavigationAllowed.current) return
    const origin = catalogOrigins.get(proposal.proposal_id)
    const source = origin && origin.accessEpoch === catalogAccessEpoch.current && origin.digest === proposal.digest && origin.productId === id
      && readCatalogConfirmation(proposal) && proposal.result?.product_id === id
      ? { origin, proposalId: proposal.proposal_id, productId: id, revision: proposal.result.draft_revision } : null
    setMerchantProductTarget(old => ({ id, request: (old?.request ?? 0) + 1, source })); choose('merchant')
  }
  function openCatalogPublication(completion: CatalogRunCompletion) {
    const origin = catalogOrigins.get(completion.proposalId), proposal = origin?.proposal
    if (!origin || !proposal || origin.digest !== completion.digest || origin.productId !== completion.productId
      || proposal.result?.draft_revision !== completion.draftRevision) return
    editProposalProduct(completion.productId, proposal)
  }
  function openPurchaseOrder(orderId: string) {
    if (leaving || accessUncertain || !isUuid(orderId)) return
    if (purchasing.verifiedOrders[orderId]?.hidden_from_customer) { setOrderDialog(orderId); return }
    setFocusedOrder({ id: orderId, request: ++orderPositionSequence.current }); choose('purchases')
  }
  function openBusinessAction(action: WorkflowAction) {
    if (leaving || accessUncertain) return
    const destination = businessDestination(action, role)
    if (!destination) return
    if (destination.kind === 'proposal') { openProposal({ kind: destination.proposalKind, proposal_id: destination.id }); return }
    if (destination.kind === 'product') { setProductDialog(destination.id); return }
    if (destination.kind === 'aftersale') { setAftersaleDialog({ id: destination.id, merchant: destination.merchant }); return }
    const { page, id } = destination
    if (page === 'purchases' && id && tab === 'agent') { setOrderDialog(id); return }
    if (page === 'purchases' && !id) { navigate('purchases'); return }
    if (page === 'purchases' && id) { openPurchaseOrder(id); return }
    if (page === 'fulfillment' && id) setFulfillmentTarget(old => ({ id, request: (old?.request ?? 0) + 1 }))
    if (page === 'refund-reviews' && id) setRefundTarget(id)
    if (page === 'payment-reviews' && id) setPaymentTarget(id)
    choose(page)
  }
  const workflowAction: WorkflowActionHandler = (plan, action, selection, reply, dispatchInput) => {
    if (leaving || accessUncertain) return
    if (action.kind === 'resume') {
      setShowWorkflows(false); chat.current?.resumeWorkflow(plan, selection, reply, dispatchInput); return
    }
    openBusinessAction(action)
  }
  const link = (id: WorkspaceTab, label: string, icon: IconName, selected: WorkspaceTab[] = [id]) => ({ id, label, icon, active: selected.includes(tab), select: () => navigate(id) })
  const navigation = role ? [
    link('merchant', '店铺与商品', 'grid'), link('shop', '商品浏览', 'product'),
    ...(role === 'catalog_manager' ? [link('fulfillment', '发货与履约', 'truck'), link('payment-reviews', '支付核查', 'audit', ['payment-reviews', 'reconciliations', 'reconciliation-reviews']), link('merchant-aftersales', '售后审核', 'shield', ['merchant-aftersales', 'refund-reviews'])] : []),
    link('marketing', '营销文案', 'tag'),
  ] : [link('shop', '商品浏览', 'product'), link('purchases', '购物车与订单', 'order'), link('aftersales', '我的售后', 'shield')]
  const businessContent = <>
    {tab === 'catalog-proposals' && role && !accessUncertain && !leaving && !proposalAccessDenied && <main ref={catalogPage} tabIndex={-1} className="commerce-main catalog-proposal-page" aria-label="商品提案页面">
      <div className="commerce-heading"><div><h1>商品提案</h1><p>核对商品内容，确认保存草稿后继续发布修改。</p></div><button type="button" onClick={() => choose('agent')}>返回对话</button></div>
      {proposalTarget && <button type="button" className="subtle" onClick={() => setProposalTarget(null)}>查看全部商品提案</button>}
      <Proposals key={proposalTarget?.proposal_id ?? 'all'} proposalId={proposalTarget?.kind === 'catalog' ? proposalTarget.proposal_id : undefined} api={api} onForbidden={proposalForbidden} onChanged={refreshActivity} onEditProduct={editProposalProduct} onApplied={confirmedCatalog} onDeferPublication={deferCatalogPublication} />
    </main>}
    {role && <div hidden={tab !== 'marketing'}><MarketingWorkspace ask={ask} /></div>}
    <div hidden={tab !== 'shop'}><Shop workbench api={api} purchasing={purchasing} active={tab === 'shop' && !leaving} ask={product => { uiContext.bind('shop', { kind: 'product', id: product.product_id, label: displayProductName(product.name) }); ask(`查看商品「${displayProductName(product.name)}」的详情。`) }} /></div>
    <div hidden={tab !== 'purchases'}><Purchasing model={purchasing} active={tab === 'purchases' && !leaving} checkoutAllowed={!accessUncertain && (!portfolio || !role)} cartEntryRequest={cartEntryRequest} payments={payments} fulfillments={fulfillments} addresses={addresses} focusOrderId={focusedOrder?.id ?? autoPurchaseOrderId} focusOrderRequest={focusedOrder?.request} autoPaymentOrderId={autoPurchaseOrderId} purchaseActivity={purchaseActivity} onViewPurchaseProgress={purchaseActivity ? () => setPaymentDialogRequest(purchaseActivity.requestId) : undefined} onAftersale={setAftersaleOrder} onViewAftersale={id => openBusinessAction({ kind: 'aftersale', target: 'aftersales', entity_id: id })} /></div>
    {aftersaleOrder && !leaving && <AftersaleRequestDialog key={aftersaleOrder.order_id} order={aftersaleOrder} api={aftersales} recovery={aftersaleRecovery} onClose={() => setAftersaleOrder(null)} onForbidden={aftersaleForbidden} onSubmitted={receipt => recordAftersale(receipt.result)} onViewDetails={caseId => { setAftersaleOrder(null); if (caseId) openBusinessAction({ kind: 'aftersale', target: 'aftersales', entity_id: caseId }); else { setAftersaleTarget(null); choose('aftersales') } }} />}
    {aftersaleDialog && !leaving && (!aftersaleDialog.merchant || role === 'catalog_manager' && !accessUncertain) && <Aftersales key={`${aftersaleDialog.merchant}:${aftersaleDialog.id}`} api={aftersales} merchant={aftersaleDialog.merchant} recovery={aftersaleRecovery} presentation="dialog" initialCaseId={aftersaleDialog.id} onClose={() => setAftersaleDialog(null)} onCaseChanged={aftersaleDialog.merchant ? undefined : recordAftersale} onForbidden={aftersaleForbidden} />}
    {productDialog && !leaving && <ProductDetails key={productDialog} id={productDialog} api={api} onClose={() => setProductDialog(null)} onAsk={product => { setProductDialog(null); uiContext.bind('shop', { kind: 'product', id: product.product_id, label: product.name }); ask(`查看商品「${displayProductName(product.name)}」的详情。`) }} />}
    {visibleOrderDialog && !leaving && !accessUncertain && <OrderDetails key={visibleOrderDialog} id={visibleOrderDialog} api={orderDetailsApi} onClose={() => { setOrderDialog(null); if (hiddenFocusedOrder) setFocusedOrder(null) }}
      liveOrder={purchasing.orders.items.find(order => order.order_id === visibleOrderDialog) ?? null}
      aftersales={!role ? { api: aftersales, recovery: aftersaleRecovery, onForbidden: aftersaleForbidden, onCaseChanged: recordAftersale } : undefined} />}
    {tab === 'aftersales' && !leaving && <Aftersales key={aftersaleTarget ? `${aftersaleTarget.id}:${aftersaleTarget.request}` : 'customer-aftersales'} initialCaseId={aftersaleTarget?.id} api={aftersales} merchant={false} recovery={aftersaleRecovery} onForbidden={aftersaleForbidden} />}
    {(tab === 'merchant-aftersales' || tab === 'refund-reviews') && role === 'catalog_manager' && !accessPending && !leaving && <nav className="commerce-aftersale-tabs" aria-label="售后审核类型"><button aria-pressed={tab === 'merchant-aftersales'} onClick={() => choose('merchant-aftersales')}>售后申请</button><button aria-pressed={tab === 'refund-reviews'} onClick={() => choose('refund-reviews')}>退款核查</button></nav>}
    {tab === 'refund-reviews' && role === 'catalog_manager' && !accessPending && !leaving && <RefundReviews initialId={refundTarget} api={refundReviews} recovery={refundReviewRecovery} onForbidden={refundReviewForbidden} />}
    {tab === 'merchant-aftersales' && role === 'catalog_manager' && !accessPending && !leaving && <Aftersales key={aftersaleTarget ? `${aftersaleTarget.id}:${aftersaleTarget.request}` : 'merchant-aftersales'} initialCaseId={aftersaleTarget?.id} api={aftersales} merchant recovery={aftersaleRecovery} onForbidden={aftersaleForbidden} />}
    {role === 'catalog_manager' && <div hidden={tab !== 'fulfillment'}><MerchantFulfillment api={fulfillments} active={tab === 'fulfillment' && !leaving && !accessUncertain} onForbidden={fulfillmentForbidden} onChanged={merchantDispatchChanged} refresh={merchantOrderRefresh} initialOrderId={fulfillmentTarget?.id} initialOrderRequest={fulfillmentTarget?.request} /></div>}
    {(tab === 'payment-reviews' || tab === 'reconciliations' || tab === 'reconciliation-reviews') && role === 'catalog_manager' && !accessPending && !leaving && <nav className="commerce-aftersale-tabs" aria-label="支付运营类型"><button aria-pressed={tab === 'payment-reviews'} onClick={() => choose('payment-reviews')}>支付核查</button><button aria-pressed={tab === 'reconciliations'} onClick={() => choose('reconciliations')}>交易账单</button><button aria-pressed={tab === 'reconciliation-reviews'} onClick={() => { setBillReviewTarget(null); choose('reconciliation-reviews') }}>差异处理</button></nav>}
    {tab === 'reconciliation-reviews' && role === 'catalog_manager' && !accessPending && !leaving && <ReconciliationReviews api={reconciliationReviews} recovery={billReviewRecovery} onForbidden={refundReviewForbidden} initialTarget={billReviewTarget} />}
    {tab === 'reconciliations' && role === 'catalog_manager' && !accessPending && !leaving && <Reconciliations onReview={target => { setBillReviewTarget(target); choose('reconciliation-reviews') }} api={reconciliations} recovery={billRecovery} onForbidden={refundReviewForbidden} onPayment={id => { setPaymentTarget(id); choose('payment-reviews') }} onRefund={id => { setRefundTarget(id); choose('refund-reviews') }} />}
    {tab === 'payment-reviews' && role === 'catalog_manager' && !accessPending && !leaving && <PaymentReviews initialId={paymentTarget} api={paymentReviews} recovery={paymentReviewRecovery} onForbidden={paymentReviewForbidden} />}
    {tab === 'merchant' && role === 'catalog_manager' && !accessUncertain && !leaving && <MerchantOverview api={overview} onForbidden={aftersaleForbidden} onNavigate={target => { setPaymentTarget(null); setRefundTarget(null); setBillReviewTarget(null); choose(target) }} />}
    {role && <div hidden={tab !== 'merchant'}><Merchant api={api} role={role} active={tab === 'merchant' && !accessUncertain && !leaving} initialProductId={merchantProductTarget?.id} initialProductRequest={merchantProductTarget?.request} onPublished={refreshActivity} onPublicationComplete={merchantPublished} /></div>}
  </>
  const notice = <>
    {orderSyncUnavailable && <p className="commerce-main safe-error" role="status">暂时无法同步最新订单状态，稍后会自动重试。</p>}
    {logoutError && <p role="alert" className="safe-error">{logoutError}</p>}
    {accessError && <div className="commerce-main commerce-access-message"><p role="alert" className="safe-error">{accessError}<button onClick={() => { setAccessPending(true); setAccessCheck(v => v + 1) }}>重新检查权限</button></p></div>}
    {(tab === 'agent' || tab === 'catalog-proposals') && proposalAccessDenied && <div className="commerce-main commerce-access-message" role="alert"><p>提案访问权限已变化，已清除提案内容并暂停读取。核实权限后可重新检查。</p><button disabled={accessPending || leaving} onClick={() => { setAccessPending(true); setAccessCheck(v => v + 1); setProposalAccessDenied(false) }}>重新检查提案权限</button></div>}
    {permissionLabel && !((tab === 'agent' || tab === 'catalog-proposals') && proposalAccessDenied) && (accessUncertain || !permissionAllowed) && <p className="commerce-main commerce-empty" role="status">{accessPending ? `正在检查${permissionLabel}权限…` : accessError ? `暂时无法确认${permissionLabel}权限，请重新检查权限。` : `当前账号没有${permissionLabel}权限。`}</p>}
  </>
  return <div className="commerce-shell commerce-agent-active commerce-codex-workspace">
    <AgentWorkspaceHeader role={role} accountName={accountName} storeName={storeName} portfolio={portfolio} leaving={leaving} tab={tab} navigate={navigate} ask={ask} tasks={toggleTasks} logout={() => void logout()}
      notifications={role === 'catalog_manager' ? <MerchantNotifications api={merchantMessages} active={!leaving && !accessUncertain} refresh={merchantMessageRefresh} onForbidden={fulfillmentForbidden} onOrdersChanged={merchantOrdersChanged}
        onOpenOrder={id => { setFulfillmentTarget(old => ({ id, request: (old?.request ?? 0) + 1 })); choose('fulfillment') }} /> : undefined} />
    <div className="commerce-agent">
      {showWorkflows && tab === 'agent' && !accessUncertain && !leaving && approvalsVisible && <ResponsivePanel label="我的任务" modal={false} side="right" close={() => setShowWorkflows(false)}><WorkflowTasks api={agentApi} refresh={approvalRefresh} onAction={workflowAction} /></ResponsivePanel>}
      {proposalPanelActive && <ResponsivePanel label="待确认操作" modal={proposalKind === 'dispatch' && !!dispatchBatch} side="right" close={() => { setShowProposals(false); refreshActivity() }}><nav className="proposal-kind" aria-label="提案类型">
        <button type="button" aria-pressed={proposalKind === 'cart'} onClick={() => { setProposalTarget(null); setProposalKind('cart') }}>购物车修改</button>
        <button type="button" aria-pressed={proposalKind === 'aftersale'} onClick={() => { setProposalTarget(null); setProposalKind('aftersale') }}>售后申请</button>
        {role && <button type="button" aria-pressed={proposalKind === 'catalog'} onClick={() => openTaskList('catalog')}>商品操作提案</button>}
        {role && !portfolio && <button type="button" aria-pressed={proposalKind === 'image'} onClick={() => { setProposalTarget(null); setProposalKind('image') }}>图片任务提案</button>}
        {role === 'catalog_manager' && <button type="button" aria-pressed={proposalKind === 'dispatch'} onClick={() => openTaskList('dispatch')}>订单发货</button>}
      </nav>{role === 'catalog_manager' && <nav className="workbench-operational-tasks" aria-label="业务待办类型"><span>业务待办</span><button onClick={() => taskDestination('refund-reviews')}>退款核查<Icon name="arrow" /></button><button onClick={() => taskDestination('payment-reviews')}>支付核查<Icon name="arrow" /></button>{!portfolio && <><button onClick={() => taskDestination('reconciliation-reviews')}>账单差异<Icon name="arrow" /></button><button onClick={() => taskDestination('reconciliations')}>交易账单<Icon name="arrow" /></button></>}</nav>}<div ref={proposalFocus} tabIndex={-1} className="proposal-target">
        {(proposalTarget || dispatchBatch && proposalKind === 'dispatch') && <div className="proposal-target-label"><p>来自选中运行 · 查看并核对当前提案</p><button type="button" onClick={() => { setProposalTarget(null); if (proposalKind === 'dispatch') setDispatchBatch(null) }}>查看全部提案</button></div>}
        {proposalKind === 'dispatch' && !dispatchBatch && [...dispatchRecovery.values()].some(value => value.batch) && <div className="catalog-notice"><p>原批次发货结果尚未确认，请先恢复原操作。其他提案暂不可执行。</p><button onClick={openDispatchRecovery}>查看并恢复原批次</button></div>}
        {proposalKind === 'aftersale' ? <AgentAftersaleProposal key={proposalTarget?.proposal_id ?? 'all'} api={agentAftersales} proposalId={proposalTarget?.proposal_id} onChanged={refreshActivity} onForbidden={proposalForbidden} /> : proposalKind === 'cart' ? <CartProposals key={proposalTarget?.proposal_id ?? 'all'} proposalId={proposalTarget?.proposal_id} api={cartProposals} recovery={cartRecovery} onForbidden={proposalForbidden} onChanged={refreshActivity} openCart={() => navigate('purchases')} /> : proposalKind === 'catalog' ? <Proposals key={proposalTarget?.proposal_id ?? 'all'} proposalId={proposalTarget?.proposal_id} api={api} onForbidden={proposalForbidden} onChanged={refreshActivity} onEditProduct={editProposalProduct} onApplied={confirmedCatalog} onDeferPublication={deferCatalogPublication} /> : proposalKind === 'image' ? <ImageProposals key={proposalTarget?.proposal_id ?? 'all'} proposalId={proposalTarget?.proposal_id} api={api} onForbidden={proposalForbidden} onChanged={refreshActivity} /> : role === 'catalog_manager' && tab === 'agent' && !leaving && !accessPending ? dispatchBatch ? <MerchantOrderPhotosProvider api={fulfillments} enabled={role === 'catalog_manager' && !accessUncertain && !leaving} onForbidden={fulfillmentForbidden}><BatchDispatchProposals key={dispatchBatch.proposalIds.join(':')} api={dispatchProposals} source={dispatchBatch} recovery={dispatchRecovery} onForbidden={fulfillmentForbidden} onChanged={refreshActivity} onComplete={dispatchCompleted} onOpenRecovery={openDispatchRecovery} /></MerchantOrderPhotosProvider> : <MerchantOrderPhotosProvider api={fulfillments} enabled={role === 'catalog_manager' && !accessUncertain && !leaving} onForbidden={fulfillmentForbidden}><DispatchProposals key={proposalTarget?.proposal_id ?? 'all'} proposalId={proposalTarget?.proposal_id} api={dispatchProposals} fulfillments={fulfillments} recovery={dispatchRecovery} onForbidden={fulfillmentForbidden} onChanged={refreshActivity} /></MerchantOrderPhotosProvider> : null}</div></ResponsivePanel>}
      <MerchantOrderPhotosProvider api={fulfillments} enabled={role === 'catalog_manager' && tab === 'agent' && !accessUncertain && !leaving} onForbidden={fulfillmentForbidden}>
      <App api={agentApi} embedded portfolio={portfolio} persona={role || portfolio && session.subject === 'portfolio:synthetic-merchant' ? 'merchant' : 'customer'} ref={chat} purchaseShortcut={portfolio && !role && !accessUncertain}
        onWorkflowAction={workflowAction} onBusinessAction={openBusinessAction} businessActionsDisabled={leaving || accessUncertain}
        workflowRefresh={approvalRefresh}
        workbench={{ accountName, storeName, businessView: { active: tab !== 'agent', content: businessContent }, navigation, onOpenAssistant: () => choose('agent'), notice, roleLabel: accessUncertain ? '权限待确认' : role === 'catalog_editor' ? '商品编辑员' : role ? '店铺管理员' : '享受好物与生活', onTasks: toggleWorkflows, onSwitchIdentity: () => void logout(), environmentNotice: portfolio ? `本机演示 · 业务与支付为模拟${portfolioModel === 'deepseek' ? ' · DeepSeek Flash' : ''}` : undefined,
          approvalBar: !accessUncertain && approvalsVisible && !proposalAccessDenied && !leaving ? <AgentApprovalBar api={api} cart={cartProposals} dispatch={dispatchProposals} overview={overview} role={role} refresh={approvalRefresh} open={toggleTasks} openList={openTaskList} navigate={taskDestination} onForbidden={proposalForbidden} billingAvailable={!portfolio} /> : <div className="workbench-approval-bar"><button className="approval-total" disabled={accessUncertain} aria-label={accessUncertain ? '正在确认操作权限' : '待确认操作'} onClick={toggleTasks}><Icon name="clock" />待确认操作</button><span>{accessUncertain ? '正在确认当前权限…' : '请重新检查提案权限。'}</span></div> }}
        onActivity={refreshActivity}
        onConversationChange={catalogConversationChanged}
        dispatchCompletions={role === 'catalog_manager' && !proposalAccessDenied && !leaving && !accessUncertain ? dispatchConfirmations : {}}
        catalogCompletions={role && !proposalAccessDenied && !leaving && !accessUncertain ? catalogCompletions : {}}
        businessReplyFocus={catalogReplyFocus && role && !accessUncertain ? catalogReplyFocus : undefined}
        renderBusinessReply={role && !proposalAccessDenied && !leaving && !accessUncertain ? (runId, sessionId) => { const completion = sessionId ? catalogCompletions[catalogRunKey(sessionId, runId)] : null; const receipts = sessionId ? dispatchReceipts[catalogRunKey(sessionId, runId)] : null; if (!completion && !receipts) return null; return <>{completion && <CatalogCompletionReply completion={completion} onPublish={() => openCatalogPublication(completion)} />}{receipts && <DispatchCompletionReply receipts={receipts} />}</> } : undefined}
        renderTurnSummary={tab === 'agent' && approvalsVisible && !proposalAccessDenied && !leaving && !accessUncertain ? (runId, source) => <RunProposalSummary key={`${runId}:${role ?? 'customer'}`} runId={runId} api={runProposals} commerce={api} role={role} refresh={approvalRefresh} onForbidden={proposalForbidden} open={item => openProposal(item, { runId, sessionId: source?.sessionId ?? '' })} onViewProduct={setProductDialog} source={source} onCatalogReady={catalogReady} onCatalogSource={catalogSource} onCatalogCompletion={catalogCompleted} onPublication={catalogPublished} onDispatchSource={dispatchSource} dispatchApi={dispatchProposals} onDispatchCompletion={dispatchRestored} restoreDispatch={!!source?.dispatchTask && !source.fresh && !dispatchReceipts[catalogRunKey(source.sessionId, runId)]} dispatchCompletion={source?.sessionId ? dispatchConfirmations[catalogRunKey(source.sessionId, runId)] : null} /> : undefined}
        onPurchaseActivity={portfolio && !role && !accessUncertain ? purchaseActivityChanged : undefined}
        purchaseOrder={livePurchaseOrder} purchaseReadError={autoPurchaseOrderId ? purchasing.orderReadErrors[autoPurchaseOrderId] ?? '' : ''} purchaseOrderStatuses={purchasing.orderStatuses} verifiedOrders={purchasing.verifiedOrders} onOrderReferences={!role && !accessUncertain ? setChatOrderReferences : undefined}
        onOpenPurchaseOrder={!role && !leaving && !accessUncertain ? openPurchaseOrder : undefined}
        onOpenPurchaseProgress={purchaseActivity ? () => setPaymentDialogRequest(purchaseActivity.requestId) : undefined}
        onRefreshPurchase={autoPurchaseOrderId ? () => void purchasing.readOrder(autoPurchaseOrderId) : undefined}
        onPurchase={portfolio && !role && !accessUncertain ? orderId => { setFocusedOrder(null); setAutoPurchaseOrderId(orderId) } : undefined} renderRunActions={tab === 'agent' && approvalsVisible && !proposalAccessDenied && !leaving && !accessUncertain ? (runId, close) => {
        const open = (item: StepLink) => {
          if (item.kind !== 'cart' && item.kind !== 'aftersale' && !role || item.kind === 'dispatch' && role !== 'catalog_manager') return
          close(); openProposal(item, { runId, sessionId: catalogConversation.current.sessionId ?? '' })
        }
        return <><ExecutionSteps api={executionApi} runId={runId} role={role} onAccessChanged={proposalForbidden} open={open} onBusinessAction={action => { close(); openBusinessAction(action) }} fill={message => { close(); requestAnimationFrame(() => chat.current?.fill(message)) }} />
          {<RunProposals key={role ?? 'customer'} role={role} api={runProposals} runId={runId} onForbidden={proposalForbidden} open={open} />}</>
      } : undefined} />
      </MerchantOrderPhotosProvider>
      {catalogProgress && !leaving && !accessUncertain && role && <CatalogProposalProgress proposal={catalogProgress.proposal} onClose={() => setCatalogProgress(null)} onContinue={continueCatalog} />}
      {purchaseActivity && paymentDialogRequest === purchaseActivity.requestId && !leaving && !accessUncertain && !role && <PaymentProgressDialog activity={purchaseActivity} order={livePurchaseOrder}
        onViewOrder={orderId => { setPaymentDialogRequest(null); openPurchaseOrder(orderId) }}
        readError={autoPurchaseOrderId ? purchasing.orderReadErrors[autoPurchaseOrderId] ?? '' : ''} onClose={() => setPaymentDialogRequest(null)}
        onResume={() => chat.current?.continuePurchase()} onRefresh={autoPurchaseOrderId ? () => void purchasing.readOrder(autoPurchaseOrderId) : undefined}
        onAssistant={() => { setPaymentDialogRequest(null); choose('agent') }} />}
    </div>
  </div>
}
