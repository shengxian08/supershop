import { money } from '../components/resultFormatting'
import type { CatalogRunCompletion } from './catalogCompletion'

export function CatalogCompletionReply({ completion, onPublish }: { completion: CatalogRunCompletion; onPublish: () => void }) {
  const publication = completion.publication
  if (!publication) return <>
    <p>{completion.needsPublication ? '提案确认完成，待前往发布页发布' : '提案确认完成，商品草稿已保存'}</p>
    <p>「{completion.name}」 · SKU：{completion.sku}</p>
    <p>本次确认已保存工作草稿，商城内容以实际发布为准。</p>
    {completion.needsPublication && <button type="button" className="card-action" onClick={onPublish}>前往商品发布页</button>}
  </>
  const prior = publication.priorPublished
  const comparable = prior?.currency === publication.currency
  const difference = prior && comparable ? publication.priceMinor - prior.priceMinor : null
  const percentage = prior && comparable && prior.priceMinor > 0 && difference !== null ? difference / prior.priceMinor * 100 : null
  return <>
    <p>{difference !== null && difference !== 0 ? '提案确认完成，商品价格修改成功' : difference === 0 ? '提案确认完成，商品修改已发布，售价未变化' : '提案确认完成，商品修改已发布'}</p>
    <p>「{publication.name}」 · SKU：{publication.sku}</p>
    <dl className="summary-metrics">
      <div><dt>原商城售价</dt><dd>{prior ? money(prior.priceMinor, prior.currency) : '原售价暂无法核对'}</dd></div>
      <div><dt>本次发布售价</dt><dd>{money(publication.priceMinor, publication.currency)}</dd></div>
      {difference !== null && <div><dt>差额</dt><dd>{difference > 0 ? '+' : difference < 0 ? '−' : ''}{money(Math.abs(difference), publication.currency)}</dd></div>}
      {percentage !== null && <div><dt>涨跌幅</dt><dd>{percentage > 0 ? '上涨 ' : percentage < 0 ? '下跌 ' : '未变化 '}{Math.abs(percentage).toLocaleString('zh-CN', { maximumFractionDigits: 2 })}%</dd></div>}
    </dl>
    {!prior && <p>缺少可核对的原商城售价，暂不计算差额与涨跌幅。</p>}
    {prior && !comparable && <p>售价币种由 {prior.currency} 变为 {publication.currency}，不计算跨币种差额与涨跌幅。</p>}
    {prior && comparable && prior.priceMinor === 0 && <p>原售价为零，不计算涨跌幅。</p>}
    <p>发布时间：<time dateTime={publication.publishedAt}>{new Date(publication.publishedAt).toLocaleString('zh-CN')}</time></p>
  </>
}
