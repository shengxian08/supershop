import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import { ReasoningEffortMenu } from './ReasoningEffortMenu'
import { TaskCompass } from './TaskCompass'

it('closes the reasoning popup when the compass opens on hover without focusing the compass', async () => {
  const user = userEvent.setup(), effort = vi.fn(), direction = vi.fn()
  render(<><TaskCompass value="" onChange={direction} /><ReasoningEffortMenu value="high" onChange={effort} /></>)
  await user.click(screen.getByRole('button', { name: '推理强度：高' }))
  await waitFor(() => expect(screen.getByRole('menuitemradio', { name: '高' })).toHaveFocus())
  const compass = screen.getByRole('button', { name: '任务方向：自动识别' })
  await user.hover(compass)
  expect(screen.getByRole('menu', { name: '任务方向' })).toBeVisible()
  expect(screen.queryByRole('menu', { name: '推理强度' })).not.toBeInTheDocument()
  expect(compass).not.toHaveFocus()
  expect(effort).not.toHaveBeenCalled()
  expect(direction).not.toHaveBeenCalled()
})

it('keeps input focus on compass hover and closes the compass on a touch-style reasoning click', async () => {
  const user = userEvent.setup()
  render(<><input aria-label="消息" /><TaskCompass value="" onChange={vi.fn()} /><ReasoningEffortMenu value="high" onChange={vi.fn()} /></>)
  const input = screen.getByRole('textbox', { name: '消息' })
  await user.click(input)
  await user.hover(screen.getByRole('button', { name: '任务方向：自动识别' }))
  expect(input).toHaveFocus()
  expect(screen.getByRole('menu', { name: '任务方向' })).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: '推理强度：高' }))
  expect(screen.getByRole('menu', { name: '推理强度' })).toBeVisible()
  expect(screen.queryByRole('menu', { name: '任务方向' })).not.toBeInTheDocument()
  expect(screen.getAllByRole('menu')).toHaveLength(1)
})

it('keeps the reasoning menu click-only while preserving keyboard control between menus', async () => {
  const user = userEvent.setup(), effort = vi.fn()
  render(<><TaskCompass value="" onChange={vi.fn()} /><ReasoningEffortMenu value="high" onChange={effort} /></>)
  const gear = screen.getByRole('button', { name: '推理强度：高' })
  await user.hover(gear)
  expect(screen.queryByRole('menu')).not.toBeInTheDocument()
  await user.tab()
  expect(screen.getByRole('menu', { name: '任务方向' })).toBeVisible()
  await user.keyboard('{Escape}')
  await user.tab()
  expect(gear).toHaveFocus()
  expect(screen.queryByRole('menu')).not.toBeInTheDocument()
  await user.keyboard('{Enter}')
  await waitFor(() => expect(screen.getByRole('menuitemradio', { name: '高' })).toHaveFocus())
  await user.keyboard('{ArrowUp}{Enter}')
  expect(effort).toHaveBeenCalledExactlyOnceWith('medium')
  expect(gear).toHaveFocus()
  expect(screen.queryByRole('menu')).not.toBeInTheDocument()
})
