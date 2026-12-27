import { act, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { useLayoutEffect, useRef, useState } from 'react'
import { SuccessFeedbackProvider, SuccessNotice, useSuccessFeedback } from './SuccessNotice'

const showPopover = vi.fn(function (this: HTMLElement) { this.dataset.shown = 'true'; this.style.display = 'grid' })
const hidePopover = vi.fn(function (this: HTMLElement) { delete this.dataset.shown; this.style.display = 'none' })
beforeEach(() => {
  vi.useFakeTimers()
  HTMLElement.prototype.showPopover = showPopover
  HTMLElement.prototype.hidePopover = hidePopover
  showPopover.mockClear(); hidePopover.mockClear()
})
afterEach(() => { vi.useRealTimers() })

it('shows passive success outside the scrolling content in the native top layer, without stealing focus', () => {
  const trigger = document.createElement('button'); document.body.append(trigger); trigger.focus()
  const view = render(<section aria-label="长表单"><SuccessNotice title="草稿保存成功" detail="请发布后再向顾客展示。" /></section>)
  const notice = screen.getByRole('status')
  expect(notice).toHaveTextContent('草稿保存成功')
  expect(notice).toHaveTextContent('请发布后再向顾客展示。')
  expect(view.container).not.toContainElement(notice)
  expect(notice).toHaveAttribute('popover', 'manual')
  expect(showPopover).toHaveBeenCalled()
  expect(trigger).toHaveFocus()
  trigger.remove()
})

it('keeps the acknowledgement visible after its source dialog closes, then expires once', () => {
  const view = render(<SuccessFeedbackProvider><SuccessNotice eventKey="cancel-1" title="取消订单成功" /></SuccessFeedbackProvider>)
  expect(screen.getByRole('status')).toHaveTextContent('取消订单成功')
  view.rerender(<SuccessFeedbackProvider>{null}</SuccessFeedbackProvider>)
  act(() => { vi.advanceTimersByTime(1500) })
  expect(screen.getByRole('status')).toBeInTheDocument()
  act(() => { vi.advanceTimersByTime(1100) })
  expect(screen.queryByRole('status')).not.toBeInTheDocument()
})

it('replaces old feedback and gives the new acknowledgement its full lifetime', () => {
  const view = render(<SuccessFeedbackProvider><SuccessNotice eventKey="save-1" title="草稿保存成功" /></SuccessFeedbackProvider>)
  act(() => { vi.advanceTimersByTime(1800) })
  view.rerender(<SuccessFeedbackProvider><SuccessNotice eventKey="publish-1" title="发布成功" /></SuccessFeedbackProvider>)
  expect(screen.getAllByRole('status')).toHaveLength(1)
  expect(screen.getByRole('status')).toHaveTextContent('发布成功')
  act(() => { vi.advanceTimersByTime(800) })
  expect(screen.getByRole('status')).toHaveTextContent('发布成功')
  act(() => { vi.advanceTimersByTime(1800) })
  expect(screen.queryByRole('status')).not.toBeInTheDocument()
})

it('does not replay the same receipt on rerender, refresh or remount, but permits an authoritative result upgrade', () => {
  const view = render(<SuccessFeedbackProvider><SuccessNotice eventKey="cancel-1" title="取消申请提交成功" /></SuccessFeedbackProvider>)
  fireEvent.click(screen.getByRole('button', { name: '关闭成功提示' }))
  view.rerender(<SuccessFeedbackProvider>{null}</SuccessFeedbackProvider>)
  view.rerender(<SuccessFeedbackProvider><SuccessNotice eventKey="cancel-1" title="取消申请提交成功" detail="正在读取最新状态。" /></SuccessFeedbackProvider>)
  expect(screen.queryByRole('status')).not.toBeInTheDocument()
  view.rerender(<SuccessFeedbackProvider><SuccessNotice eventKey="cancel-1" title="取消订单成功" /></SuccessFeedbackProvider>)
  expect(screen.getByRole('status')).toHaveTextContent('取消订单成功')
})

it('cleans up on session replacement and can show a later independent operation with the same title', () => {
  const view = render(<SuccessFeedbackProvider key="customer"><SuccessNotice eventKey="add-1" title="加入购物车成功" /></SuccessFeedbackProvider>)
  act(() => { vi.advanceTimersByTime(1000) })
  view.rerender(<SuccessFeedbackProvider key="merchant">{null}</SuccessFeedbackProvider>)
  expect(screen.queryByRole('status')).not.toBeInTheDocument()
  view.rerender(<SuccessFeedbackProvider key="merchant"><SuccessNotice eventKey="add-2" title="加入购物车成功" /></SuccessFeedbackProvider>)
  act(() => { vi.advanceTimersByTime(1600) })
  expect(screen.getByRole('status')).toHaveTextContent('加入购物车成功')
  view.unmount()
  expect(document.querySelector('.commerce-success-layer')).toBeNull()
})

it('falls back to a viewport portal when the browser has no popover support', () => {
  Object.defineProperty(HTMLElement.prototype, 'showPopover', { configurable: true, writable: true, value: undefined })
  render(<SuccessNotice title="图片上传成功" />)
  expect(screen.getByRole('status')).toHaveAttribute('data-fallback', 'true')
  fireEvent.click(screen.getByRole('button', { name: '关闭成功提示' }))
  expect(screen.queryByRole('status')).not.toBeInTheDocument()
})

it.each(['new', 'reopened'] as const)('keeps feedback over a pre-existing parent, but dismisses for a %s dialog lifetime', async mode => {
  const parent = document.createElement('dialog'), source = document.createElement('dialog'), next = document.createElement('dialog')
  document.body.append(parent, source, next); parent.showModal(); source.showModal()
  const view = render(<SuccessFeedbackProvider><SuccessNotice eventKey="child-action" title="售后申请提交成功" /></SuccessFeedbackProvider>)
  expect(source).toContainElement(screen.getByRole('status'))
  await act(async () => { source.close() })
  expect(parent).toContainElement(screen.getByRole('status'))
  act(() => { vi.advanceTimersByTime(1500) })
  expect(parent).toContainElement(screen.getByRole('status'))
  if (mode === 'reopened') {
    await act(async () => { parent.close() })
    expect(document.body).toContainElement(screen.getByRole('status'))
    await act(async () => { parent.showModal() })
  } else await act(async () => { next.showModal() })
  expect(screen.queryByRole('status')).not.toBeInTheDocument()
  view.unmount(); parent.close(); next.close(); parent.remove(); source.remove(); next.remove()
})

it('clears an old acknowledgement when the user starts interacting with another action', () => {
  render(<SuccessFeedbackProvider><button>下一项操作</button><SuccessNotice eventKey="old-action" title="草稿保存成功" /></SuccessFeedbackProvider>)
  fireEvent.pointerDown(screen.getByRole('button', { name: '下一项操作' }))
  expect(screen.queryByRole('status')).not.toBeInTheDocument()
})

it('shows success on the page when the source native dialog unmounts in the same commit', () => {
  HTMLElement.prototype.showPopover = function () {
    if (!this.isConnected) throw new DOMException('Invalid on disconnected popover elements.', 'InvalidStateError')
    this.style.display = 'grid'
  }
  function Form() {
    const success = useSuccessFeedback(), dialog = useRef<HTMLDialogElement>(null)
    const [open, setOpen] = useState(true)
    useLayoutEffect(() => { dialog.current?.showModal() }, [])
    return open ? <dialog ref={dialog}><button onClick={() => {
      success({ eventKey: 'same-commit', title: '加入购物车成功' }); setOpen(false)
    }}>确认加入</button></dialog> : null
  }
  render(<SuccessFeedbackProvider><Form /></SuccessFeedbackProvider>)
  fireEvent.click(screen.getByRole('button', { name: '确认加入' }))
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  expect(screen.getByRole('status')).toHaveTextContent('加入购物车成功')
  expect(screen.getByRole('status').parentElement).toBe(document.body)
})
