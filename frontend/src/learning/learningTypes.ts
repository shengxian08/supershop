export interface LearningBlock {
  id: string
  title: string
  anchor: string
  lines: number
  explanation: string
}
export interface LearningNotes {
  source: string
  functionName: string
  purpose: string
  why: string
  next: { module: string; description: string; data: string }
  data: { summary: string; input: unknown; output: unknown }
  blocks: LearningBlock[]
}
export interface ModuleGuide {
  purpose: string
  functionName: string
  description: string
  input: string
  output: string
}
