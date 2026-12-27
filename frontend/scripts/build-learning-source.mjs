import { createHash } from 'node:crypto'
import { existsSync, mkdirSync, readFileSync, realpathSync, writeFileSync } from 'node:fs'
import { dirname, extname, isAbsolute, relative, resolve } from 'node:path'
import process from 'node:process'
import { fileURLToPath } from 'node:url'

const hash = value => createHash('sha256').update(value).digest('hex')

export function snapshotSource(root, id, spec) {
  const normalized = spec.path.replaceAll('\\', '/')
  if (!/^(frontend\/src\/|src\/ecommerce_agent\/)/.test(normalized)
    || !['.py', '.ts', '.tsx'].includes(extname(normalized))) throw new Error(`Invalid source path: ${spec.path}`)
  const base = realpathSync(root)
  const target = realpathSync(resolve(base, normalized))
  const inside = relative(base, target)
  if (!inside || inside.startsWith('..') || isAbsolute(inside)) throw new Error(`Escaping source path: ${spec.path}`)
  const content = readFileSync(target, 'utf8').replace(/\r\n/g, '\n')
  const lines = content.split('\n')
  const matches = lines.flatMap((line, index) => line.includes(spec.anchor) ? [index] : [])
  if (matches.length !== 1) throw new Error(`${id}: anchor must occur exactly once, found ${matches.length}: ${spec.anchor}`)
  const anchorLine = matches[0] + 1
  const start = Math.max(1, anchorLine - (spec.before ?? 3))
  const end = Math.min(lines.length, anchorLine + (spec.after ?? 32))
  let focusStart = anchorLine
  if (spec.focusAnchor) {
    const focusMatches = lines.slice(start - 1, end).flatMap((line, index) => line.includes(spec.focusAnchor) ? [start + index] : [])
    if (focusMatches.length !== 1) throw new Error(`${id}: focus anchor must occur exactly once in the snippet`)
    focusStart = focusMatches[0]
  }
  return {
    reference: { id, path: normalized, start, end,
      focusStart, focusEnd: Math.min(end, focusStart + (spec.focusLines ?? 4) - 1) },
    file: { content, hash: hash(content), language: extname(normalized) === '.py' ? 'python' : 'typescript', lines: lines.length },
  }
}

function resolveLesson(reference, file, lesson) {
  const { id, path, start, end } = reference
  const lines = file.content.split('\n')
  const blockIds = new Set(), anchors = new Set()
  const highlights = lesson.blocks.map(block => {
    const label = `${id}: block ${block.id ?? '(missing id)'}`
    if (typeof block.id !== 'string' || !block.id.trim()) throw new Error(`${label}: id must be non-empty`)
    if (blockIds.has(block.id)) throw new Error(`${id}: duplicate block id: ${block.id}`)
    blockIds.add(block.id)
    if (typeof block.title !== 'string' || !block.title.trim()) throw new Error(`${label}: title must be non-empty`)
    if (typeof block.anchor !== 'string' || !block.anchor.trim()) throw new Error(`${label}: anchor must be a non-empty complete source line`)
    if (anchors.has(block.anchor)) throw new Error(`${label}: duplicate anchor: ${JSON.stringify(block.anchor)}`)
    anchors.add(block.anchor)
    if (!Number.isInteger(block.lines) || block.lines <= 0) throw new Error(`${label}: lines must be a positive integer, received ${JSON.stringify(block.lines)}`)
    const matches = lines.slice(start - 1, end).flatMap((line, index) => line === block.anchor ? [start + index] : [])
    if (matches.length !== 1) throw new Error(`${label}: anchor must match exactly once in snippet ${path}:${start}-${end}, found ${matches.length}: ${JSON.stringify(block.anchor)}`)
    const blockStart = matches[0], blockEnd = blockStart + block.lines - 1
    if (blockEnd > end) throw new Error(`${label}: range ${blockStart}-${blockEnd} is outside snippet ${path}:${start}-${end}; shorten lines or extend the source manifest scope`)
    return { id: block.id, title: block.title, start: blockStart, end: blockEnd }
  })
  return { ...reference, highlights, ...(lesson.functionName ? { functionName: lesson.functionName } : {}) }
}

export function buildSnapshot(root, manifest, lessons) {
  const files = {}, references = {}
  for (const [id, spec] of Object.entries(manifest)) {
    const result = snapshotSource(root, id, spec)
    references[id] = result.reference
    files[result.reference.path] = result.file
  }
  const lessonSources = new Set()
  for (const lesson of lessons?.shopping ?? []) {
    if (lesson.blocks === undefined || Array.isArray(lesson.blocks) && lesson.blocks.length === 0) continue
    if (!Array.isArray(lesson.blocks)) throw new Error(`${lesson.source}: lesson blocks must be an array`)
    if (!Object.hasOwn(references, lesson.source)) throw new Error(`${lesson.source}: lesson source is not present in the source manifest`)
    if (lessonSources.has(lesson.source)) throw new Error(`${lesson.source}: duplicate source lesson`)
    lessonSources.add(lesson.source)
    const reference = references[lesson.source]
    references[lesson.source] = resolveLesson(reference, files[reference.path], lesson)
  }
  return { schemaVersion: 1, fingerprint: hash(JSON.stringify(files)), files, references }
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const root = fileURLToPath(new URL('../../', import.meta.url))
  const manifestPath = new URL('../src/learning/source-manifest.json', import.meta.url)
  const lessonsPath = new URL('../src/learning/learning-notes.json', import.meta.url)
  const output = fileURLToPath(new URL('../src/learning/generated/sources.json', import.meta.url))
  const lessons = existsSync(lessonsPath) ? JSON.parse(readFileSync(lessonsPath, 'utf8')) : undefined
  const snapshot = buildSnapshot(root, JSON.parse(readFileSync(manifestPath, 'utf8')), lessons)
  const serialized = JSON.stringify(snapshot) + '\n'
  if (process.argv.includes('--check')) {
    if (!existsSync(output) || readFileSync(output, 'utf8') !== serialized) {
      throw new Error('Learning source snapshot is stale. Run npm run atlas:source.')
    }
  } else {
    mkdirSync(dirname(output), { recursive: true })
    if (!existsSync(output) || readFileSync(output, 'utf8') !== serialized) writeFileSync(output, serialized)
  }
  process.stdout.write(`Code Atlas: ${Object.keys(snapshot.files).length} real files, ${Object.keys(snapshot.references).length} verified references (${snapshot.fingerprint.slice(0, 8)}).\n`)
}
