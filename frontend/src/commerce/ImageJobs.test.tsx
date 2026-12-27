import { act, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState } from 'react'
import { expect, it, vi } from 'vitest'
import { ImageJobs, imageJobAlt } from './ImageJobs'
import { CommerceError, createCommerceApi, parseImageJob, type CommerceApi, type ImageJob, type ProductImage } from './api'

const id = '10000000-0000-4000-8000-000000000001'
export const jobFixture = {
  job_id: id, client_request_id: id, model: 'image-test', status: 'succeeded',
  input: { prompt: '白色背景商品图', operation: 'generate', input_asset_ids: [], size: '1024x1024', quality: 'medium', output_format: 'png', background: 'opaque' },
  created_at: '2026-09-12T00:00:00Z', started_at: '2026-09-12T00:00:01Z', finished_at: '2026-09-12T00:00:02Z',
  output_asset_id: id, error_code: null, usage: null, provider_request_id: 'request-test', replayed: false,
}
function Editor({ api, activity }: { api: CommerceApi; activity: (busy: boolean) => void }) {
  const [images, setImages] = useState<ProductImage[]>([])
  return <form><ImageJobs api={api} images={images} disabled={false} onChange={setImages} onActivity={activity} /></form>
}
it('restores successful tasks and adds output to the draft only on explicit adoption', async () => {
  const onChange = vi.fn(), user = userEvent.setup()
  const api = { ...createCommerceApi(), imageJobs: vi.fn().mockResolvedValue([parseImageJob(jobFixture)]) }
  render(<ImageJobs api={api} images={[]} disabled={false} onChange={onChange} onActivity={vi.fn()} />)
  await screen.findByText('用量：暂无记录')
  expect(onChange).not.toHaveBeenCalled()
  await user.click(screen.getByRole('button', { name: '加入商品草稿' }))
  expect(onChange).toHaveBeenCalledWith([{ asset_id: id, alt: '白色背景商品图' }])
})
it('retains an unknown submission and retries the same request before unlocking the editor', async () => {
  const activity = vi.fn(), user = userEvent.setup()
  const api = { ...createCommerceApi(), imageJobs: vi.fn().mockResolvedValue([]),
    submitImageJob: vi.fn().mockRejectedValueOnce(new CommerceError()).mockResolvedValueOnce(parseImageJob(jobFixture)) }
  render(<Editor api={api} activity={activity} />)
  await user.type(screen.getByLabelText('图片要求'), '白色背景商品图')
  await user.click(screen.getByRole('button', { name: '提交图片任务' }))
  await user.click(await screen.findByRole('button', { name: '重试原任务请求' }))
  await waitFor(() => expect(activity).toHaveBeenLastCalledWith(false))
  expect(api.submitImageJob.mock.calls[0][0]).toEqual(api.submitImageJob.mock.calls[1][0])
  expect(document.querySelectorAll('form')).toHaveLength(1)
})
it('rejects inconsistent, unsafe, and unknown image job responses', () => {
  expect(parseImageJob(jobFixture).usage).toBeNull()
  for (const change of [{ status: 'mystery' }, { output_asset_id: '../../file' }, { status: 'running' },
    { usage: { input_tokens: 1, output_tokens: 2, total_tokens: 9 } },
    { input: { ...jobFixture.input, operation: 'edit', input_asset_ids: [] } }]) {
    expect(() => parseImageJob({ ...jobFixture, ...change })).toThrow()
  }
})
it('creates valid catalog descriptions from multiline prompts without cutting Unicode characters', () => {
  expect(imageJobAlt('白色\n背景\u200b商品图')).toBe('白色 背景商品图')
  expect([...imageJobAlt('😀'.repeat(201))]).toHaveLength(200)
  expect(imageJobAlt('\u200b')).toBe('商品生成图片')
})
it('waits for a slow list response and never aborts it just to start another poll', async () => {
  vi.useFakeTimers()
  let complete!: (jobs: ImageJob[]) => void
  const slow = new Promise<ImageJob[]>(resolve => { complete = resolve })
  const api = { ...createCommerceApi(), imageJobs: vi.fn<CommerceApi['imageJobs']>()
    .mockResolvedValueOnce([parseImageJob({ ...jobFixture, status: 'running', finished_at: null, output_asset_id: null })])
    .mockReturnValueOnce(slow) }
  const view = render(<ImageJobs api={api} images={[]} disabled={false} onChange={vi.fn()} onActivity={vi.fn()} />)
  try {
    await act(async () => { await vi.advanceTimersByTimeAsync(2000) })
    expect(api.imageJobs).toHaveBeenCalledTimes(2)
    await act(async () => { await vi.advanceTimersByTimeAsync(6000) })
    expect(api.imageJobs).toHaveBeenCalledTimes(2)
    expect(api.imageJobs.mock.calls[1][0]?.aborted).toBe(false)
    await act(async () => { complete([parseImageJob(jobFixture)]) })
    expect(screen.getByText('已完成')).toBeInTheDocument()
    await act(async () => { await vi.advanceTimersByTimeAsync(2000) })
    expect(api.imageJobs).toHaveBeenCalledTimes(2)
  } finally { view.unmount(); vi.useRealTimers() }
})
