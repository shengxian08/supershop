import { type ReactNode, useState } from 'react'
import type { ChatSuccess, Run } from '../api/contracts'

export function displayTime(value: string | null) {
  return value ? new Date(value).toLocaleString('zh-CN', { hour12: false }) : '—'
}
export function RunInspector({ runs, latest, sessionId, requestId, hasMore, loading, more, renderActions }: {
  runs: Run[]; latest: ChatSuccess | null; sessionId: string | null
  requestId?: string
  hasMore: boolean; loading: boolean; more: () => void; renderActions?: (runId: string) => ReactNode
}) {
  const [runId, setRunId] = useState<string | null>(null)
  const selected = runs.find(run => run.run_id === runId)
    ?? (requestId ? runs.find(run => run.client_request_id === requestId || run.run_id === latest?.run_id) : runs.at(-1))
  const fallback = !selected && latest ? latest : null
  const rows = [
    ['状态', selected?.status ?? (fallback ? 'succeeded' : '—')],
    ['Session ID', sessionId ?? '—'], ['Run ID', selected?.run_id ?? fallback?.run_id ?? '—'],
    ['Trace ID', selected?.trace_id ?? fallback?.trace_id ?? '—'],
    ['开始时间', displayTime(selected?.started_at ?? null)], ['完成时间', displayTime(selected?.completed_at ?? null)],
    ['模型步骤', selected?.model_step_count ?? fallback?.model_steps ?? '—'],
    ['工具调用', selected?.tool_call_count ?? fallback?.tool_calls ?? '—'],
    ['失败类别', selected?.failure_category ?? '—'],
    ['用量记录', !selected?.usage?.reported_calls ? '暂无用量记录'
      : selected.usage.complete ? '完整' : '部分记录（实际用量可能更高）'],
    ['输入 Token', selected?.usage?.input_tokens ?? '暂无记录'],
    ['输出 Token', selected?.usage?.output_tokens ?? '暂无记录'],
    ['缓存输入 Token', selected?.usage?.cached_input_tokens ?? '暂无记录'],
  ]
  return <aside className="run-inspector" aria-label="运行详情">
    {requestId && !selected && !fallback && <p className="empty-note" role="status">本次请求尚无可见运行记录。</p>}
    {runs.length > 1 && <label className="run-picker">选择运行
      <select value={selected?.run_id ?? ''} onChange={event => setRunId(event.target.value)}>
        {!selected && <option value="">本次请求（暂无可见记录）</option>}
        {runs.map((run, index) => <option key={run.run_id} value={run.run_id}>{index + 1} · {run.status} · {run.run_id.slice(0, 8)}</option>)}
      </select>
    </label>}
    {(selected?.run_id ?? fallback?.run_id) && renderActions?.((selected?.run_id ?? fallback?.run_id)!)}
    {window.location.pathname.startsWith('/demo/') && (selected?.client_request_id ?? requestId) && <p><a className="subtle" href={`/demo/learn?mode=live&request=${encodeURIComponent(selected?.client_request_id ?? requestId!)}`} target="_blank" rel="noreferrer">查看本次真实执行链路 ↗</a></p>}
    <dl>{rows.map(([label, value]) => <div key={label} className="metadata-row">
      <dt>{label}</dt><dd className={String(label).endsWith('ID') ? 'identifier' : ''}>{value}</dd>
    </div>)}</dl>
    {hasMore && <button className="subtle" disabled={loading} onClick={more}>加载更多运行</button>}
    <p className="pane-footnote">按当前权限展示业务结果与运行信息</p>
  </aside>
}
