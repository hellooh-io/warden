import { atom, read, update } from 'claude-code'
import type { Elements, EngineInterface, Register } from 'claude-code'

import type { Warden, WardenItem, WardenOutcome, WardenPlace, WardenStatus, WardenSuggestion } from '../types'

const PANE = 'warden'
const rev = atom({ plugin: 'warden', key: 'rev' } as const, 0)
const tab = atom({ plugin: 'warden', key: 'tab' } as const, 'plugins')
const busy = atom({ plugin: 'warden', key: 'busy' } as const, '')
const editing = atom({ plugin: 'warden', key: 'editing' } as const, '')
const making = atom({ plugin: 'warden', key: 'making' } as const, false)
const looked = atom({ plugin: 'warden', key: 'looked' } as const, false)
// The Workflows tab: the workflow open and the ones drilled through to reach it ('new' for the New page),
// whether its Mermaid is shown, Claude's draft, and whether Claude is drafting.
const trail = atom({ plugin: 'warden', key: 'trail' } as const, [])
const mermaidOpen = atom({ plugin: 'warden', key: 'mermaidOpen' } as const, false)
const draft = atom({ plugin: 'warden', key: 'draft' } as const, null)
const drafting = atom({ plugin: 'warden', key: 'drafting' } as const, false)

const TABS = [
  ['plugins', 'Plugins'],
  ['workflows', 'Workflows'],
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

async function setStepsFromPane($: EngineInterface, workflow: string, steps: string[]) {
  await update($, busy, () => `skill:${bare(workflow)}`)
  const r = await $.warden.setSteps({ workflow, steps })
  await update($, busy, () => '')
  await update($, rev, n => n + 1)
  $.ui.invalidate('command.describe')
  $.ui.toast(r.message)
}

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
export async function wardenView($: EngineInterface, els: Els) {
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
    picked === 'workflows' ? await workflowsView($, els, status)
    : picked === 'skills' ? await skillsView($, els, status)
    : await listView($, els, status, picked === 'mcp' ? 'mcp' : 'plugin')
  return (
    <Box flexDirection="column" gap={2}>
      <Box flexDirection="column">
        <Text size="title" weight="bold">Warden</Text>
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
      <Text size="caption" dimColor wrap="wrap">
        {status.registry}
      </Text>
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
async function listView($: EngineInterface, els: Els, status: WardenStatus, kind: WardenItem['kind']) {
  const running = await read($, busy)
  const items = status.items.filter(i => i.kind === kind)
  if (items.length === 0) return <els.Text dimColor>Nothing here.</els.Text>
  return card(els, '', '', items.map(i => itemRow($, els, i, running)))
}

type GNode = { ref: string; label: string; runs?: 'one' | 'all'; kids: GNode[] }
/** A laid-out piece of a left-to-right flowchart: size, its main line's height, and how to draw it. */
type Laid = { w: number; h: number; mid: number; draw: (x: number, y: number) => string }

const esc = (t: string) => t.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
const BOX_H = 44
const GAP = 40

/** A labelled box, wrapped onto two lines when long; `pill` for the start and end. */
function shape(label: string, kind: 'box' | 'pill'): Laid {
  const words = label.split(/(?<=-)/)
  const lines = label.length > 16 && words.length > 1 ? [words.slice(0, Math.ceil(words.length / 2)).join(''), words.slice(Math.ceil(words.length / 2)).join('')] : [label]
  const w = Math.max(kind === 'pill' ? 96 : 118, Math.max(...lines.map(l => l.length)) * 7.4 + 28)
  return {
    w,
    h: BOX_H,
    mid: BOX_H / 2,
    draw: (x, y) =>
      `<rect x="${x}" y="${y}" width="${w}" height="${BOX_H}" rx="${kind === 'pill' ? BOX_H / 2 : 6}" class="${kind}"/>` +
      lines.map((l, i) => `<text x="${x + w / 2}" y="${y + BOX_H / 2 + (i - (lines.length - 1) / 2) * 14}" class="label">${esc(l)}</text>`).join(''),
  }
}

const arrow = (x1: number, y1: number, x2: number, y2: number) => `<path d="M${x1} ${y1} H${x2 - 1}" class="edge" marker-end="url(#arrow)"/>`.replace(`H${x2 - 1}`, y1 === y2 ? `H${x2 - 1}` : `V${y2} H${x2 - 1}`)

/** Pieces side by side on one main line, joined by arrows. */
function chain(parts: Laid[]): Laid {
  const mid = Math.max(...parts.map(p => p.mid))
  const below = Math.max(...parts.map(p => p.h - p.mid))
  const w = parts.reduce((a, p) => a + p.w, 0) + GAP * (parts.length - 1)
  return {
    w,
    h: mid + below,
    mid,
    draw: (x, y) => {
      let out = ''
      let at = x
      parts.forEach((p, i) => {
        if (i) out += arrow(at - GAP, y + mid, at, y + mid)
        out += p.draw(at, y + mid - p.mid)
        at += p.w + GAP
      })
      return out
    },
  }
}

/** A decision: a diamond whose branches stack to its right, then meet again on the main line. */
function fork(branches: Laid[], ask: string): Laid {
  const D = 70
  const gapY = 22
  const lead = 34
  const tail = 26
  const stack = branches.reduce((a, b) => a + b.h, 0) + gapY * (branches.length - 1)
  const bw = Math.max(...branches.map(b => b.w))
  const h = Math.max(stack, D)
  const mid = h / 2
  return {
    w: D + lead + bw + tail,
    h,
    mid,
    draw: (x, y) => {
      const cy = y + mid
      let out = `<path d="M${x + D / 2} ${cy - D / 2} L${x + D} ${cy} L${x + D / 2} ${cy + D / 2} L${x} ${cy} Z" class="decision"/>`
      out += `<text x="${x + D / 2}" y="${cy}" class="small">${esc(ask)}</text>`
      const bx = x + D + lead
      const merge = bx + bw + tail
      let top = y + (h - stack) / 2
      branches.forEach((b, i) => {
        const by = top + b.mid
        const fromX = by < cy - 1 ? x + D / 2 : by > cy + 1 ? x + D / 2 : x + D
        const fromY = by < cy - 1 ? cy - D / 2 : by > cy + 1 ? cy + D / 2 : cy
        out += `<path d="M${fromX} ${fromY} V${by} H${bx - 1}" class="edge" marker-end="url(#arrow)"/>`
        out += `<text x="${bx - lead / 2 - 4}" y="${by - 7}" class="small">${i + 1}</text>`
        out += b.draw(bx, top)
        out += `<path d="M${bx + b.w} ${by} H${merge} V${cy}" class="edge"/>`
        top += b.h + gapY
      })
      return out
    },
  }
}

/** A workflow step: a sequence chains its stages after it; a router forks into them. */
function flow(n: GNode): Laid {
  const me = shape(n.label, 'box')
  if (n.kids.length === 0) return me
  const kids = n.kids.map(flow)
  return n.runs === 'one' ? chain([me, fork(kids, 'one of')]) : chain([me, ...kids])
}

function graphSvg(root: GNode): { source: string; w: number; h: number } {
  const kids = root.kids.map(flow)
  const body = root.runs === 'one' ? [fork(kids, 'one of')] : kids
  const g = chain([shape(root.label, 'pill'), ...body, shape('Done', 'pill')])
  const w = Math.ceil(g.w + 16)
  const h = Math.ceil(g.h + 16)
  const font = "-apple-system, BlinkMacSystemFont, 'SF Pro Text', system-ui, sans-serif"
  const style =
    `.box,.pill,.decision{fill:#F6B5A6;stroke:none}` +
    `.label{font:500 12px ${font};fill:#2b1712;text-anchor:middle;dominant-baseline:central}` +
    `.small{font:500 10.5px ${font};fill:#2b1712;text-anchor:middle;dominant-baseline:central}` +
    `.edge{fill:none;stroke:#8e8e93;stroke-width:1.3}` +
    `#arrow path{fill:#8e8e93}`
  const source =
    `<svg xmlns="http://www.w3.org/2000/svg" width="${w}" height="${h}" viewBox="0 0 ${w} ${h}">` +
    `<style>${style}</style>` +
    `<defs><marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M0 0 L10 5 L0 10 z"/></marker></defs>` +
    g.draw(8, 8) +
    `</svg>`
  return { source, w, h }
}

/**
 * A workflow as Mermaid: the workflow a stadium, a step that runs ONE of its steps a decision `{}`, any
 * other workflow a box; each edge numbered with its step's order. What `fromMermaid` reads back.
 */
export function toMermaid(root: WardenItem, byRef: Map<string, WardenItem>): string {
  const ids = new Map<string, string>()
  const lines = ['flowchart LR']
  const idOf = (i: WardenItem) => {
    const ref = i.ref ?? i.name
    if (!ids.has(ref)) {
      const id = `n${ids.size}`
      ids.set(ref, id)
      const label = bare(ref)
      lines.push(`  ${id}${i === root ? `([${label}])` : i.runs === 'one' ? `{${label}}` : `[${label}]`}`)
    }
    return ids.get(ref) ?? ''
  }
  const seen = new Set<string>()
  const walk = (i: WardenItem) => {
    const ref = i.ref ?? i.name
    if (seen.has(ref)) return
    seen.add(ref)
    const from = idOf(i)
    ;(i.children ?? []).forEach((c, n) => {
      const kid = byRef.get(c)
      if (!kid) return
      lines.push(`  ${from} -->|${n + 1}| ${idOf(kid)}`)
      walk(kid)
    })
  }
  walk(root)
  if (root.runs === 'one') lines.splice(1, 1, `  ${ids.get(root.ref ?? root.name)}{${bare(root.ref ?? root.name)}}`)
  return lines.join('\n')
}

/**
 * Reads a Mermaid flowchart back into workflows: each node with outgoing edges is a workflow whose
 * steps are its edge targets (ordered by a numeric edge label, else as written), a `{}` node a router.
 * Labels name skills by `plugin:name` or a bare name.
 */
export function fromMermaid(text: string, skills: WardenItem[], prefer?: string | null) {
  const nodes = new Map<string, { label: string; decision: boolean }>()
  const edges: { from: string; to: string; order: number; at: number }[] = []
  const node = /^\s*([A-Za-z_][\w-]*)\s*(?:(\(\[|\[\[|\[|\{\{|\{|\(\(|\()\s*"?([^\]\}\)"]+?)"?\s*(?:\]\)|\]\]|\]|\}\}|\}|\)\)|\)))?\s*$/
  const read = (part: string) => {
    const m = node.exec(part)
    if (!m || !m[1]) return null
    const id = m[1]
    if (m[3]) nodes.set(id, { label: m[3].trim(), decision: (m[2] ?? '').startsWith('{') })
    else if (!nodes.has(id)) nodes.set(id, { label: id, decision: false })
    return id
  }
  for (const raw of text.split('\n')) {
    const line = raw.trim()
    if (!line || /^(flowchart|graph|%%|classDef|class |style |subgraph|end$)/.test(line)) continue
    const parts = line.split(/\s*-{2,}>\s*(?:\|\s*([^|]*?)\s*\|\s*)?/)
    // split keeps captured labels at odd places: [node, label, node, label, node...]
    let prev: string | null = read(parts[0] ?? '')
    for (let k = 1; k + 1 < parts.length; k += 2) {
      const next = read(parts[k + 1] ?? '')
      if (prev && next) edges.push({ from: prev, to: next, order: Number(parts[k]) || Infinity, at: edges.length })
      prev = next
    }
  }
  const refOfLabel = (label: string) => {
    const hits = skills.filter(s => s.ref === label || s.name === label || bare(s.ref ?? s.name) === label)
    const best = hits.find(s => s.plugin && s.plugin === prefer) ?? hits[0]
    return best ? (best.ref ?? best.name) : null
  }
  const workflows = new Map<string, string[]>()
  const routers = new Set<string>()
  const unknown = new Set<string>()
  const refs = new Map<string, string>()
  for (const [id, n] of nodes) {
    const ref = refOfLabel(n.label)
    if (ref) refs.set(id, ref)
    else unknown.add(n.label)
  }
  for (const [id, n] of nodes) {
    const out = edges.filter(e => e.from === id).sort((x, y) => x.order - y.order || x.at - y.at)
    const ref = refs.get(id)
    if (!ref || out.length === 0) continue
    workflows.set(ref, out.map(e => refs.get(e.to)).filter((r): r is string => !!r))
    if (n.decision) routers.add(ref)
  }
  return { workflows, routers, nodes: new Set(refs.values()), unknown: [...unknown] }
}

async function saveMermaid($: EngineInterface, text: string, root: WardenItem, skills: WardenItem[]) {
  const parsed = fromMermaid(text, skills, root.plugin)
  if (parsed.unknown.length) {
    $.ui.toast(`Not saved: no skill named ${parsed.unknown.join(', ')}`)
    return
  }
  if (parsed.workflows.size === 0) {
    $.ui.toast('Not saved: draw at least one edge, like a --> b')
    return
  }
  // A workflow drawn with no edges now, but which had steps, stops being one.
  for (const ref of parsed.nodes) {
    const had = skills.find(s => (s.ref ?? s.name) === ref)?.children?.length
    if (had && !parsed.workflows.has(ref)) await $.warden.setSteps({ workflow: ref, steps: [] })
  }
  for (const [ref, steps] of parsed.workflows) {
    await $.warden.setSteps({ workflow: ref, steps })
    await $.warden.setKind({ workflow: ref, kind: parsed.routers.has(ref) ? 'router' : 'sequence' })
  }
  await update($, editing, () => '')
  await update($, rev, n => n + 1)
  $.ui.invalidate('command.describe')
  $.ui.toast(`Saved ${parsed.workflows.size} workflow${parsed.workflows.size === 1 ? '' : 's'}`)
}

/** A skill's ref, the name warden and the / menu know it by. */
const refOf = (i: WardenItem) => i.ref ?? i.name

/** A workflow's steps changed in place: no toast, the chart and list redraw. */
async function setSteps($: EngineInterface, workflow: string, steps: string[]) {
  const r = await $.warden.setSteps({ workflow, steps })
  if (!r.ok) $.ui.toast(r.message)
  await update($, rev, n => n + 1)
  $.ui.invalidate('command.describe')
}

async function setKind($: EngineInterface, workflow: string, kind: 'router' | 'sequence') {
  const r = await $.warden.setKind({ workflow, kind })
  if (!r.ok) $.ui.toast(r.message)
  await update($, rev, n => n + 1)
}

/** Claude drafts a workflow from a sentence: Haiku picks the steps from the skills warden lists. */
async function askClaude($: EngineInterface, ask: string, skills: WardenItem[]) {
  await update($, drafting, () => true)
  const list = skills.map(s => `${refOf(s)}: ${firstSentence(s.description)}`).join('\n')
  const r = await $.model
    .complete({
      model: 'haiku',
      maxTokens: 400,
      system:
        'You design workflows for Claude Code skills. A workflow is one skill that runs others. Reply with JSON only: ' +
        '{"workflow": "<ref of the skill that runs the others>", "runs": "one" | "all", "steps": ["<ref>", ...]}. ' +
        '"one" when it picks one step (a router), "all" when it runs them in order. Use only refs from the list.',
      prompt: `Skills:\n${list}\n\nThe workflow: ${ask}`,
    })
    .catch(() => null)
  await update($, drafting, () => false)
  const known = new Set(skills.map(refOf))
  try {
    const m = r && r.isAnswered ? /\{[\s\S]*\}/.exec(r.text) : null
    const d = m ? (JSON.parse(m[0]) as { workflow?: string; runs?: string; steps?: string[] }) : null
    const steps = (d?.steps ?? []).filter(x => known.has(x) && x !== d?.workflow)
    if (!d?.workflow || !known.has(d.workflow) || steps.length === 0) throw new Error('no draft')
    await update($, draft, () => ({ workflow: d.workflow ?? '', runs: d.runs === 'one' ? 'one' : 'all', steps }))
  } catch {
    $.ui.toast('Claude could not draft that from your skills; try naming the skills it should run')
  }
}

/** Keeps a workflow (Claude's draft or a suggestion) and opens it. */
async function keep($: EngineInterface, workflow: string, steps: string[], runs: 'one' | 'all') {
  await setSteps($, workflow, steps)
  await setKind($, workflow, runs === 'one' ? 'router' : 'sequence')
  await update($, draft, () => null)
  await update($, trail, () => [workflow])
  $.ui.toast(`${bare(workflow)} is a workflow; its steps left the / menu and Claude's skill list`)
}

/**
 * Workflows like Shortcuts: a tab per workflow, its chart, a One of these / All, in order switch, and its
 * steps as a list edited in place (swap, reorder, remove, add). A step that is a workflow opens into its own
 * page. New starts from a skill, from what warden found, or from a sentence Claude drafts.
 */
async function workflowsView($: EngineInterface, els: Els, status: WardenStatus) {
  const { Box, Text, Button, Select, Input, Markdown, Svg } = els
  const skills = status.items.filter(i => i.kind === 'skill')
  const byRef = new Map(skills.map(s => [refOf(s), s]))
  const tops = skills.filter(s => s.children?.length && !(s.workflows ?? []).some(p => byRef.has(p)))
  const path = ((await read($, trail)) as string[]).filter(r => r === 'new' || byRef.has(r))
  const open = path.length ? path : tops[0] ? [refOf(tops[0])] : ['new']
  const current = open[open.length - 1] ?? 'new'
  const tabs = [...tops.map(refOf), ...(open[0] && open[0] !== 'new' && !tops.some(t => refOf(t) === open[0]) ? [open[0]] : [])]
  const graph = (w: WardenItem): GNode => {
    const walk = (i: WardenItem, seen: Set<string>): GNode => {
      const ref = refOf(i)
      const kids = seen.has(ref) ? [] : (i.children ?? []).map(c => byRef.get(c)).filter((c): c is WardenItem => !!c)
      const next = new Set(seen).add(ref)
      return { ref, label: titleOf(i).name, runs: i.runs, kids: kids.map(k => walk(k, next)) }
    }
    return walk(w, new Set())
  }
  const chart = (key: string, node: GNode) =>
    Svg ? <Svg key={key} source={graphSvg(node).source} alt={`${node.label} workflow`} /> : <Markdown key={key} text={'```\n' + node.label + '\n```'} />

  const tabRow = (
    <Box key="wf-tabs" flexDirection="row" gap={1} flexWrap="wrap">
      {tabs.map(ref => (
        <Button key={`wf-tab-${ref}`} label={bare(ref)} variant={open[0] === ref ? 'primary' : 'secondary'} onPress={() => update($, trail, () => [ref])} />
      ))}
      <Button key="wf-tab-new" label="+ New" variant={current === 'new' ? 'primary' : 'secondary'} onPress={() => update($, trail, () => ['new'])} />
    </Box>
  )

  if (current === 'new') {
    const found = (await $.warden.suggest({})).filter(f => !f.steps.every(c => byRef.get(f.workflow)?.children?.includes(c)))
    const d = (await read($, draft)) as { workflow: string; runs: 'one' | 'all'; steps: string[] } | null
    const isDrafting = await read($, drafting)
    const starters = skills.filter(s => !s.children?.length)
    return (
      <Box flexDirection="column" gap={2}>
        {tabRow}
        {card(els, 'ask', 'Ask Claude', [
          <Text key="ask-about" size="footnote" dimColor wrap="wrap">
            Say what it should do, like "scoping takes a Jira card or an idea and makes a plan". Claude picks the steps from your skills.
          </Text>,
          isDrafting ? (
            <Text key="ask-wait" dimColor>Drafting...</Text>
          ) : (
            <Input key="ask-input" placeholder="What should the workflow do?" submitLabel="Draft" onSubmit={v => v.trim() && askClaude($, v.trim(), skills)} />
          ),
          ...(d
            ? [
                chart('ask-chart', { ref: d.workflow, label: bare(d.workflow), runs: d.runs, kids: d.steps.map(x => ({ ref: x, label: bare(x), kids: [] })) }),
                <Box key="ask-keep" flexDirection="row" gap={1}>
                  <Button key="keep-draft" label="Keep" variant="primary" onPress={() => keep($, d.workflow, d.steps, d.runs)} />
                  <Button key="drop-draft" label="Discard" onPress={() => update($, draft, () => null)} />
                </Box>,
              ]
            : []),
        ])}
        {found.length > 0 &&
          card(els, 'found', 'Found in your skills', found.map(f => (
            <Box key={`found-${f.workflow}`} flexDirection="row" alignItems="center" gap={2}>
              <Box flexDirection="column" flexGrow={1} flexShrink={1}>
                <Text weight="medium">{`${bare(f.workflow)}${f.recommended ? '  ·  Recommended' : ''}`}</Text>
                <Text size="footnote" dimColor wrap="wrap">{`Runs ${f.steps.map(bare).join(', ')}`}</Text>
              </Box>
              <Button key={`apply-${f.workflow}`} label="Use" onPress={() => keep($, f.workflow, [...new Set([...(byRef.get(f.workflow)?.children ?? []), ...f.steps])], f.recommended ? 'one' : 'all')} />
            </Box>
          )))}
        {card(els, 'start', 'Start from a skill', [
          <Text key="start-about" size="footnote" dimColor wrap="wrap">Pick the skill that runs the others, then add its steps.</Text>,
          <Select key="start-pick" options={[{ value: '', label: 'Choose a skill...' }, ...starters.map(s => ({ value: refOf(s), label: refOf(s) }))]} value=""
            onSelect={v => v && update($, trail, () => [v])} />,
        ])}
      </Box>
    )
  }

  const flow = byRef.get(current)
  if (!flow) return tabRow
  const steps = flow.children ?? []
  // A workflow and the ones above it cannot be its own step.
  const banned = new Set(open)
  const choices = skills.filter(s => !banned.has(refOf(s)))
  const swap = (n: number, ref: string) => setSteps($, current, steps.map((x, i) => (i === n ? ref : x)))
  const moveBy = (n: number, by: number) => {
    const next = [...steps]
    const [x] = next.splice(n, 1)
    if (x) next.splice(n + by, 0, x)
    return setSteps($, current, next)
  }
  const isRouter = flow.runs === 'one'
  const showMermaid = await read($, mermaidOpen)
  return (
    <Box flexDirection="column" gap={2}>
      {tabRow}
      {open.length > 1 && (
        <Box flexDirection="row" gap={1} flexWrap="wrap">
          {open.slice(0, -1).map((r, n) => (
            <Button key={`crumb-${r}`} label={`‹ ${bare(r)}`} onPress={() => update($, trail, () => open.slice(0, n + 1))} />
          ))}
        </Box>
      )}
      <Box flexDirection="column">
        <Text size="heading" weight="semibold">{bare(current)}</Text>
        <Text size="footnote" dimColor wrap="wrap">{firstSentence(flow.description)}</Text>
      </Box>
      {steps.length > 0 && chart(`chart-${current}`, graph(flow))}
      <Box flexDirection="row" alignItems="center" gap={1}>
        <Text dimColor>Runs</Text>
        <Button key="kind-one" label="One of these" variant={isRouter ? 'primary' : 'secondary'} onPress={() => !isRouter && setKind($, current, 'router')} />
        <Button key="kind-all" label="All, in order" variant={isRouter ? 'secondary' : 'primary'} onPress={() => isRouter && setKind($, current, 'sequence')} />
      </Box>
      {card(els, `steps-${current}`, 'Steps', [
        ...steps.map((ref, n) => {
          const step = byRef.get(ref)
          return (
            <Box key={`step-${n}-${ref}`} flexDirection="row" alignItems="center" gap={1}>
              <Text dimColor>{`${n + 1}`}</Text>
              <Box flexGrow={1} flexShrink={1}>
                <Select key={`step-pick-${n}`} options={[{ value: ref, label: ref }, ...choices.filter(c => refOf(c) !== ref).map(c => ({ value: refOf(c), label: refOf(c) }))]} value={ref}
                  onSelect={v => v !== ref && swap(n, v)} />
              </Box>
              {step?.children?.length ? <Button key={`open-${n}`} label={`${step.children.length} steps ›`} onPress={() => update($, trail, () => [...open, ref])} /> : null}
              {n > 0 && <Button key={`up-${n}`} label="↑" onPress={() => moveBy(n, -1)} />}
              {n < steps.length - 1 && <Button key={`down-${n}`} label="↓" onPress={() => moveBy(n, 1)} />}
              <Button key={`del-${n}`} label="✕" onPress={() => setSteps($, current, steps.filter((_, i) => i !== n))} />
            </Box>
          )
        }),
        <Select key={`add-${current}`} options={[{ value: '', label: steps.length ? '+ Add step' : '+ Add the first step' }, ...choices.filter(c => !steps.includes(refOf(c))).map(c => ({ value: refOf(c), label: refOf(c) }))]} value=""
          onSelect={v => v && setSteps($, current, [...steps, v])} />,
      ])}
      <Box flexDirection="row" gap={1}>
        <Button key="mermaid" label={showMermaid ? 'Hide Mermaid' : 'Mermaid'} onPress={() => update($, mermaidOpen, x => !x)} />
        {steps.length > 0 && (
          <Button key="unmake" label="Stop being a workflow" onPress={async () => {
            await setSteps($, current, [])
            await update($, trail, () => [])
          }} />
        )}
      </Box>
      {showMermaid && steps.length > 0 && (
        <Input key={`mermaid-${current}`} value={toMermaid(flow, byRef)} rows={Math.min(14, toMermaid(flow, byRef).split('\n').length + 1)} submitLabel="Save" onSubmit={v => saveMermaid($, v, flow, skills)} />
      )}
    </Box>
  )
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
