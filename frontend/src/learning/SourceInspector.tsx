import { Fragment, useEffect, useMemo, useRef, useState } from 'react'
import type { Ref } from 'react'
import { sources } from './catalog'
import type { AtlasStep, SourceFile, SourceReference } from './catalog'

export interface SourceDocument { reference: SourceReference; file: SourceFile }
function highlightedLine(line: string) {
  return line.split(/(#.*$|\/\/.*$|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\b(?:async|await|def|class|return|if|else|elif|try|except|finally|const|let|function|export|import|from|for|while|with|raise|new|None|True|False|null|undefined)\b|\b\d+(?:\.\d+)?\b)/g).map((part, index) => {
    const kind = /^(#|\/\/)/.test(part) ? 'comment' : /^["']/.test(part) ? 'string' : /^\d/.test(part) ? 'number' : /^(async|await|def|class|return|if|else|elif|try|except|finally|const|let|function|export|import|from|for|while|with|raise|new|None|True|False|null|undefined)$/.test(part) ? 'keyword' : ''
    return <Fragment key={index}>{kind ? <span className={`atlas-syntax-${kind}`}>{part}</span> : part}</Fragment>
  })
}

export function SourceLine({ line, number, highlighted, focused = false, ref }: { line: string; number: number; highlighted: boolean; focused?: boolean; ref?: Ref<HTMLDivElement> }) {
  return <div className={`atlas-code-line ${highlighted ? 'is-highlighted' : ''} ${focused ? 'is-focused' : ''}`} ref={ref}>
    <span className="atlas-line-number">{number}</span>
    <span className="atlas-line-content">{highlightedLine(line)}</span>
  </div>
}

export function SourceInspector({ step, document, visible = true, functionName, focusRequest }: { step: AtlasStep; document?: SourceDocument; live?: boolean; visible?: boolean; functionName?: string; focusRequest?: { id: string; version: number } }) {
  const [full, setFull] = useState(false), [copied, setCopied] = useState(false)
  const scroll = useRef<HTMLDivElement>(null), focus = useRef<HTMLDivElement>(null)
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const reference = document?.reference ?? sources.references[step.source]
  const file = document?.file ?? sources.files[reference.path]
  const ranges = reference.highlights?.length ? reference.highlights : [{ id: 'focus', title: '当前定位', start: reference.focusStart, end: reference.focusEnd }]
  const selectedRange = ranges.find(range => range.id === focusRequest?.id) ?? ranges[0]
  const lines = useMemo(() => file.content.split('\n'), [file.content])
  const start = full ? 1 : reference.start, end = full ? lines.length : reference.end
  useEffect(() => {
    if (scroll.current && focus.current && scroll.current.clientHeight) {
      const offset = focus.current.getBoundingClientRect().top - scroll.current.getBoundingClientRect().top + scroll.current.scrollTop
      scroll.current.scrollTop = Math.max(0, offset - 100)
      scroll.current.scrollLeft = 0
      if (focusRequest) focus.current.scrollIntoView({ block: 'nearest', inline: 'nearest' })
    }
  }, [reference.path, selectedRange.start, full, visible, focusRequest])
  useEffect(() => () => clearTimeout(timer.current), [])
  async function copy() {
    try { await navigator.clipboard.writeText(`${reference.path}:${selectedRange.start}`); setCopied(true); clearTimeout(timer.current); timer.current = setTimeout(() => setCopied(false), 2000) }
    catch { setCopied(false) }
  }
  return <section className="reference-source" aria-label="对应真实源码"><header className="reference-source-header"><span className="reference-source-path" data-testid="source-path" title={reference.path}>{reference.path}</span><button className="reference-source-scope" aria-label={full ? '只看当前片段' : '查看完整文件'} onClick={() => setFull(value => !value)}>{full ? '当前片段' : '完整文件'}</button><button className="reference-source-link" aria-label={copied ? '已复制源码位置' : '复制源码位置'} onClick={() => void copy()}>{copied ? '已复制' : '复制位置'}</button></header><div className="reference-source-context"><span>{functionName ?? reference.functionName ?? step.learning?.functionName ?? (document ? step.subtitle : '当前源码片段')}</span><span>重点 {ranges.map(range => `L${range.start}–${range.end}`).join(' / ')}</span></div><div className="atlas-code-scroll" ref={scroll} tabIndex={0} aria-label="带行号的真实源码"><code>{lines.slice(start - 1, end).map((line, offset) => {
    const number = start + offset, active = ranges.some(range => number >= range.start && number <= range.end), focused = number >= selectedRange.start && number <= selectedRange.end
    return <SourceLine key={number} line={line} number={number} highlighted={active} focused={focused} ref={number === selectedRange.start ? focus : undefined} />
  })}</code></div></section>
}
