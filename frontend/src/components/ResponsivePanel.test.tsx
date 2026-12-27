import { fireEvent, render, screen } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import { ResponsivePanel } from './ResponsivePanel'

it('leaves Escape and focus to a native detail dialog above the task panel', () => {
  const close = vi.fn()
  render(<ResponsivePanel label="我的任务" modal close={close} side="right"><button>查看售后详情</button></ResponsivePanel>)
  const child = document.createElement('dialog'), control = document.createElement('button')
  child.setAttribute('open', ''); child.append(control); document.body.append(child)
  control.focus()
  fireEvent.keyDown(control, { key: 'Escape' })
  fireEvent.keyDown(control, { key: 'Tab' })
  expect(close).not.toHaveBeenCalled()
  expect(control).toHaveFocus()
  child.remove()
  fireEvent.keyDown(document, { key: 'Escape' })
  expect(close).toHaveBeenCalledOnce()
})

it('includes native step summaries in the modal focus boundary', () => {
  render(<ResponsivePanel label="运行详情" modal close={vi.fn()} side="right"><button>刷新步骤</button><details><summary>最后一个步骤</summary><p>业务结果</p></details></ResponsivePanel>)
  const summary = screen.getByText('最后一个步骤')
  summary.focus()
  fireEvent.keyDown(summary, { key: 'Tab' })
  expect(screen.getByRole('button', { name: '关闭运行详情' })).toHaveFocus()
  fireEvent.keyDown(document.activeElement!, { key: 'Tab', shiftKey: true })
  expect(summary).toHaveFocus()
})

it('blocks the business pane and shared composer while keeping a nested dialog interactive', () => {
  const view = render(<div className="workspace"><div className="workbench-center"><section className="workbench-business-pane"><button>商品详情</button></section><form className="composer"><textarea aria-label="消息" /></form>
    <ResponsivePanel label="业务设置" modal close={vi.fn()} side="right"><button>设置操作</button></ResponsivePanel></div><aside className="workbench-aside">账户</aside></div>)
  expect(view.container.querySelector<HTMLElement>('.workbench-business-pane')?.inert).toBe(true)
  expect(view.container.querySelector<HTMLElement>('.composer')?.inert).toBe(true)
  expect(view.container.querySelector<HTMLElement>('.workbench-aside')?.inert).toBe(true)
  expect(view.container.querySelector<HTMLElement>('.workbench-center')?.inert).not.toBe(true)
  expect(screen.getByRole('button', { name: '关闭业务设置' })).toHaveFocus()
})
