import { fireEvent, render, screen } from '@testing-library/react'
import { expect, it } from 'vitest'
import { SourceInspector } from './SourceInspector'
import type { SourceDocument } from './SourceInspector'
import type { AtlasStep } from './catalog'

const step: AtlasStep = { source: 'client', node: 'client', title: '请求', subtitle: 'query', description: '', input: '', output: '' }
const document: SourceDocument = {
  reference: { id: 'test', path: 'frontend/src/api/client.ts', start: 1, end: 8, focusStart: 2, focusEnd: 3, functionName: 'query', highlights: [{ id: 'admit', title: '受理', start: 2, end: 3 }, { id: 'result', title: '结果', start: 6, end: 6 }] },
  file: { content: '// context\nconst admitted = true\ncheck(admitted)\n// boundary\n// next\nreturn result\n// end\n', hash: 'a'.repeat(64), language: 'typescript', lines: 8 },
}

it('shows function metadata, all highlight ranges and an explicit full-file control', () => {
  const view = render(<SourceInspector step={step} document={document} />)
  expect(view.container.querySelectorAll('.is-highlighted')).toHaveLength(3)
  expect(screen.getByText('重点 L2–3 / L6–6')).toBeInTheDocument()
  expect(screen.getByRole('button', { name: '查看完整文件' })).toHaveTextContent('完整文件')
  fireEvent.click(screen.getByRole('button', { name: '查看完整文件' }))
  expect(screen.getByRole('button', { name: '只看当前片段' })).toHaveTextContent('当前片段')
})

it('selecting another explanation block changes the focused source range', () => {
  const view = render(<SourceInspector step={step} document={document} />)
  expect(view.container.querySelector('.is-focused .atlas-line-number')).toHaveTextContent('2')
  view.rerender(<SourceInspector step={step} document={document} focusRequest={{ id: 'result', version: 1 }} />)
  expect(view.container.querySelector('.is-focused .atlas-line-number')).toHaveTextContent('6')
})
