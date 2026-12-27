import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { copyFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { spawnSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { resolve } from 'node:path'
import { snapshotSource, buildSnapshot } from './build-learning-source.mjs'

const root = fileURLToPath(new URL('../../', import.meta.url))
const manifest = JSON.parse(readFileSync(new URL('../src/learning/source-manifest.json', import.meta.url), 'utf8'))
const lessonsPath = new URL('../src/learning/learning-notes.json', import.meta.url)

test('every exported source line and highlight refers to the current real file', () => {
  const lessons = existsSync(lessonsPath) ? JSON.parse(readFileSync(lessonsPath, 'utf8')) : undefined
  const snapshot = buildSnapshot(root, manifest, lessons)
  for (const reference of Object.values(snapshot.references)) {
    const disk = readFileSync(resolve(root, reference.path), 'utf8').replace(/\r\n/g, '\n').split('\n')
    const source = snapshot.files[reference.path]
    assert.equal(source.content, disk.join('\n'))
    assert.equal(source.hash, createHash('sha256').update(disk.join('\n')).digest('hex'))
    assert.ok(reference.start >= 1 && reference.end <= disk.length)
    assert.ok(reference.focusStart >= reference.start && reference.focusEnd <= reference.end)
    const spec = manifest[reference.id]
    assert.ok(disk[reference.focusStart - 1].includes(spec.focusAnchor ?? spec.anchor))
    for (const range of reference.highlights ?? []) {
      const block = lessons.shopping.find(lesson => lesson.source === reference.id).blocks.find(block => block.id === range.id)
      assert.equal(disk[range.start - 1], block.anchor)
      assert.equal(range.end - range.start + 1, block.lines)
      assert.ok(range.start >= reference.start && range.end <= reference.end)
    }
  }
})

test('out-of-scope and escaping paths are refused', () => {
  for (const path of ['../other.py', '.env', 'frontend/package.json', 'docs/README.py']) {
    assert.throws(() => snapshotSource(root, 'bad', { path, anchor: 'x' }), /source path/i)
  }
})

test('missing and ambiguous anchors fail instead of showing stale source locations', () => {
  const path = 'frontend/src/api/client.ts'
  assert.throws(() => snapshotSource(root, 'missing', { path, anchor: 'THIS_ANCHOR_DOES_NOT_EXIST' }), /exactly once/)
  assert.throws(() => snapshotSource(root, 'ambiguous', { path, anchor: 'const ' }), /exactly once/)
})

const clientLesson = {
  source: 'client',
  functionName: 'query',
  blocks: [
    { id: 'admission', title: 'Submit the frozen request', anchor: "      const admitted = await request('/agent/requests', parseRequestRun, signal, body)", lines: 4 },
    { id: 'result', title: 'Read the completed result', anchor: '      const completed = await result(body.client_request_id, signal)', lines: 3 },
  ],
}

test('lesson blocks resolve multiple exact source ranges without changing the legacy focus', () => {
  const legacy = buildSnapshot(root, manifest)
  const snapshot = buildSnapshot(root, manifest, { shopping: [clientLesson] })
  const reference = snapshot.references.client
  const disk = readFileSync(resolve(root, reference.path), 'utf8').replace(/\r\n/g, '\n').split('\n')
  assert.equal(reference.functionName, 'query')
  assert.deepEqual(reference.highlights, clientLesson.blocks.map(block => {
    const start = disk.indexOf(block.anchor) + 1
    return { id: block.id, title: block.title, start, end: start + block.lines - 1 }
  }))
  assert.equal(reference.focusStart, legacy.references.client.focusStart)
  assert.equal(reference.focusEnd, legacy.references.client.focusEnd)
  assert.deepEqual(snapshot.files, legacy.files)
  assert.deepEqual(snapshot.references.send, legacy.references.send)
  assert.notEqual(JSON.stringify(snapshot), JSON.stringify(legacy))
  for (const range of reference.highlights) {
    assert.ok(range.start >= reference.start && range.end <= reference.end)
  }
})

test('missing lessons and notes without blocks preserve the complete legacy snapshot', () => {
  const legacy = buildSnapshot(root, manifest)
  assert.equal('highlights' in legacy.references.client, false)
  assert.equal('functionName' in legacy.references.client, false)
  assert.deepEqual(buildSnapshot(root, manifest, { shopping: [] }), legacy)
  assert.deepEqual(buildSnapshot(root, manifest, { shopping: [{ source: 'client', functionName: 'query' }] }), legacy)
  assert.deepEqual(buildSnapshot(root, manifest, { shopping: [{ ...clientLesson, blocks: [] }] }), legacy)
})

function withClientBlock(block) {
  return () => buildSnapshot(root, manifest, { shopping: [{ ...clientLesson, blocks: [{ ...clientLesson.blocks[0], ...block }] }] })
}

test('lesson anchors must match one exact complete line within the reference snippet', () => {
  assert.throws(withClientBlock({ anchor: 'THIS_ANCHOR_DOES_NOT_EXIST' }), /client.*admission.*exactly once.*found 0/i)
  assert.throws(withClientBlock({ anchor: '      const admitted = await request(' }), /client.*admission.*exactly once.*found 0/i)
  assert.throws(withClientBlock({ anchor: '' }), /client.*admission.*anchor.*non-empty/i)
  const widerManifest = { client: { ...manifest.client, before: 100, after: 100 } }
  assert.throws(() => buildSnapshot(root, widerManifest, { shopping: [{ ...clientLesson, blocks: [{ ...clientLesson.blocks[0], anchor: '      }' }] }] }), /client.*admission.*exactly once.*found [2-9]/i)
  const file = readFileSync(resolve(root, manifest.client.path), 'utf8').replace(/\r\n/g, '\n').split('\n')
  const outside = file.find(line => line.startsWith('export '))
  assert.ok(outside)
  assert.throws(withClientBlock({ anchor: outside }), /client.*admission.*exactly once.*snippet.*found 0/i)
})

test('invalid lesson lengths and ranges outside the snippet fail instead of being clipped', () => {
  for (const lines of [0, -1, 1.5, '3', null, Infinity]) {
    assert.throws(withClientBlock({ lines }), /client.*admission.*lines.*positive integer/i)
  }
  assert.throws(withClientBlock({ lines: 10000 }), /client.*admission.*outside.*snippet/i)
})

test('repeated block identities, anchors and source lessons are rejected explicitly', () => {
  assert.throws(() => buildSnapshot(root, manifest, { shopping: [{ ...clientLesson, blocks: [clientLesson.blocks[0], { ...clientLesson.blocks[1], id: 'admission' }] }] }), /client.*duplicate.*block.*admission/i)
  assert.throws(() => buildSnapshot(root, manifest, { shopping: [{ ...clientLesson, blocks: [clientLesson.blocks[0], { ...clientLesson.blocks[0], id: 'again' }] }] }), /client.*again.*duplicate.*anchor/i)
  assert.throws(() => buildSnapshot(root, manifest, { shopping: [clientLesson, clientLesson] }), /client.*duplicate.*lesson/i)
  assert.throws(() => buildSnapshot(root, manifest, { shopping: [{ ...clientLesson, source: 'unknown' }] }), /unknown.*source.*manifest/i)
})

test('CLI loads optional lesson metadata and checks reference changes even when file hashes match', () => {
  const fixture = mkdtempSync(resolve(tmpdir(), 'atlas-source-'))
  try {
    for (const directory of ['frontend/scripts', 'frontend/src/learning/generated', 'frontend/src/api']) {
      mkdirSync(resolve(fixture, directory), { recursive: true })
    }
    const script = resolve(fixture, 'frontend/scripts/build-learning-source.mjs')
    const output = resolve(fixture, 'frontend/src/learning/generated/sources.json')
    copyFileSync(fileURLToPath(new URL('./build-learning-source.mjs', import.meta.url)), script)
    copyFileSync(resolve(root, manifest.client.path), resolve(fixture, manifest.client.path))
    const fixtureManifest = { client: manifest.client }
    writeFileSync(resolve(fixture, 'frontend/src/learning/source-manifest.json'), JSON.stringify(fixtureManifest))
    const legacy = buildSnapshot(fixture, fixtureManifest)
    writeFileSync(output, JSON.stringify(legacy) + '\n')
    assert.equal(spawnSync(process.execPath, [script, '--check'], { encoding: 'utf8' }).status, 0)
    const lessons = { shopping: [clientLesson] }
    writeFileSync(resolve(fixture, 'frontend/src/learning/learning-notes.json'), JSON.stringify(lessons))
    const expected = buildSnapshot(fixture, fixtureManifest, lessons)
    assert.equal(expected.fingerprint, legacy.fingerprint)
    const stale = spawnSync(process.execPath, [script, '--check'], { encoding: 'utf8' })
    assert.notEqual(stale.status, 0)
    assert.match(stale.stderr, /snapshot is stale/)
    assert.equal(spawnSync(process.execPath, [script], { encoding: 'utf8' }).status, 0)
    assert.equal(readFileSync(output, 'utf8'), JSON.stringify(expected) + '\n')
    assert.equal(spawnSync(process.execPath, [script, '--check'], { encoding: 'utf8' }).status, 0)
  } finally {
    // fixture is the absolute directory created by mkdtempSync within tmpdir().
    rmSync(fixture, { recursive: true, force: true })
  }
})
