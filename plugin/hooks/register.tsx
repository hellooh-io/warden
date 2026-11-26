import { atom, read, update } from 'claude-code'
import type { EngineInterface, Register } from 'claude-code'

import type { Warden, WardenItem, WardenOutcome, WardenPlace, WardenStatus, WardenSuggestion } from '../types'

const PANE = 'warden'
const rev = atom({ plugin: 'warden', key: 'rev' } as const, 0)
const tab = atom({ plugin: 'warden', key: 'tab' } as const, 'plugins')
const busy = atom({ plugin: 'warden', key: 'busy' } as const, '')
const editing = atom({ plugin: 'warden', key: 'editing' } as const, '')
const making = atom({ plugin: 'warden', key: 'making' } as const, false)
const looked = atom({ plugin: 'warden', key: 'looked' } as const, false)

const TABS = [
  ['plugins', 'Plugins'],
  ['workflows', 'Workflows'],
  ['skills', 'Skills'],
  ['mcp', 'MCP servers'],
  ['settings', 'Settings'],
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
let suggested: WardenSuggestion[] | null = null

function makeWarden(run: Run): Warden {
  const status: Warden['status'] = async ({ refresh }) => {
    if (cache && !refresh) return cache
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
    cache = null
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
    return next(e)
  })

  // A workflow's steps stay out of the / menu; typed in full or loaded by the workflow, they still run.
  on('command.describe', async ($, e, next) => {
    const r = await next(e)
    const status = await $.warden.status({}).catch(() => null)
    const hidden = (status?.items ?? []).some(i => i.kind === 'skill' && i.in_menu === false && (i.ref ?? i.name) === e.command)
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
    const { Box, Text, Button, Select, Input, Markdown } = $.ui.resolve(e)
    return (
      <Box flexDirection="column" gap={1} width={e.props.bodyColumns} paddingX={2} paddingY={1}>
        {await wardenView($, { Box, Text, Button, Select, Input, Markdown })}
      </Box>
    )
  })
}

// Native controls only: the desktop app draws Button and Select as its own macOS controls.
type Els = Pick<ReturnType<EngineInterface['ui']['resolve']>, 'Box' | 'Text' | 'Button' | 'Select' | 'Input' | 'Markdown'>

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
    picked === 'settings' ? await settingsView($, els, status)
    : picked === 'workflows' ? await workflowsView($, els, status)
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
  if (id === 'settings') await update($, looked, () => true)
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

/**
 * Workflows, each with its steps under it; a skill may be a step of several, and a workflow a step of
 * another (drawn deeper). Make workflow picks the skill to turn into one; Edit shows Add / Remove.
 */
async function workflowsView($: EngineInterface, els: Els, status: WardenStatus) {
  const { Box, Text, Button, Input, Markdown } = els
  const running = await read($, busy)
  const edit = await read($, editing)
  const isMaking = await read($, making)
  const skills = status.items.filter(i => i.kind === 'skill')
  const byRef = new Map(skills.map(s => [refOf(s), s]))
  const editSteps = (edit && byRef.get(edit)?.children) || []
  // The edited workflow and every workflow above it cannot be its step (a cycle).
  const above = new Set<string>()
  const climb = (ref: string) => {
    for (const p of byRef.get(ref)?.workflows ?? []) if (!above.has(p)) (above.add(p), climb(p))
  }
  if (edit) climb(edit)
  const hintOf = (item: WardenItem) =>
    item.children?.length ? `Workflow · ${item.children.length} stage${item.children.length === 1 ? '' : 's'}` : 'Step · out of context'
  // A stage: its number, the skill, and what it does (the first sentence of its description).
  const stageHint = (item: WardenItem) =>
    [item.children?.length ? `Workflow · ${item.children.length} stages` : null, firstSentence(item.description)].filter(Boolean).join('  ·  ') || 'Step · out of context'
  // Depth-first; `path` stops a hand-made cycle from looping, while a skill shared by two workflows shows under each.
  const tree = (item: WardenItem, depth: number, path: Set<string>, extra: (i: WardenItem) => unknown, stage = 0): unknown[] => {
    const ref = refOf(item)
    if (path.has(ref)) return []
    const next = new Set(path).add(ref)
    const kids = (item.children ?? []).map(c => byRef.get(c)).filter((c): c is WardenItem => !!c)
    const row = itemRow($, els, item, running, {
      depth,
      title: stage ? `↳ ${stage}. ${titleOf(item).name}` : undefined,
      hint: depth ? stageHint(item) : `${hintOf(item)}  ·  ${firstSentence(item.description)}`,
      extra: extra(item),
      noPicker: true,
    })
    return [row, ...kids.flatMap((k, n) => tree(k, depth + 1, next, () => null, n + 1))]
  }
  const grouped = (rows: WardenItem[], key: string, extra: (i: WardenItem) => unknown) => {
    const groups = new Map<string, WardenItem[]>()
    for (const s of rows) {
      const g = s.plugin ? s.plugin.split('@')[0] ?? s.plugin : 'Personal'
      groups.set(g, [...(groups.get(g) ?? []), s])
    }
    return [...groups].map(([g, list]) =>
      card(els, `${key}-${g}`, g, list.map(i => itemRow($, els, i, running, { hint: i.workflows?.length ? `In ${i.workflows.map(bare).join(', ')}` : undefined, extra: extra(i), noPicker: true }))),
    )
  }

  if (isMaking)
    return (
      <Box flexDirection="column" gap={2}>
        <Box key="toolbar" flexDirection="row" alignItems="center" gap={2}>
          <Text weight="semibold">Choose the skill that runs the others.</Text>
          <Button key="cancel" label="Cancel" onPress={() => update($, making, () => false)} />
        </Box>
        {grouped(skills.filter(s => !s.children?.length), 'make', i => (
          <Button key={`make-${refOf(i)}`} label="Make workflow" onPress={async () => {
            await update($, making, () => false)
            await update($, editing, () => refOf(i))
          }} />
        ))}
      </Box>
    )

  if (edit) {
    const row = byRef.get(edit)
    if (!row) return <Text dimColor>{`${edit} is not a skill warden lists.`}</Text>
    const source = row.children?.length ? toMermaid(row, byRef) : `flowchart LR\n  n0([${bare(edit)}]) -->|1| n1[step-skill]`
    return (
      <Box flexDirection="column" gap={1}>
        <Text size="footnote" dimColor wrap="wrap">
          Edit as Mermaid. Each arrow is a step, numbered by order. A {'{'}decision{'}'} node runs one of its steps; any other runs them in order. Labels are skill names (plugin:name or bare).
        </Text>
        <Input key={`mermaid-${edit}`} value={source} rows={Math.min(16, source.split('\n').length + 2)} submitLabel="Save" onSubmit={v => saveMermaid($, v, row, skills)} />
        <Box flexDirection="row" gap={1}>
          <Button key="cancel-edit" label="Cancel" onPress={() => update($, editing, () => '')} />
        </Box>
      </Box>
    )
  }

  const tops = skills.filter(s => s.children?.length && !(s.workflows ?? []).some(p => byRef.has(p)))
  const suggestions = !(await read($, looked)) && tops.length === 0 ? await $.warden.suggest({}) : []
  return (
    <Box flexDirection="column" gap={2}>
      <Box key="toolbar" flexDirection="row" alignItems="center" gap={2}>
        <Button key="make" label="Make workflow" variant="primary" onPress={() => update($, making, () => true)} />
        {suggestions.length > 0 && (
          <Box flexDirection="row" alignItems="center" gap={1}>
            <Text size="footnote" dimColor>{`Warden found ${suggestions.filter(x => x.recommended).length || suggestions.length} workflows in your skills.`}</Text>
            <Button key="review" label="Review" onPress={() => openTab($, 'settings')} />
          </Box>
        )}
      </Box>
      {tops.length === 0 ? (
        <Text dimColor wrap="wrap">No workflows yet. A workflow is a skill that runs others; its steps leave the model's skill list, which keeps context small.</Text>
      ) : (
        tops.map(w => {
          const edit = <Button key={`edit-${refOf(w)}`} label="Edit" onPress={() => update($, editing, () => refOf(w))} />
          return card(els, `wf-${refOf(w)}`, '', [
            <Box key="head" flexDirection="row" alignItems="center" gap={2}>
              <Box flexDirection="column" flexGrow={1} flexShrink={1}>
                <Text weight="semibold">{titleOf(w).name}</Text>
                <Text size="footnote" dimColor wrap="wrap">
                  {`${w.runs === 'one' ? 'Runs one of' : 'Runs in order'}  ·  ${firstSentence(w.description)}`}
                </Text>
              </Box>
              {edit}
            </Box>,
            <Markdown key={`graph-${refOf(w)}`} text={'```mermaid\n' + toMermaid(w, byRef) + '\n```'} />,
          ])
        })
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

/** Settings: find the workflows the skills imply and apply them. */
async function settingsView($: EngineInterface, els: Els, status: WardenStatus) {
  const { Box, Text, Button } = els
  const found = await $.warden.suggest({})
  const have = new Map(status.items.filter(i => i.children?.length).map(i => [i.ref ?? i.name, i.children ?? []]))
  const open = found.filter(f => !f.steps.every(c => have.get(f.workflow)?.includes(c)))
  const apply = (f: WardenSuggestion) => setStepsFromPane($, f.workflow, [...new Set([...(have.get(f.workflow) ?? []), ...f.steps])])
  const recommended = open.filter(f => f.recommended)
  return (
    <Box flexDirection="column" gap={2}>
      {card(els, 'find', 'Workflows', [
        <Text key="about" size="footnote" dimColor wrap="wrap">
          A workflow is a skill that runs others. Its steps leave the model's skill list and the / menu, so they cost no context, and still load when the workflow calls them. Warden reads your skills for the ones that name others.
        </Text>,
        <Box key="find-actions" flexDirection="row" gap={1}>
          <Button key="find" label="Look again" onPress={async () => {
            await $.warden.suggest({ refresh: true })
            await update($, rev, n => n + 1)
          }} />
          {recommended.length > 0 && (
            <Button key="apply-all" label={`Apply ${recommended.length} recommended`} variant="primary" onPress={async () => {
              for (const f of recommended) await apply(f)
            }} />
          )}
        </Box>,
      ])}
      {open.length === 0 ? (
        <Text dimColor>Every workflow warden found is set up.</Text>
      ) : (
        card(els, 'found', `Found (${open.length})`, open.map(f => (
          <Box key={`found-${f.workflow}`} flexDirection="row" alignItems="center" gap={2}>
            <Box flexDirection="column" flexGrow={1} flexShrink={1}>
              <Text weight="medium">{`${bare(f.workflow)}${f.recommended ? '  ·  Recommended' : ''}`}</Text>
              <Text size="footnote" dimColor wrap="wrap">{`Runs ${f.steps.map(bare).join(', ')}`}</Text>
            </Box>
            <Button key={`apply-${f.workflow}`} label="Apply" onPress={() => apply(f)} />
          </Box>
        )))
      )}
    </Box>
  )
}

// shortcut: module-level, so a reload lists once more; fine, since a listing is cheap to redo.
let lastRev = -1
