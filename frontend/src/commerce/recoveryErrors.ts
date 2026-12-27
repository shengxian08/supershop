import { CommerceError } from './api'

// A proxy status alone does not prove whether an upstream write committed.
// Only a recognized application rejection with its actual route status does.
const admissionErrors: Record<string, number> = {
  BILL_REVIEW_CONFLICT: 409, BILL_REVIEW_INVALID: 409, BILL_REVIEW_CAPACITY: 429,
  BILL_CONFLICT: 409, BILL_INVALID: 422, BILL_CAPACITY: 429,
  PURCHASE_FORBIDDEN: 403, PURCHASE_NOT_FOUND: 404, PURCHASE_CONFLICT: 409,
  CART_CHANGED: 409, CHECKOUT_CHANGED: 409, CART_EMPTY: 409, PRODUCT_UNAVAILABLE: 409,
  STOCK_INSUFFICIENT: 409, STOCK_CHANGED: 409, INVALID_PURCHASE: 422, PURCHASE_CAPACITY: 429,
  ORDER_STATE_CONFLICT: 409, PAYMENT_IN_PROGRESS: 409, REFUND_REVIEW_REQUIRED: 409,
  PAYMENT_NOT_FOUND: 404, PAYMENT_CONFLICT: 409, PAYMENT_INVALID: 409,
  PAYMENT_AMOUNT_UNSUPPORTED: 422, PAYMENT_VERIFICATION_FAILED: 400, PAYMENT_REVIEW_REQUIRED: 409,
  FORBIDDEN: 403, REQUEST_FORBIDDEN: 403,
}
export const definiteAdmissionFailure = (cause: unknown) => cause instanceof CommerceError && admissionErrors[cause.code] === cause.status
export const missingRecovery = (cause: unknown, code: 'PURCHASE_NOT_FOUND' | 'PAYMENT_NOT_FOUND') => cause instanceof CommerceError && cause.status === 404 && cause.code === code
