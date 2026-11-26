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

/** The places a row offers: hidden only for a skill already behind warden. */
export function placesFor(item: WardenItem): WardenPlace[] {
  // A plugin's skills move with the plugin: only Warden and Hidden switch here once it is behind warden.
  if (item.kind === 'skill' && item.plugin) return item.state === 'native' ? ['native'] : ['warden', 'hidden']
  return item.kind === 'skill' && item.state !== 'native' ? ['native', 'warden', 'hidden'] : ['native', 'warden']
}

/** The CLI calls that move `item` to `to`, or a reason it cannot move. */
export function planMove(item: WardenItem, to: WardenPlace): string[][] | string {
  if (item.state === to) return []
  if (to === 'off') return 'warden does not switch plugins off; use /plugin disable'
  if (item.kind === 'skill' && item.plugin && (item.state === 'native' || to === 'native'))
    return `a plugin's skills move with it: move ${item.plugin} on the Plugins tab`
  if (item.state === 'native' || item.state === 'off') {
    if (item.kind === 'plugin' && item.state === 'off') return `${item.name} is disabled; enable it first`
    if (to === 'hidden') return 'move it behind warden first'
    const flag = item.kind === 'plugin' ? '--plugins' : item.kind === 'mcp' ? '--mcp' : '--skills'
    return [['migrate', flag, item.name, '--apply']]
  }
  if (to === 'native') {
    if (!item.migration) return `${item.name} was added to warden by hand; remove it from the registry to go native`
    const steps = [['restore', '--id', item.migration]]
    return item.state === 'hidden' && item.ref ? [['unhide', item.ref], ...steps] : steps
  }
  if (item.kind !== 'skill' || !item.ref) return 'only skills can be hidden'
  return [[to === 'hidden' ? 'hide' : 'unhide', item.ref]]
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
      const native = to === 'native' || item.state === 'native'
      const note = native && item.kind !== 'skill' ? '; run /reload-plugins or restart Claude Code to apply' : ''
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

  on('command.run', { command: 'warden' }, async $ => {
    await update($, rev, n => n + 1)
    await $.ui.open({ id: PANE, title: 'warden' })
    return { text: 'warden is open beside the chat.', isTextDisplayOnly: true as const }
  })

  on('ui.render', { component: 'Pane', requestId: PANE }, async ($, e) => {
    const { Box, Text, Button } = $.ui.resolve(e)
    return (
      <Box flexDirection="column" gap={1} width={e.props.bodyColumns} paddingX={1} paddingY={1}>
        <Text size="title" weight="bold">
          warden
        </Text>
        {await wardenView($, { Box, Text, Button })}
      </Box>
    )
  })
}

type Els = Pick<ReturnType<EngineInterface['ui']['resolve']>, 'Box' | 'Text' | 'Button'>

/** One segmented choice: the current place lit, the others pressable. */
function choice($: EngineInterface, { Text, Button }: Els, item: WardenItem, place: WardenPlace, isBusy: boolean) {
  const lit = item.state === place
  const label = PLACE_LABEL[place]
  const face = lit ? (
    <Text inverse weight="semibold">{` ${label} `}</Text>
  ) : (
    <Text dimColor>{` ${label} `}</Text>
  )
  if (lit || isBusy) return face
  return (
    <Button key={`move-${item.kind}-${item.name}-${place}`} plain label={label} dimColor onPress={() => moveFromPane($, item, place)}>
      {face}
    </Button>
  )
}

async function moveFromPane($: EngineInterface, item: WardenItem, to: WardenPlace) {
  await update($, busy, () => `${item.kind}:${item.name}`)
  const r = await $.warden.move({ kind: item.kind, name: item.name, to })
  await update($, busy, () => '')
  await update($, rev, n => n + 1)
  $.ui.toast(r.message)
}

async function toggleAutoStart($: EngineInterface, item: WardenItem) {
  const r = await $.warden.autoStart({ ref: item.ref ?? item.name, on: !item.auto_start })
  await update($, rev, n => n + 1)
  $.ui.toast(r.message)
}

/**
 * The view warden's pane draws, and what a host draws in its own tab with its own elements:
 * `await wardenView($, { Box, Text, Button })`. Its buttons are the drawing plugin's, so a host
 * that embeds it owns them; that is why a host draws from `$.warden` rather than this function.
 */
export async function wardenView($: EngineInterface, els: Els) {
  const { Box, Text, Button } = els
  const seen = await read($, rev)
  const status = await $.warden.status({ refresh: seen !== lastRev })
  lastRev = seen
  const picked = (await read($, tab)) as keyof typeof KIND
  const running = await read($, busy)
  if (status.error)
    return (
      <Box flexDirection="column" gap={1}>
        <Text color="error">warden could not run.</Text>
        <Text size="footnote" dimColor wrap="wrap">
          {status.error}
        </Text>
        <Text size="footnote" dimColor wrap="wrap">
          Set the warden command in /config (Plugins, warden), or install warden with pip install.
        </Text>
      </Box>
    )
  const items = status.items.filter(i => i.kind === KIND[picked])
  const groups = new Map<string, WardenItem[]>()
  for (const i of items) {
    const g = i.kind === 'skill' ? (i.plugin ?? 'Personal and registered') : ''
    groups.set(g, [...(groups.get(g) ?? []), i])
  }
  return (
    <Box flexDirection="column" gap={1}>
      <Box flexDirection="row" gap={2}>
        {TABS.map(([id, name]) => (
          <Button key={`tab-${id}`} plain label={name} dimColor={picked !== id} onPress={() => update($, tab, () => id)}>
            {picked === id ? <Text inverse weight="semibold">{` ${name} `}</Text> : <Text dimColor>{` ${name} `}</Text>}
          </Button>
        ))}
      </Box>
      {items.length === 0 && <Text dimColor>Nothing here.</Text>}
      {[...groups].map(([group, rows]) => (
        <Box key={`group-${group}`} flexDirection="column" gap={1}>
          {group !== '' && (
            <Text size="caption" dimColor>
              {group.toUpperCase()}
            </Text>
          )}
          {rows.map(item => {
            const isBusy = running === `${item.kind}:${item.name}`
            return (
              <Box key={`row-${item.kind}-${item.name}`} flexDirection="row" alignItems="center" gap={2}>
                <Box flexDirection="column" flexGrow={1} flexShrink={1}>
                  <Text weight="medium">{item.name}</Text>
                  <Text size="footnote" dimColor wrap="wrap">
                    {isBusy ? 'working...' : item.description || PLACE_HINT[item.state]}
                  </Text>
                </Box>
                <Box flexShrink={0} flexDirection="row" gap={1}>
                  {placesFor(item).map(p => choice($, els, item, p, isBusy))}
                  {item.kind === 'skill' && item.state === 'warden' && (
                    <Button key={`auto-${item.name}`} plain label="Auto-start" dimColor={!item.auto_start} onPress={() => toggleAutoStart($, item)}>
                      {item.auto_start ? <Text inverse>{' Auto '}</Text> : <Text dimColor>{' Auto '}</Text>}
                    </Button>
                  )}
                </Box>
              </Box>
            )
          })}
        </Box>
      ))}
      <Text size="footnote" dimColor wrap="wrap">
        {`Registry: ${status.registry}`}
      </Text>
    </Box>
  )
}

// shortcut: module-level, so a reload lists once more; fine, since a listing is cheap to redo.
let lastRev = -1
