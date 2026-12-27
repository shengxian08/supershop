import { useState } from 'react'
import { usePageContext } from '../context/UiContext'

export function MarketingWorkspace({ ask }: { ask: (message: string) => void }) {
  const [product, setProduct] = useState(''), [features, setFeatures] = useState('')
  const [audience, setAudience] = useState(''), [channel, setChannel] = useState('商品详情页')
  usePageContext('marketing', { filters: product.trim() ? { query: product.trim() } : {} })
  return <main className="commerce-main marketing-workspace">
    <div className="commerce-heading"><div><h1>营销工作台</h1><p>整理商品卖点与文案需求，为下一次上新做好准备。</p></div></div>
    <div className="marketing-grid">
      <form className="commerce-card marketing-brief" aria-label="营销文案需求" onSubmit={event => {
        event.preventDefault()
        if (!product.trim() || !features.trim()) return
        ask(`请为商品“${product.trim()}”起草${channel}文案。\n商品卖点：${features.trim()}${audience.trim() ? `\n目标顾客：${audience.trim()}` : ''}\n只使用已提供的信息，未确认的规格、优惠和承诺请标注待核对。`)
      }}>
        <div className="card-title"><h2>文案需求</h2><span>先整理，再起草</span></div>
        <label>商品名称<input required maxLength={120} value={product} onChange={event => setProduct(event.target.value)} placeholder="例如：青禾暖光阅读台灯" /></label>
        <label>商品卖点<textarea required rows={5} maxLength={2000} value={features} onChange={event => setFeatures(event.target.value)} placeholder="填写已确认的功能、材质和适用场景" /></label>
        <div className="marketing-fields"><label>使用场景<select value={channel} onChange={event => setChannel(event.target.value)}><option>商品详情页</option><option>社交平台种草</option><option>顾客常见问题</option></select></label>
          <label>目标顾客<input maxLength={120} value={audience} onChange={event => setAudience(event.target.value)} placeholder="选填，例如：喜欢阅读的人" /></label></div>
        <p className="marketing-note">起草需求会带入店铺助手，核对后发送。</p>
        <button className="primary" type="submit" disabled={!product.trim() || !features.trim()}>使用店铺助手起草</button>
      </form>
      <section className="commerce-card marketing-checklist" aria-label="文案准备要点"><h2>让好商品被看见</h2><p>清晰、具体地介绍商品，帮助顾客做出选择。</p>
        <ol><li><strong>说清楚商品</strong><p>写明名称、已确认的规格和适用场景。</p></li><li><strong>讲具体的好处</strong><p>结合日常使用，说明功能可以解决什么问题。</p></li><li><strong>发布前核对</strong><p>核对价格、库存、优惠条件和服务承诺。</p></li></ol>
      </section>
    </div>
  </main>
}
