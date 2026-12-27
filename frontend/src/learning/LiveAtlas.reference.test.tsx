import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import LiveAtlas from './LiveAtlas'

const fixture = vi.hoisted(() => ({ value: {} as Record<string, unknown> }))
vi.mock('./useLiveRun', () => ({ useLiveRun: () => fixture.value }))
const id = '10000000-0000-4000-8000-000000000001', model = '10000000-0000-4000-8000-000000000002'
const source = { path: 'src/ecommerce_agent/agent/runtime/runtime.py', line: 2, function: 'AgentRuntime._invoke_model', sha256: 'a'.repeat(64), position_kind: 'function' }
const events = [
  { sequence: 1, span_id: id, parent_id: null, node: 'worker', title: 'Worker', phase: 'enter', duration_ms: null, source, data: {} },
  { sequence: 2, span_id: model, parent_id: id, node: 'model', title: '模型调用', phase: 'enter', duration_ms: null, source, data: { available_tools: 3 } },
  { sequence: 3, span_id: model, parent_id: id, node: 'model', title: '模型调用', phase: 'exit', duration_ms: 30, source, data: { result_type: 'ModelAnswer' } },
  { sequence: 4, span_id: id, parent_id: null, node: 'worker', title: 'Worker', phase: 'exit', duration_ms: 35, source, data: {} },
]
beforeEach(() => {
  fixture.value = { requestId: id, events, session: null, authLoading: false, provider: 'test', state: { status: 'succeeded', truncated: false, recording_error: false },
    result: null, message: '', connection: '本次观察完成', observing: true, running: false, uncertain: false,
    login: vi.fn(), send: vi.fn(), setMessage: vi.fn(), stop: vi.fn(), resume: vi.fn(), cancel: vi.fn(), clear: vi.fn(), retryOriginal: vi.fn(),
    commerce: { request: vi.fn(async (_path: string, parse: (value: unknown) => unknown) => parse({ reference: { id: 'live', path: source.path, start: 1, end: 4, focusStart: 2, focusEnd: 4 }, file: { content: 'class Demo:\n    async def model(self):\n        return None\n', language: 'python', lines: 4, hash: source.sha256 } })) } }
})
it('replaying a completed entry describes its actual return rather than waiting', async () => {
  render(<LiveAtlas />)
  fireEvent.click(screen.getByRole('button', { name: '跳到第 2 步' }))
  await waitFor(() => expect(screen.getByTestId('source-path')).toBeInTheDocument())
  expect(screen.getByText(/本次调用耗时 30 ms/)).toBeInTheDocument()
  expect(screen.queryByText(/正在执行，等待真实返回/)).not.toBeInTheDocument()
})
it('an unrecorded module opens an explicit source snapshot without inventing an event', async () => {
  render(<LiveAtlas />)
  fireEvent.click(screen.getByRole('button', { name: '查看模块 ContextBuilder' }))
  await waitFor(() => expect(screen.getByTestId('source-path')).toHaveTextContent('src/ecommerce_agent/agent/runtime/context.py'))
  expect(screen.getByText(/尚未出现在本次采集记录/)).toBeInTheDocument()
  expect(screen.getByText('4 / 4')).toBeInTheDocument()
})

it('retains the raw execution record after an actual answer arrives', () => {
  fixture.value.result = { answer: '这是原请求保存的回答。' }
  render(<LiveAtlas />)
  expect(screen.getByText('这是原请求保存的回答。')).toBeInTheDocument()
  const records = screen.getByText('执行记录（4 条原始事件）')
  expect(records).toBeInTheDocument()
  fireEvent.click(records)
  expect(screen.getByText(/02\s+模型调用 · 进入/)).toBeInTheDocument()
})
