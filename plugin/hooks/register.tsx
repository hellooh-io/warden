import { atom, read, update } from 'claude-code'
import type { EngineInterface, Register } from 'claude-code'

import type { Warden, WardenItem, WardenOutcome, WardenPlace, WardenStatus } from '../types'

const PANE = 'warden'
const rev = atom({ plugin: 'warden', key: 'rev' } as const, 0)
const tab = atom({ plugin: 'warden', key: 'tab' } as const, 'plugins')
const busy = atom({ plugin: 'warden', key: 'busy' } as const, '')

const TABS = [
  ['plugins', 'Plugins'],
  ['skills', 'Skills'],
  ['mcp', 'MCP servers'],
] as const
const KIND = { plugins: 'plugin', skills: 'skill', mcp: 'mcp' } as const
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
    group: async ({ ref, workflow }) => {
      const skills = (await status({})).items.filter(i => i.kind === 'skill')
      const steps: string[][] = []
      for (const parent of skills.filter(i => i.children?.includes(ref) && i.ref !== workflow)) {
        const rest = (parent.children ?? []).filter(c => c !== ref)
        steps.push(rest.length ? ['workflow', 'set', parent.ref ?? parent.name, ...rest] : ['workflow', 'remove', parent.ref ?? parent.name])
      }
      if (workflow) {
        const parent = skills.find(i => i.ref === workflow)
        const kids = [...new Set([...(parent?.children ?? []), ref])]
        steps.push(['workflow', 'set', workflow, ...kids])
      }
      const bare = (r: string) => r.split(':').pop() ?? r
      return apply(steps, workflow ? `${bare(ref)} is now a step of ${bare(workflow)}, out of the / menu` : `${bare(ref)} is back in the / menu`)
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
    const steps = await workflowSteps($)
    return steps.has(e.command) ? { ...r, isHidden: true } : r
  })

  on('command.run', { command: 'warden' }, async $ => {
    await update($, rev, n => n + 1)
    await $.ui.open({ id: PANE, title: 'warden' })
    return { text: 'warden is open beside the chat.', isTextDisplayOnly: true as const }
  })

  on('ui.render', { component: 'Pane', requestId: PANE }, async ($, e) => {
    const { Box, Text, Button, Select } = $.ui.resolve(e)
    return (
      <Box flexDirection="column" gap={1} width={e.props.bodyColumns} paddingX={2} paddingY={1}>
        {await wardenView($, { Box, Text, Button, Select })}
      </Box>
    )
  })
}

// Native controls only: the desktop app draws Button and Select as its own macOS controls.
type Els = Pick<ReturnType<EngineInterface['ui']['resolve']>, 'Box' | 'Text' | 'Button' | 'Select'>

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
  return new Set((status?.items ?? []).filter(i => i.kind === 'skill' && i.workflow).map(i => i.ref ?? i.name))
}

async function groupFromPane($: EngineInterface, item: WardenItem, workflow: string | null) {
  await update($, busy, () => `${item.kind}:${item.name}`)
  const r = await $.warden.group({ ref: item.ref ?? item.name, workflow })
  await update($, busy, () => '')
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
  const { Box, Text, Button, Select } = els
  const seen = await read($, rev)
  const status = await $.warden.status({ refresh: seen !== lastRev })
  lastRev = seen
  const picked = (await read($, tab)) as keyof typeof KIND
  const running = await read($, busy)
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
  const items = all.filter(i => i.kind === KIND[picked])
  const count = (k: WardenItem['kind']) => all.filter(i => i.kind === k).length
  const behind = all.filter(i => i.state === 'warden' || i.state === 'hidden').length
  const groups = new Map<string, WardenItem[]>()
  for (const i of items) {
    const g = i.kind === 'skill' ? (i.plugin ? i.plugin.split('@')[0] ?? i.plugin : 'Personal') : ''
    groups.set(g, [...(groups.get(g) ?? []), i])
  }
  // A workflow's steps sit right under it, indented; a step whose workflow is elsewhere stays in place.
  for (const [g, rows] of groups) {
    const refs = new Set(rows.map(r => r.ref))
    const top = rows.filter(r => !r.workflow || !refs.has(r.workflow))
    groups.set(g, top.flatMap(r => [r, ...rows.filter(c => c.workflow && c.workflow === r.ref)]))
  }
  const bare = (r: string) => r.split(':').pop() ?? r
  return (
    <Box flexDirection="column" gap={2}>
      <Box flexDirection="column">
        <Text size="title" weight="bold">Warden</Text>
        <Text size="footnote" dimColor>
          {`${count('plugin')} plugins · ${count('skill')} skills · ${count('mcp')} servers · ${behind} behind warden`}
        </Text>
      </Box>
      <Box flexDirection="row" gap={1}>
        {TABS.map(([id, name]) => (
          <Button key={`tab-${id}`} label={name} variant={picked === id ? 'primary' : 'secondary'} onPress={() => update($, tab, () => id)} />
        ))}
      </Box>
      {items.length === 0 && <Text dimColor>Nothing here.</Text>}
      {[...groups].map(([group, rows]) => (
        <Box key={`group-${group}`} flexDirection="column" gap={1}>
          {group !== '' && (
            <Text size="caption" dimColor weight="medium">
              {group.toUpperCase()}
            </Text>
          )}
          <Box flexDirection="column" gap={1} borderStyle="round" borderColor="inactive" paddingX={2} paddingY={1}>
            {rows.map(item => {
              const isBusy = running === `${item.kind}:${item.name}`
              const choices = choicesFor(item)
              const { name, source } = titleOf(item)
              const isStep = item.kind === 'skill' && !!item.workflow
              const steps = item.children?.length ?? 0
              const hint = isBusy
                ? 'Updating...'
                : isStep
                  ? `Step of ${bare(item.workflow ?? '')} · out of the / menu`
                  : steps
                    ? `Workflow · ${steps} step${steps === 1 ? '' : 's'} · ${SHORT_HINT[item.state]}`
                    : SHORT_HINT[item.state]
              // Any other skill of the same group can be this one's workflow.
              const parents = rows.filter(r => r.ref !== item.ref && !r.workflow && r.ref)
              return (
                <Box key={`row-${item.kind}-${item.name}`} flexDirection="row" alignItems="center" gap={2} paddingLeft={isStep ? 3 : 0}>
                  <Box flexDirection="column" flexGrow={1} flexShrink={1}>
                    <Text weight="medium" dimColor={isStep}>{isStep ? `\u21B3 ${name}` : name}</Text>
                    <Text size="footnote" dimColor wrap="wrap">
                      {[source, hint].filter(Boolean).join('  ·  ')}
                    </Text>
                  </Box>
                  {item.kind === 'skill' && steps === 0 && !isBusy && (
                    <Box flexShrink={0}>
                      <Select
                        key={`flow-${item.name}`}
                        options={[{ value: '', label: 'No workflow' }, ...parents.map(r => ({ value: r.ref ?? r.name, label: `In ${bare(r.ref ?? r.name)}` }))]}
                        value={item.workflow ?? ''}
                        onSelect={v => v !== (item.workflow ?? '') && groupFromPane($, item, v || null)}
                      />
                    </Box>
                  )}
                  {item.kind === 'skill' && item.state === 'warden' && (
                    <Box flexShrink={0}>
                      <Select
                        key={`auto-${item.name}`}
                        options={[
                          { value: 'demand', label: 'On demand' },
                          { value: 'start', label: 'At session start' },
                        ]}
                        value={item.auto_start ? 'start' : 'demand'}
                        onSelect={v => (v === 'start') !== (item.auto_start === true) && toggleAutoStart($, item)}
                      />
                    </Box>
                  )}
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
                </Box>
              )
            })}
          </Box>
        </Box>
      ))}
      <Text size="caption" dimColor wrap="wrap">
        {status.registry}
      </Text>
    </Box>
  )
}

// shortcut: module-level, so a reload lists once more; fine, since a listing is cheap to redo.
let lastRev = -1
