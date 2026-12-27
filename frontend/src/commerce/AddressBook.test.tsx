import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import { AddressBook } from './AddressBook'
import { CommerceError } from './api'
import type { AddressBookApi, AddressBookView, AddressCommand, AddressReceipt } from './addressBookApi'
import { orderFixture } from './purchasingFixtures'

const id = 'a1000000-0000-4000-8000-000000000001'
const item = { address_id: id, label: '家', shipping: { ...orderFixture.shipping }, updated_at: orderFixture.created_at }
function fixture() {
  let book: AddressBookView = { version: 1, items: [item], default_address_id: null }
  const read = vi.fn<AddressBookApi['read']>(async () => structuredClone(book))
  const change = vi.fn(async (body: AddressCommand): Promise<AddressReceipt> => {
    book = { ...book, version: book.version + 1, default_address_id: body.operation === 'default' ? id : book.default_address_id }
    if (body.operation === 'delete') book = { ...book, items: [], default_address_id: null }
    return { client_request_id: body.client_request_id, version: body.expected_version + 1, operation: body.operation, address_id: id }
  })
  const api: AddressBookApi = { read, change, receipt: vi.fn() }
  return { api, read, change }
}
async function open() { fireEvent.click(screen.getByRole('button', { name: '常用收货地址' })); await screen.findByRole('button', { name: '使用此地址' }) }

it('loads only when opened, explicitly selects, sets default, and confirms deletion', async () => {
  const { api, read, change } = fixture(), selected = vi.fn()
  render(<AddressBook api={api} active blocked={false} onSelect={selected} />)
  expect(read).not.toHaveBeenCalled()
  await open()
  expect(selected).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: '使用此地址' }))
  expect(selected).toHaveBeenCalledWith(item.shipping)
  fireEvent.click(screen.getByRole('button', { name: '设为默认' }))
  await screen.findByText('默认地址')
  fireEvent.click(screen.getByRole('button', { name: '删除地址' }))
  expect(change).toHaveBeenCalledTimes(1)
  fireEvent.click(screen.getByRole('button', { name: '确认删除地址' }))
  await screen.findByText('尚未保存常用地址。')
  expect(change).toHaveBeenCalledTimes(2)
})

it('retains a private draft across refresh and a failed mutation retries the identical body', async () => {
  const { api, change } = fixture()
  change.mockRejectedValueOnce(new Error('PRIVATE_SERVER_ERROR'))
  render(<AddressBook api={api} active blocked={false} onSelect={vi.fn()} />)
  await open()
  fireEvent.click(screen.getByRole('button', { name: '编辑地址' }))
  const form = screen.getByRole('form', { name: '编辑收货地址' })
  fireEvent.change(within(form).getByLabelText('详细地址'), { target: { value: 'PRIVATE_EDITED_STREET' } })
  fireEvent.click(screen.getByRole('button', { name: '刷新地址簿' }))
  await waitFor(() => expect(screen.getByRole('button', { name: '保存地址' })).toBeEnabled())
  expect(within(form).getByLabelText('详细地址')).toHaveValue('PRIVATE_EDITED_STREET')
  fireEvent.submit(form)
  const retry = await screen.findByRole('button', { name: '重试原地址请求' })
  expect(screen.queryByText('PRIVATE_SERVER_ERROR')).not.toBeInTheDocument()
  expect(within(form).getByLabelText('详细地址')).toBeDisabled()
  fireEvent.click(retry)
  await waitFor(() => expect(change).toHaveBeenCalledTimes(2))
  expect(change.mock.calls[1][0]).toEqual(change.mock.calls[0][0])
  expect(change.mock.calls[0][0].shipping?.address_line).toBe('PRIVATE_EDITED_STREET')
  expect(JSON.stringify(sessionStorage)).not.toContain('PRIVATE_EDITED_STREET')
  expect(JSON.stringify(localStorage)).not.toContain('PRIVATE_EDITED_STREET')
})

it('does not resend a successful command when the following read fails', async () => {
  const { api, read, change } = fixture()
  read.mockResolvedValueOnce({ version: 1, items: [item], default_address_id: null }).mockRejectedValue(new Error('read failed'))
  render(<AddressBook api={api} active blocked={false} onSelect={vi.fn()} />)
  await open()
  fireEvent.click(screen.getByRole('button', { name: '设为默认' }))
  await screen.findByText('默认地址已更新。')
  expect(screen.queryByRole('button', { name: '重试原地址请求' })).not.toBeInTheDocument()
  expect(change).toHaveBeenCalledTimes(1)
})

it('keeps the edit base version across a newer read and requires reopening the changed address', async () => {
  const { api, read, change } = fixture()
  const latest = { ...item, shipping: { ...item.shipping, phone: '13900000000' } }
  read.mockResolvedValueOnce({ version: 1, items: [item], default_address_id: null })
    .mockResolvedValue({ version: 2, items: [latest], default_address_id: null })
  render(<AddressBook api={api} active blocked={false} onSelect={vi.fn()} />)
  await open()
  fireEvent.click(screen.getByRole('button', { name: '编辑地址' }))
  const form = screen.getByRole('form', { name: '编辑收货地址' })
  fireEvent.change(within(form).getByLabelText('详细地址'), { target: { value: 'PRIVATE_UNSAVED_EDIT' } })
  fireEvent.click(screen.getByRole('button', { name: '刷新地址簿' }))
  await screen.findByText(/13900000000/)
  expect(within(form).getByLabelText('详细地址')).toHaveValue('PRIVATE_UNSAVED_EDIT')
  expect(screen.getByRole('button', { name: '保存地址' })).toBeDisabled()
  fireEvent.submit(form)
  expect(change).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: '取消编辑' }))
  fireEvent.click(screen.getByRole('button', { name: '编辑地址' }))
  expect(screen.getByLabelText('联系电话')).toHaveValue('13900000000')
  fireEvent.submit(screen.getByRole('form', { name: '编辑收货地址' }))
  await waitFor(() => expect(change).toHaveBeenCalledTimes(1))
  expect(change.mock.calls[0][0].expected_version).toBe(2)
  expect(change.mock.calls[0][0].shipping?.phone).toBe('13900000000')
})

it('blocks selection during checkout and ignores an aborted inactive read', async () => {
  const { api, read } = fixture(), select = vi.fn()
  let finish: ((value: AddressBookView) => void) | undefined
  read.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  const view = render(<AddressBook api={api} active blocked onSelect={select} />)
  fireEvent.click(screen.getByRole('button', { name: '常用收货地址' }))
  await waitFor(() => expect(read).toHaveBeenCalledTimes(1))
  const signal = read.mock.calls[0][0]
  view.rerender(<AddressBook api={api} active={false} blocked onSelect={select} />)
  expect(signal?.aborted).toBe(true)
  await act(async () => finish?.({ version: 1, items: [item], default_address_id: null }))
  view.rerender(<AddressBook api={api} active blocked onSelect={select} />)
  await screen.findByRole('button', { name: '使用此地址' })
  expect(screen.getByRole('button', { name: '使用此地址' })).toBeDisabled()
  expect(select).not.toHaveBeenCalled()
})

it('treats version conflict as definitive and requires a fresh book before saving again', async () => {
  const { api, change } = fixture()
  change.mockRejectedValue(new CommerceError(409, 'ADDRESS_BOOK_CHANGED'))
  render(<AddressBook api={api} active blocked={false} onSelect={vi.fn()} />)
  await open()
  fireEvent.click(screen.getByRole('button', { name: '设为默认' }))
  await screen.findByRole('alert')
  expect(screen.queryByRole('button', { name: '重试原地址请求' })).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: '新增地址' })).toBeDisabled()
})
