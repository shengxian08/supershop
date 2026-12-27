import { useSuccessFeedback } from './SuccessNotice'
import { useEffect, useRef, useState } from 'react'
import { confirmedAccessDenied, CommerceError } from './api'
import type { AgentAftersaleApi, AgentAftersaleProposal as Proposal } from './agentAftersaleApi'
import { money } from '../components/ResultCards'

export function AgentAftersaleProposal({ api, proposalId, onChanged, onForbidden }: { api: AgentAftersaleApi; proposalId?: string; onChanged: () => void; onForbidden: () => void }) {
  const success = useSuccessFeedback()
  const [proposal, setProposal] = useState<Proposal | null>(null), [error, setError] = useState(''), [busy, setBusy] = useState(false), [uncertain, setUncertain] = useState(false), [refresh, setRefresh] = useState(0)
  const [policies, setPolicies] = useState<Awaited<ReturnType<AgentAftersaleApi['policy']>>[]>([])
  const lock = useRef(false), mounted = useRef(true)
  useEffect(() => { mounted.current = true; return () => { mounted.current = false } }, [])
  useEffect(() => {
    if (!proposalId) return
    const controller = new AbortController()
    void api.get(proposalId, controller.signal).then(async current => {
      if (controller.signal.aborted) return
      setProposal(current); setError(''); setUncertain(false)
      const sources = await Promise.all(current.input.policy_ids.map(id => api.policy(id, controller.signal)))
      if (!controller.signal.aborted) setPolicies(sources)
    }).catch(cause => {
      if (controller.signal.aborted) return
      if (confirmedAccessDenied(cause) || cause instanceof CommerceError && cause.status === 404) { setProposal(null); setPolicies([]); onForbidden() }
      setError('当前记录或政策来源无法确认，请稍后重新查询。')
    })
    return () => controller.abort()
  }, [api, proposalId, refresh, onForbidden])
  async function act(confirm: boolean) {
    if (!proposal || lock.current || uncertain || proposal.status !== 'pending') return
    const fixed = proposal
    lock.current = true; setBusy(true); setError('')
    try {
      const result = confirm ? await api.confirm(fixed.proposal_id, fixed.digest) : await api.reject(fixed.proposal_id)
      if (!mounted.current) return
      if (result.proposal_id === fixed.proposal_id && result.digest === fixed.digest && (confirm && result.status === 'confirmed' || !confirm && result.status === 'rejected')) success({ eventKey: `aftersale-proposal:${fixed.proposal_id}:${result.status}`, title: confirm ? '售后申请提交成功' : '售后提案已拒绝', detail: confirm ? '等待商家审核，申请成功不代表退款完成。' : '未执行这份售后提案。' })
      setProposal(result); onChanged()
    } catch (cause) {
      if (!mounted.current) return
      if (confirmedAccessDenied(cause)) { setProposal(null); onForbidden() }
      setUncertain(true); setError('结果尚未确认，请查询当前记录后再操作。')
    } finally {
      lock.current = false
      if (mounted.current) setBusy(false)
    }
  }
  if (!proposalId) return <p>从运行记录选择售后申请提案，核对后独立确认。</p>
  return <section className="proposal-card" aria-label="售后申请提案">
    <h3>售后申请提案</h3>
    <p>确认会提交申请，审核、退货验收及退款仍按业务流程处理。</p>
    {error && <p role="alert">{error}</p>}
    {proposal && <>
      <p>订单 {proposal.snapshot.order_no} · {money(proposal.snapshot.total_amount_minor, proposal.snapshot.currency)}</p>
      <p>{proposal.input.reason}</p>
      <p>观察时间 {new Date(proposal.snapshot.observed_at).toLocaleString('zh-CN')} · 内容版本 {proposal.content_version}</p>
      {policies.map(policy => <details key={policy.id}><summary>{policy.title} · 版本 {policy.version} · {policy.source}</summary><p>{policy.text}</p><p>历史订单适用性仍需人工核对。</p></details>)}
      {!proposal.input.policy_ids.length && <p>未关联政策来源，适用规则需人工确认。</p>}
      {proposal.status === 'confirmed' ? <><strong>申请已提交</strong><p>申请编号 {proposal.result?.case_id}。请到售后页面核对当前处理状态。</p></> : proposal.status === 'pending' ? <div>
        <button disabled={busy || uncertain || Date.parse(proposal.expires_at) <= Date.now()} onClick={() => void act(true)}>确认提交售后申请</button>
        <button disabled={busy || uncertain} onClick={() => void act(false)}>拒绝本提案</button>
      </div> : <p>{proposal.status === 'expired' ? '提案已过期' : '提案已拒绝'}</p>}
    </>}
    <button disabled={busy} onClick={() => setRefresh(value => value + 1)}>查询当前记录</button>
  </section>
}
