import { expect, mock, test } from 'claude-code/testing'
import type { On } from 'claude-code'

const PATH = '/p/docs/handoffs/2026-01-01-1000-work.md'
const HANDOFF = 'auto-handoff:handoff'
const presentation = { isFullscreen: false, columns: 80 }

type Setup = { draft?: string; status?: 'idle' | 'busy'; tokens?: number; surfaces?: readonly 'terminal'[]; stored?: Record<string, unknown> }

const engine = (on: On, setup: Setup = {}) => {
  const { draft = '', status = 'idle', tokens, surfaces = ['terminal'], stored = {} } = setup
  const live = { draft, status, tokens, session: 's1' }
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
  on('prompt.read', () => ({ value: { text: live.draft, cursor: 0 } }))
  on('session.info', () => ({ value: { state: { status: live.status } } as never }))
  on('session.usage', () => ({ value: { context: { tokens: live.tokens, window: 1_000_000 } } as never }))
  on('session.surfaces', () => ({ value: surfaces }))
  on('session.id', () => ({ value: live.session }))
  on('store.get', (_$, e) => ({ value: stored[e.key] as never }))
  on('store.set', (_$, e) => {
    stored[e.key] = e.value
    return { value: undefined }
  })
  on('store.delete', (_$, e) => {
    delete stored[e.key]
    return { value: undefined }
  })
  on('ui.toast', () => ({ value: undefined }))
  on('turn.complete', (_$, e) => ({ text: e.answer }))
  on('prompt.submit', (_$, e) => {
    contexts.push(e.context)
    return { text: e.text }
  })
  on('session.end', (_$, e) => ({ sessionId: e.sessionId }))

  return { clock, ran, contexts, live, stored }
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

test('the note outlives the process: it is kept under the new session until used', async ($, on) => {
  const { clock, contexts, stored } = engine(on)

  await $.command.run(handoff(IDLE))
  await $.tool.call(write)
  await $.turn.complete(done)
  await clock.advance(1)
  expect(stored).toEqual({ 'note:s1': PATH })

  await $.prompt.submit(prompt)
  expect(contexts[0]?.[0]).toContain(PATH)
  expect(stored).toEqual({})
})

test('a restarted session gets the note it was left, once, and no other session does', async ($, on) => {
  const { contexts, live } = engine(on, { stored: { 'note:s1': PATH } })

  live.session = 's2'
  await $.prompt.submit(prompt)
  expect(contexts[0]).toBe(undefined)

  live.session = 's1'
  await $.prompt.submit({ ...prompt, origin: { kind: 'plugin', name: 'other' } })
  await $.prompt.submit(prompt)
  await $.prompt.submit(prompt)
  expect(contexts[1]).toBe(undefined)
  expect(contexts[2]?.[0]).toContain(PATH)
  expect(contexts[3]).toBe(undefined)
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
  const { clock, contexts, live } = engine(on)

  await $.command.run(handoff(IDLE))
  await $.tool.call(write)
  await $.turn.complete(done)
  await clock.advance(1)
  await $.session.end({ reason: 'clear', sessionId: 's2', resume: { id: 's2' } })
  live.session = 's2'
  await $.prompt.submit(prompt)
  expect(contexts[0]).toBe(undefined)
})

const LARGE = { options: { context_tokens: 200_000 } }

test('off by default: a large context alone does nothing', async ($, on) => {
  const { clock, ran } = engine(on, { tokens: 900_000 })

  await $.turn.complete(done)
  await clock.advance(1)
  expect(ran).toEqual([])
})

test('at the threshold a finished turn hands off, clears and passes the note on', LARGE, async ($, on) => {
  const { clock, ran, contexts } = engine(on, { tokens: 200_000 })

  await $.turn.complete(done)
  expect(ran).toEqual([])
  await clock.advance(1)
  expect(ran).toEqual([HANDOFF])

  await $.tool.call(write)
  await $.turn.complete(done)
  await clock.advance(1)
  expect(ran).toEqual([HANDOFF, 'clear'])

  await $.prompt.submit(prompt)
  expect(contexts[0]?.[0]).toContain(PATH)
})

test('below the threshold, or with no size known, nothing happens', LARGE, async ($, on) => {
  const { clock, ran, live } = engine(on, { tokens: 199_999 })

  await $.turn.complete(done)
  await clock.advance(1)
  live.tokens = undefined
  await $.turn.complete(done)
  await clock.advance(1)
  expect(ran).toEqual([])
})

test('only an answered turn of the main conversation counts', LARGE, async ($, on) => {
  const { clock, ran } = engine(on, { tokens: 300_000 })

  await $.turn.complete({ ...done, agentId: 'a1' })
  await $.turn.complete({ ...done, reason: 'aborted', isAborted: true })
  await $.turn.complete({ ...done, reason: 'error' })
  await clock.advance(1)
  expect(ran).toEqual([])
})

test('a new message during the note keeps the session, and it is not tried again', LARGE, async ($, on) => {
  const { clock, ran } = engine(on, { tokens: 300_000 })

  await $.turn.complete(done)
  await clock.advance(1)
  await $.tool.call(write)
  await $.prompt.submit(prompt)
  await $.turn.complete(done)
  await clock.advance(1)
  await $.turn.complete(done)
  await clock.advance(1)
  expect(ran).toEqual([HANDOFF])
})

test('a message sent as the turn ends comes first', LARGE, async ($, on) => {
  const { clock, ran } = engine(on, { tokens: 300_000 })

  await $.turn.complete(done)
  await $.prompt.submit(prompt)
  await clock.advance(1)
  expect(ran).toEqual([])
})

test('a draft or a background agent puts it off to a later turn', LARGE, async ($, on) => {
  const { clock, ran, live } = engine(on, { tokens: 300_000, draft: 'wait' })

  await $.turn.complete(done)
  await clock.advance(1)
  live.draft = ''
  live.status = 'busy'
  await $.turn.complete(done)
  await clock.advance(1)
  expect(ran).toEqual([])

  live.status = 'idle'
  await $.turn.complete(done)
  await clock.advance(1)
  expect(ran).toEqual([HANDOFF])
})

test('a session resumed after its handoff is left alone, a new one is not', LARGE, async ($, on) => {
  const { clock, ran, live } = engine(on, { tokens: 300_000, stored: { 'context:s1': true } })

  await $.turn.complete(done)
  await clock.advance(1)
  expect(ran).toEqual([])

  live.session = 's2'
  await $.turn.complete(done)
  await clock.advance(1)
  expect(ran).toEqual([HANDOFF])
})

test('a session with nobody to see it, like claude -p, is left alone', LARGE, async ($, on) => {
  const { clock, ran } = engine(on, { tokens: 300_000, surfaces: [] })

  await $.turn.complete(done)
  await clock.advance(1)
  expect(ran).toEqual([])
})

test('a handoff the person types over the threshold does not clear', LARGE, async ($, on) => {
  const { clock, ran } = engine(on, { tokens: 300_000, stored: { 'context:s1': true } })

  await $.command.run(handoff({ kind: 'composer' }))
  await $.tool.call(write)
  await $.turn.complete(done)
  await clock.advance(1)
  expect(ran).toEqual([HANDOFF])
})
