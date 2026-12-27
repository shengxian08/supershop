import type { TaskMode } from './api/taskOutcome'
import { useCallback, useEffect, useImperativeHandle, useMemo, useRef, useState } from 'react'
import type { ReactNode, Ref } from 'react'
import { createApiClient } from './api/client'
import type { ApiClient } from './api/client'
import type { ReasoningEffort, Turn } from './api/contracts'
import { isUuid } from './api/contracts'
import type { PurchaseActivity } from './commerce/PurchaseProgress'
import { PurchaseProgress } from './commerce/PurchaseProgress'
import type { PurchaseOrder } from './commerce/purchasingApi'
import { conversationOrderReferences, conversationPurchaseLinks } from './commerce/purchaseState'
import type { OrderReference, VerifiedOrders } from './commerce/purchaseState'
import { useWorkspace } from './hooks/useWorkspace'
import { StatusHeader } from './components/StatusHeader'
import { RunInspector, displayTime } from './components/RunInspector'
import { Icon } from './components/Icon'
import type { IconName } from './components/Icon'
import { ResultCards } from './components/ResultCards'
import { canCompactOrderWorkflow, getOrderQueryTable } from './components/orderQueryPresentation'
import { isVisibleResultBlock } from './components/resultFormatting'
import { ResponsivePanel, useViewportWidth } from './components/ResponsivePanel'
import type { Presentation, Product } from './api/presentation'
import { isPurchaseProgressRequest, progressText } from './hooks/requestProgress'
import { AssistantAnswer } from './components/AssistantAnswer'
import { WorkbenchGuide, WorkbenchSidebar, shortTime, dayLabel } from './components/AssistantWorkbench'
import type { Guide, WorkbenchOptions } from './components/AssistantWorkbench'
import { visibleRequestMessage } from './hooks/requestMessage'
import { useConversationIntro } from './hooks/useConversationIntro'
import { DiscussionContext } from './components/DiscussionContext'
import { ConversationWorkflow } from './components/WorkflowTasks'
import type { WorkflowActionHandler } from './components/WorkflowTasks'
import type { DispatchInput, UiEntity, WorkflowAction, WorkflowPlan } from './api/interaction'
import { useUiContext } from './context/UiContext'
import { ReasoningEffortMenu } from './components/ReasoningEffortMenu'
import { canProjectCatalogTurn, catalogRunKey } from './commerce/catalogCompletion'
import type { CatalogRunCompletion } from './commerce/catalogCompletion'
import type { DispatchProposal } from './commerce/dispatchProposalApi'
import { canProjectDispatchTurn, pureDispatchTask } from './commerce/dispatchPresentation'

const defaultApi = createApiClient()
const shortcuts: { label: string; icon: IconName; prompt: string }[] = [
  { label: '搜索耳机', icon: 'search', prompt: '搜索耳机。' },
  { label: '商品详情', icon: 'product', prompt: '查看商品 d3000000-0000-4000-8000-000000000001 的详情。' },
  { label: '查看订单', icon: 'order', prompt: '查看订单 DEMO-10086 的详情。' },
  { label: '查看物流', icon: 'truck', prompt: '查看订单 DEMO-10086 的物流。' },
  { label: '查询商品与订单', icon: 'grid', prompt: '搜索耳机，查看商品详情，再查询订单 DEMO-10086 的详情和物流。' },
]
type Task = { label: string; detail: string; icon: IconName; prompt: string; accessibleName?: string; example?: string }
const customerTasks: Task[] = [
  { label: '挑选商品', detail: '看看在售商品与价格', icon: 'search', prompt: '搜索耳机。' },
  { label: '调整购物车', detail: '准备修改，核对后再确认', icon: 'product', prompt: '把青岚降噪耳机的购物车数量改为 2。', accessibleName: '把青岚降噪耳机的购物车数量改为 2。' },
  { label: '查看订单', detail: '查询订单与物流进度', icon: 'order', prompt: '请帮我查询我的订单与物流' },
]
const merchantTasks: Task[] = [
  { label: '商品调整', detail: '修改价格、标题、描述、主图，核对后执行', icon: 'tag', prompt: '把青岚降噪耳机的价格改为 329 元，准备商品修改提案。', accessibleName: '把青岚降噪耳机的价格改为 329 元，准备商品修改提案。', example: '“把耳机的价格调整为 329 元”' },
  { label: '订单履约', detail: '查询订单状态、物流，准备发货方案', icon: 'product', prompt: '为待发货订单准备发货提案，使用模拟承运商，并为每笔订单自动生成独立模拟运单号。', accessibleName: '为待发货订单准备发货提案，使用模拟承运商，并为每笔订单自动生成独立模拟运单号。', example: '“准备待发货订单的发货方案”' },
  { label: '查询与核对', detail: '核对商品、订单与店铺业务记录', icon: 'audit', prompt: '搜索耳机。', example: '“查一下耳机的售价与商品信息”' },
]
function Message({ role, content, presentation, fill, onBuy, disabled = false, workbench, time, summary, onBusinessAction, hasWorkflow = false, workflow, livePurchaseStatuses, verifiedOrders, purchaseOrderLinks, onOpenPurchaseOrder, catalogCompletion, dispatchCompletion }: {
  role: 'user' | 'assistant'; content: string; presentation?: Presentation | null; fill: (prompt: string, selection?: UiEntity) => void; onBuy?: (product: Product) => void; disabled?: boolean; workbench?: WorkbenchOptions; time?: string; summary?: ReactNode; onBusinessAction?: (action: WorkflowAction) => void; hasWorkflow?: boolean; workflow?: WorkflowPlan | null; livePurchaseStatuses?: Readonly<Record<string, PurchaseOrder['status']>>; verifiedOrders?: VerifiedOrders; purchaseOrderLinks?: Readonly<Record<string, string>>; onOpenPurchaseOrder?: (orderId: string) => void; catalogCompletion?: CatalogRunCompletion | null; dispatchCompletion?: DispatchProposal[] | null
}) {
  const compactOrders = role === 'assistant' && canCompactOrderWorkflow(workflow, getOrderQueryTable(presentation))
  return <article className={`message ${role}`} aria-label={role === 'user' ? '用户消息' : '助手消息'}>
    <span className="avatar" aria-hidden="true">{role === 'user' ? workbench?.accountName.slice(0, 1) || '我' : workbench ? <Icon name="leaf" /> : '答'}</span>
    <div className="message-body">{!compactOrders && !(role === 'assistant' && (catalogCompletion || dispatchCompletion)) && <div className="message-text">{role === 'assistant' ? <AssistantAnswer dispatchTask={pureDispatchTask(presentation, workflow)} content={content} hasCards={!!presentation?.blocks.some(isVisibleResultBlock)} hasProposal={!!summary} hasPurchase={!!presentation?.blocks.some(block => block.kind === 'portfolio_purchase')} dispatchContext={workflow?.dispatch_context?.tracking_mode === 'synthetic_auto' ? workflow.dispatch_context : undefined} /> : workbench ? visibleRequestMessage(content) : content}</div>}
      {role === 'assistant' && <>{hasWorkflow && summary}<ResultCards presentation={presentation} compactOrders={compactOrders} onBusinessAction={onBusinessAction} fill={fill} onBuy={onBuy} disabled={disabled} livePurchaseStatuses={livePurchaseStatuses} verifiedOrders={verifiedOrders} purchaseOrderLinks={purchaseOrderLinks} onOpenPurchaseOrder={onOpenPurchaseOrder} catalogCompletion={catalogCompletion} dispatchCompletion={dispatchCompletion} />{!hasWorkflow && summary}</>}
      {workbench && time && <time className="message-time" dateTime={time}>{shortTime(time)}</time>}</div>
  </article>
}

export interface ChatHandle { fill: (message: string) => void; resumeWorkflow: (plan: WorkflowPlan, selection?: UiEntity[], reply?: string, dispatchInput?: DispatchInput) => void; continuePurchase: () => void; openConversation: (sessionId: string, runId?: string) => void }
export interface RunSummaryContext { fresh: boolean; requestId: string; sessionId: string; selectionVersion: number; dispatchTask?: boolean }
export function App({ api = defaultApi, embedded = false, portfolio = false, persona, ref, renderRunActions, renderTurnSummary, renderBusinessReply, businessReplyFocus, onConversationChange, onActivity, workbench, onPurchase, onPurchaseActivity, purchaseShortcut = false, purchaseOrder = null, purchaseReadError = '', purchaseOrderStatuses = {}, verifiedOrders, onOrderReferences, onOpenPurchaseOrder, onRefreshPurchase, onOpenPurchaseProgress, onWorkflowAction, onBusinessAction, businessActionsDisabled = false, workflowRefresh = 0, catalogCompletions = {}, dispatchCompletions = {} }: { api?: ApiClient; embedded?: boolean; portfolio?: boolean; persona?: 'customer' | 'merchant'; ref?: Ref<ChatHandle>; renderRunActions?: (runId: string, close: () => void) => ReactNode; renderTurnSummary?: (runId: string, source?: RunSummaryContext) => ReactNode; renderBusinessReply?: (runId: string, sessionId?: string) => ReactNode; businessReplyFocus?: { runId: string; request: number }; onConversationChange?: (sessionId: string | null, selectionVersion: number) => void; onActivity?: () => void; workbench?: WorkbenchOptions; onPurchase?: (orderId: string) => void; onPurchaseActivity?: (activity: PurchaseActivity | null) => void; purchaseShortcut?: boolean; purchaseOrder?: PurchaseOrder | null; purchaseReadError?: string; purchaseOrderStatuses?: Readonly<Record<string, PurchaseOrder['status']>>; verifiedOrders?: VerifiedOrders; onOrderReferences?: (references: OrderReference[]) => void; onOpenPurchaseOrder?: (orderId: string) => void; onRefreshPurchase?: () => void; onOpenPurchaseProgress?: () => void; onWorkflowAction?: WorkflowActionHandler; onBusinessAction?: (action: WorkflowAction) => void; businessActionsDisabled?: boolean; workflowRefresh?: number; catalogCompletions?: Readonly<Record<string, CatalogRunCompletion>>; dispatchCompletions?: Readonly<Record<string, DispatchProposal[]>> }) {
  const state = useWorkspace(api)
  const uiContext = useUiContext()
  const [liveWorkflows, setLiveWorkflows] = useState<Record<string, WorkflowPlan>>({})
  const currentWorkflow = useCallback((plan: WorkflowPlan) => { if (plan.dispatch_context) setLiveWorkflows(old => ({ ...old, [plan.id]: plan })) }, [])
  const input = useRef<HTMLTextAreaElement>(null)
  const conversation = useRef<HTMLDivElement>(null)
  const [panel, setPanel] = useState<'sessions' | 'inspector' | null>(null)
  const [guide, setGuide] = useState<Guide | null>(null)
  const [taskSelection, setTaskSelection] = useState<{ selectionVersion: number; mode: TaskMode | '' }>({ selectionVersion: state.selectionVersion, mode: '' })
  const taskMode = taskSelection.selectionVersion === state.selectionVersion ? taskSelection.mode : ''
  const setTaskMode = (mode: TaskMode | '') => setTaskSelection({ selectionVersion: state.selectionVersion, mode })
  const [reasoningEffort, setReasoningEffort] = useState<ReasoningEffort>('high')
  const [attachmentError, setAttachmentError] = useState('')
  const [purchaseDraft, setPurchaseDraft] = useState<{ message: string; selectionVersion: number } | null>(null)
  const attachment = useRef<HTMLInputElement>(null)
  const width = useViewportWidth()
  const businessActive = !!workbench?.businessView?.active
  const [returnTarget, setReturnTarget] = useState<{ sessionId: string; runId: string } | null>(null)
  const returnCursors = useRef(new Set<string>())
  useEffect(() => { onConversationChange?.(state.selected, state.selectionVersion) }, [state.selected, state.selectionVersion, onConversationChange])
  const positionedBusinessReply = useRef<string | null>(null)
  useEffect(() => {
    if (businessActive || !businessReplyFocus) return
    const key = `${businessReplyFocus.runId}:${businessReplyFocus.request}`
    if (positionedBusinessReply.current === key) return
    const frame = requestAnimationFrame(() => {
      const node = [...(conversation.current?.querySelectorAll<HTMLElement>('[data-business-run-id]') ?? [])].find(element => element.dataset.businessRunId === businessReplyFocus.runId)
      if (!node || document.querySelector('dialog[open]')) return
      positionedBusinessReply.current = key
      node.scrollIntoView?.({ block: 'end', behavior: 'smooth' }); node.focus({ preventScroll: true })
    })
    return () => cancelAnimationFrame(frame)
  }, [businessActive, businessReplyFocus, state.selected, state.turns.turns, state.latest, catalogCompletions, dispatchCompletions])
  const fill = (prompt: string, selection?: UiEntity) => { setPurchaseDraft(null); workbench?.onOpenAssistant?.(); if (selection) uiContext.bind('agent', selection); state.setMessage(prompt); if (workbench) requestAnimationFrame(() => input.current?.focus()); else input.current?.focus() }
  function continuePurchase() {
    if (state.busy) return
    if (state.retry?.client_request_id === purchaseRequest) {
      setPurchaseRecovery(null)
      void state.send(state.retry)
    } else {
      setPurchaseRecoveryVersion(value => value + 1); state.continueRequest()
    }
  }
  useImperativeHandle(ref, () => ({ fill, resumeWorkflow, continuePurchase, openConversation: (sessionId, runId) => {
    closePanel()
    returnCursors.current.clear(); setReturnTarget(runId ? { sessionId, runId } : null)
    if (state.selected !== sessionId) state.choose(sessionId)
  } }))
  const closePanel = () => setPanel(null)
  const currentLatest = state.latest?.result.session_id === state.selected ? state.latest : null
  const readMoreTurns = state.more
  useEffect(() => {
    if (!returnTarget) return
    if (state.selected !== returnTarget.sessionId || currentLatest?.result.run_id === returnTarget.runId || state.turns.turns.some(turn => turn.run_id === returnTarget.runId)) {
      setReturnTarget(null); return
    }
    if (state.historyLoading) { returnCursors.current.clear(); return }
    if (state.moreLoading || state.readError || !state.turns.has_more || !state.turns.next_cursor) return
    const cursor = state.turns.next_cursor
    if (returnCursors.current.has(cursor)) return
    returnCursors.current.add(cursor); void readMoreTurns('turns')
  }, [returnTarget, state.selected, currentLatest?.result.run_id, state.turns, state.historyLoading, state.moreLoading, state.readError, readMoreTurns])
  const orderReferencesKey = JSON.stringify(conversationOrderReferences([currentLatest?.result.presentation, ...[...state.turns.turns].reverse().map(turn => turn.presentation)]))
  const purchaseOrderLinks = useMemo(() => {
    const receipts = state.turns.turns.map(turn => ({ presentation: turn.presentation, at: Date.parse(turn.completed_at) }))
    if (currentLatest) {
      const id = currentLatest.result.run_id
      const completedAt = state.turns.turns.find(turn => turn.run_id === id)?.completed_at
        ?? state.runs.runs.find(run => run.run_id === id)?.completed_at
      // A fresh synchronous response may precede its persisted turn. Restored
      // responses already have a run timestamp and must not outrank newer turns.
      receipts.unshift({ presentation: currentLatest.result.presentation, at: completedAt ? Date.parse(completedAt) : Infinity })
    }
    return conversationPurchaseLinks(receipts.sort((a, b) => b.at - a.at).map(receipt => receipt.presentation))
  }, [currentLatest, state.turns.turns, state.runs.runs])
  useEffect(() => { onOrderReferences?.(JSON.parse(orderReferencesKey) as OrderReference[]) }, [onOrderReferences, orderReferencesKey])
  const newestTurn = state.turns.turns.reduce<Turn | null>((newest, turn) => !newest || Date.parse(turn.completed_at) > Date.parse(newest.completed_at) ? turn : newest, null)
  const actualTask = (currentLatest ? currentLatest.result.presentation : newestTurn?.presentation)?.blocks.find(block => block.kind === 'agent_task')
  const actualTaskMode = actualTask?.kind === 'agent_task' ? actualTask.data.task_mode : null
  const tasks: Task[] = portfolio && persona ? persona === 'merchant' ? merchantTasks : customerTasks :
    (embedded ? [shortcuts[0], { label: '查询商品与订单', icon: 'grid' as const, prompt: '请帮我查询商品与订单，需要我提供哪些信息？' }] : shortcuts)
      .map(item => ({ ...item, detail: item.prompt }))
  const availableTasks = purchaseShortcut && persona !== 'merchant' ? [
    ...tasks.slice(0, portfolio && persona === 'customer' ? 2 : 1),
    { label: '一键购买', detail: '填入购买消息，发送后使用演示地址与模拟支付', icon: 'order' as const, prompt: '我想买一件青岚降噪耳机。' },
    ...tasks.slice(portfolio && persona === 'customer' ? 2 : 1),
  ] : tasks
  const hasConversation = !!(state.turns.turns.length || currentLatest || state.pending)
  const intro = useConversationIntro(!!workbench, hasConversation || state.historyLoading, state.selected)
  const { recordAutomaticScroll } = intro
  const title = persona === 'merchant' ? '店铺助手' : persona === 'customer' ? '购物助手' : '与电商 Agent 对话'
  const description = persona === 'merchant' ? '专注电商经营的实用助手，帮你更高效地管理商品、订单与店铺运营。'
    : persona === 'customer' ? '挑选商品、跟进订单，让每一步都有依据。' : '商品、订单与物流，在这里一起查清。'
  const openedPurchaseRun = useRef<string | null>(null)
  const purchaseCallback = useRef(onPurchase)
  purchaseCallback.current = onPurchase
  const activityCallback = useRef(onPurchaseActivity)
  activityCallback.current = onPurchaseActivity
  const reportsPurchaseActivity = !!onPurchaseActivity
  const [purchaseRequest, setPurchaseRequest] = useState<string | null>(() => {
    const id = new URLSearchParams(window.location.search).get('purchase')
    return isUuid(id) ? id : null
  })
  const [restoredPurchaseRequest] = useState(() => {
    const query = new URLSearchParams(window.location.search)
    const id = query.get('purchase') ?? query.get('request')
    return isUuid(id) ? id : null
  })
  const purchaseStarting = useRef(false)
  const [purchaseRecovery, setPurchaseRecovery] = useState<{ requestId: string; status: 'checking' | 'absent' | 'found' | 'error'; orderId?: string } | null>(null)
  const [purchaseRecoveryVersion, setPurchaseRecoveryVersion] = useState(0)
  const currentFailedPurchaseRequest = onPurchase && state.progress && ['failed', 'interrupted'].includes(state.progress.status)
    ? state.progress.client_request_id : null
  const unresolvedPurchaseRequest = onPurchase && purchaseRecovery && ['checking', 'error'].includes(purchaseRecovery.status)
    ? purchaseRecovery.requestId : null
  const unknownPurchaseRequest = purchaseRequest && !state.busy && state.error && currentLatest?.body.client_request_id !== purchaseRequest ? purchaseRequest : null
  const failedPurchaseRequest = unresolvedPurchaseRequest ?? currentFailedPurchaseRequest ?? unknownPurchaseRequest
  const purchaseRecoveryStatus = failedPurchaseRequest && purchaseRecovery?.requestId === failedPurchaseRequest
    ? purchaseRecovery.status : 'checking'
  const purchaseRecoveryBlocked = !!failedPurchaseRequest && ['checking', 'error'].includes(purchaseRecoveryStatus)
  const { markPurchaseRecovered } = state
  const completedRunId = currentLatest?.result.run_id
  useEffect(() => { if (completedRunId) onActivity?.() }, [completedRunId, onActivity])
  useEffect(() => {
    if (!failedPurchaseRequest) return
    const controller = new AbortController()
    setPurchaseRecovery({ requestId: failedPurchaseRequest, status: 'checking' })
    void api.purchaseOutcome(failedPurchaseRequest, controller.signal).then(outcome => {
      if (controller.signal.aborted) return
      if (outcome.order_id) {
        setPurchaseRecovery({ requestId: failedPurchaseRequest, status: 'found', orderId: outcome.order_id })
        setPurchaseRequest(failedPurchaseRequest)
        const url = new URL(window.location.href); url.searchParams.set('purchase', failedPurchaseRequest)
        window.history.replaceState(null, '', url.pathname + url.search + url.hash)
        markPurchaseRecovered(failedPurchaseRequest)
        purchaseCallback.current?.(outcome.order_id)
      } else {
        setPurchaseRecovery({ requestId: failedPurchaseRequest, status: 'absent' })
      }
    }).catch(() => {
      if (!controller.signal.aborted) setPurchaseRecovery({ requestId: failedPurchaseRequest, status: 'error' })
    })
    return () => controller.abort()
  }, [api, failedPurchaseRequest, purchaseRecoveryVersion, markPurchaseRecovered])
  const purchaseRun = state.runs.runs.find(run => run.client_request_id === purchaseRequest)
  const purchaseTurn = purchaseRun ? state.turns.turns.find(turn => turn.run_id === purchaseRun.run_id) : undefined
  const purchaseResult = currentLatest?.body.client_request_id === purchaseRequest ? currentLatest.result
    : purchaseTurn ? { answer: purchaseTurn.messages[1].content, presentation: purchaseTurn.presentation } : null
  const purchaseBlock = purchaseResult?.presentation?.blocks.find(block => block.kind === 'portfolio_purchase')
  const recoveredOrderId = purchaseRecovery?.requestId === purchaseRequest && purchaseRecovery.status === 'found' ? purchaseRecovery.orderId : undefined
  const purchaseOrderId = purchaseBlock?.kind === 'portfolio_purchase' ? purchaseBlock.data.order_id : recoveredOrderId
  const terminalPurchaseFailure = !state.busy && state.progress?.client_request_id === purchaseRequest && ['failed', 'interrupted'].includes(state.progress.status)
  const purchasePhase: PurchaseActivity['phase'] = purchaseOrderId ? 'created' : purchaseResult ? 'needs_input'
    : purchaseRecoveryBlocked ? purchaseRecoveryStatus === 'error' ? 'unknown' : 'checking'
      : terminalPurchaseFailure && purchaseRecoveryStatus === 'absent' ? 'failed'
        : !state.busy && (state.error || terminalPurchaseFailure) ? 'unknown' : 'buying'
  const currentPurchaseActivity: PurchaseActivity | null = purchaseRequest ? { requestId: purchaseRequest, phase: purchasePhase,
    ...(purchaseOrderId ? { orderId: purchaseOrderId } : {}),
    ...(purchasePhase === 'needs_input' ? { detail: purchaseResult?.answer } : {}) } : null
  const matchingPurchaseOrder = purchaseOrder?.order_id === purchaseOrderId ? purchaseOrder : null
  const purchaseSelectionVersion = useRef(state.selectionVersion)
  const pendingPurchaseRequestId = state.pending?.client_request_id
  useEffect(() => {
    if (purchaseSelectionVersion.current !== state.selectionVersion || (purchaseRequest && pendingPurchaseRequestId && pendingPurchaseRequestId !== purchaseRequest)) {
      purchaseSelectionVersion.current = state.selectionVersion
      setPurchaseRequest(null); activityCallback.current?.(null)
      return
    }
    if (!purchaseRequest) return
    activityCallback.current?.({ requestId: purchaseRequest, phase: purchasePhase,
      ...(restoredPurchaseRequest === purchaseRequest ? { restored: true } : {}),
      ...(purchaseOrderId ? { orderId: purchaseOrderId } : {}),
      ...(purchasePhase === 'needs_input' ? { detail: purchaseResult?.answer } : {}) })
  }, [state.selectionVersion, pendingPurchaseRequestId, purchaseRequest, purchasePhase, purchaseOrderId, purchaseResult?.answer, reportsPurchaseActivity, restoredPurchaseRequest])
  useEffect(() => {
    if (!onPurchase) return
    const matchingLatest = !purchaseRequest || currentLatest?.body.client_request_id === purchaseRequest ? currentLatest : null
    const purchase = (matchingLatest?.result.presentation ?? purchaseTurn?.presentation)?.blocks.find(block => block.kind === 'portfolio_purchase')
    const runId = matchingLatest?.result.run_id ?? purchaseRun?.run_id
    if (!purchase || purchase.kind !== 'portfolio_purchase' || !runId || openedPurchaseRun.current === runId) return
    openedPurchaseRun.current = runId
    if (!purchaseRequest && matchingLatest) {
      const requestId = matchingLatest.body.client_request_id
      setPurchaseRequest(requestId)
      const url = new URL(window.location.href); url.searchParams.set('purchase', requestId)
      window.history.replaceState(null, '', url.pathname + url.search + url.hash)
    }
    onPurchase(purchase.data.order_id)
  }, [currentLatest, onPurchase, purchaseTurn, purchaseRun?.run_id, purchaseRequest])
  useEffect(() => {
    const node = conversation.current
    const completed = node?.querySelectorAll<HTMLElement>('.completed-turn')
    const target = node?.querySelector<HTMLElement>(state.pending ? '.pending-turn'
      : `.completed-turn[data-run-id="${currentLatest?.result.run_id}"]`)
      ?? (!state.historyLoading ? completed?.item(completed.length - 1) : null)
    if (node && target) {
      node.scrollTop = target.offsetTop
      recordAutomaticScroll(node.scrollTop)
    }
  }, [state.pending, currentLatest?.result.run_id, state.historyLoading, recordAutomaticScroll])
  async function addAttachment(file?: File) {
    setAttachmentError('')
    if (!file) return
    if (!/\.(txt|md|csv)$/i.test(file.name) || file.size > 16000) { setAttachmentError('请选择不超过 16 KB 的 TXT、Markdown 或 CSV 文本文件。'); return }
    try {
      const text = await new Promise<string>((resolve, reject) => { const reader = new FileReader(); reader.onload = () => resolve(String(reader.result)); reader.onerror = () => reject(reader.error); reader.readAsText(file) })
      const message = `${state.message}\n\n附件：${file.name}\n${text}`.trim()
      if (message.length > 7800 || text.includes('\0')) { setAttachmentError('附件内容过长或不是有效文本，请精简后添加。'); return }
      fill(message)
    } catch { setAttachmentError('暂时无法读取附件，请重新选择。') }
    finally { if (attachment.current) attachment.current.value = '' }
  }
  const newRequestBlocked = state.busy || !!state.pending || !!state.retry || purchaseRecoveryBlocked
  function resumeWorkflow(plan: WorkflowPlan, selection: UiEntity[] = [], reply?: string, dispatchInput?: DispatchInput) {
    if (newRequestBlocked || ['completed', 'cancelled'].includes(plan.status)) return
    intro.collapse(); workbench?.onOpenAssistant?.()
    void state.send({ message: `继续处理原任务：${plan.title}${reply?.trim() ? `\n本次补充：${reply.trim()}` : ''}`,
      client_request_id: crypto.randomUUID(), ...(state.selected && !plan.dispatch_context ? { session_id: state.selected } : {}),
      response_mode: 'detailed', ...(workbench ? { reasoning_effort: reasoningEffort } : {}), ...(plan.task_mode ? { task_mode: plan.task_mode } : {}),
      ui_context: { version: 1, page: 'agent', selection, candidates: plan.dispatch_context ? plan.dispatch_context.candidates.map(row => ({ kind: 'order', id: row.order_id, label: row.order_no })) : plan.choices, truncated: plan.dispatch_context?.has_more ?? false, filters: {}, workflow_id: plan.id, ...(dispatchInput ? { dispatch_input: dispatchInput } : {}) } })
  }
  const workflowAction: WorkflowActionHandler = (plan, action, selection, reply, dispatchInput) => {
    if (onWorkflowAction) { if (dispatchInput) onWorkflowAction(plan, action, selection, reply, dispatchInput); else onWorkflowAction(plan, action, selection, reply) }
    else if (action.kind === 'resume') resumeWorkflow(plan, selection, reply, dispatchInput)
  }
  const catalogCompletionFor = (runId: string) => {
    const completion = state.selected ? catalogCompletions[catalogRunKey(state.selected, runId)] : null
    if (!completion) return null
    const presentation = currentLatest?.result.run_id === runId ? currentLatest.result.presentation : state.turns.turns.find(turn => turn.run_id === runId)?.presentation
    const workflow = state.runs.runs.find(run => run.run_id === runId)?.workflow
    return canProjectCatalogTurn(completion, presentation, workflow) ? completion : null
  }
  const dispatchCompletionFor = (runId: string) => {
    const receipts = state.selected ? dispatchCompletions[catalogRunKey(state.selected, runId)] : null
    if (!receipts) return null
    const presentation = currentLatest?.result.run_id === runId ? currentLatest.result.presentation : state.turns.turns.find(turn => turn.run_id === runId)?.presentation
    const stored = state.runs.runs.find(run => run.run_id === runId)?.workflow
    const workflow = stored ? liveWorkflows[stored.id] ?? stored : stored
    return canProjectDispatchTurn(receipts, presentation, workflow) ? receipts : null
  }
  const turnSummary = (runId: string) => {
    const stored = state.runs.runs.find(run => run.run_id === runId)?.workflow
    const workflow = stored ? liveWorkflows[stored.id] ?? stored : stored
    const dispatchFamily = workflow && state.runs.runs.some(run => run.workflow?.id === workflow.id && !!(liveWorkflows[workflow.id] ?? run.workflow).dispatch_context)
    const currentDispatchRun = !dispatchFamily || [...state.runs.runs].reverse().find(run => run.workflow?.id === workflow!.id)?.run_id === runId
    const complex = workflow && currentDispatchRun && (workflow.steps.length > 1 || ['needs_input', 'needs_confirmation'].includes(workflow.status) || workflow.choices.length > 0 || !!workflow.dispatch_context)
    const latest = currentLatest?.result.run_id === runId ? currentLatest : null
    const orderQuery = getOrderQueryTable(latest?.result.presentation ?? state.turns.turns.find(turn => turn.run_id === runId)?.presentation)
    const proposalSummary = renderTurnSummary?.(runId, { fresh: !!latest && state.localRequestId === latest.body.client_request_id,
      dispatchTask: !!pureDispatchTask(latest?.result.presentation ?? state.turns.turns.find(turn => turn.run_id === runId)?.presentation, workflow), requestId: latest?.body.client_request_id ?? '', sessionId: state.selected ?? '', selectionVersion: state.selectionVersion })
    // Keep the proposal reader mounted when its verified receipt hides the old workflow.
    return <>{proposalSummary}{complex && !catalogCompletionFor(runId) && !dispatchCompletionFor(runId) && <ConversationWorkflow key={workflow.id} api={api} plan={workflow} refresh={workflowRefresh} onCurrent={currentWorkflow} onAction={workflowAction} disabled={newRequestBlocked || businessActionsDisabled} orderQuery={orderQuery} />}</>
  }
  const hasWorkflow = (runId: string) => {
    const plan = state.runs.runs.find(run => run.run_id === runId)?.workflow
    // Message placement follows workflow metadata, never the reader's own completion.
    return !!plan && (plan.steps.length > 1 || ['needs_input', 'needs_confirmation'].includes(plan.status) || plan.choices.length > 0)
  }
  const businessReply = (runId: string) => {
    const reply = renderBusinessReply?.(runId, state.selected ?? undefined)
    return reply ? <article className="message assistant catalog-business-reply" aria-label="商品修改结果" data-business-run-id={runId} tabIndex={-1}><span className="avatar" aria-hidden="true"><Icon name="leaf" /></span><div className="message-body"><div className="message-text">{reply}</div></div></article> : null
  }
  const send = () => {
    if (newRequestBlocked || !state.message.trim()) return
    const dispatchRun = [...state.runs.runs].reverse().find(run => run.workflow?.dispatch_context && run.workflow.status === 'needs_input')
    const dispatchPlan = dispatchRun?.workflow ? liveWorkflows[dispatchRun.workflow.id] ?? dispatchRun.workflow : null
    // A short selection/amendment answers the visible snapshot, even if a queue changed meanwhile.
    if (dispatchPlan?.dispatch_context && dispatchPlan.status === 'needs_input' && (/^\s*(?:第?\s*\d+(?:\s*[-－~到至、,，]\s*\d+)*\s*(?:笔|个|单|号)?[。.!！]?|订单(?:号)?\s*\S+)\s*$/.test(state.message) || /承运商|快递公司|运单号/.test(state.message))) {
      resumeWorkflow(dispatchPlan, [], state.message.trim(), { candidate_snapshot_id: dispatchPlan.dispatch_context.candidate_snapshot_id, operation: 'prepare' }); return
    }
    if (purchaseDraft?.selectionVersion === state.selectionVersion && purchaseDraft.message === state.message
      || purchaseShortcut && persona !== 'merchant' && isPurchaseProgressRequest(state.message)) {
      startPurchase(state.message); return
    }
    if (purchaseRequest) { setPurchaseRequest(null); activityCallback.current?.(null) }
    intro.collapse(); workbench?.onOpenAssistant?.()
    void state.send(undefined, workbench || taskMode ? { detailed: true, ...(workbench ? { reasoningEffort } : {}), ...(taskMode ? { taskMode } : {}) } : undefined)
  }
  const resultActionsDisabled = newRequestBlocked || state.historyLoading || businessActionsDisabled
  function preparePurchase(message: string, product?: Product) {
    if (newRequestBlocked || businessActionsDisabled) return
    fill(message, product ? { kind: 'product', id: product.product_id, label: product.name } : undefined)
    setTaskMode('')
    setPurchaseDraft({ message, selectionVersion: state.selectionVersion })
  }
  function startPurchase(message: string) {
    if (newRequestBlocked || purchaseStarting.current) return
    purchaseStarting.current = true
    const requestId = crypto.randomUUID()
    const context = uiContext.context ? uiContext.snapshot() : undefined
    if (context) uiContext.clear()
    setPurchaseDraft(null)
    intro.collapse(); setTaskMode('')
    const url = new URL(window.location.href)
    url.searchParams.set('purchase', requestId)
    window.history.replaceState(null, '', url.pathname + url.search + url.hash)
    setPurchaseRequest(requestId)
    workbench?.onOpenAssistant?.()
    activityCallback.current?.({ requestId, phase: 'buying' })
    void state.send({ message, client_request_id: requestId,
      ...(context ? { ui_context: context } : {}),
      response_mode: 'detailed', ...(workbench ? { reasoning_effort: reasoningEffort } : {}), ...(state.selected ? { session_id: state.selected } : {}) })
      .finally(() => { purchaseStarting.current = false })
  }
  const buyFromCard = purchaseShortcut && persona !== 'merchant' ? (product: Product) => {
    if (resultActionsDisabled || product.available === 0) return
    preparePurchase(`购买 ${product.sku} 1 件`, product)
  } : undefined
  const sidebar = workbench ? <WorkbenchSidebar sessions={state.sessions} selected={state.selected} merchant={persona === 'merchant'} loading={state.listLoading} busy={state.busy} blocked={purchaseRecoveryBlocked} deleting={state.deletingSessionId} error={state.listError} options={{ ...workbench, navigation: workbench.navigation?.map(item => ({ ...item, select: () => { closePanel(); item.select() } })), onOpenAssistant: () => { closePanel(); workbench.onOpenAssistant?.(); requestAnimationFrame(() => input.current?.focus()) }, onTasks: () => { closePanel(); workbench.onTasks() } }}
    choose={id => { if (id === null) intro.reset(); else intro.collapse(); workbench.onOpenAssistant?.(); state.choose(id); closePanel(); requestAnimationFrame(() => input.current?.focus()) }} remove={session => { if (window.confirm(`确定永久删除会话“${session.title || '未命名会话'}”及其聊天记录吗？`)) void state.removeSession(session.session_id) }} load={cursor => { void state.loadSessions(cursor) }} guide={name => { closePanel(); setGuide(name) }} /> : <aside className="session-sidebar" aria-label="会话">
        <h2>最近会话</h2>
        <button className="new-session" disabled={purchaseRecoveryBlocked} onClick={() => { state.choose(null); closePanel(); input.current?.focus() }}>
          <Icon name="plus" />新建会话
        </button>
        <div className="session-list" aria-busy={state.listLoading}>
        {state.sessions.sessions.map(session => <div className="session-item" key={session.session_id}>
            <button className={`session-row ${session.session_id === state.selected ? 'selected' : ''}`}
              aria-label={`打开会话 ${session.session_id}`} aria-pressed={session.session_id === state.selected}
              disabled={state.deletingSessionId !== null || purchaseRecoveryBlocked}
              onClick={() => { state.choose(session.session_id); closePanel() }}>
              <span className="session-copy"><strong className="session-title">{session.title || '未命名会话'}</strong>
                <time dateTime={session.last_activity_at}>{displayTime(session.last_activity_at)}</time></span>
              <span className="session-state">{session.status === 'active' ? '活跃' : '已关闭'}</span>
            </button>
            <button className="session-delete" type="button" aria-label={`删除会话 ${session.session_id}`}
              disabled={state.deletingSessionId !== null || purchaseRecoveryBlocked || state.busy && session.session_id === state.selected}
              title="删除会话" onClick={() => {
                if (window.confirm(`确定永久删除会话“${session.title || '未命名会话'}”及其聊天记录吗？`))
                  void state.removeSession(session.session_id)
              }}><Icon name="archive" />删除</button>
          </div>)}
          {!state.listLoading && state.sessions.sessions.length === 0 && <p className="empty-note">还没有会话。发送第一条消息即可创建。</p>}
          {state.listError && <p role="alert" className="safe-error">{state.listError}</p>}
        </div>
        <div className="sidebar-actions">
          {state.sessions.has_more && <button className="subtle" disabled={state.listLoading}
            onClick={() => void state.loadSessions(state.sessions.next_cursor ?? undefined)}>加载更多会话</button>}
          <button className="subtle refresh-list" disabled={state.listLoading} onClick={() => void state.loadSessions()}>刷新会话列表</button>
        </div>
        <p className="pane-footnote">{embedded ? '当前账号的会话' : '本地演示 · 静态身份'}</p>
      </aside>
  const composer = <form className="composer" aria-label="发送消息" hidden={businessActive} onSubmit={event => { event.preventDefault(); send() }}>
          <DiscussionContext />
          <label htmlFor="message-input">消息</label>
          <textarea id="message-input" ref={input} value={state.message} disabled={state.busy || purchaseRecoveryBlocked} maxLength={workbench ? 7800 : 8000}
            placeholder={workbench ? '输入你的问题或需求，支持商品、订单、数据等操作…' : '输入商品、订单或物流问题…'} onChange={event => state.setMessage(event.target.value)}
            onKeyDown={event => {
              if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing && event.keyCode !== 229) {
                event.preventDefault(); send()
              }
            }} aria-describedby="composer-hint" />
          {state.error && !purchaseRecoveryBlocked && <p className="safe-error" role="alert">{workbench ? state.error.replace('可以重试原请求', '请先核对原请求进度与业务记录') : state.error}</p>}
          {attachmentError && <p className="safe-error" role="alert">{attachmentError}</p>}
          {failedPurchaseRequest && purchaseRecoveryStatus === 'checking' && <p role="status">正在核查原请求是否已创建订单…</p>}
          {failedPurchaseRequest && purchaseRecoveryStatus === 'error' && <p role="alert" className="safe-error">暂时无法核查订单，已暂停重新购买。<button type="button" onClick={() => setPurchaseRecoveryVersion(value => value + 1)}>重新核查订单</button></p>}
          {workbench && currentPurchaseActivity && !currentPurchaseActivity.orderId && onOpenPurchaseProgress && <button type="button" className="subtle purchase-recovery-entry" onClick={onOpenPurchaseProgress}>查看本次购买进度</button>}
          {actualTaskMode && <p className="task-direction-hint" aria-label="当前任务方向" aria-live="polite">当前方向：{{ shopping: '选购', aftersales: '售后', merchant_ops: '商品与经营' }[actualTaskMode]}</p>}
          <div className="composer-actions">{workbench && <><input ref={attachment} type="file" className="visually-hidden" accept=".txt,.md,.csv" aria-label="添加文本附件" onChange={event => { void addAttachment(event.target.files?.[0]) }} /><button className="attachment-button" type="button" aria-label="添加附件" disabled={state.busy || purchaseRecoveryBlocked} onClick={() => attachment.current?.click()}><Icon name="attachment" /><span className="attachment-label">添加附件</span></button></>}<span id="composer-hint">Enter 发送 · Shift + Enter 换行</span>
            <div>{!workbench && <label className="processing-mode"><select aria-label="任务方向" disabled={state.busy} value={taskMode} onChange={event => setTaskMode(event.target.value as TaskMode | '')}><option value="">自动识别</option><option value="shopping">多条件选购</option><option value="aftersales">售后助手</option>{persona === 'merchant' && <option value="merchant_ops">商品内容与运营</option>}</select></label>}{workbench && <ReasoningEffortMenu value={reasoningEffort} onChange={setReasoningEffort} disabled={state.busy} />}{state.busy && <button type="button" disabled={state.cancelling || !state.progress} onClick={() => void state.cancel()}>{state.cancelling ? '正在取消…' : '取消查询'}</button>}
              {!workbench && state.retry && (!failedPurchaseRequest || purchaseRecoveryStatus === 'absent') && <button type="button" disabled={state.busy} onClick={() => { intro.collapse(); if (state.progress?.status === 'running') state.continueRequest(); else void state.send(state.retry ?? undefined) }}>
                {state.progress?.status === 'running' ? '继续查看进度' : '重试原请求'}</button>}
              <button className="primary" type="submit" aria-label={workbench ? state.busy ? '执行中…' : '发送消息' : undefined} disabled={newRequestBlocked || !state.message.trim()}>
                <Icon name={workbench ? 'arrowUp' : 'send'} /><span className="composer-submit-label">{state.busy ? '执行中…' : workbench ? '发送' : '发送消息'}</span></button></div></div>
        </form>
  const headingActions = <>
    {width < 768 && <button className="subtle" aria-expanded={panel === 'sessions'} onClick={() => setPanel(panel === 'sessions' ? null : 'sessions')}>会话列表</button>}
    {!workbench && <button className="inspector-toggle" aria-expanded={panel === 'inspector'} onClick={() => setPanel(panel === 'inspector' ? null : 'inspector')}><Icon name="info" />运行详情</button>}
  </>
  const introduction = <>
        <div className="chat-heading"><div><h1 id="chat-title">{title}</h1>
          <p>{description}</p></div>{intro.expanded && <div className="heading-actions">{headingActions}</div>}{workbench && <div className="hero-brand-copy" aria-hidden="true"><strong>好商品<br />让生活更美好</strong><small>GOOD PRODUCTS<br />A BETTER TOMORROW</small></div>}</div>
        <section className={`shortcuts${hasConversation && !workbench ? ' shortcuts-compact' : ''}`} aria-label={embedded ? '快捷查询' : '快捷演示'}>
          <div className="shortcuts-heading"><strong>{persona ? '你可以这样开始' : '常用查询'}</strong>{!workbench && <span>选择一项填入消息，核对后发送</span>}</div>
          <div className="shortcuts-list">{availableTasks.map(item => <button type="button" key={item.label} aria-label={item.accessibleName ?? item.label}
            disabled={state.busy || purchaseRecoveryBlocked} onClick={() => item.label === '一键购买' ? preparePurchase(item.prompt) : fill(item.prompt)}><span className="task-icon"><Icon name={item.icon} /></span><span className="task-copy"><strong>{item.label}</strong><small>{item.detail}</small></span>{workbench && item.example && <span className="task-example">{item.example}</span>}<span className="task-arrow" aria-hidden="true"><Icon name="chevron" /></span></button>)}</div>
        </section>
      </>
  const chatPane = <section className="chat-pane" aria-label={workbench ? title : undefined} aria-labelledby={workbench ? undefined : 'chat-title'} hidden={workbench?.businessView?.active}>
        {workbench && !intro.expanded && width < 768 && <div className="workbench-chat-toolbar">{headingActions}</div>}
        {workbench ? <div className="workbench-intro" aria-hidden={!intro.expanded} inert={!intro.expanded}><div className="workbench-intro-content">{introduction}</div></div> : introduction}
        <div className="conversation" ref={conversation} aria-label="会话消息" aria-busy={state.historyLoading} tabIndex={workbench ? 0 : undefined}
          onScroll={workbench ? event => intro.scrolled(event.currentTarget.scrollTop) : undefined}
          onKeyDown={workbench ? event => intro.keyScroll(event.key, event.currentTarget.scrollTop) : undefined}>
          {workbench && <div className="conversation-date"><span>{state.turns.turns[0] ? `${dayLabel(state.turns.turns[0].completed_at)} · ${new Date(state.turns.turns[0].completed_at).getMonth() + 1}月${new Date(state.turns.turns[0].completed_at).getDate()}日` : '今天'}</span></div>}
          {state.historyLoading && <p role="status" className="empty-note">正在读取完整轮次…</p>}
          {state.readError && <div className="read-error"><p role="alert" className="safe-error">{state.readError}</p>
            <button onClick={state.refreshHistory}>重新读取历史</button></div>}
          {!state.historyLoading && !state.readError && !state.turns.turns.length && !currentLatest && !state.pending
            && <div className="conversation-empty"><p>先说说你想处理的事。</p>
              <span>{intro.expanded ? '可以从上方任务开始，也可以直接输入商品、订单或物流问题。' : '直接输入商品、订单或物流问题，向上滚动可再次查看建议。'}</span></div>}
          {state.turns.turns.filter(turn => turn.run_id !== currentLatest?.result.run_id).map(turn =>
            <div key={turn.run_id} className="completed-turn" data-run-id={turn.run_id}>
              {turn.messages.map(message => <Message key={message.role} {...message} workbench={workbench} time={turn.completed_at} presentation={turn.presentation} fill={fill} onBusinessAction={onBusinessAction} onBuy={buyFromCard} disabled={resultActionsDisabled} livePurchaseStatuses={purchaseOrderStatuses} verifiedOrders={verifiedOrders} purchaseOrderLinks={purchaseOrderLinks} onOpenPurchaseOrder={onOpenPurchaseOrder} hasWorkflow={hasWorkflow(turn.run_id)} workflow={(() => { const plan = state.runs.runs.find(run => run.run_id === turn.run_id)?.workflow; return plan ? liveWorkflows[plan.id] ?? plan : plan })()} summary={message.role === 'assistant' ? turnSummary(turn.run_id) : undefined} catalogCompletion={catalogCompletionFor(turn.run_id)} dispatchCompletion={dispatchCompletionFor(turn.run_id)} />)}
              {businessReply(turn.run_id)}
            </div>)}
          {state.turns.has_more && <button className="subtle history-more" disabled={state.moreLoading}
            onClick={() => void state.more('turns')}>加载更多历史</button>}
          {currentLatest && <div className="completed-turn" data-run-id={currentLatest.result.run_id}>
            <Message role="user" content={currentLatest.body.message} fill={fill} workbench={workbench} time={state.runs.runs.find(run => run.run_id === currentLatest.result.run_id)?.completed_at ?? undefined} />
            <Message role="assistant" content={currentLatest.result.answer} presentation={currentLatest.result.presentation} fill={fill} onBusinessAction={onBusinessAction} onBuy={buyFromCard} disabled={resultActionsDisabled} livePurchaseStatuses={purchaseOrderStatuses} verifiedOrders={verifiedOrders} purchaseOrderLinks={purchaseOrderLinks} onOpenPurchaseOrder={onOpenPurchaseOrder} workbench={workbench} hasWorkflow={hasWorkflow(currentLatest.result.run_id)} workflow={(() => { const plan = state.runs.runs.find(run => run.run_id === currentLatest.result.run_id)?.workflow; return plan ? liveWorkflows[plan.id] ?? plan : plan })()} summary={turnSummary(currentLatest.result.run_id)} catalogCompletion={catalogCompletionFor(currentLatest.result.run_id)} dispatchCompletion={dispatchCompletionFor(currentLatest.result.run_id)} />
            {businessReply(currentLatest.result.run_id)}
          </div>}
          {state.pending && <div className="pending-turn">
            <Message role="user" content={state.pending.message} fill={fill} workbench={workbench} />
            <p className={`query-progress ${state.busy ? '' : 'query-failed'}`} role="status">{state.busy ? progressText(state.progress, state.cancelling) : purchaseRecoveryBlocked ? '正在核查原请求的订单结果，暂不能重新购买。' : state.cancelled ? '本次查询已取消。' : workbench ? '本次查询未完成。可刷新页面查看状态，或新建对话继续。' : '本次查询未完成，可在下方重试原请求。'}</p>
          </div>}
          {!state.pending && state.busy && <p className="query-progress" role="status">{progressText(state.progress, state.cancelling)}</p>}
          {!state.pending && state.cancelled && <p role="status">本次查询已取消。</p>}
          {!workbench && currentPurchaseActivity && <PurchaseProgress activity={currentPurchaseActivity} order={matchingPurchaseOrder} readError={purchaseReadError}
            onResume={continuePurchase} onRefresh={onRefreshPurchase}
            onViewOrder={purchaseOrderId && onBusinessAction ? () => onBusinessAction({ kind: 'navigate', target: 'purchases', entity_id: purchaseOrderId }) : undefined} />}
        </div>
        {!workbench && composer}
      </section>
  const WorkspaceElement = workbench ? 'div' : 'main'
  return <div className={`app-shell${embedded ? ' app-embedded' : ''}${persona ? ` app-${persona}` : ''}${workbench ? ' app-workbench' : ''}`}>
    <a className="skip-link" href={businessActive ? '#commerce-work-area' : '#message-input'}>{businessActive ? '跳到业务内容' : '跳到消息输入'}</a>
    {!embedded && <StatusHeader api={api} />}
    <WorkspaceElement className={`workspace ${!workbench && panel === 'inspector' && width >= 1280 ? 'with-inspector' : ''}`} role={workbench && !workbench.businessView?.active ? 'main' : undefined}>
      {width >= 768 ? sidebar : panel === 'sessions' && <ResponsivePanel label={businessActive ? '工作台导航' : '会话列表'} modal side="left" close={closePanel}>{sidebar}</ResponsivePanel>}
      {workbench ? <div className="workbench-main">{!businessActive && workbench.approvalBar}{workbench.notice && <div className="workbench-notices">{workbench.notice}</div>}<div className="workbench-columns"><div className="workbench-center"
        onWheel={!businessActive ? event => intro.scrollIntent(event.deltaY, conversation.current?.scrollTop ?? 0) : undefined}
        onTouchStart={!businessActive ? event => intro.touchStart(event.touches[0]?.clientY) : undefined}
        onTouchMove={!businessActive ? event => intro.touchMove(event.touches[0]?.clientY, conversation.current?.scrollTop ?? 0) : undefined}>{chatPane}
        <section className="workbench-business-pane" aria-label="商城业务工作区" hidden={!workbench.businessView?.active}>
          {width < 768 && <div className="workbench-business-toolbar"><button className="subtle" aria-expanded={panel === 'sessions'} onClick={() => setPanel(panel === 'sessions' ? null : 'sessions')}>工作台导航</button></div>}
          <div id="commerce-work-area" className="workbench-business-content" tabIndex={-1}>{workbench.businessView?.content}</div>
        </section>{composer}</div></div></div> : chatPane}
      {guide && workbench && <WorkbenchGuide name={guide} close={() => setGuide(null)} options={workbench} merchant={persona === 'merchant'} fill={fill} />}
      {panel === 'inspector' && !businessActive && <ResponsivePanel label="运行详情" modal={!!workbench || width < 1280} side="right" close={closePanel}><RunInspector key={`${state.selected ?? 'draft'}:${state.inspection?.requestId ?? 'history'}`} sessionId={state.selected} runs={state.runs.runs}
        requestId={state.inspection?.requestId} renderActions={renderRunActions ? runId => renderRunActions(runId, closePanel) : undefined}
        latest={state.inspection?.runId === currentLatest?.result.run_id ? currentLatest?.result ?? null : null}
        hasMore={state.runs.has_more} loading={state.moreLoading}
        more={() => void state.more('runs')} /></ResponsivePanel>}
    </WorkspaceElement>
  </div>
}
