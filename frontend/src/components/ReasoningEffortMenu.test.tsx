import { useState } from 'react'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import type { ReasoningEffort } from '../api/contracts'
import { ReasoningEffortMenu } from './ReasoningEffortMenu'

function Controlled() {
  const [value, setValue] = useState<ReasoningEffort>('high')
  return <ReasoningEffortMenu value={value} onChange={setValue} />
}

it('shows four descriptions and the selected check, then selects without submitting the form', async () => {
  const user = userEvent.setup(), submit = vi.fn(), change = vi.fn()
  render(<form onSubmit={submit}><ReasoningEffortMenu value="high" onChange={change} /></form>)
  await user.click(screen.getByRole('button', { name: '推理强度：高' }))
  expect(screen.getAllByRole('menuitemradio').map(row => row.getAttribute('aria-label'))).toEqual(['低', '中', '高', '超高'])
  expect(screen.getByRole('menuitemradio', { name: '高' })).toHaveAttribute('aria-checked', 'true')
  for (const description of ['快速响应', '轻量推理', '深入推理', '最大推理']) expect(screen.getByText(description)).toBeVisible()
  await user.click(screen.getByRole('menuitemradio', { name: '超高' }))
  expect(change).toHaveBeenCalledExactlyOnceWith('xhigh')
  expect(submit).not.toHaveBeenCalled()
  expect(screen.queryByRole('menu')).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: '推理强度：高' })).toHaveFocus()
})

it('supports arrow keys, Home, End, Enter and Escape with focus restoration', async () => {
  const user = userEvent.setup()
  render(<Controlled />)
  await user.tab()
  await user.keyboard('{ArrowDown}')
  await waitFor(() => expect(screen.getByRole('menuitemradio', { name: '高' })).toHaveFocus())
  await user.keyboard('{ArrowUp}')
  expect(screen.getByRole('menuitemradio', { name: '中' })).toHaveFocus()
  await user.keyboard('{Home}')
  expect(screen.getByRole('menuitemradio', { name: '低' })).toHaveFocus()
  await user.keyboard('{End}{Enter}')
  expect(screen.getByRole('button', { name: '推理强度：超高' })).toHaveFocus()
  await user.keyboard('{Enter}{Escape}')
  expect(screen.getByRole('button', { name: '推理强度：超高' })).toHaveFocus()
  expect(screen.queryByRole('menu')).not.toBeInTheDocument()
})

it('toggles on click and closes on outside pointer or when focus leaves', async () => {
  const user = userEvent.setup()
  render(<><Controlled /><button>其他位置</button></>)
  const trigger = screen.getByRole('button', { name: '推理强度：高' })
  fireEvent.click(trigger)
  expect(trigger).toHaveAttribute('aria-expanded', 'true')
  fireEvent.click(trigger)
  expect(screen.queryByRole('menu')).not.toBeInTheDocument()
  await user.click(trigger)
  fireEvent.pointerDown(screen.getByRole('button', { name: '其他位置' }))
  expect(screen.queryByRole('menu')).not.toBeInTheDocument()
  await user.click(trigger)
  await waitFor(() => expect(screen.getByRole('menuitemradio', { name: '高' })).toHaveFocus())
  await user.tab()
  expect(screen.getByRole('button', { name: '其他位置' })).toHaveFocus()
  expect(screen.queryByRole('menu')).not.toBeInTheDocument()
})

it('closes and blocks changes while disabled and stays closed after the request completes', async () => {
  const user = userEvent.setup(), change = vi.fn()
  const view = render(<ReasoningEffortMenu value="high" onChange={change} />)
  await user.click(screen.getByRole('button', { name: '推理强度：高' }))
  view.rerender(<ReasoningEffortMenu value="high" onChange={change} disabled />)
  expect(screen.getByRole('button', { name: '推理强度：高' })).toBeDisabled()
  expect(screen.queryByRole('menu')).not.toBeInTheDocument()
  view.rerender(<ReasoningEffortMenu value="high" onChange={change} />)
  expect(screen.queryByRole('menu')).not.toBeInTheDocument()
  expect(change).not.toHaveBeenCalled()
})
