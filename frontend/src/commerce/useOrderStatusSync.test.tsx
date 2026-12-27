import { act, renderHook } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import { useOrderStatusSync } from './useOrderStatusSync'

it('keeps refreshing after payment, pauses while hidden, and refreshes on return without overlap', async () => {
  vi.useFakeTimers()
  const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible')
  try {
    const read = vi.fn().mockResolvedValue(undefined)
    const view = renderHook(() => useOrderStatusSync(read, [{ id: 'owned-order' }], true))
    await act(async () => {})
    expect(read).toHaveBeenCalledTimes(1)
    await act(async () => { vi.advanceTimersByTime(5000) })
    expect(read).toHaveBeenCalledTimes(2)
    visibility.mockReturnValue('hidden')
    act(() => document.dispatchEvent(new Event('visibilitychange')))
    await act(async () => { vi.advanceTimersByTime(15000) })
    expect(read).toHaveBeenCalledTimes(2)
    visibility.mockReturnValue('visible')
    await act(async () => { document.dispatchEvent(new Event('visibilitychange')) })
    expect(read).toHaveBeenCalledTimes(3)
    view.unmount()
    await act(async () => { vi.advanceTimersByTime(15000) })
    expect(read).toHaveBeenCalledTimes(3)
  } finally { visibility.mockRestore(); vi.useRealTimers() }
})

it('aborts old conversation reads and stops entirely when customer access is unavailable', async () => {
  const read = vi.fn().mockImplementation(() => new Promise<void>(() => {}))
  const view = renderHook(({ id, enabled }) => useOrderStatusSync(read, [{ id }], enabled), { initialProps: { id: 'first', enabled: true } })
  const first = read.mock.calls[0][1] as AbortSignal
  act(() => window.dispatchEvent(new Event('focus')))
  expect(read).toHaveBeenCalledTimes(1)
  view.rerender({ id: 'second', enabled: true })
  expect(first.aborted).toBe(true)
  expect(read).toHaveBeenCalledTimes(2)
  const second = read.mock.calls[1][1] as AbortSignal
  view.rerender({ id: 'second', enabled: false })
  expect(second.aborted).toBe(true)
  act(() => window.dispatchEvent(new Event('focus')))
  expect(read).toHaveBeenCalledTimes(2)
})

it('preserves an unavailable indicator until a later read succeeds', async () => {
  vi.useFakeTimers()
  try {
    const read = vi.fn().mockRejectedValueOnce(new Error('unavailable')).mockResolvedValue(undefined)
    const view = renderHook(() => useOrderStatusSync(read, [{ orderNo: 'ORDER-1' }], true))
    await act(async () => {})
    expect(view.result.current).toBe(true)
    await act(async () => { vi.advanceTimersByTime(5000) })
    expect(view.result.current).toBe(false)
    view.unmount()
  } finally { vi.useRealTimers() }
})
