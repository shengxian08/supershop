import { render, screen } from '@testing-library/react'
import { expect, it } from 'vitest'
import { TaskOutcomeCard } from './TaskOutcomeCard'
import type { TaskOutcome } from '../api/taskOutcome'

const data: TaskOutcome = { task_mode: 'merchant_ops', outcome: 'needs_confirmation', facts: [], constraints: {}, constraint_origin: 'model_interpretation', free_text_support: 'unverified',
  issues: [], subtasks: [], summary: '是否需要确认：是。提案等待确认。', clarification_fields: ['selection'], draft: '旧的商品内容草稿' }
const completion = { proposalId: '12000000-0000-4000-8000-000000000001', digest: 'a'.repeat(64), productId: '11000000-0000-4000-8000-000000000001', draftRevision: 5,
  name: '合成提案耳机', sku: 'CATALOG-FLOW-01', confirmedAt: '2026-10-22T00:00:00Z', needsPublication: true, publication: null }

it('projects a verified matching catalog confirmation over stale saved confirmation instructions without changing the snapshot', () => {
  const saved = structuredClone(data)
  render(<TaskOutcomeCard data={data} catalogCompletion={completion} />)
  const card = screen.getByRole('region', { name: '任务核查结果' })
  expect(card).toHaveTextContent('提案确认完成')
  expect(card).toHaveTextContent('待前往发布页发布')
  expect(card).not.toHaveTextContent(/是否需要确认|提案等待确认|请补充|内容草稿/)
  expect(data).toEqual(saved)
})

it.each(['failed', 'unknown', 'needs_input'] as const)('keeps an actual %s outcome honest even when a catalog action has completed', outcome => {
  render(<TaskOutcomeCard data={{ ...data, outcome }} catalogCompletion={completion} />)
  expect(screen.getByRole('region', { name: '任务核查结果' })).not.toHaveTextContent('提案确认完成')
})

it('keeps an unresolved verified-task issue visible instead of converting the whole task to completed', () => {
  render(<TaskOutcomeCard data={{ ...data, outcome: 'verified', issues: ['tool_unavailable'] }} catalogCompletion={completion} />)
  expect(screen.getByRole('region', { name: '任务核查结果' })).not.toHaveTextContent('提案确认完成')
  expect(screen.getByText(/部分依据待核对/)).toBeVisible()
})

it('supersedes historical needs-confirmation draft warnings after the exact proposal is verified applied', () => {
  render(<TaskOutcomeCard data={{ ...data, issues: ['proposal_requires_independent_confirmation', 'free_text_unverified'] }} catalogCompletion={completion} />)
  const card = screen.getByRole('region', { name: '任务核查结果' })
  expect(card).toHaveTextContent('提案确认完成')
  expect(card).not.toHaveTextContent(/部分依据待核对|请补充|是否需要确认|内容草稿/)
})
