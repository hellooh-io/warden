import { atom, read, update } from 'claude-code'
import type { Elements, EngineInterface, Register } from 'claude-code'

import type { Warden, WardenItem, WardenOutcome, WardenPlace, WardenStatus, WardenSuggestion } from '../types'

const PANE = 'warden'
const rev = atom({ plugin: 'warden', key: 'rev' } as const, 0)
const tab = atom({ plugin: 'warden', key: 'tab' } as const, 'plugins')
const busy = atom({ plugin: 'warden', key: 'busy' } as const, '')
const TABS = [
  ['plugins', 'Plugins'],
  ['skills', 'Skills'],
  ['mcp', 'MCP servers'],
] as const
const bare = (r: string) => r.split(':').pop() ?? r
const PLACE_LABEL: Record<WardenPlace, string> = { native: 'Native', warden: 'Warden', hidden: 'Hidden', off: 'Off' }
const PLACE_HINT: Record<WardenPlace, string> = {
  native: 'Claude Code loads it every session',
  warden: 'behind warden: found through search and route',
  hidden: 'behind warden, out of search and route; use_skill still loads it',
  off: 'installed but disabled',
}

type Run = (args: string[]) => Promise<{ ok: boolean; out: string }>

/**
 * The places a row's picker offers, in order: a plugin can also be Off, a skill Hidden. A plugin's
 * skill offers all three, and Native or Warden moves its whole plugin.
 */
export function choicesFor(item: WardenItem): WardenPlace[] {
  if (item.kind === 'plugin') return ['off', 'native', 'warden']
  if (item.kind === 'mcp') return ['native', 'warden']
  return ['native', 'warden', 'hidden']
}

/** The CLI calls that move `item` to `to`, or a reason it cannot move. A step led by `@claude` runs the claude CLI. */
export function planMove(item: WardenItem, to: WardenPlace, owner?: WardenItem): string[][] | string {
  if (item.state === to) return []
  const migrate = () => [['migrate', item.kind === 'plugin' ? '--plugins' : item.kind === 'mcp' ? '--mcp' : '--skills', item.name, '--apply']]
  const restore = () => {
    if (!item.migration) return `${item.name} was added to warden by hand; remove it from the registry to go native`
    return [['restore', '--id', item.migration]]
  }
  if (item.kind === 'plugin') {
    if (to === 'off') {
      const back = item.state === 'warden' ? restore() : []
      return typeof back === 'string' ? back : [...back, ['@claude', 'plugin', 'disable', item.name]]
    }
    if (to === 'hidden') return 'a plugin is switched off, not hidden'
    const enable = item.state === 'off' ? [['@claude', 'plugin', 'enable', item.name]] : []
    if (to === 'native') return item.state === 'off' ? enable : restore()
    return [...enable, ...migrate()]
  }
  if (to === 'off') return 'only plugins switch off'
  if (item.kind === 'mcp') return to === 'native' ? restore() : to === 'warden' ? migrate() : 'an MCP server cannot be hidden'
  if (item.plugin) {
    // A plugin's skill moves with its plugin (`owner`): Warden or Native moves the whole plugin.
    const ref = item.ref ?? item.name
    if (item.state === 'native' || to === 'native') {
      if (!owner) return `warden does not list the plugin ${item.plugin}`
      const moved = planMove(owner, to === 'native' ? 'native' : 'warden')
      if (typeof moved === 'string') return moved
      if (to === 'native') return item.state === 'hidden' ? [['unhide', ref], ...moved] : moved
      return to === 'hidden' ? [...moved, ['hide', ref]] : moved
    }
    return [[to === 'hidden' ? 'hide' : 'unhide', ref]]
  }
  const ref = item.ref ?? item.name
  if (item.state === 'native') return to === 'hidden' ? [...migrate(), ['hide', ref]] : migrate()
  if (to === 'native') {
    const back = restore()
    return typeof back === 'string' || item.state !== 'hidden' ? back : [['unhide', ref], ...back]
  }
  return [[to === 'hidden' ? 'hide' : 'unhide', ref]]
}

// One cache for every plugin's $.warden, so a move from a host tab shows in warden's pane too.
let cache: WardenStatus | null = null
let inflight: Promise<WardenStatus> | null = null
let suggested: WardenSuggestion[] | null = null
// The host panes that asked for warden's view (`$.warden.host`), each with the plugins its own cards show.
const hosts = new Map<string, string[]>()

function makeWarden(run: Run): Warden {
  const status: Warden['status'] = async ({ refresh }) => {
    if (cache && !refresh) return cache
    // Many callers at once (the / menu asks per command) share one run.
    if (!inflight || refresh) inflight = load().finally(() => (inflight = null))
    return inflight
  }
  const load = async (): Promise<WardenStatus> => {
    const r = await run(['status'])
    try {
      cache = r.ok ? (JSON.parse(r.out) as WardenStatus) : { registry: '', items: [], error: r.out.trim() || 'warden status failed' }
    } catch {
      cache = { registry: '', items: [], error: 'warden status printed something that is not JSON' }
    }
    return cache
  }
  const apply = async (steps: string[][] | string, done: string): Promise<WardenOutcome> => {
    if (typeof steps === 'string') return { ok: false, message: steps }
    for (const step of steps) {
      const r = await run(step)
      if (!r.ok) {
        cache = null
        return { ok: false, message: r.out.trim().split('\n').pop() || `warden ${step[0]} failed` }
      }
    }
    // Reload now, so hooks that read the cache (the / menu) see the change before the next redraw.
    cache = null
    await status({ refresh: true }).catch(() => undefined)
    return { ok: true, message: done }
  }
  return {
    status,
    move: async ({ kind, name, to }) => {
      const item = (await status({})).items.find(i => i.kind === kind && i.name === name)
      if (!item) return { ok: false, message: `warden does not list ${kind} ${name}` }
      const owner = item.plugin ? (await status({})).items.find(i => i.kind === 'plugin' && i.name === item.plugin) : undefined
      const movesPlugin = !!owner && (item.state === 'native' || to === 'native')
      const note = item.kind !== 'skill' || movesPlugin ? '; run /reload-plugins or restart Claude Code to apply' : ''
      if (movesPlugin && owner) {
        const siblings = (await status({})).items.filter(i => i.kind === 'skill' && i.plugin === owner.name).length
        return apply(planMove(item, to, owner), `${name}: ${PLACE_LABEL[to]}; moved all ${siblings} ${owner.name.split('@')[0]} skills with it${note}`)
      }
      if (to === 'native' && item.migration) {
        // restore undoes the whole migration: say what else goes back with it.
        const others = (await status({})).items.filter(i => i !== item && i.kind !== 'skill' && i.migration === item.migration)
        if (others.length) {
          const r = await apply(planMove(item, to), '')
          return r.ok ? { ok: true, message: `${name} and ${others.map(o => o.name).join(', ')} (one migration): Native${note}` } : r
        }
      }
      return apply(planMove(item, to), `${name}: ${PLACE_LABEL[to]}${note}`)
    },
    setSteps: async ({ workflow, steps }) =>
      apply(
        [steps.length ? ['workflow', 'set', workflow, ...steps] : ['workflow', 'remove', workflow]],
        steps.length ? `${bare(workflow)}: ${steps.length} step${steps.length === 1 ? '' : 's'}, kept out of context` : `${bare(workflow)} is no longer a workflow`,
      ),
    applyMenu: async () => {
      const r = await run(['menu', 'apply'])
      return { ok: r.ok, message: r.out.trim().split('\n').pop() ?? '' }
    },
    setKind: async ({ workflow, kind }) =>
      apply([['workflow', 'kind', workflow, kind]], `${bare(workflow)}: ${kind === 'router' ? 'runs one of its steps' : 'runs its steps in order'}`),
    menu: async ({ ref, show }) =>
      apply([['menu', show === null ? 'reset' : show ? 'show' : 'hide', ref]], `${bare(ref)}: ${show === null ? 'default' : show ? 'shown' : 'hidden'} in the / menu`),
    suggest: async ({ refresh }) => {
      if (suggested && !refresh) return suggested
      const r = await run(['workflow', 'suggest'])
      try {
        const found = r.ok ? ((JSON.parse(r.out) as { suggestions: WardenSuggestion[] }).suggestions ?? []) : []
        suggested = found
          .map(f => ({ ...f, recommended: f.steps.some(c => bare(c).startsWith(`${bare(f.workflow)}-`)) }))
          .sort((x, y) => Number(y.recommended) - Number(x.recommended) || y.steps.length - x.steps.length)
      } catch {
        suggested = []
      }
      return suggested
    },
    autoStart: async ({ ref, on }) =>
      apply([['auto-start', on ? 'add' : 'remove', ref]], `${ref}: ${on ? 'loads at every session start' : 'loads on demand'}`),
    host: async ({ requestId, shown }) => {
      hosts.set(requestId, shown ?? [])
    },
  }
}

export const register: Register = (on, options) => {
  const argv = String(options.command ?? 'warden').trim().split(/\s+/)
  const pythonPath = String(options.pythonPath ?? '')

  on('engine.create', async ($, e, next) => {
    const beneath = await next(e)
    const root = beneath.plugin.root
    const attempt = (cmd: string[], args: string[], path: string) =>
      beneath.process
        .run([...cmd, ...args], { timeoutMs: 120_000, env: path ? { PYTHONPATH: path } : {} })
        .catch((err: unknown) => ({ exitCode: 127, stdout: '', stderr: `could not run ${cmd.join(' ')}: ${String(err)}` }))
    // With no warden on PATH and no PYTHONPATH set, run the checkout this mod ships in (plugin/..),
    // through any symlink the mods folder holds.
    let found: Promise<string> | null = null
    const checkout = () =>
      (found ??= beneath.process
        .run(['/bin/sh', '-c', 'cd -P "$0" && cd .. && pwd -P', root])
        .then(r => r.stdout.trim())
        .catch(() => ''))
    const run: Run = async args => {
      if (args[0] === '@claude') {
        const c = await attempt(['claude'], args.slice(1), '')
        return { ok: c.exitCode === 0, out: c.exitCode === 0 ? c.stdout : `${c.stderr}\n${c.stdout}` }
      }
      let r = await attempt(argv, args, pythonPath)
      if (r.exitCode === 127 && /ENOENT|not found/.test(r.stderr) && !pythonPath) {
        const repo = await checkout()
        if (repo) r = await attempt(['python3', '-m', 'warden'], args, repo)
      }
      return { ok: r.exitCode === 0, out: r.exitCode === 0 ? r.stdout : `${r.stderr}\n${r.stdout}` }
    }
    return { ...beneath, warden: makeWarden(run) }
  })

  on('session.start', async ($, e, next) => {
    await $.command.register({ name: 'warden', description: 'Choose where each plugin, skill and MCP server is exposed' })
    // Load the listing once, then have the / menu ask again, so hidden steps leave it at once.
    void $.warden.status({}).then(() => $.ui.invalidate('command.describe')).catch(() => undefined)
    // Reapply the skills' own `user-invocable: false` (a plugin update rewrites them); say so only when it changed files.
    void $.warden
      .applyMenu({})
      .then(r => r.ok && !r.message.includes('updated 0') && $.ui.toast(`warden ${r.message}`))
      .catch(() => undefined)
    return next(e)
  })

  // A workflow's steps stay out of the / menu; typed in full or loaded by the workflow, they still run.
  on('command.describe', async ($, e, next) => {
    const r = await next(e)
    // The cached listing only: a run per command would outlast the hook's budget and hide nothing.
    const hidden = (cache?.items ?? []).some(i => i.kind === 'skill' && i.in_menu === false && (i.ref ?? i.name) === e.command)
    return hidden ? { ...r, isHidden: true } : r
  })

  // A workflow's steps leave the skill listing the model reads, which is what saves context; the Skill
  // tool still loads one by name when its workflow says to.
  on('prompt.attachment', { type: 'skill_listing' }, async ($, e, next) => {
    const steps = await workflowSteps($)
    if (steps.size === 0) return next(e)
    const kept = e.text.split('\n').filter(line => {
      const m = /^\s*-\s+([^\s:]+(?::[^\s:]+)?)\s*:/.exec(line)
      return !(m && m[1] && steps.has(m[1]))
    })
    return next({ ...e, text: kept.join('\n') })
  })

  // A workflow skill, when it loads, names its steps with what each does, so Claude loads the right one
  // by name with the Skill tool even though the steps are out of its skill list.
  on('skill.prompt', async ($, e, next) => {
    const status = await $.warden.status({}).catch(() => null)
    const skills = (status?.items ?? []).filter(i => i.kind === 'skill')
    const flow = skills.find(i => i.children?.length && (i.ref === e.skill || i.name === e.skill))
    if (!flow) return next(e)
    const lines = (flow.children ?? []).map(c => {
      const step = skills.find(i => i.ref === c)
      return `- ${c}${step?.description ? `: ${step.description.slice(0, 200)}` : ''}`
    })
    const note = `\n\nThis is a warden workflow. Its steps are not in your skill list; when these instructions call for one, load it by this exact name with the Skill tool:\n${lines.join('\n')}`
    return next({ ...e, text: e.text + note })
  })

  on('command.run', { command: 'warden' }, async $ => {
    await update($, rev, n => n + 1)
    await $.ui.open({ id: PANE, title: 'warden' })
    return { text: 'warden is open beside the chat.', isTextDisplayOnly: true as const }
  })

  // The host standard: a plugin's pane draws `<Box key="warden-slot">{await next(e)}</Box>` and warden is
  // drawn in it, whichever of the two hooks runs first. Above the host, warden finds the slot in the host's
  // tree and fills it. Beneath it, the host's `next(e)` reaches warden with nothing beneath but the engine's
  // own node (a pane's owner never asks beneath otherwise), and warden answers its view for the slot.
  on('ui.render', { component: 'Pane', plugin: '*' }, async ($, e, next) => {
    const tree = await next(e)
    if (e.plugin === 'warden') return tree
    const slot = findSlot(tree)
    const shown = hosts.get(e.requestId)
    // Beneath the host, answer only a pane that asked (`$.warden.host`); any other pane's `next` is left alone.
    const asked = shown !== undefined && (tree as { type?: string } | null)?.type === 'engine'
    if (!slot && !asked) return tree
    const resolved = $.ui.resolve(e)
    const { Box, Text, Button, Select, Input, Markdown } = resolved
    const Svg = e.surface !== 'terminal' && 'Svg' in resolved ? (resolved.Svg as SvgEl) : undefined
    const view = await wardenView($, { Box, Text, Button, Select, Input, Markdown, Svg }, { plugin: e.plugin, shown: shown ?? [] })
    if (!slot) return view
    slot.children = [view]
    return tree
  })

  on('ui.render', { component: 'Pane', requestId: PANE }, async ($, e) => {
    const resolved = $.ui.resolve(e)
    const { Box, Text, Button, Select, Input, Markdown } = resolved
    const Svg = e.surface !== 'terminal' && 'Svg' in resolved ? (resolved.Svg as SvgEl) : undefined
    return (
      <Box flexDirection="column" gap={1} width={e.props.bodyColumns} paddingX={2} paddingY={1}>
        {await wardenView($, { Box, Text, Button, Select, Input, Markdown, Svg })}
      </Box>
    )
  })
}

/** The Box a host keyed `warden-slot`, anywhere in its tree. */
function findSlot(node: unknown): { children?: unknown[] } | null {
  if (!node || typeof node !== 'object') return null
  const n = node as { type?: string; props?: { key?: string }; key?: string; children?: unknown[] }
  if (n.key === 'warden-slot' || n.props?.key === 'warden-slot') return n
  for (const c of n.children ?? []) {
    const hit = findSlot(c)
    if (hit) return hit
  }
  return null
}

// Native controls only: the desktop app draws Button and Select as its own macOS controls.
type SvgEl = Elements['desktop']['Svg']
type Els = Pick<ReturnType<EngineInterface['ui']['resolve']>, 'Box' | 'Text' | 'Button' | 'Select' | 'Input' | 'Markdown'> & { Svg?: SvgEl }

async function moveFromPane($: EngineInterface, item: WardenItem, to: WardenPlace) {
  await update($, busy, () => `${item.kind}:${item.name}`)
  const r = await $.warden.move({ kind: item.kind, name: item.name, to })
  await update($, busy, () => '')
  await update($, rev, n => n + 1)
  $.ui.toast(r.message)
}

/** The commands a workflow's steps answer to: `plugin:name` for a plugin's skill, the bare name otherwise. */
async function workflowSteps($: EngineInterface): Promise<Set<string>> {
  const status = await $.warden.status({}).catch(() => null)
  return new Set((status?.items ?? []).filter(i => i.kind === 'skill' && i.workflows?.length).map(i => i.ref ?? i.name))
}

const refOf = (i: WardenItem) => i.ref ?? i.name

async function menuFromPane($: EngineInterface, item: WardenItem, show: boolean) {
  // Back to the default when the pick is what the default would be.
  const fallback = !item.workflows?.length
  const r = await $.warden.menu({ ref: refOf(item), show: show === fallback ? null : show })
  await update($, rev, n => n + 1)
  $.ui.invalidate('command.describe')
  $.ui.toast(r.message)
}

async function toggleAutoStart($: EngineInterface, item: WardenItem) {
  const r = await $.warden.autoStart({ ref: item.ref ?? item.name, on: !item.auto_start })
  await update($, rev, n => n + 1)
  $.ui.toast(r.message)
}

const SHORT_HINT: Record<WardenPlace, string> = {
  native: 'Loads every session',
  warden: 'Loads on demand through warden',
  hidden: 'Hidden from search; loads by name',
  off: 'Turned off',
}

/** `claude-security@claude-plugins-official` as a title and a quiet source line. */
const titleOf = (item: WardenItem) => {
  const [name, source] = item.kind === 'plugin' ? item.name.split('@') : [item.name, undefined]
  return { name: name ?? item.name, source }
}

/** The view warden's pane draws. A host draws its own tab from `$.warden` (see types/index.d.ts). */
/** `host`: the pane drawing warden in its slot, and the plugins its own cards already show (left out here). */
export async function wardenView($: EngineInterface, els: Els, host?: { plugin?: string; shown: string[] }) {
  const { Box, Text, Button } = els
  const seen = await read($, rev)
  const status = await $.warden.status({ refresh: seen !== lastRev })
  lastRev = seen
  if (status.error)
    return (
      <Box flexDirection="column" gap={1}>
        <Text size="title" weight="bold">Warden</Text>
        <Text weight="semibold">warden could not run</Text>
        <Text size="footnote" dimColor wrap="wrap">{status.error}</Text>
        <Text size="footnote" dimColor wrap="wrap">Set the warden command in /config (Plugins, warden), or install warden with pip install.</Text>
      </Box>
    )
  const all = status.items
  const count = (k: WardenItem['kind']) => all.filter(i => i.kind === k).length
  const behind = all.filter(i => i.state === 'warden' || i.state === 'hidden').length
  const steps = all.filter(i => i.kind === 'skill' && i.workflows?.length).length
  const picked = (await read($, tab)) as (typeof TABS)[number][0]
  const body =
    picked === 'skills' ? await skillsView($, els, status)
    : await listView($, els, status, picked === 'mcp' ? 'mcp' : 'plugin', host)
  return (
    <Box flexDirection="column" gap={2}>
      <Box flexDirection="column">
        {!host && <Text size="title" weight="bold">Warden</Text>}
        <Text size="footnote" dimColor>
          {`${count('plugin')} plugins · ${count('skill')} skills · ${count('mcp')} servers · ${behind} behind warden · ${steps} workflow steps out of context`}
        </Text>
      </Box>
      <Box flexDirection="row" gap={1}>
        {TABS.map(([id, name]) => (
          <Button key={`tab-${id}`} label={name} variant={picked === id ? 'primary' : 'secondary'} onPress={() => openTab($, id)} />
        ))}
      </Box>
      {body}
      {!host && (
        <Text size="caption" dimColor wrap="wrap">
          {status.registry}
        </Text>
      )}
    </Box>
  )
}

/** Opens a tab; opening Settings counts as having seen what warden found. */
async function openTab($: EngineInterface, id: string) {
  await update($, tab, () => id)
}

/** One item's row: its name and a quiet line, `extra` controls, then its place picker. */
function itemRow($: EngineInterface, els: Els, item: WardenItem, running: string, opts: { depth?: number; title?: string; hint?: string; extra?: unknown; noPicker?: boolean } = {}) {
  const { Box, Text, Select } = els
  const isBusy = running === `${item.kind}:${item.name}` || running === `skill:${bare(item.ref ?? item.name)}`
  const choices = choicesFor(item)
  const { name, source } = titleOf(item)
  const depth = opts.depth ?? 0
  return (
    <Box key={`row-${item.kind}-${item.name}`} flexDirection="row" alignItems="center" gap={2} paddingLeft={depth * 3}>
      <Box flexDirection="column" flexGrow={1} flexShrink={1}>
        <Text weight="medium">{opts.title ?? (depth ? `↳ ${name}` : name)}</Text>
        <Text size="footnote" dimColor wrap="wrap">
          {[source, isBusy ? 'Updating...' : opts.hint ?? SHORT_HINT[item.state]].filter(Boolean).join('  ·  ')}
        </Text>
      </Box>
      {opts.extra ? <Box flexShrink={0} flexDirection="row" gap={1}>{opts.extra as never}</Box> : null}
      {!opts.noPicker && (
        <Box flexShrink={0}>
          {choices.length > 0 && !isBusy ? (
            <Select
              key={`place-${item.kind}-${item.name}`}
              options={choices.map(p => ({ value: p, label: PLACE_LABEL[p] }))}
              value={item.state}
              onSelect={v => v !== item.state && moveFromPane($, item, v as WardenPlace)}
            />
          ) : (
            <Text dimColor>{isBusy ? '...' : PLACE_LABEL[item.state]}</Text>
          )}
        </Box>
      )}
    </Box>
  )
}

const card = (els: Els, key: string, title: string, children: unknown[]) => {
  const { Box, Text } = els
  return (
    <Box key={`card-${key}`} flexDirection="column" gap={1}>
      {title !== '' && (
        <Text size="caption" dimColor weight="medium">
          {title.toUpperCase()}
        </Text>
      )}
      <Box flexDirection="column" gap={1} borderStyle="round" borderColor="inactive" paddingX={2} paddingY={1}>
        {children as never}
      </Box>
    </Box>
  )
}

/** Plugins or MCP servers: one card of rows. */
async function listView($: EngineInterface, els: Els, status: WardenStatus, kind: WardenItem['kind'], host?: { plugin?: string; shown: string[] }) {
  const running = await read($, busy)
  const items = status.items.filter(i => i.kind === kind && !(kind === 'plugin' && host?.shown.includes(i.name)))
  if (items.length === 0) return <els.Text dimColor>Nothing here.</els.Text>
  // warden, and the plugin drawing it, stay native: moving either would take this view away.
  const keep = (i: WardenItem) => i.kind === 'plugin' && [PANE, host?.plugin].includes(bare(i.name.split('@')[0] ?? ''))
  return card(els, '', '', items.map(i => itemRow($, els, i, running, keep(i) ? { noPicker: true, hint: 'Native · runs this view' } : {})))
}

/** The first sentence of a description, for a quiet one-line subtitle. */
const firstSentence = (text = '') => {
  const t = text.replace(/\s+/g, ' ').trim()
  const end = t.search(/[.!?](\s|$)/)
  const one = end === -1 ? t : t.slice(0, end + 1)
  return one.length > 110 ? `${one.slice(0, 107)}...` : one
}

/** Skills: whether each one shows in the / menu (a workflow's step hides unless you show it). */
async function skillsView($: EngineInterface, els: Els, status: WardenStatus) {
  const { Box, Text, Button } = els
  const running = await read($, busy)
  const skills = status.items.filter(i => i.kind === 'skill')
  const groups = new Map<string, WardenItem[]>()
  for (const s of skills) {
    const g = s.plugin ? s.plugin.split('@')[0] ?? s.plugin : 'Personal'
    groups.set(g, [...(groups.get(g) ?? []), s])
  }
  return (
    <Box flexDirection="column" gap={2}>
      <Text size="footnote" dimColor wrap="wrap">
        Choose which skills appear when you type / in the prompt. A hidden skill still works: Claude and its workflow can load it.
      </Text>
      {[...groups].map(([g, list]) =>
        card(els, `menu-${g}`, g, list.map(i => itemRow($, els, i, running, {
          hint: i.workflows?.length ? `Step of ${i.workflows.map(bare).join(', ')}` : firstSentence(i.description) || ' ',
          noPicker: true,
          extra: (
            <Button
              key={`menu-${refOf(i)}`}
              label={i.in_menu === false ? 'Hidden' : 'Shown'}
              variant={i.in_menu === false ? 'secondary' : 'primary'}
              onPress={() => menuFromPane($, i, i.in_menu === false)}
            />
          ),
        }))),
      )}
    </Box>
  )
}

// shortcut: module-level, so a reload lists once more; fine, since a listing is cheap to redo.
let lastRev = -1
