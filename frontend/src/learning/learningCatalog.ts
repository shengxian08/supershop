import notes from './learning-notes.json'
import type { LearningNotes, ModuleGuide } from './learningTypes'

export const shoppingLessons: LearningNotes[] = notes.shopping
export const moduleGuides: Record<string, ModuleGuide> = notes.modules
