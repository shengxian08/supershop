import Markdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import type { Components } from 'react-markdown'
import { useMemo } from 'react'
import { displayProductName } from './resultFormatting'
import { formatAssistantAnswer } from './assistantAnswerFormatting'
import { matchesDispatchCandidateTable, MerchantOrderPhotoRow, MerchantOrderPhotoTable } from './MerchantOrderPhotos'
import type { DispatchContext } from '../api/interaction'
import type { TaskOutcome } from '../api/taskOutcome'
import { dispatchTaskReply, readDispatchTask } from '../commerce/dispatchPresentation'
import './assistant-answer.css'

const plugins = [remarkGfm]
const components: Components = {
  table: MerchantOrderPhotoTable,
  tr: MerchantOrderPhotoRow,
  a: ({ href, children }) => href ? <a href={href} target="_blank" rel="noopener noreferrer">{children}</a> : <span>{children}</span>,
  // Model output must not load arbitrary remote images in the user's browser.
  img: ({ alt }) => <span className="answer-image-description">{alt || '图片描述'}</span>,
  h1: ({ children }) => <h3>{children}</h3>,
  h2: ({ children }) => <h3>{children}</h3>,
}

export function AssistantAnswer({ content, hasCards = false, hasProposal = false, hasPurchase = false, dispatchContext, dispatchTask }: { content: string; hasCards?: boolean; hasProposal?: boolean; hasPurchase?: boolean; dispatchContext?: DispatchContext; dispatchTask?: TaskOutcome | null }) {
  const renderers = useMemo<Components>(() => hasCards || dispatchContext ? { ...components, table: props => (!dispatchContext ? hasCards : matchesDispatchCandidateTable(props.node, dispatchContext.candidates.map(row => row.order_no))) ? <details className="answer-detail"><summary>查看文字明细</summary><MerchantOrderPhotoTable {...props} /></details> : <MerchantOrderPhotoTable {...props} /> } : components, [hasCards, dispatchContext])
  const dispatchRows = dispatchTask ? readDispatchTask(dispatchTask) : null
  const productContent = dispatchRows ? dispatchTaskReply(dispatchRows) : displayProductName(content)
  const formatted = formatAssistantAnswer(productContent, hasPurchase)
  const stalePrompts = dispatchContext ? formatted.split('\n').filter(line => !/^\s*\|/.test(line) && !/失败|错误|异常|无法/.test(line) && /(?:请|还需|需要|待补充).*(?:运单号|承运商|快递公司)/.test(line) && (dispatchContext.tracking_mode === 'synthetic_auto' || !!dispatchContext.carrier)) : []
  const displayContent = stalePrompts.length ? formatted.split('\n').filter(line => !stalePrompts.includes(line)).join('\n') : formatted
  const split = displayContent.indexOf('\n\n')
  const collapse = hasProposal && split > 0 && /(?:提案\s*ID|proposal_id|方案标识)/i.test(displayContent.slice(split))
  return <div className="assistant-answer"><Markdown remarkPlugins={plugins} components={renderers}>{collapse ? displayContent.slice(0, split) : displayContent}</Markdown>
    {collapse && <details className="answer-detail"><summary>查看完整方案说明</summary><Markdown remarkPlugins={plugins} components={renderers}>{displayContent.slice(split).trim()}</Markdown></details>}
    {!!stalePrompts.length && <details className="answer-detail"><summary>查看原任务文字说明</summary><Markdown remarkPlugins={plugins} components={renderers}>{stalePrompts.join('\n')}</Markdown></details>}
  </div>
}
