import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { parseRequestInput } from './contracts'
import { parsePresentation } from './presentation'
import { ResultCards } from '../components/ResultCards'

const id = '10000000-0000-4000-8000-000000000001'
const data = { task_mode: 'shopping', outcome: 'verified', constraints: { budget_minor: 600 },
  constraint_origin: 'model_interpretation', free_text_support: 'unverified', issues: [], subtasks: [],
  facts: [{ tool_call_id: 'quote-1', tool_name: 'quote_purchase_plan', path: 'subtotal_minor', value: 597, observed_at: '2026-10-04T00:00:00Z' }] }
describe('persisted agent tasks', () => {
  it('preserves the immutable task mode when recovering a request', () => {
    expect(parseRequestInput({ message: '选购', client_request_id: id, session_id: id, task_mode: 'shopping' }).task_mode).toBe('shopping')
    expect(() => parseRequestInput({ message: '选购', client_request_id: id, session_id: id, task_mode: 'admin' })).toThrow()
  })
  it('retains shopping observations without repeating the technical result card in chat', () => {
    const presentation = parsePresentation({ version: 1, truncated: false, blocks: [{ kind: 'agent_task', data }] })
    const { container } = render(<ResultCards presentation={presentation} fill={() => {}} disabled={false} />)
    expect(presentation?.blocks).toHaveLength(1)
    expect(screen.queryByText('选购查询结果')).not.toBeInTheDocument()
    expect(container).toBeEmptyDOMElement()
  })
  it('rejects unsafe integer facts and a forged verification state', () => {
    for (const unsafe of [{ ...data, outcome: 'paid' }, { ...data, facts: [{ ...data.facts[0], value: 9007199254740992 }] }]) {
      expect(parsePresentation({ version: 1, truncated: false, blocks: [{ kind: 'agent_task', data: unsafe }] })).toBeNull()
    }
  })
  it('presents merchant content as a draft awaiting human review', () => {
    const presentation = parsePresentation({ version: 1, truncated: false, blocks: [{ kind: 'agent_task',
      data: { ...data, task_mode: 'merchant_ops', draft: '公开草稿：让日常更便捷' } }] })
    render(<ResultCards presentation={presentation} fill={() => {}} disabled={false} />)
    expect(screen.getByText('内容草稿（待人工核对）')).toBeInTheDocument()
    expect(screen.getByText('公开草稿：让日常更便捷')).toBeInTheDocument()
  })
})
