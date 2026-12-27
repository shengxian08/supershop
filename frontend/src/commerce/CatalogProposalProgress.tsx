import type { Proposal } from './api'
import { AftersaleDialog } from './AftersaleDialog'
import { ProductPhoto } from './ProductPhoto'

export function CatalogProposalProgress({ proposal, mode = 'opening', onClose, onContinue }: {
  proposal: Proposal; mode?: 'opening' | 'executing'; onClose: () => void; onContinue?: () => void
}) {
  const content = proposal.input.content ?? proposal.before
  const image = content?.images?.[0] ?? proposal.before?.images?.[0]
  return <AftersaleDialog open busy={mode === 'executing'} heading="正在执行商品提案" onClose={onClose}>
    <div className="catalog-proposal-progress" role="status" aria-live="polite">
      <span className="catalog-proposal-spinner" aria-hidden="true" />
      {image && <ProductPhoto image={image} />}
      <strong>{content?.name ?? '商品修改方案'}</strong>
      <p>{mode === 'executing' ? '正在保存你确认的商品修改，请稍候…' : '正在核对商品修改方案，稍后自动打开商品提案。'}</p>
      {mode === 'opening' && <p className="muted">核对提案并确认保存草稿，发布修改后更新商城。</p>}
      {mode === 'opening' && onContinue && <button type="button" onClick={onContinue}>立即查看商品提案</button>}
    </div>
  </AftersaleDialog>
}
