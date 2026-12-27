import { uuid } from '../api/contracts'
import { CommerceError } from './api'
import type { CommerceApi } from './api'
import { parseShipping } from './purchasingApi'
import type { ShippingAddress } from './purchasingApi'

export interface SavedAddress { address_id: string; label: string; shipping: ShippingAddress; updated_at: string }
export interface AddressBookView { version: number; items: SavedAddress[]; default_address_id: string | null }
export type AddressOperation = 'create' | 'update' | 'delete' | 'default'
export interface AddressCommand { client_request_id: string; expected_version: number; operation: AddressOperation; address_id?: string; label?: string; shipping?: ShippingAddress }
export interface AddressReceipt { client_request_id: string; version: number; operation: AddressOperation; address_id: string }
const invalid = (): never => { throw new CommerceError(0, 'invalid') }
const object = (value: unknown): Record<string, unknown> => value !== null && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : invalid()
const integer = (value: unknown, min = 0) => typeof value === 'number' && Number.isSafeInteger(value) && value >= min && value <= 9e12 ? value : invalid()
export function parseAddressBook(value: unknown): AddressBookView {
  const raw = object(value), version = integer(raw.version)
  if (!Array.isArray(raw.items) || raw.items.length > 20 || (version === 0 && raw.items.length)) return invalid()
  const items = raw.items.map(value => {
    const item = object(value)
    if (typeof item.label !== 'string' || [...item.label].length > 40 || /\p{C}/u.test(item.label)) return invalid()
    if (typeof item.updated_at !== 'string' || item.updated_at.length > 40 || !/^\d{4}-\d{2}-\d{2}T/.test(item.updated_at) || !Number.isFinite(Date.parse(item.updated_at))) return invalid()
    return { address_id: uuid(item.address_id), label: item.label, shipping: parseShipping(item.shipping), updated_at: item.updated_at }
  })
  const ids = new Set(items.map(item => item.address_id)), default_address_id = raw.default_address_id === null ? null : uuid(raw.default_address_id)
  if (ids.size !== items.length || default_address_id !== null && !ids.has(default_address_id)) return invalid()
  return { version, items, default_address_id }
}
function parseReceipt(value: unknown): AddressReceipt {
  const raw = object(value)
  if (!['create', 'update', 'delete', 'default'].includes(String(raw.operation))) return invalid()
  return { client_request_id: uuid(raw.client_request_id), address_id: uuid(raw.address_id), version: integer(raw.version, 1), operation: raw.operation as AddressOperation }
}
export function createAddressBookApi(api: Pick<CommerceApi, 'request'>) {
  return {
    read: (signal?: AbortSignal) => api.request('/commerce/addresses', parseAddressBook, signal),
    change: (command: AddressCommand) => api.request('/commerce/addresses/changes', value => {
      const receipt = parseReceipt(value)
      if (receipt.client_request_id !== command.client_request_id || receipt.operation !== command.operation || receipt.version !== command.expected_version + 1 || (command.address_id !== undefined && command.address_id !== receipt.address_id)) return invalid()
      return receipt
    }, undefined, 'POST', command),
    receipt: (requestId: string, signal?: AbortSignal) => api.request(`/commerce/addresses/receipts/${uuid(requestId)}`, value => {
      const receipt = parseReceipt(value)
      return receipt.client_request_id === requestId ? receipt : invalid()
    }, signal),
  }
}
export type AddressBookApi = ReturnType<typeof createAddressBookApi>
