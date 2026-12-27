import { useSuccessFeedback } from './SuccessNotice'
import { useCallback, useEffect, useRef, useState } from 'react'
import { CommerceError, confirmedAccessDenied, privateImageUrl, type CommerceApi, type ImageJob, type ImageProposal } from './api'

const statuses: Record<ImageProposal['status'], string> = {
  pending: '待确认', accepted: '已提交任务', rejected: '已拒绝', expired: '已过期', stale: '模型或参考图片已变化，请重新提案',
}
const jobStatuses: Record<ImageJob['status'], string> = {
  queued: '图片任务排队中', running: '图片处理中', succeeded: '图片已完成', failed: '图片任务失败', cancelled: '图片任务已取消', interrupted: '图片任务已中断',
}
const errorMessage = (cause: unknown) => cause instanceof CommerceError ? cause.message : '暂时无法确认结果，请刷新记录或重试原操作。'

export function ImageProposals({ api, onForbidden, proposalId, onChanged }: { api: CommerceApi; proposalId?: string; onForbidden?: () => void; onChanged?: () => void }) {
  const success = useSuccessFeedback()
  const [items, setItems] = useState<ImageProposal[]>([]), [error, setError] = useState('')
  const [refresh, setRefresh] = useState(0), [loading, setLoading] = useState(true), [busy, setBusy] = useState(false)
  const sequence = useRef(0), locked = useRef(false), action = useRef<AbortController | null>(null)
  const [denied, setDenied] = useState(false)
  const revoked = useRef(false), listRead = useRef<AbortController | null>(null)
  const revoke = useCallback(() => {
    if (revoked.current) return
    revoked.current = true; locked.current = true; ++sequence.current
    listRead.current?.abort(); action.current?.abort()
    setItems([]); setDenied(true); setLoading(false); setBusy(false)
    setError('当前权限已失效，已清除提案内容。请重新检查权限。')
    onForbidden?.()
  }, [onForbidden])
  useEffect(() => () => action.current?.abort(), [])
  useEffect(() => {
    if (revoked.current) return
    const controller = new AbortController(), version = ++sequence.current; listRead.current = controller
    void (proposalId ? api.imageProposal(proposalId, controller.signal).then(item => [item]) : api.imageProposals(controller.signal)).then(result => {
      if (!controller.signal.aborted && version === sequence.current) setItems(result)
    }).catch(cause => {
      if (!controller.signal.aborted && version === sequence.current) { if (confirmedAccessDenied(cause)) revoke(); else setError(errorMessage(cause)) }
    }).finally(() => { if (!controller.signal.aborted && version === sequence.current) setLoading(false) })
    return () => controller.abort()
  }, [api, refresh, revoke, proposalId])
  async function decide(proposal: ImageProposal, confirm: boolean) {
    if (locked.current || revoked.current) return
    locked.current = true; ++sequence.current; setBusy(true); setError('')
    const controller = new AbortController(); action.current = controller
    try {
      const result = confirm ? await api.confirmImageProposal(proposal.proposal_id, proposal.digest, controller.signal)
        : await api.rejectImageProposal(proposal.proposal_id, controller.signal)
      if (!controller.signal.aborted) {
        if (result.proposal_id === proposal.proposal_id && result.digest === proposal.digest && (confirm && result.status === 'accepted' || !confirm && result.status === 'rejected')) success({ eventKey: `image-proposal:${proposal.proposal_id}:${result.status}`, title: confirm ? '图片任务提交成功' : '图片提案已拒绝', detail: confirm ? '任务已受理，生成结果请以任务状态为准。' : '未执行这份图片提案。' })
        setItems(current => current.map(item => item.proposal_id === result.proposal_id ? result : item)); onChanged?.()
      }
    } catch (cause) { if (!controller.signal.aborted) { if (confirmedAccessDenied(cause)) revoke(); else setError(errorMessage(cause)) } }
    finally { locked.current = false; if (!controller.signal.aborted) setBusy(false) }
  }
  return <section className="proposal-panel" aria-label="Agent 图片任务提案">
    <div className="card-title"><div><h2>核对图片任务方案</h2><p className="muted">{proposalId ? '本次运行选中的图片提案。' : '当前身份最近 20 条图片提案。'}请核对模型、图片要求和参考图片，方案有效期 15 分钟。</p></div>
      <button type="button" disabled={busy || denied} onClick={() => { setError(''); setLoading(true); setRefresh(value => value + 1); onChanged?.() }}>刷新图片提案</button></div>
    <p className="catalog-notice">确认后将提交给独立图片模型，可能产生调用费用。当前无法预估具体金额；取消不代表供应商退款。</p>
    {error && <p role="alert" className="safe-error">{error}</p>}
    {loading && <p role="status">正在读取图片提案…</p>}
    {!loading && !error && items.length === 0 && <p>还没有图片方案。在对话中描述需要生成或编辑的商品图片。</p>}
    <div className="proposal-list">{items.map(proposal => <article className="proposal-card" key={proposal.proposal_id}>
      <div className="card-title"><h3>{proposal.input.operation === 'generate' ? '生成新图片' : '编辑已有图片'}</h3><strong role="status">{statuses[proposal.status]}</strong></div>
      <dl className="image-proposal-options">
        <div><dt>图片模型</dt><dd>{proposal.model}</dd></div>
        <div><dt>尺寸</dt><dd>{proposal.input.size}</dd></div>
        <div><dt>质量</dt><dd>{{ low: '低', medium: '中', high: '高' }[proposal.input.quality]}</dd></div>
        <div><dt>格式与背景</dt><dd>{proposal.input.output_format.toUpperCase()} · {{ opaque: '不透明', transparent: '透明', auto: '自动' }[proposal.input.background]}</dd></div>
      </dl>
      <h4>完整图片要求</h4><p className="image-job-prompt">{proposal.input.prompt}</p>
      {proposal.references.length > 0 && <><h4>参考图片（按输入顺序）</h4><div className="image-proposal-references">{proposal.references.map((ref, index) => <figure key={ref.asset_id}>
        <img src={privateImageUrl(ref.asset_id)} alt={`参考图片 ${index + 1}`} loading="lazy" />
        <figcaption>图片 {index + 1} · {ref.width} × {ref.height}</figcaption>
        <details><summary>图片标识与校验值</summary><p>{ref.asset_id}</p><p>SHA-256：{ref.sha256}</p></details>
      </figure>)}</div></>}
      <p className="muted">确认截止 {new Date(proposal.expires_at).toLocaleString('zh-CN')}</p>
      {proposal.status === 'pending' && <div className="proposal-actions">
        <button className="primary" type="button" disabled={busy || loading} onClick={() => void decide(proposal, true)}>确认并提交图片任务</button>
        <button type="button" disabled={busy || loading} onClick={() => void decide(proposal, false)}>拒绝图片提案</button>
      </div>}
      {proposal.job_id && <ProposalJob key={proposal.job_id} api={api} id={proposal.job_id} onForbidden={revoke} />}
      <details><summary>提案标识与时间</summary><p>{proposal.proposal_id}</p><p>创建于 {new Date(proposal.created_at).toLocaleString('zh-CN')}</p>
        {proposal.finished_at && <p>处理于 {new Date(proposal.finished_at).toLocaleString('zh-CN')}</p>}</details>
    </article>)}</div>
  </section>
}

function ProposalJob({ api, id, onForbidden }: { api: CommerceApi; id: string; onForbidden: () => void }) {
  const success = useSuccessFeedback()
  const [job, setJob] = useState<ImageJob | null>(null), [error, setError] = useState('')
  const [refresh, setRefresh] = useState(0), [busy, setBusy] = useState(false)
  const action = useRef<AbortController | null>(null), locked = useRef(false), sequence = useRef(0)
  useEffect(() => () => action.current?.abort(), [])
  useEffect(() => {
    if (busy) return
    const controller = new AbortController(), version = ++sequence.current
    let timer: ReturnType<typeof setTimeout> | undefined
    async function load() {
      try {
        const result = await api.imageJob(id, controller.signal)
        if (controller.signal.aborted || version !== sequence.current) return
        setJob(result)
        if (result.status === 'queued' || result.status === 'running') timer = setTimeout(() => void load(), 2000)
      } catch (cause) { if (!controller.signal.aborted && version === sequence.current) { if (confirmedAccessDenied(cause)) { setJob(null); onForbidden() } else setError(errorMessage(cause)) } }
    }
    void load()
    return () => { controller.abort(); clearTimeout(timer) }
  }, [api, id, refresh, busy, onForbidden])
  async function cancel() {
    if (locked.current) return
    locked.current = true; ++sequence.current; setBusy(true); setError('')
    const controller = new AbortController(); action.current = controller
    try { const result = await api.cancelImageJob(id, controller.signal); if (!controller.signal.aborted) { if (result.status === 'cancelled') success({ eventKey: `image-cancel:${id}`, title: '图片任务已取消', detail: '取消不代表供应商退款。' }); setJob(result) } }
    catch (cause) { if (!controller.signal.aborted) { if (confirmedAccessDenied(cause)) { setJob(null); onForbidden() } else setError(errorMessage(cause)) } }
    finally { locked.current = false; if (!controller.signal.aborted) setBusy(false) }
  }
  return <section className="proposal-job" aria-label="已确认图片任务">
    <h4 role="status">{job ? jobStatuses[job.status] : '正在读取图片任务…'}</h4>
    {error && <p role="alert" className="safe-error">{error}</p>}
    {job?.output_asset_id && <><img className="image-job-output" src={privateImageUrl(job.output_asset_id)} alt="已生成的商品图片" loading="lazy" />
      <p>可在商家工作台的“生成 / 编辑图片”中预览此任务并加入商品草稿。</p></>}
    {job && ['failed', 'interrupted'].includes(job.status) && <p className="safe-error">本次未获得可用图片。请先核对调用记录；如需重新生成，请提出新方案并再次确认。</p>}
    <p>用量：{job?.usage ? `输入 ${job.usage.input_tokens} / 输出 ${job.usage.output_tokens} tokens` : '暂无记录'}</p>
    <div className="proposal-actions"><button type="button" disabled={busy} onClick={() => { setError(''); setRefresh(value => value + 1) }}>刷新图片任务</button>
      {job && ['queued', 'running'].includes(job.status) && <button type="button" disabled={busy} onClick={() => void cancel()}>取消已确认任务</button>}</div>
    <details><summary>任务与调用标识</summary><p>任务：{id}</p><p>供应商请求：{job?.provider_request_id ?? '暂无记录'}</p></details>
  </section>
}
