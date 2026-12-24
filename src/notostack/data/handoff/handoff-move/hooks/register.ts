import type { EngineInterface, PromptOrigin, Register } from 'claude-code'

// Companion to obie/auto-handoff, which only writes the note. Once an idle
// handoff is written, this runs /clear, so the person comes back to a new
// session, and attaches the note's path to their first prompt there. No turn
// runs until then: a resume at idle time would pay for a cache that expires
// before anyone returns. The old session stays available in /resume.
//
// With the context_tokens option set (it is not by default) it also starts that
// handoff itself, once per session, when a turn ends with that much context.

const HANDOFF = 'auto-handoff:handoff'
const HANDOFF_FILE = /(^|[\\/])docs[\\/]handoffs[\\/][^\\/]+\.md$/
const PERSON: ReadonlySet<PromptOrigin['kind']> = new Set(['composer', 'bridge', 'sdk'])

// Module variables outlive /clear but not the process, and the desktop app stops
// the process of an idle session: the note's path is also in $.store until used.
let isAutoHandoff = false
let isStarting = false
let isMoving = false
let written: string | null = null
let pending: string | null = null

function reset() {
  isAutoHandoff = false
  isStarting = false
  isMoving = false
  written = null
  pending = null
}

const noteKey = async ($: EngineInterface) => `note:${await $.session.id()}`

async function keep($: EngineInterface, path: string) {
  try {
    await $.store.set(await noteKey($), path)
  } catch {
    // Still in memory, which is enough while Claude Code keeps running.
  }
}

async function take($: EngineInterface) {
  const path = pending
  pending = null

  try {
    const key = await noteKey($)
    const kept = await $.store.get(key)

    if (typeof kept !== 'string') return path

    await $.store.delete(key)

    return path ?? kept
  } catch {
    return path
  }
}

async function isInUse($: EngineInterface) {
  const { text } = await $.prompt.read()
  const { state } = await $.session.info()

  return text.trim() !== '' || state?.status !== 'idle'
}

async function start($: EngineInterface, threshold: number) {
  try {
    const { context } = await $.session.usage()
    const tokens = context.tokens ?? 0

    if (tokens < threshold) return
    // `claude -p` draws nowhere: its one answer is all its caller wants.
    if ((await $.session.surfaces()).length === 0) return

    // Kept across restarts: a person who resumes the old session wants it back.
    const key = `context:${await $.session.id()}`

    if ((await $.store.get(key)) !== undefined) return
    if (await isInUse($)) return // the next turn's end tries again
    if (!isStarting) return

    await $.store.set(key, true)

    if (!isStarting) return

    // A plugin's own hooks do not hear the commands it runs.
    isAutoHandoff = true
    written = null
    $.ui.toast(`context at ${Math.round(tokens / 1000)}k tokens: writing a handoff, then a new session`)
    await $.command.run({ command: HANDOFF })
  } catch (error) {
    isAutoHandoff = false
    const reason = error instanceof Error ? error.message : String(error)
    $.ui.toast(`could not hand off on context size: ${reason}`)
  } finally {
    isStarting = false
  }
}

async function move($: EngineInterface, path: string) {
  try {
    const isBusy = await isInUse($)

    if (!isMoving) return

    if (isBusy) {
      $.ui.toast(`handoff saved to ${path}; staying here, the session is in use`)
      return
    }

    await $.command.run({ command: 'clear' })
    // After the clear: its own session.end resets everything.
    pending = path
    await keep($, path)
    $.ui.toast(`new session; your next message continues from ${path}`)
  } catch (error) {
    const reason = error instanceof Error ? error.message : String(error)
    $.ui.toast(`handoff saved to ${path}, but could not start a new session: ${reason}`)
  } finally {
    isMoving = false
  }
}

export const register: Register = (on, options) => {
  const threshold = Number(options.context_tokens)

  on('command.run', { command: HANDOFF }, ($, e, next) => {
    // Only the idle timer's run moves; a handoff typed by the person does not.
    isAutoHandoff = e.origin.kind === 'plugin' && e.origin.name === 'auto-handoff'
    written = null

    return next(e)
  })

  on('tool.call', { tool: 'Write' }, async ($, e, next) => {
    const result = await next(e)
    const isWritten = result.deny === undefined && result.isError !== true

    if (isAutoHandoff && isWritten && HANDOFF_FILE.test(e.file_path)) {
      written = e.file_path
    }

    return result
  })

  on('turn.complete', ($, e, next) => {
    if (e.agentId !== undefined) return next(e)

    if (isAutoHandoff) {
      isAutoHandoff = false

      if (e.reason === 'answer' && written !== null) {
        const path = written
        isMoving = true
        // The engine refuses a command run from inside a hook it waits on.
        $.clock.after(0, () => void move($, path))
      }
    } else if (threshold > 0 && e.reason === 'answer') {
      isStarting = true
      $.clock.after(0, () => void start($, threshold))
    }

    return next(e)
  })

  on('prompt.submit', async ($, e, next) => {
    if (!PERSON.has(e.origin.kind)) return next(e)

    // The person is back: whatever was under way, do not clear under them.
    isAutoHandoff = false
    isStarting = false
    isMoving = false

    if (e.command !== undefined) return next(e)

    const path = await take($)

    if (path === null) return next(e)

    const note = `This session continues earlier work that was cleared. Before answering, read the handoff at ${path}, then handle the message with that context. If the message is clearly unrelated, ignore the handoff.`

    return next({ ...e, context: [...(e.context ?? []), note] })
  })

  on('session.end', ($, e, next) => {
    reset()

    return next(e)
  })
}
