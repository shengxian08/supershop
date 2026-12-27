import type { CartProposal } from './cartProposalApi'
const now = Date.now()
const id = 'a1000000-0000-4000-8000-000000000001'
export const cartProposalFixture: CartProposal = {
  proposal_id: id, client_request_id: id, digest: 'a'.repeat(64), input: { product_id: id, quantity: 3 },
  snapshot: { product: { product_id: id, sku: 'HEADPHONE', name: '无线降噪耳机', unit_price_minor: 29900, currency: 'CNY', purchasable: true }, cart_version: 1, before_quantity: 1, available_quantity: 2 },
  status: 'pending', created_at: new Date(now).toISOString(), expires_at: new Date(now + 900000).toISOString(), finished_at: null, result: null,
}
export const appliedCartProposal: CartProposal = { ...cartProposalFixture, status: 'applied', finished_at: cartProposalFixture.created_at, result: { product_id: id, quantity: 3, cart_version: 2 } }
