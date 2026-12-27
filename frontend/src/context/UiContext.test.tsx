import { act, renderHook } from '@testing-library/react'
import { expect, it } from 'vitest'
import { UiContextProvider, usePageContext, useUiContext } from './UiContext'
import type { UiEntity } from '../api/interaction'

const product: UiEntity = { kind: 'product', id: '10000000-0000-4000-8000-000000000001', label: '耳机' }
const order: UiEntity = { kind: 'order', id: '10000000-0000-4000-8000-000000000002', label: '我的订单' }

it('retains a business selection after opening Agent and ignores hidden page updates', () => {
  const { result, rerender } = renderHook(({ hiddenOrder }: { hiddenOrder: UiEntity[] }) => {
    usePageContext('shop', { selection: [product], candidates: [product], filters: { query: '耳机' } })
    usePageContext('purchases', { selection: hiddenOrder, candidates: hiddenOrder })
    return useUiContext()
  }, { wrapper: ({ children }) => <UiContextProvider initialPage="shop">{children}</UiContextProvider>, initialProps: { hiddenOrder: [] as UiEntity[] } })
  expect(result.current.context?.selection).toEqual([product])
  act(() => result.current.activate('agent'))
  rerender({ hiddenOrder: [order] })
  expect(result.current.context?.selection).toEqual([product])
  expect(result.current.snapshot()?.page).toBe('shop')
  act(() => result.current.clear())
  expect(result.current.context).toBeNull()
})

it('bounds, copies and freezes the original request snapshot independently of later selections', () => {
  const { result } = renderHook(() => useUiContext(), { wrapper: ({ children }) => <UiContextProvider initialPage="shop">{children}</UiContextProvider> })
  const candidates = Array.from({ length: 25 }, (_, index) => ({ ...product, id: `10000000-0000-4000-8000-${String(index).padStart(12, '0')}` }))
  act(() => result.current.publish('shop', { selection: candidates.slice(0, 9), candidates }))
  const original = result.current.snapshot()!
  expect(original.selection).toHaveLength(8)
  expect(original.candidates).toEqual([])
  expect(original.truncated).toBe(true)
  expect(original.candidates_prefix).toBe(true)
  act(() => result.current.publish('shop', { selection: [order] }))
  expect(original.selection[0].id).toBe(candidates[0].id)
  expect(result.current.context?.selection).toEqual([order])
  expect(Object.isFrozen(original.selection[0])).toBe(true)
})

it('keeps the last meaningful selection while another business page is still empty', () => {
  const { result } = renderHook(() => useUiContext(), { wrapper: ({ children }) => <UiContextProvider initialPage="shop">{children}</UiContextProvider> })
  act(() => result.current.publish('shop', { selection: [product] }))
  act(() => { result.current.activate('aftersales'); result.current.publish('aftersales', {}) })
  expect(result.current.snapshot()?.selection).toEqual([product])
  act(() => result.current.publish('aftersales', { candidates: [order] }))
  expect(result.current.snapshot()?.page).toBe('shop')
})

it('clears selections from all previously visited pages without blocking a new explicit choice', () => {
  const { result } = renderHook(() => useUiContext(), { wrapper: ({ children }) => <UiContextProvider initialPage="shop">{children}</UiContextProvider> })
  act(() => result.current.publish('shop', { selection: [product] }))
  act(() => { result.current.activate('purchases'); result.current.publish('purchases', { selection: [order] }) })
  act(() => { result.current.activate('agent'); result.current.clear() })
  expect(result.current.snapshot()).toBeUndefined()
  for (const [page, entity] of [['shop', product], ['purchases', order]] as const) {
    act(() => { result.current.activate(page); result.current.publish(page, { selection: [entity] }) })
    expect(result.current.snapshot()).toBeUndefined()
  }
  act(() => result.current.replaceSelection('shop', [product]))
  expect(result.current.snapshot()?.selection).toEqual([product])
})
