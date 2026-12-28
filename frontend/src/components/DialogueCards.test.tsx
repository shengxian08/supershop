import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { parsePresentation } from '../api/presentation'
import { customerOrdersData, customerTaskData, productId, taskSnapshot } from '../test/customerTaskFixtures'
import { ResultCards } from './ResultCards'
import { TaskOutcomeCard } from './TaskOutcomeCard'
import { parseTaskOutcome } from '../api/taskOutcome'

describe('intent-aware customer dialogue cards', () => {
  it('keeps a legacy order card read-only instead of starting an application', async () => {
    const fill = vi.fn(), user = userEvent.setup()
    render(<ResultCards presentation={parsePresentation(taskSnapshot('customer_orders', customerOrdersData))} fill={fill} disabled={false} />)
    await user.click(screen.getByRole('button', { name: '查看订单' }))
    expect(fill).toHaveBeenCalledWith('查看订单 ORDER-1 的详情。')
    expect(screen.queryByText(/申请提交/)).not.toBeInTheDocument()
  })
  it('uses the actual tracking intent in its button and message', async () => {
    const fill = vi.fn(), user = userEvent.setup()
    render(<ResultCards presentation={parsePresentation(taskSnapshot('customer_orders', { ...customerOrdersData, intent: 'tracking' }))} fill={fill} disabled={false} />)
    await user.click(screen.getByRole('button', { name: '查看物流' }))
    expect(fill).toHaveBeenCalledWith('查看订单 ORDER-1 的物流与当前状态。')
  })
  it('shows a grounded recommendation and separates it from selection', () => {
    render(<TaskOutcomeCard data={parseTaskOutcome({ ...customerTaskData,
      intent: 'recommend', recommended_product_id: productId, recommendation_reasons: ['当前售价：299 元'],
      assumptions: { use_case: 'office' }, next_question: 'use_case', answer_origin: 'grounded', summary: '先推荐轻盈耳机。',
    })} />)
    const card = screen.getByRole('region', { name: '任务核查结果' })
    expect(within(card).getByText('推荐依据')).toBeVisible()
    expect(within(card).getByText('当前售价：299 元')).toBeVisible()
    expect(within(card).getByText(/暂按.*办公/)).toBeVisible()
  })
  it('accepts a policy query without attaching application instructions', () => {
    render(<TaskOutcomeCard data={parseTaskOutcome({ ...customerTaskData,
      task_mode: 'aftersales', intent: 'policy_query',
    })} />)
    expect(screen.getByText('政策查询结果')).toBeVisible()
    expect(screen.queryByText(/确认后才会提交申请/)).not.toBeInTheDocument()
  })
  it('does not attach application warnings to an order lookup outcome', () => {
    render(<ResultCards presentation={parsePresentation(taskSnapshot('agent_task', { ...customerTaskData,
      task_mode: 'aftersales', intent: 'order_lookup',
    }))} fill={vi.fn()} disabled={false} />)
    expect(screen.queryByText(/确认后才会提交申请/)).not.toBeInTheDocument()
    expect(screen.getByText('订单查询结果')).toBeVisible()
  })
})
