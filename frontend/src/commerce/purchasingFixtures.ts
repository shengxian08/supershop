// Synthetic data for contract/component tests only. Never imported by the application.
const id = '10000000-0000-4000-8000-000000000001'
export const cartFixture = { version: 1, items: [{ product_id: id, sku: 'SKU', name: '耳机', quantity: 2, unit_price_minor: 9900, currency: 'CNY', line_total_minor: 19800, available_quantity: 10, purchasable: true }], currency: 'CNY', total_amount_minor: 19800, quote_digest: 'a'.repeat(64) }
export const shippingFixture = { recipient: '测试顾客', phone: '13800000000', country: 'CN', region: '上海', city: '上海', address_line: '测试地址', postal_code: '' }
export const orderFixture = { order_id: id, order_no: 'TEST-001', status: 'pending_payment', currency: 'CNY', total_amount_minor: 19800, items: cartFixture.items, shipping: shippingFixture, created_at: new Date().toISOString(), expires_at: new Date(Date.now() + 900000).toISOString(), cancelled_reason: null }
