import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import { useState } from 'react'
import { ProductImages } from './ProductImages'
import { CommerceError, createCommerceApi, parseImages } from './api'
import type { CommerceApi, ProductImage } from './api'

const id = '10000000-0000-4000-8000-000000000001'
function Form({ api, activity }: { api: CommerceApi; activity: (busy: boolean) => void }) {
  const [images, setImages] = useState<ProductImage[]>([])
  return <ProductImages api={api} images={images} disabled={false} onChange={setImages} onActivity={activity} />
}
it('retains the exact image and request ID on uncertain upload and adds it once', async () => {
  const user = userEvent.setup(), activity = vi.fn()
  const api = { ...createCommerceApi(), uploadImage: vi.fn().mockRejectedValueOnce(new CommerceError())
    .mockResolvedValueOnce({ asset_id: id }) }
  render(<Form api={api} activity={activity} />)
  const file = new File(['image test'], 'private-name.png', { type: 'image/png' })
  await user.upload(screen.getByLabelText('选择商品图片'), file)
  await screen.findByRole('button', { name: '重试原图片' })
  expect(screen.queryByText('图片上传成功')).not.toBeInTheDocument()
  await user.click(await screen.findByRole('button', { name: '重试原图片' }))
  await screen.findByLabelText('图片说明 1')
  expect(screen.getByText('图片上传成功')).toBeVisible()
  expect(screen.getByText('已加入当前编辑内容，请保存草稿后发布给顾客。')).toBeVisible()
  expect(api.uploadImage.mock.calls[0].slice(0, 2)).toEqual(api.uploadImage.mock.calls[1].slice(0, 2))
  expect(screen.getAllByRole('img')).toHaveLength(1)
  expect(screen.queryByText('private-name.png')).not.toBeInTheDocument()
  await waitFor(() => expect(activity).toHaveBeenLastCalledWith(false))
  await user.click(screen.getByRole('button', { name: '移除图片 1' }))
  expect(screen.queryByRole('img')).not.toBeInTheDocument()
  expect(screen.queryByText('图片上传成功')).not.toBeInTheDocument()
})
it('validates image references and accepts old text-only responses', () => {
  expect(parseImages(undefined)).toEqual([])
  for (const value of [null, [{ asset_id: '../../private', alt: 'x' }],
    Array(9).fill({ asset_id: id, alt: 'x' }), Array(2).fill({ asset_id: id, alt: 'x' })]) {
    expect(() => parseImages(value)).toThrow()
  }
})
it('releases the editor after a definite capacity rejection', async () => {
  const user = userEvent.setup(), activity = vi.fn()
  const api = { ...createCommerceApi(), uploadImage: vi.fn().mockRejectedValue(new CommerceError(429, 'ASSET_CAPACITY_EXCEEDED')) }
  render(<Form api={api} activity={activity} />)
  await user.upload(screen.getByLabelText('选择商品图片'), new File(['png'], 'file.png', { type: 'image/png' }))
  await screen.findByRole('alert')
  expect(screen.queryByText('图片上传成功')).not.toBeInTheDocument()
  expect(activity).toHaveBeenLastCalledWith(false)
  expect(screen.getByLabelText('选择商品图片')).toBeEnabled()
  expect(screen.queryByRole('button', { name: '重试原图片' })).not.toBeInTheDocument()
})
it('does not lose an unknown upload when its retry is temporarily rejected', async () => {
  const user = userEvent.setup(), activity = vi.fn()
  const api = { ...createCommerceApi(), uploadImage: vi.fn().mockRejectedValueOnce(new CommerceError())
    .mockRejectedValueOnce(new CommerceError(429, 'ASSET_CAPACITY_EXCEEDED')).mockResolvedValueOnce({ asset_id: id }) }
  render(<Form api={api} activity={activity} />)
  await user.upload(screen.getByLabelText('选择商品图片'), new File(['png'], 'file.png', { type: 'image/png' }))
  await user.click(await screen.findByRole('button', { name: '重试原图片' }))
  await screen.findByText(/已达到限额/)
  expect(activity).toHaveBeenLastCalledWith(true)
  await user.click(screen.getByRole('button', { name: '重试原图片' }))
  await screen.findByLabelText('图片说明 1')
  expect(api.uploadImage.mock.calls[0].slice(0, 2)).toEqual(api.uploadImage.mock.calls[2].slice(0, 2))
  expect(screen.getAllByRole('img')).toHaveLength(1)
})
it('uploads raw bytes with CSRF and validates the returned request identity', async () => {
  const file = new File(['png'], 'local.png', { type: 'image/png' })
  const fetcher = vi.fn<typeof fetch>().mockResolvedValue(new Response(JSON.stringify({
    asset: { asset_id: id, media_type: 'image/png', width: 30, height: 20, byte_size: 100,
      sha256: 'a'.repeat(64), source: 'upload', created_at: '2026-09-12T00:00:00Z' }, client_request_id: id, replayed: false,
  }), { headers: { 'Content-Type': 'application/json' } }))
  await createCommerceApi({ fetcher, csrf: 'secret-test-token' }).uploadImage(file, id)
  const options = fetcher.mock.calls[0][1]!
  expect(options.body).toBe(file)
  expect(new Headers(options.headers).get('X-CSRF-Token')).toBe('secret-test-token')
  expect(new Headers(options.headers).get('X-Client-Request-Id')).toBe(id)
})
