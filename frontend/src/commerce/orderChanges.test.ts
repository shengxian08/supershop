import { afterEach, expect, it, vi } from 'vitest'
import { notifyOrderChanged, ORDER_CHANGED_EVENT, watchOrderChanges } from './orderChanges'

const id = '10000000-0000-4000-8000-000000000001'
afterEach(() => vi.unstubAllGlobals())

it('sends only a valid order identity locally and through a same-origin channel, with clean subscriptions', () => {
  const instances: FakeChannel[] = []
  class FakeChannel {
    onmessage: ((event: MessageEvent) => void) | null = null
    closed = false
    constructor(readonly name: string) { instances.push(this) }
    postMessage(data: unknown) { for (const peer of instances) if (peer !== this && !peer.closed && peer.name === this.name) peer.onmessage?.({ data } as MessageEvent) }
    close() { this.closed = true }
  }
  vi.stubGlobal('BroadcastChannel', FakeChannel)
  const refresh = vi.fn(), stop = watchOrderChanges(refresh), local = vi.fn()
  window.addEventListener(ORDER_CHANGED_EVENT, local)
  try {
    notifyOrderChanged(id)
    expect(refresh).toHaveBeenCalledTimes(2) // local subscriber and other-tab channel delivery
    expect((local.mock.calls[0][0] as CustomEvent).detail).toEqual({ orderId: id })
    expect(instances[1].closed).toBe(true)
    window.dispatchEvent(new CustomEvent(ORDER_CHANGED_EVENT, { detail: { orderId: 'invalid', status: 'refunded' } }))
    instances[0].onmessage?.({ data: { orderId: null } } as MessageEvent)
    notifyOrderChanged('invalid')
    expect(refresh).toHaveBeenCalledTimes(2)
    stop(); expect(instances[0].closed).toBe(true)
    notifyOrderChanged(id); expect(refresh).toHaveBeenCalledTimes(2)
  } finally { stop(); window.removeEventListener(ORDER_CHANGED_EVENT, local) }
})

it('keeps local revalidation usable when the browser cannot open a broadcast channel', () => {
  vi.stubGlobal('BroadcastChannel', class { constructor() { throw new Error('unavailable') } })
  const refresh = vi.fn(), stop = watchOrderChanges(refresh)
  try { expect(() => notifyOrderChanged(id)).not.toThrow(); expect(refresh).toHaveBeenCalledOnce() }
  finally { stop() }
})
