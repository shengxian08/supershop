import type { OrderState, ResultBlock } from '../api/presentation'

export const isVisibleResultBlock = (block: ResultBlock): boolean => block.kind !== 'agent_task' || block.data.task_mode !== 'shopping'

// Catalog sample labels are metadata, not part of the customer-facing product name.
const productSampleLabel = /[ \t]*(?:（[ \t]*合成(?:商品|样品)[ \t]*）|\([ \t]*合成(?:商品|样品)[ \t]*\))/g
export const displayProductName = (value: string): string => value.replace(productSampleLabel, '')

export const orderLabels: Record<OrderState, string> = { pending_payment: '待付款', paid: '已付款', processing: '处理中', shipped: '已发货', delivered: '已送达', cancelled: '已取消', refund_pending: '退款处理中', refunded: '已退款' }
export const customerOrderLabels: Record<OrderState, string> = { ...orderLabels, paid: '待发货', processing: '待发货' }

export function money(amount: number | null, currency: string | null) {
  if (amount === null || currency === null) return '暂无记录'
  const formatter = new Intl.NumberFormat('zh-CN', { style: 'currency', currency, currencyDisplay: 'code' })
  const digits = formatter.resolvedOptions().maximumFractionDigits ?? 2
  return formatter.format(amount / 10 ** digits)
}

const specificationLabels: Record<string, string> = {
  headphones: '耳机', headphone: '耳机', earbuds: '耳塞', over_ear: '头戴式', on_ear: '贴耳式', in_ear: '入耳式', open_ear: '开放式',
  speaker: '音箱', keyboard: '键盘', charger: '充电器', lamp: '台灯', cushion: '抱枕', vase: '花瓶', table: '边桌', cup: '水杯', umbrella: '雨伞', bag: '收纳包', diffuser: '香薰扩香器',
  commuting: '通勤', commute: '通勤', travel: '旅行', work: '办公', office: '办公', sport: '运动', sports: '运动', gaming: '游戏', music: '听音乐',
  synthetic_demo: '演示数据', demo: '演示数据', digital: '数码', home: '家居', daily: '日用', other: '其他',
  recommended: '推荐顺序', price_asc: '价格从低到高', price_desc: '价格从高到低', weight_asc: '重量从轻到重', battery_desc: '续航从长到短',
}
export const readableSpecification = (value: string | null | undefined): string => value ? specificationLabels[value] ?? value : '待确认'

export const fieldLabels: Record<string, string> = {
  name: '商品', price_minor: '当前售价', unit_price_minor: '商品单价', currency: '币种', available: '可用库存', available_quantity: '可用库存',
  product_type: '商品类型', wearing_style: '佩戴方式', material: '材质', dimensions: '尺寸', weight_g: '重量', battery_hours: '续航', noise_cancelling: '降噪', use_cases: '适用场景', source: '规格来源',
  quantity: '数量', subtotal_minor: '商品小计', total_amount_minor: '订单金额', total_minor: '应付总额', shipping_minor: '运费', discount_minor: '优惠',
  stock_sufficient: '库存核对', reserved: '库存预留', requires_revalidation: '确认前复核', order_no: '订单号', status: '订单状态', reason: '售后原因',
  budget_minor: '预算上限', max_price_minor: '预算上限', min_price_minor: '价格下限', max_weight_g: '重量上限', min_battery_hours: '续航下限',
  available_only: '库存要求', exclude_terms: '排除条件', excluded_wearing_styles: '排除佩戴方式', sort_by: '排列方式', query: '搜索需求', category: '商品分类', budget: '预算',
}

export function readableValue(key: string, value: unknown, currency: string | null = null): string {
  if (value === null || value === undefined || value === '') return '待确认'
  if (typeof value === 'number') {
    if (key.endsWith('_minor')) return currency ? money(value, currency) : `${value}（最小货币单位，币种待确认）`
    if (key === 'weight_g' || key === 'max_weight_g') return `${value} 克`
    if (key === 'battery_hours' || key === 'min_battery_hours') return `${value} 小时`
    if (['available', 'available_quantity', 'quantity'].includes(key)) return `${value} 件`
    return String(value)
  }
  if (typeof value === 'boolean') {
    if (key === 'noise_cancelling') return value ? '支持' : '不支持'
    if (key === 'stock_sufficient') return value ? '查询时库存足够' : '库存不足'
    if (key === 'reserved') return value ? '已预留' : '尚未预留库存'
    if (key === 'requires_revalidation') return value ? '确认前需重新核对' : '未提供复核要求'
    if (key === 'available_only') return value ? '仅选择有库存商品' : '同时查看无库存商品'
    return value ? '是' : '否'
  }
  if (Array.isArray(value)) {
    if (!value.length) return key === 'excluded_wearing_styles' || key === 'exclude_terms' ? '未排除' : '待确认'
    return value.map(item => key === 'use_cases' && item === 'home' ? '居家' : readableSpecification(typeof item === 'string' ? item : null)).join('、')
  }
  if (typeof value === 'string') {
    if (key === 'status' && Object.hasOwn(orderLabels, value)) return orderLabels[value as OrderState]
    return readableSpecification(value)
  }
  return '请查看查询依据'
}
