import type { Run } from '../api/contracts'
export { watchRequest } from '../api/requestProgress'

// This only selects the pending feedback UI. The server still decides whether
// to create an order, and an observed order is required for payment feedback.
export function isPurchaseProgressRequest(message: string): boolean {
  const text = message.trim().replace(/^就(?=购买|买)/u, '')
  if (text.length > 160 || /不|别|勿|莫|无需|无须|如果|假如|假设|要是|若|除非|只要|只在|等到|的话|才|就|有货|没货|否则|和|与|及|或|还是|再|并|但|各|还有|也要|也买|跟|加|同时|连同|顺便|吗|么|如何|怎么|多少钱|能否|是否|可否|比较|对比|推荐|先|咨询|考虑|计划|之前|[？?]/u.test(text)) return false
  const match = text.match(/^(?:请帮我|请给我|帮我|给我|我想要|我想|我要|想要|想|要|现在|立刻|请)?(?:直接|立即)?\s*(?:购买|买|下单)\s*(?:([0-9零一二三四五六七八九十百千万两]+)\s*[件个台把副双本条套张支瓶盒包款]\s*)?([\u4e00-\u9fffA-Za-z0-9（）()_\- ]{1,100}?)\s*(?:([0-9零一二三四五六七八九十百千万两]+)\s*[件个台把副双本条套张支瓶盒包款])?\s*[。！!]?$/u)
  if (!match || match[2].trim().length < 2 || /购买|买|下单|[0-9零一二三四五六七八九十百千万两]+\s*[件个台把副双本条套张支瓶盒包款]/u.test(match[2])) return false
  if (match[1] && match[3]) return false
  return !match[1] && !match[3] || /^(?:[1-5]|一|二|两|三|四|五)$/u.test(match[1] || match[3])
}

export function progressText(run: Run | null, cancelling: boolean): string {
  if (cancelling || run?.cancel_requested) return '正在取消，请等待服务端确认…'
  if (run?.stage === 'model') return '正在理解问题并整理结果…'
  if (run?.stage === 'finalizing') return '正在保存查询结果…'
  if (run?.stage === 'queued') return '查询已保存，正在等待执行…'
  if (run?.stage === 'tool') {
    const names: Partial<Record<NonNullable<Run['tool_name']>, string>> = { search_products: '正在搜索商品…', get_product_detail: '正在读取商品详情…',
      get_order: '正在读取订单…', get_order_status: '正在查询物流…', get_cart: '正在读取购物车…',
      search_products_filtered: '正在按条件筛选商品…', compare_products: '正在比较商品…',
      quote_purchase_plan: '正在核对购买方案的价格和库存…', list_customer_orders: '正在查询你的订单…',
      search_policy: '正在查询适用政策…', get_aftersales_context: '正在核对订单与售后条件…',
      prepare_aftersales_request: '正在准备待确认的售后申请…', get_merchant_overview: '正在读取店铺经营概况…', propose_order_dispatch_batch: '正在逐笔准备发货提案…' }
    return (run.tool_name ? names[run.tool_name] : undefined) ?? '正在执行查询…'
  }
  return '正在执行查询，请稍候…'
}
