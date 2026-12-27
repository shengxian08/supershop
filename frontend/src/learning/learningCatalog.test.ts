import { expect, it } from 'vitest'
import { flows, sources } from './catalog'
import { diagramNodes } from './ReferenceGraph'
import { moduleGuides, shoppingLessons } from './learningCatalog'

it('covers exactly sixteen ordered shopping lessons and every diagram module', () => {
  const shopping = flows.find(flow => flow.id === 'shopping')!
  expect(shopping.steps).toHaveLength(16)
  expect(shoppingLessons).toHaveLength(16)
  shopping.steps.forEach((step, index) => {
    expect(step.learning).toBe(shoppingLessons[index])
    expect(step.learning!.source).toBe(step.source)
    expect(step.learning!.blocks.length).toBeGreaterThanOrEqual(1)
    expect(step.learning!.blocks.length).toBeLessThanOrEqual(3)
    expect(step.learning!.purpose).toBeTruthy()
    expect(step.learning!.why).toBeTruthy()
    expect(step.learning!.next.description).toBeTruthy()
    const reference = sources.references[step.source]
    expect(reference.highlights).toHaveLength(step.learning!.blocks.length)
    step.learning!.blocks.forEach(block => {
      const range = reference.highlights!.find(item => item.id === block.id)!
      expect(sources.files[reference.path].content.split('\n')[range.start - 1]).toBe(block.anchor)
      expect(range.end - range.start + 1).toBe(block.lines)
    })
  })
  expect(Object.keys(moduleGuides).sort()).toEqual(diagramNodes.map(node => node.id).sort())
  diagramNodes.forEach(node => { expect(moduleGuides[node.id].functionName).toBeTruthy(); expect(moduleGuides[node.id].purpose).toBeTruthy() })
})

it('keeps one synthetic identity set, real monetary units and explicitly unknown specs', () => {
  const serialized = JSON.stringify(shoppingLessons.map(note => note.data))
  expect(new Set(serialized.match(/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/g))).toEqual(new Set([
    '10000000-0000-4000-8000-000000000001', '20000000-0000-4000-8000-000000000001',
    '30000000-0000-4000-8000-000000000001', '40000000-0000-4000-8000-000000000001',
  ]))
  expect(serialized).toContain('"max_price_minor":35000')
  expect(serialized).toContain('"price_minor":29900')
  expect(serialized).toContain('"weight_g":null')
  expect(serialized).toContain('CNY 299.00')
  expect(serialized).not.toContain('permitted_tool_names')
  expect(flows.filter(flow => flow.id !== 'shopping').every(flow => flow.steps.every(step => !step.learning))).toBe(true)
})
