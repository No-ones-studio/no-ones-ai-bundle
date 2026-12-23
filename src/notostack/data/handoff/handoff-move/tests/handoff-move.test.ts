import { expect, mock, test } from 'claude-code/testing'
import type { On } from 'claude-code'

const PATH = '/p/docs/handoffs/2026-01-01-1000-work.md'
const HANDOFF = 'auto-handoff:handoff'
const presentation = { isFullscreen: false, columns: 80 }

const engine = (on: On, { draft = '', status = 'idle' as 'idle' | 'busy' } = {}) => {
  const clock = mock.clock(on)
  const ran: string[] = []
  const contexts: (readonly string[] | undefined)[] = []

  on('tool.call', { tool: 'Write' }, (_$, e) => ({
    result: { type: 'create' as const, filePath: e.file_path, content: e.content, structuredPatch: [], originalFile: null },
  }))
  on('command.run', (_$, e) => {
    ran.push(e.command)
    return { text: '' }
  })
  on('prompt.read', () => ({ value: { text: draft, cursor: 0 } }))
  on('session.info', () => ({ value: { state: { status } } as never }))
  on('ui.toast', () => ({ value: undefined }))
  on('turn.complete', (_$, e) => ({ text: e.answer }))
  on('prompt.submit', (_$, e) => {
    contexts.push(e.context)
    return { text: e.text }
  })
  on('session.end', (_$, e) => ({ sessionId: e.sessionId }))

  return { clock, ran, contexts }
}

const handoff = (origin: { kind: 'plugin'; name: string } | { kind: 'composer' }) => ({ command: HANDOFF, args: '', origin, presentation })
const IDLE = { kind: 'plugin' as const, name: 'auto-handoff' }
const write = { tool: 'Write' as const, file_path: PATH, content: 'x' }
const done = { turnId: 't1', answer: 'saved', durationMs: 1, isAborted: false, reason: 'answer' as const }
const prompt = { text: 'go on', wait: false, origin: { kind: 'composer' as const } }

test('an idle handoff clears, and only the next prompt gets the note', async ($, on) => {
  const { clock, ran, contexts } = engine(on)

  await $.command.run(handoff(IDLE))
  await $.tool.call(write)
  await $.turn.complete(done)
  await clock.advance(1)
  expect(ran).toEqual([HANDOFF, 'clear'])

  await $.prompt.submit(prompt)
  await $.prompt.submit(prompt)
  expect(contexts[0]?.[0]).toContain(PATH)
  expect(contexts[1]).toBe(undefined)
})

test('a Windows path counts as a handoff', async ($, on) => {
  const { clock, ran } = engine(on)

  await $.command.run(handoff(IDLE))
  await $.tool.call({ ...write, file_path: 'C:\\repo\\docs\\handoffs\\note.md' })
  await $.turn.complete(done)
  await clock.advance(1)
  expect(ran).toEqual([HANDOFF, 'clear'])
})

test('a handoff the person typed does not clear', async ($, on) => {
  const { clock, ran } = engine(on)

  await $.command.run(handoff({ kind: 'composer' }))
  await $.tool.call(write)
  await $.turn.complete(done)
  await clock.advance(1)
  expect(ran).toEqual([HANDOFF])
})

test('nothing written, nothing cleared', async ($, on) => {
  const { clock, ran } = engine(on)

  await $.command.run(handoff(IDLE))
  await $.turn.complete(done)
  await clock.advance(1)
  expect(ran).toEqual([HANDOFF])
})

test('a prompt during the handoff cancels the move', async ($, on) => {
  const { clock, ran } = engine(on)

  await $.command.run(handoff(IDLE))
  await $.tool.call(write)
  await $.prompt.submit(prompt)
  await $.turn.complete(done)
  await clock.advance(1)
  expect(ran).toEqual([HANDOFF])
})

test('a half-typed draft keeps the session', async ($, on) => {
  const { clock, ran } = engine(on, { draft: 'wait, also' })

  await $.command.run(handoff(IDLE))
  await $.tool.call(write)
  await $.turn.complete(done)
  await clock.advance(1)
  expect(ran).toEqual([HANDOFF])
})

test('a running background agent keeps the session', async ($, on) => {
  const { clock, ran } = engine(on, { status: 'busy' })

  await $.command.run(handoff(IDLE))
  await $.tool.call(write)
  await $.turn.complete(done)
  await clock.advance(1)
  expect(ran).toEqual([HANDOFF])
})

test('a later /clear by the person drops the note', async ($, on) => {
  const { clock, contexts } = engine(on)

  await $.command.run(handoff(IDLE))
  await $.tool.call(write)
  await $.turn.complete(done)
  await clock.advance(1)
  await $.session.end({ reason: 'clear', sessionId: 's2', resume: { id: 's2' } })
  await $.prompt.submit(prompt)
  expect(contexts[0]).toBe(undefined)
})
