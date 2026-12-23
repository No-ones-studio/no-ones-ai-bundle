import type { EngineInterface, PromptOrigin, Register } from 'claude-code'

// Companion to obie/auto-handoff, which only writes the note. Once an idle
// handoff is written, this runs /clear, so the person comes back to a new
// session, and attaches the note's path to their first prompt there. No turn
// runs until then: a resume at idle time would pay for a cache that expires
// before anyone returns. The old session stays available in /resume.

const HANDOFF_FILE = /(^|[\\/])docs[\\/]handoffs[\\/][^\\/]+\.md$/
const PERSON: ReadonlySet<PromptOrigin['kind']> = new Set(['composer', 'bridge', 'sdk'])

// ponytail: module variables outlive /clear but not a plugin reload or quitting
// Claude Code; use $.store if a handoff must follow the person across restarts.
let isIdleHandoff = false
let isMoving = false
let written: string | null = null
let pending: string | null = null

function reset() {
  isIdleHandoff = false
  isMoving = false
  written = null
  pending = null
}

async function move($: EngineInterface, path: string) {
  try {
    const { text } = await $.prompt.read()
    const { state } = await $.session.info()

    if (!isMoving) return

    if (text.trim() !== '' || state?.status !== 'idle') {
      $.ui.toast(`handoff saved to ${path}; staying here, the session is in use`)
      return
    }

    await $.command.run({ command: 'clear' })
    // After the clear: its own session.end resets everything.
    pending = path
    $.ui.toast(`new session; your next message continues from ${path}`)
  } catch (error) {
    const reason = error instanceof Error ? error.message : String(error)
    $.ui.toast(`handoff saved to ${path}, but could not start a new session: ${reason}`)
  } finally {
    isMoving = false
  }
}

export const register: Register = on => {
  on('command.run', { command: 'auto-handoff:handoff' }, ($, e, next) => {
    // Only the idle timer's run moves; a handoff typed by the person does not.
    isIdleHandoff = e.origin.kind === 'plugin' && e.origin.name === 'auto-handoff'
    written = null

    return next(e)
  })

  on('tool.call', { tool: 'Write' }, async ($, e, next) => {
    const result = await next(e)
    const isWritten = result.deny === undefined && result.isError !== true

    if (isIdleHandoff && isWritten && HANDOFF_FILE.test(e.file_path)) {
      written = e.file_path
    }

    return result
  })

  on('turn.complete', ($, e, next) => {
    if (e.agentId === undefined && isIdleHandoff) {
      isIdleHandoff = false

      if (e.reason === 'answer' && written !== null) {
        const path = written
        isMoving = true
        // The engine refuses a command run from inside a hook it waits on.
        $.clock.after(0, () => void move($, path))
      }
    }

    return next(e)
  })

  on('prompt.submit', ($, e, next) => {
    if (!PERSON.has(e.origin.kind)) return next(e)

    // The person is back: whatever was under way, do not clear under them.
    isIdleHandoff = false
    isMoving = false

    if (pending === null || e.command !== undefined) return next(e)

    const note = `This session continues earlier work that was cleared after an idle break. Before answering, read the handoff at ${pending}, then handle the message with that context. If the message is clearly unrelated, ignore the handoff.`
    pending = null

    return next({ ...e, context: [...(e.context ?? []), note] })
  })

  on('session.end', ($, e, next) => {
    reset()

    return next(e)
  })
}
