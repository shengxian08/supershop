import { useState } from 'react'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import type { TaskMode } from '../api/taskOutcome'
import { TaskCompass } from './TaskCompass'

function Controlled({ merchant = false }: { merchant?: boolean }) {
  const [value, setValue] = useState<TaskMode | ''>('')
  return <TaskCompass value={value} onChange={setValue} merchant={merchant} />
}

it('opens on hover, selects a direction without submitting, and hides the options', async () => {
  const user = userEvent.setup(), change = vi.fn(), submit = vi.fn()
  render(<form onSubmit={submit}><TaskCompass value="" onChange={change} /></form>)
  expect(screen.queryByRole('menu')).not.toBeInTheDocument()
  await user.hover(screen.getByRole('button', { name: '任务方向：自动识别' }))
  expect(screen.getAllByRole('menuitemradio').map(item => item.textContent)).toEqual(['多条件选购', '自动识别', '售后助手'])
  await user.click(screen.getByRole('menuitemradio', { name: '多条件选购' }))
  expect(change).toHaveBeenCalledExactlyOnceWith('shopping')
  expect(submit).not.toHaveBeenCalled()
  expect(screen.queryByRole('menu')).not.toBeInTheDocument()
})

it('supports keyboard navigation, selection and Escape with focus restoration', async () => {
  const user = userEvent.setup()
  render(<Controlled />)
  await user.tab()
  await user.keyboard('{ArrowDown}')
  await waitFor(() => expect(screen.getByRole('menuitemradio', { name: '自动识别' })).toHaveFocus())
  await user.keyboard('{ArrowLeft}')
  await waitFor(() => expect(screen.getByRole('menuitemradio', { name: '多条件选购' })).toHaveFocus())
  await user.keyboard('{Enter}')
  const trigger = screen.getByRole('button', { name: '任务方向：多条件选购' })
  expect(trigger).toHaveFocus()
  expect(screen.queryByRole('menu')).not.toBeInTheDocument()
  await user.keyboard('{Enter}')
  await user.keyboard('{Escape}')
  expect(trigger).toHaveFocus()
  expect(screen.queryByRole('menu')).not.toBeInTheDocument()
})

it('supports touch-style clicks and closes when clicking outside', async () => {
  render(<><Controlled /><button>其他位置</button></>)
  fireEvent.click(screen.getByRole('button', { name: '任务方向：自动识别' }))
  fireEvent.click(screen.getByRole('menuitemradio', { name: '售后助手' }))
  expect(screen.getByRole('button', { name: '任务方向：售后助手' })).toHaveAttribute('aria-expanded', 'false')
  fireEvent.click(screen.getByRole('button', { name: '任务方向：售后助手' }))
  fireEvent.pointerDown(screen.getByRole('button', { name: '其他位置' }))
  expect(screen.queryByRole('menu')).not.toBeInTheDocument()
})

it('retains the merchant direction and blocks changes while disabled', async () => {
  const user = userEvent.setup(), change = vi.fn()
  const view = render(<TaskCompass value="" onChange={change} merchant />)
  await user.hover(screen.getByRole('button', { name: '任务方向：自动识别' }))
  await user.click(screen.getByRole('menuitemradio', { name: '商品内容与运营' }))
  expect(change).toHaveBeenCalledExactlyOnceWith('merchant_ops')
  view.rerender(<TaskCompass value="shopping" onChange={change} disabled />)
  const trigger = screen.getByRole('button', { name: '任务方向：多条件选购' })
  expect(trigger).toBeDisabled()
  await user.hover(trigger)
  expect(screen.queryByRole('menu')).not.toBeInTheDocument()
  expect(change).toHaveBeenCalledTimes(1)
})
