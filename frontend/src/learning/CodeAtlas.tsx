import { useCallback, useEffect, useState } from 'react'
import { edges, flows, readLocation, sources } from './catalog'
import type { AtlasStep } from './catalog'
import { diagramFocus, diagramId, ReferenceGraph } from './ReferenceGraph'
import type { DiagramNode } from './ReferenceGraph'
import { ReferenceLog, ReferencePage, ReferenceStepper } from './ReferenceLayout'
import { SourceInspector } from './SourceInspector'
import { LearningExplanation, ModuleExplanation } from './LearningExplanation'
import { moduleGuides } from './learningCatalog'

export function CodeAtlas() {
  const [position, setPosition] = useState(() => readLocation(window.location.search))
  const [inspected, setInspected] = useState<DiagramNode | null>(null)
  const [focus, setFocus] = useState<{ scope: string; id: string; version: number } | null>(null)
  const { flow, index } = position, step = flow.steps[index]
  const reference = sources.references[step.source]
  const sourceStep: AtlasStep = inspected ? { ...step, source: inspected.source, learning: undefined } : step
  const guide = inspected ? moduleGuides[inspected.id] : undefined
  const scope = `${flow.id}:${index}:${inspected?.id ?? ''}`
  const focusBlock = (id: string) => setFocus(old => ({ scope, id, version: (old?.version ?? 0) + 1 }))
  const input = step.learning ? JSON.stringify(step.learning.data.input, null, 2) : step.input
  const output = step.learning ? JSON.stringify(step.learning.data.output, null, 2) : step.output
  const edge = edges.find(item => item.id === step.edge)
  const connection = !inspected && edge ? { from: diagramId(edge.from), to: diagramId(edge.to) } : undefined
  const seek = useCallback((value: number) => { setInspected(null); setPosition(old => ({ ...old, index: Math.max(0, Math.min(old.flow.steps.length - 1, value)) })) }, [])
  useEffect(() => { document.title = '一张图看懂 Supershop · 请求流转'; document.documentElement.lang = 'zh-CN' }, [])
  useEffect(() => {
    const url = new URL(window.location.href); url.searchParams.set('flow', flow.id); url.searchParams.set('step', String(index)); window.history.replaceState(null, '', url)
  }, [flow.id, index])
  useEffect(() => {
    const listener = (event: KeyboardEvent) => {
      if (event.ctrlKey || event.metaKey || event.altKey || (event.target as HTMLElement).closest('button,select,input,textarea,a,[role="button"],[aria-label="带行号的真实源码"],.learning-code-preview')) return
      if (event.key === 'ArrowRight') { event.preventDefault(); seek(index + 1) }
      if (event.key === 'ArrowLeft') { event.preventDefault(); seek(index - 1) }
    }
    const restore = () => { setPosition(readLocation(window.location.search)); setInspected(null) }
    window.addEventListener('keydown', listener); window.addEventListener('popstate', restore)
    return () => { window.removeEventListener('keydown', listener); window.removeEventListener('popstate', restore) }
  }, [index, seek])
  return <ReferencePage><div className="reference-scenario"><label htmlFor="reference-scenario">场景：</label><select id="reference-scenario" aria-label="选择讲解场景" value={flow.id} onChange={event => { setInspected(null); setPosition({ flow: flows.find(item => item.id === event.target.value) ?? flows[0], index: 0 }) }}>{flows.map(item => <option key={item.id} value={item.id}>{item.title}「{item.id === 'shopping' ? '帮我找 350 元以内的耳机' : item.message}」</option>)}</select><nav className="reference-mode-links" aria-label="观察模式"><span className="is-current">示例讲解</span><a href={import.meta.env.DEV ? 'http://127.0.0.1:8002/demo/learn?mode=live' : '?mode=live'}>真实运行</a></nav></div>
    <ReferenceStepper index={index} count={flow.steps.length} title={inspected ? `浏览模块：${inspected.title}` : step.title} description={guide?.purpose ?? step.learning?.purpose ?? step.description} seek={seek}
      context={inspected ? <div className="reference-inspection"><span>模块浏览 · 讲解停留在第 {index + 1}/{flow.steps.length} 步</span><button type="button" onClick={() => setInspected(null)}>返回当前步骤</button></div> : <span className="reference-reading-state">步骤讲解</span>} />
    <div className="reference-panels"><ReferenceGraph active={inspected?.id ?? diagramFocus(step.node, step.source)} connection={connection} select={setInspected} /><div className="reference-right"><SourceInspector key={`${scope}:${sourceStep.source}`} step={sourceStep} functionName={guide?.functionName} focusRequest={focus?.scope === scope ? focus : undefined} /><ReferenceLog
      input={inspected ? undefined : input} output={inspected ? undefined : output}
      dataLabel={inspected ? undefined : '示例数据'} summary={inspected ? undefined : step.learning?.data.summary ?? `${step.input} → ${step.output}`}
      context={guide ? <ModuleExplanation guide={guide} /> : step.learning ? <LearningExplanation key={scope} notes={step.learning} reference={reference} file={sources.files[reference.path]} focusBlock={focusBlock} /> : undefined}
      records={<section className="reference-guide-history"><h3>讲解记录{inspected ? `（停留第 ${index + 1} 步）` : ''}</h3><ol>{flow.steps.slice(0, index + 1).map((item, number) => <li key={number}><button type="button" aria-label={`讲解记录 ${number + 1}：${item.title}`} aria-current={number === index ? 'step' : undefined} onClick={() => seek(number)}>{String(number + 1).padStart(2, '0')} · {item.title}</button></li>)}</ol></section>}
      footer={inspected ? <>模块浏览不新增执行记录；返回后继续原步骤。</> : <>数据流向： {step.learning?.next.module ?? (edge ? `${edge.from} → ${edge.to}` : '—')}</>}
    /></div></div>
    <p className="reference-footnote">这是基于当前源码的步骤讲解，示例数据不会发送到业务服务。点击「真实运行」可观察实际请求。源码标题栏可展开完整文件，代码说明可定位对应重点块。</p>
  </ReferencePage>
}
