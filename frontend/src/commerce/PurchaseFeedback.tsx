import type { PurchaseWorkspace } from './Purchasing'
import { SuccessNotice } from './SuccessNotice'

export function PurchaseFeedback({ model }: { model: PurchaseWorkspace }) {
  return <div className="purchase-feedback" aria-live="polite">
    {model.error && <p role="alert" className="safe-error">{model.error}</p>}
    {model.notice && (model.noticeEvent ? <SuccessNotice eventKey={`purchase:${model.noticeEvent.key}`} title={model.noticeEvent.title} detail={model.notice} /> : <p role="status" className="purchase-notice">{model.notice}</p>)}
    {model.pending && !model.busy && <div className="catalog-notice"><p>原请求结果尚未确认，已保留原始内容。请重试确认，避免重复操作。</p><button type="button" onClick={() => void model.retry()}>{model.pending.kind === 'checkout' ? '重试原结算请求' : '重试原购物车请求'}</button></div>}
    {model.busy && <p role="status">正在确认交易数据…</p>}
  </div>
}
