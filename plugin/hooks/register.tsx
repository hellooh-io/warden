import { atom, read, update } from 'claude-code'
import type { Elements, EngineInterface, Register } from 'claude-code'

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

/** Where Off puts an item: a plugin is disabled, a skill hidden; an MCP server has no Off. */
export function offPlace(item: WardenItem): WardenPlace | null {
  return item.kind === 'plugin' ? 'off' : item.kind === 'skill' ? 'hidden' : null
}

export const isOn = (item: WardenItem) => item.state !== 'off' && item.state !== 'hidden'

/** Where On puts an item that is off: a plugin back to native, a skill back behind warden. */
export const onPlace = (item: WardenItem): WardenPlace => (item.kind === 'skill' ? 'warden' : 'native')

/** The Native / Warden choice on the second line of an item that is on; a plugin's skill moves with its plugin. */
export function placesFor(item: WardenItem): WardenPlace[] {
  return item.kind === 'skill' && item.plugin ? [] : ['native', 'warden']
}

/** The CLI calls that move `item` to `to`, or a reason it cannot move. A step led by `@claude` runs the claude CLI. */
export function planMove(item: WardenItem, to: WardenPlace): string[][] | string {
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
    if (item.state === 'native') return `a plugin's skills move with it: move ${item.plugin} to Warden first`
    if (to === 'native') return `a plugin's skills move with it: move ${item.plugin} to Native`
    return [[to === 'hidden' ? 'hide' : 'unhide', item.ref ?? item.name]]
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
      const note = item.kind !== 'skill' ? '; run /reload-plugins or restart Claude Code to apply' : ''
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

  on('command.run', { command: 'warden' }, async $ => {
    await update($, rev, n => n + 1)
    await $.ui.open({ id: PANE, title: 'warden' })
    return { text: 'warden is open beside the chat.', isTextDisplayOnly: true as const }
  })

  on('ui.render', { component: 'Pane', requestId: PANE }, async ($, e) => {
    const els = $.ui.resolve(e)
    const { Box, Text, Button } = els
    const Svg = 'Svg' in els ? (els.Svg as SvgEl) : undefined
    return (
      <Box flexDirection="column" gap={1} width={e.props.bodyColumns} paddingX={2} paddingY={1}>
        {await wardenView($, { Box, Text, Button, Svg })}
      </Box>
    )
  })
}

type SvgEl = Elements['desktop']['Svg']
type Els = Pick<ReturnType<EngineInterface['ui']['resolve']>, 'Box' | 'Text' | 'Button'> & { Svg?: SvgEl }

// Apple's system colors: green for a switch that is on, the translucent fills for tracks and
// grouped backgrounds, so the pane reads right on a light or a dark theme.
const GREEN = '#34C759'
const FILL = 'rgba(120,120,128,0.32)'
// Liquid Glass: panels of low-alpha white with a thin bright edge.
const GROUP = 'rgba(255,255,255,0.045)'
const EDGE = 'rgba(255,255,255,0.12)'
const SELECTED = 'rgba(255,255,255,0.18)'
// 'transparent' as a border color draws white on the desktop app; a zero-alpha color draws nothing.
const CLEAR = 'rgba(0,0,0,0)'

const switchSvg = (isOn: boolean, isDim: boolean) =>
  `<svg xmlns="http://www.w3.org/2000/svg" width="40" height="24" viewBox="0 0 40 24" opacity="${isDim ? 0.45 : 1}">` +
  `<rect width="40" height="24" rx="12" fill="${isOn ? GREEN : FILL}"/>` +
  `<circle cx="${isOn ? 28 : 12}" cy="12.6" r="10" fill="#000000" fill-opacity="0.15"/>` +
  `<circle cx="${isOn ? 28 : 12}" cy="12" r="10" fill="#ffffff"/></svg>`

/**
 * An iOS switch. Where the surface draws SVG it is one, with a Button laid over it to take the press
 * (a Button holds text alone); elsewhere a text track and knob.
 */
function toggle({ Box, Text, Button, Svg }: Els, key: string, label: string, isOn: boolean, press?: () => unknown) {
  if (Svg)
    return (
      <Box key={`${key}-box`} position="relative" width={5}>
        <Svg source={switchSvg(isOn, !press)} alt={`${label}: ${isOn ? 'on' : 'off'}`} width={40} height={24} />
        {press && (
          <Box position="absolute" top={0} left={0}>
            <Button key={key} plain onPress={press}>
              <Text color="transparent">{'     '}</Text>
            </Button>
          </Box>
        )}
      </Box>
    )
  const face = (
    <Text color={isOn ? 'success' : undefined} dimColor={!isOn} weight="semibold">
      {isOn ? '[ on ]' : '[off ]'}
    </Text>
  )
  if (!press) return face
  return (
    <Button key={key} plain onPress={press}>
      {face}
    </Button>
  )
}

const FONT = "-apple-system, BlinkMacSystemFont, 'SF Pro Text', 'Helvetica Neue', system-ui, sans-serif"

/**
 * The chosen segment: a Liquid Glass capsule (translucent body, bright rim lit from above, soft
 * shadow) with its label. With `fill` it has no viewBox and spans its slot (`width="100%"`), so the
 * capsule fills its section; otherwise it is sized to the label.
 */
const glassPillSvg = (label: string, small: boolean, fill: boolean) => {
  const size = small ? 12 : 14
  const h = small ? 24 : 32
  const r = h / 2 - 1
  const w = fill ? '100%' : String(Math.round(label.length * size * 0.58 + (small ? 24 : 36)))
  const inner = fill ? 'calc(100% - 2px)' : String(Number(w) - 2)
  return (
    `<svg xmlns="http://www.w3.org/2000/svg" width="${w}" height="${h + 4}">` +
    `<defs>` +
    `<linearGradient id="body" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#ffffff" stop-opacity="0.30"/><stop offset="1" stop-color="#ffffff" stop-opacity="0.12"/></linearGradient>` +
    `<linearGradient id="rim" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#ffffff" stop-opacity="0.85"/><stop offset="0.5" stop-color="#ffffff" stop-opacity="0.15"/><stop offset="1" stop-color="#ffffff" stop-opacity="0.35"/></linearGradient>` +
    `<linearGradient id="sheen" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#ffffff" stop-opacity="0.35"/><stop offset="1" stop-color="#ffffff" stop-opacity="0"/></linearGradient>` +
    `</defs>` +
    `<rect x="1.5" y="3" width="${inner}" height="${h}" rx="${r}" fill="#000000" fill-opacity="0.28"/>` +
    `<rect x="1" y="1" width="${inner}" height="${h}" rx="${r}" fill="url(#body)" stroke="url(#rim)" stroke-width="1"/>` +
    `<rect x="${r / 2}" y="2.5" width="${fill ? `calc(100% - ${r}px)` : Number(w) - r}" height="${h * 0.42}" rx="${h * 0.21}" fill="url(#sheen)"/>` +
    `<text x="50%" y="${1 + h / 2}" dominant-baseline="central" text-anchor="middle" font-family="${FONT}" font-size="${size}" font-weight="600" fill="#ffffff">${label}</text>` +
    `</svg>`
  )
}

/**
 * A segmented control on a frosted track; the chosen segment is a glass capsule where the surface
 * draws SVG. With `fill` the track spans the width and each option takes an equal section.
 */
function segmented({ Box, Text, Button, Svg }: Els, key: string, options: readonly (readonly [string, string])[], chosen: string, pick?: (id: string) => unknown, small = false, fill = false) {
  return (
    <Box key={`seg-${key}`} flexDirection="row" alignItems="center" width={fill ? '100%' : undefined} backgroundColor="rgba(255,255,255,0.06)" borderStyle="round" borderColor={EDGE} paddingX={fill || small ? 0 : 1}>
      {options.map(([id, name]) => {
        const isChosen = id === chosen
        const section = fill ? { flexGrow: 1, width: 0, justifyContent: 'center' as const, alignItems: 'center' as const } : { paddingX: small ? 1 : 2 }
        if (isChosen && Svg)
          return (
            <Box key={`seg-${key}-${id}`} {...section}>
              <Svg source={glassPillSvg(name, small, fill)} alt={`${name}, selected`} />
            </Box>
          )
        const label = (
          <Text size={small ? 'footnote' : 'body'} weight={isChosen ? 'semibold' : 'medium'} dimColor={!isChosen}>
            {name}
          </Text>
        )
        return (
          <Box key={`seg-${key}-${id}`} {...section}>
            {isChosen || !pick ? (
              label
            ) : (
              <Button key={`${key}-${id}`} plain onPress={() => pick(id)}>
                {label}
              </Button>
            )}
          </Box>
        )
      })}
    </Box>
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

const SHORT_HINT: Record<WardenPlace, string> = {
  native: 'Loads every session',
  warden: 'On demand through warden',
  hidden: 'Hidden from search',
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
  const picked = (await read($, tab)) as keyof typeof KIND
  const running = await read($, busy)
  if (status.error)
    return (
      <Box flexDirection="column" gap={1}>
        <Text size="title" weight="bold">Warden</Text>
        <Box flexDirection="column" gap={1} borderStyle="round" borderColor={EDGE} backgroundColor={GROUP} paddingX={2} paddingY={1}>
          <Text weight="semibold">warden could not run</Text>
          <Text size="footnote" dimColor wrap="wrap">{status.error}</Text>
          <Text size="footnote" dimColor wrap="wrap">Set the warden command in /config (Plugins, warden), or install warden with pip install.</Text>
        </Box>
      </Box>
    )
  const all = status.items
  const items = all.filter(i => i.kind === KIND[picked])
  const count = (k: WardenItem['kind'], st?: WardenPlace) => all.filter(i => i.kind === k && (!st || i.state === st)).length
  const summary = `${count('plugin')} plugins · ${count('skill')} skills · ${count('mcp')} servers · ${all.filter(i => i.state === 'warden' || i.state === 'hidden').length} behind warden`
  const groups = new Map<string, WardenItem[]>()
  for (const i of items) {
    const g = i.kind === 'skill' ? (i.plugin ? i.plugin.split('@')[0] ?? i.plugin : 'Personal') : ''
    groups.set(g, [...(groups.get(g) ?? []), i])
  }
  return (
    <Box flexDirection="column" gap={2}>
      <Box flexDirection="column">
        <Text size="title" weight="bold">Warden</Text>
        <Text size="footnote" dimColor>{summary}</Text>
      </Box>
      <Box flexDirection="row" width="100%">{segmented(els, 'tab', TABS, picked, id => update($, tab, () => id), false, true)}</Box>
      {items.length === 0 && <Text dimColor>Nothing here.</Text>}
      {[...groups].map(([group, rows]) => (
        <Box key={`group-${group}`} flexDirection="column" gap={0}>
          {group !== '' && (
            <Box paddingX={2} paddingBottom={0}>
              <Text size="caption" dimColor weight="medium">{group.toUpperCase()}</Text>
            </Box>
          )}
          <Box flexDirection="column" gap={1} borderStyle="round" borderColor={EDGE} backgroundColor={GROUP} paddingX={2} paddingY={1}>
            {rows.map(item => {
              const isBusy = running === `${item.kind}:${item.name}`
              const off = offPlace(item)
              const on = isOn(item)
              const locked = item.kind === 'skill' && !!item.plugin && item.state === 'native'
              const places = on ? placesFor(item) : []
              const { name, source } = titleOf(item)
              const hint = isBusy ? 'Updating...' : locked ? 'Loads with its plugin' : SHORT_HINT[item.state]
              return (
                <Box key={`row-${item.kind}-${item.name}`} flexDirection="column" gap={0}>
                  <Box flexDirection="row" alignItems="center" gap={2}>
                    <Box flexDirection="column" flexGrow={1} flexShrink={1}>
                      <Text weight="medium">{name}</Text>
                      <Text size="footnote" dimColor wrap="wrap">
                        {[source, hint].filter(Boolean).join('  ·  ')}
                      </Text>
                    </Box>
                    <Box flexShrink={0}>
                      {item.kind === 'mcp'
                        ? segmented(els, `place-${item.kind}-${item.name}`, placesFor(item).map(p => [p, PLACE_LABEL[p]] as const), item.state, isBusy ? undefined : id => moveFromPane($, item, id as WardenPlace), true)
                        : locked
                          ? toggle(els, `switch-${item.kind}-${item.name}`, name, true, () => $.ui.toast(`${name} moves with ${item.plugin}: move that plugin to Warden first`))
                          : off && toggle(els, `switch-${item.kind}-${item.name}`, name, on, isBusy ? undefined : () => moveFromPane($, item, on ? off : onPlace(item)))}
                    </Box>
                  </Box>
                  {item.kind !== 'mcp' && (places.length > 0 || (item.kind === 'skill' && item.state === 'warden')) && (
                    <Box flexDirection="row" alignItems="center" gap={2} paddingTop={0}>
                      {places.length > 0 &&
                        segmented(els, `place-${item.kind}-${item.name}`, places.map(p => [p, PLACE_LABEL[p]] as const), item.state, isBusy ? undefined : id => moveFromPane($, item, id as WardenPlace), true)}
                      {item.kind === 'skill' && item.state === 'warden' && (
                        <Box flexDirection="row" alignItems="center" gap={1}>
                          <Text size="footnote" dimColor>Auto-start</Text>
                          {toggle(els, `auto-${item.name}`, `${name} auto-start`, item.auto_start === true, () => toggleAutoStart($, item))}
                        </Box>
                      )}
                    </Box>
                  )}
                  {item.description && item.kind === 'skill' && (
                    <Text size="footnote" dimColor wrap="wrap">{item.description}</Text>
                  )}
                </Box>
              )
            })}
          </Box>
        </Box>
      ))}
      <Text size="caption" dimColor wrap="wrap">{status.registry}</Text>
    </Box>
  )
}

// shortcut: module-level, so a reload lists once more; fine, since a listing is cheap to redo.
let lastRev = -1
