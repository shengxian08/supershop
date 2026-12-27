export const productId = 'd3000000-0000-4000-8000-000000000001'
export const secondProductId = 'd3000000-0000-4000-8000-000000000002'
export const observedAt = '2026-10-10T02:00:00Z'
export const customerProduct = {
  product_id: productId, sku: 'HEADPHONE-1', name: '轻盈耳机', price_minor: 29900, currency: 'CNY',
  available: 8, observed_at: observedAt,
  specifications: { product_type: 'headphones', wearing_style: 'over_ear', weight_g: 215,
    battery_hours: 35, noise_cancelling: true, use_cases: ['commuting'], source: 'synthetic_demo' },
}
export const unknownProduct = {
  product_id: secondProductId, sku: 'HEADPHONE-2', name: '待核对耳机', price_minor: 24900, currency: 'CNY',
  specifications: { product_type: null, wearing_style: null, weight_g: null, battery_hours: null,
    noise_cancelling: null, use_cases: [], source: null },
}
export const comparisonData = { items: [customerProduct, unknownProduct], has_more: false, observed_at: observedAt }
export const quoteData = { lines: [{ product: customerProduct, quantity: 2, subtotal_minor: 59800, stock_sufficient: true }],
  currency: 'CNY', subtotal_minor: 59800, stock_sufficient: true, observed_at: observedAt,
  shipping_minor: null, discount_minor: null, total_minor: null, reserved: false, requires_revalidation: true }
export const customerOrdersData = { items: [{ order_id: 'e4000000-0000-4000-8000-000000000001', order_no: 'ORDER-1',
  status: 'delivered', currency: 'CNY', total_amount_minor: 29900, created_at: observedAt, item_names: ['轻盈耳机'] }],
  has_more: false, next_cursor: null, observed_at: observedAt }
export const customerTaskData = { task_mode: 'shopping', outcome: 'verified', constraints: {},
  constraint_origin: 'model_interpretation', free_text_support: 'unverified', issues: [], subtasks: [],
  facts: [{ tool_call_id: 'compare-call-1', tool_name: 'compare_products', path: 'items.0.price_minor', value: 29900, observed_at: observedAt },
    { tool_call_id: 'compare-call-1', tool_name: 'compare_products', path: 'items.0.currency', value: 'CNY', observed_at: observedAt }] }
export const taskSnapshot = (kind: string, data: unknown) => ({ version: 1, truncated: false, blocks: [{ kind, data }] })
