import { render, screen, within } from '@testing-library/react'
import { expect, it } from 'vitest'
import type { TaskOutcome } from '../api/taskOutcome'
import { appliedDispatchFixture as applied } from '../commerce/dispatchProposalFixtures'
import { TaskOutcomeCard } from './TaskOutcomeCard'
import { AssistantAnswer } from './AssistantAnswer'

const data: TaskOutcome = { task_mode: 'merchant_ops', outcome: 'needs_confirmation', constraints: {}, constraint_origin: 'model_interpretation', free_text_support: 'unverified', issues: [], subtasks: [], summary: '原始长编号说明，等待独立确认。', facts: Object.entries({ 'order.order_no': applied.order.order_no, 'input.carrier': applied.input.carrier, 'input.tracking_number': applied.input.tracking_number, status: 'pending' }).map(([path, value]) => ({ tool_call_id: 'batch', tool_name: 'propose_order_dispatch_batch', path: `items.0.proposal.${path}`, value, subject: applied.order.order_no, observed_at: null })) }

it('groups verified dispatch facts once per order with carrier first instead of repeating every subject', () => {
  render(<TaskOutcomeCard data={data} />)
  const table = screen.getByRole('table', { name: '待确认发货明细' })
  expect(within(table).getAllByRole('columnheader')[0]).toHaveTextContent('承运商')
  expect(within(table).getAllByRole('rowheader', { name: applied.order.order_no })).toHaveLength(1)
  expect(within(table).getByRole('cell', { name: applied.input.tracking_number })).toBeVisible()
  expect(screen.queryByText(data.summary!)).not.toBeInTheDocument()
})
it('updates the original result only from matching applied receipts and keeps its saved summary intact', () => {
  render(<TaskOutcomeCard data={data} dispatchCompletion={[applied]} />)
  expect(screen.getByText('提案确认成功')).toBeVisible()
  expect(screen.getByText('已发货 1 笔，已核对逐笔发货回执。')).toBeVisible()
  expect(screen.queryByText('提案等待独立确认')).not.toBeInTheDocument()
  expect(data.summary).toBe('原始长编号说明，等待独立确认。')
})
it('keeps unrelated errors and text when the structured batch is incomplete', () => {
  const incomplete = { ...data, facts: data.facts.slice(0, 3), issues: ['另一项失败'] }
  render(<TaskOutcomeCard data={incomplete} dispatchCompletion={[applied]} />)
  expect(screen.queryByText('提案确认成功')).not.toBeInTheDocument()
  expect(screen.getByText(data.summary!)).toBeVisible()
  expect(screen.getByText(/部分依据待核对/)).toBeVisible()
})
it('uses the concise factual top reply without duplicating details or changing stored content', () => {
  render(<AssistantAnswer content={data.summary!} dispatchTask={data} />)
  expect(screen.getByText(`承运商：${applied.input.carrier}。已准备1笔发货提案，请核对下方订单后确认。`)).toBeVisible()
  expect(screen.queryByText(applied.input.tracking_number)).not.toBeInTheDocument()
  expect(data.summary).toBe('原始长编号说明，等待独立确认。')
})
