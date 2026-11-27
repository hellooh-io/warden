// The warden host standard. Any plugin's pane becomes a place warden manages plugins, skills and MCP
// servers. In its Pane hook (taking `next`), where warden should go, the host asks and leaves a slot:
//
//   await Promise.resolve().then(() => $.warden.host({ requestId: e.requestId, shown })).catch(() => null)
//   <Box key="warden-slot">{await next(e)}</Box>
//
// warden's `ui.render` hook on every Pane draws its own view there, above the host's hook (it fills the
// Box) or beneath it (it answers that `next`, for a pane that asked). The view's controls stay warden's;
// warden and the host plugin stay native in it, and plugins in `shown` are left to the host's own cards.
// Where warden is not loaded the `$.warden` call throws, so test it the same way and draw the slot only
// when it did not. A host needs no `dependencies` entry.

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
  /** The workflows a skill is a step of (one skill may serve several), by ref. A step leaves the model's skill list. */
  workflows?: string[]
  /** Whether the skill shows in the / menu: hidden by default for a step, else shown, unless set. */
  in_menu?: boolean
  /** A workflow's steps, by ref. */
  children?: string[]
  /** A workflow's kind: `one` runs one of its steps (a router), `all` runs them in order. */
  runs?: 'one' | 'all'
}

/** A workflow `warden workflow suggest` found. `recommended`: its steps share its name, as a router's do. */
export type WardenSuggestion = { workflow: string; steps: string[]; description?: string; recommended?: boolean }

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
   * Sets workflow `workflow`'s steps (skill refs; a workflow may be a step of another). No steps removes
   * it. Steps leave the model's skill listing and the / menu, and warden's search and route; they still
   * load by name when their workflow calls them.
   */
  setSteps: (input: { workflow: string; steps: string[] }) => Promise<WardenOutcome>
  /** Shows a skill in the / menu, hides it, or (null) goes back to the default. */
  menu: (input: { ref: string; show: boolean | null }) => Promise<WardenOutcome>
  /**
   * Writes `user-invocable: false` into each hidden skill's SKILL.md (and removes warden's own line from a
   * shown one), so Claude Code's / menu leaves it out. Run at session start, since a plugin update rewrites its files.
   */
  applyMenu: (input: Record<string, never>) => Promise<WardenOutcome>
  /** Makes a workflow a router (runs one of its steps) or a sequence (runs them in order). */
  setKind: (input: { workflow: string; kind: 'router' | 'sequence' }) => Promise<WardenOutcome>
  /** Workflows the skills imply (a skill whose SKILL.md names others), with `recommended` on the routers. */
  suggest: (input: { refresh?: boolean }) => Promise<WardenSuggestion[]>
  /** Loads a warden skill at every session start, or stops that. */
  autoStart: (input: { ref: string; on: boolean }) => Promise<WardenOutcome>
  /**
   * Asks for warden's view in pane `requestId`'s `warden-slot` (call it while drawing, before `next(e)`).
   * `shown`: plugin keys (`name@marketplace`) the host's own cards already draw, which warden leaves out.
   */
  host: (input: { requestId: string; shown?: string[] }) => Promise<void>
}

declare module 'claude-code' {
  interface EngineInterface {
    warden: Warden
  }
  interface PluginState {
    warden: {
      /** Bumped after each change, so every drawing that reads it lists again. */
      rev: number
      /** The pane's tab: plugins, skills or mcp. */
      tab: string
      /** The item a change is running for, so its row shows it. */
      busy: string
    }
  }
}
