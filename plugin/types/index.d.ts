// The warden integration contract. A host mod that shows warden as a tab calls
// `Promise.resolve().then(() => $.warden.status({})).catch(() => null)` while drawing and shows the
// tab only when that is not null (where warden is not loaded the call throws), and calls
// `$.warden.move()` / `$.warden.autoStart()` the same way from its own button handlers.

/** Where an item is exposed. `off`: an installed plugin that is disabled and not behind warden. */
export type WardenPlace = 'native' | 'warden' | 'hidden' | 'off'

/** One plugin, skill or MCP server, as `warden status` lists it. */
export type WardenItem = {
  kind: 'plugin' | 'skill' | 'mcp'
  name: string
  state: WardenPlace
  /** A skill's plugin key (`name@marketplace`), null for a personal or registered skill. */
  plugin?: string | null
  /** The name warden resolves a skill by: `plugin:name` or the bare name. */
  ref?: string
  /** The migration that put the item behind warden: what moving it back to native restores. */
  migration?: string | null
  auto_start?: boolean
  skills_only?: boolean
  description?: string
  /** A skill that is a step of a workflow: that workflow's ref. Hidden from the / menu, still runs. */
  workflow?: string | null
  /** A workflow's steps, by ref. */
  children?: string[]
}

/** The whole listing, or `error` when the warden command could not run. */
export type WardenStatus = { registry: string; items: WardenItem[]; error?: string }

/** What a change answers: `ok`, and one line to show the person. */
export type WardenOutcome = { ok: boolean; message: string }

export type Warden = {
  /** The listing; cached until a change or `{ refresh: true }`. */
  status: (input: { refresh?: boolean }) => Promise<WardenStatus>
  /**
   * Moves one item: native -> warden migrates it, warden -> native restores its migration,
   * warden <-> hidden hides or shows a skill in search and route.
   */
  move: (input: { kind: WardenItem['kind']; name: string; to: WardenPlace }) => Promise<WardenOutcome>
  /**
   * Makes skill `ref` a step of workflow `workflow` (a skill's ref), or of none with null. A step is
   * kept out of the / menu and out of warden's search and route; it still runs when the workflow loads it.
   */
  group: (input: { ref: string; workflow: string | null }) => Promise<WardenOutcome>
  /** Loads a warden skill at every session start, or stops that. */
  autoStart: (input: { ref: string; on: boolean }) => Promise<WardenOutcome>
}

declare module 'claude-code' {
  interface EngineInterface {
    warden: Warden
  }
  interface PluginState {
    warden: {
      /** Bumped after each change, so every drawing that reads it lists again. */
      rev: number
      /** The pane's filter: plugins, skills or mcp. */
      tab: string
      /** The item a change is running for, so its row shows it. */
      busy: string
    }
  }
}
