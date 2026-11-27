// The warden integration contract. A host mod that shows warden as a tab calls
// `Promise.resolve().then(() => $.warden.status({})).catch(() => null)` while drawing and shows the
// tab only when that is not null (where warden is not loaded the call throws), and calls
// `$.warden.move()` / `$.warden.autoStart()` / `$.warden.up()` / `$.warden.add()` the same way from its own
// button handlers. A move of a `required` item to Off or Warden answers ok: false.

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
  /** `repo`: the repo's `.warden/` declares it (or its plugin); `personal`: the person's own setup. */
  source?: 'repo' | 'personal'
  /** From the repo's `.warden/`: `required` items get no Off or Warden move in a UI; `other` when undeclared. */
  group?: 'required' | 'suggested' | 'other'
  /** The agents warden sets the item up for (`claude-code`, `codex`). */
  agents?: string[]
  /** A skill's place in the model's view: `listed`, `on-demand` (loaded by name only) or `hidden`. */
  visibility?: 'listed' | 'on-demand' | 'hidden'
}

/** A workflow `warden workflow suggest` found. `recommended`: its steps share its name, as a router's do. */
export type WardenSuggestion = { workflow: string; steps: string[]; description?: string; recommended?: boolean }

/** The whole listing, or `error` when the warden command could not run. */
export type WardenStatus = {
  registry: string
  /** The repo whose `.warden/` is laid over the personal setup, or null outside one. */
  repo?: string | null
  items: WardenItem[]
  error?: string
}

/** What a change answers: `ok`, and one line to show the person. */
export type WardenOutcome = { ok: boolean; message: string }

/** What `up` and `add` answer: `plan` is warden up's output; `needsAllow` when the repo must be approved first. */
export type WardenUpOutcome = WardenOutcome & { plan?: string; needsAllow?: boolean }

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
  /**
   * Runs `warden up` in this session's repo, so every agent matches its `.warden/`. `allow` approves the repo's
   * `.warden/` as it is first; without it, a `.warden/` that installs or runs code answers `needsAllow` with the
   * plan, for the person to read. `check` changes nothing and says what would change.
   */
  up: (input: { allow?: boolean; check?: boolean }) => Promise<WardenUpOutcome>
  /** Declares a plugin in the repo's `.warden/warden.toml` (a + button), then runs `up`. */
  add: (input: { plugin: string; state?: 'native' | 'warden' | 'off'; group?: 'required' | 'suggested' }) => Promise<WardenUpOutcome>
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
      /** The pane's tab: plugins, skills or mcp. */
      tab: string
      /** The item a change is running for, so its row shows it. */
      busy: string
    }
  }
}
