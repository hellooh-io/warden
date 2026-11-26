import { expect, test } from 'claude-code/testing'

import { fromMermaid, toMermaid } from '../hooks/register'

const PANE = {
  plugin: 'warden',
  component: 'Pane',
  requestId: 'warden',
  props: {
    title: 'warden',
    isFocused: false,
    bodyColumns: 80,
    placement: 'dock',
    scroll: { offset: 0, bodyRows: 40 },
    view: {},
  },
} as const

const STATUS = {
  registry: '/cfg/config.json',
  items: [
    { kind: 'plugin', name: 'alpha@mkt', state: 'native', migration: null },
    { kind: 'plugin', name: 'beta@mkt', state: 'warden', migration: 'm1' },
    { kind: 'skill', name: 'deploy', plugin: 'beta@mkt', ref: 'beta:deploy', state: 'warden', auto_start: false, description: 'Ship it' },
  ],
}

const ran = (stdout: string, exitCode = 0, stderr = '') => ({
  value: { exitCode, stdout, stderr, isStdoutTruncated: false, isStderrTruncated: false },
})

test('the pane lists plugins and moves one behind warden', async ($, on) => {
  const calls: string[][] = []
  on('process.run', (_$, e) => {
    calls.push(e.argv.slice(1))
    return ran(e.argv[1] === 'status' ? JSON.stringify(STATUS) : 'ok')
  })
  for (const surface of ['terminal', 'desktop'] as const) {
    const ui = await $.ui.mount({ ...PANE, surface })
    expect((await ui.find({ type: 'Text', text: /^alpha$/ }))?.text).toBe('alpha')
    await ui.select({ key: 'place-plugin-alpha@mkt', value: 'warden' })
    await ui.unmount()
  }
  expect(calls).toContainEqual(['migrate', '--plugins', 'alpha@mkt', '--apply'])
})

test('a plugin behind warden moves back to native', async ($, on) => {
  const calls: string[][] = []
  const toasts: string[] = []
  on('ui.toast', (_$, e) => {
    toasts.push(String(e.text))
    return { value: undefined }
  })
  on('process.run', (_$, e) => {
    calls.push(e.argv.slice(1))
    return ran(e.argv[1] === 'status' ? JSON.stringify(STATUS) : 'ok')
  })
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.select({ key: 'place-plugin-beta@mkt', value: 'native' })
  expect(calls).toContainEqual(['restore', '--id', 'm1'])
  expect(toasts).toContain('beta@mkt: Native; run /reload-plugins or restart Claude Code to apply')
  await ui.unmount()
})

test('Off switches a native plugin off with the claude CLI', async ($, on) => {
  const argvs: string[][] = []
  on('process.run', (_$, e) => {
    argvs.push([...e.argv])
    return ran(e.argv[1] === 'status' ? JSON.stringify(STATUS) : 'ok')
  })
  on('ui.toast', () => ({ value: undefined }))
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.select({ key: 'place-plugin-alpha@mkt', value: 'off' })
  expect(argvs).toContainEqual(['claude', 'plugin', 'disable', 'alpha@mkt'])
  await ui.unmount()
})

const flowItems = (steps: string[], runs: 'one' | 'all' = 'all') => [
  { kind: 'skill', name: 'scoping', plugin: 'alpha@mkt', ref: 'alpha:scoping', state: 'native', runs, children: steps, workflows: [] },
  { kind: 'skill', name: 'plan', plugin: 'alpha@mkt', ref: 'alpha:plan', state: 'native', children: [], workflows: steps.includes('alpha:plan') ? ['alpha:scoping'] : [], in_menu: !steps.includes('alpha:plan') },
  { kind: 'skill', name: 'card', plugin: 'alpha@mkt', ref: 'alpha:card', state: 'native', children: [], workflows: steps.includes('alpha:card') ? ['alpha:scoping'] : [] },
]

test('a workflow edits in place: add, reorder, switch kind, and its steps leave the menu and skill list', async ($, on) => {
  const calls: string[][] = []
  let steps = ['alpha:card']
  let runs: 'one' | 'all' = 'all'
  on('process.run', (_$, e) => {
    const a = e.argv.slice(1)
    calls.push(a)
    if (a[0] === 'workflow' && a[1] === 'set') steps = a.slice(3)
    if (a[0] === 'workflow' && a[1] === 'kind') runs = a[3] === 'router' ? 'one' : 'all'
    if (a[0] === 'workflow' && a[1] === 'suggest') return ran(JSON.stringify({ suggestions: [] }))
    return ran(a[0] === 'status' ? JSON.stringify({ registry: '/r', items: flowItems(steps, runs) }) : 'ok')
  })
  on('ui.toast', () => ({ value: undefined }))
  on('ui.invalidate', () => ({ value: undefined }))
  on('command.describe', (_$, e) => ({ description: e.description, isHidden: e.isHidden }))
  on('prompt.attachment', (_$, e) => ({ text: e.text }))
  on('skill.prompt', (_$, e) => ({ text: e.text }))
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  await ui.press({ key: 'tab-workflows' })
  await ui.select({ key: 'add-alpha:scoping', value: 'alpha:plan' })
  expect(calls).toContainEqual(['workflow', 'set', 'alpha:scoping', 'alpha:card', 'alpha:plan'])
  await ui.press({ key: 'up-1' })
  expect(calls).toContainEqual(['workflow', 'set', 'alpha:scoping', 'alpha:plan', 'alpha:card'])
  await ui.press({ key: 'kind-one' })
  expect(calls).toContainEqual(['workflow', 'kind', 'alpha:scoping', 'router'])
  await ui.unmount()

  const base = { description: 'd', isHidden: false, immediate: false, provider: { plugin: 'alpha', tier: 'user' } } as const
  expect((await $.command.describe({ ...base, command: 'alpha:plan' })).isHidden).toBe(true)
  expect((await $.command.describe({ ...base, command: 'alpha:scoping' })).isHidden).toBe(false)
  const listing = await $.prompt.attachment({ type: 'skill_listing', text: '- alpha:scoping: routes\n- alpha:plan: plans', origin: { kind: 'engine' } } as never)
  expect((listing as { text: string }).text).toBe('- alpha:scoping: routes')
  const loaded = await $.skill.prompt({ skill: 'alpha:scoping', text: 'Route the request.' })
  expect(loaded.text).toContain('load it by this exact name with the Skill tool:\n- alpha:plan')
})

test('New: Claude drafts a workflow, and Keep makes it', async ($, on) => {
  const calls: string[][] = []
  on('process.run', (_$, e) => {
    const a = e.argv.slice(1)
    calls.push(a)
    if (a[1] === 'suggest') return ran(JSON.stringify({ suggestions: [] }))
    return ran(a[0] === 'status' ? JSON.stringify({ registry: '/r', items: flowItems([]) }) : 'ok')
  })
  on('model.complete', () => ({ value: { isAnswered: true, text: '{"workflow":"alpha:scoping","runs":"one","steps":["alpha:card","alpha:plan"]}', usage: {} } }) as never)
  on('ui.toast', () => ({ value: undefined }))
  on('ui.invalidate', () => ({ value: undefined }))
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  await ui.press({ key: 'tab-workflows' })
  await ui.input({ key: 'ask-input', text: 'scoping takes a card or a plan' })
  await ui.press({ key: 'keep-draft' })
  expect(calls).toContainEqual(['workflow', 'set', 'alpha:scoping', 'alpha:card', 'alpha:plan'])
  expect(calls).toContainEqual(['workflow', 'kind', 'alpha:scoping', 'router'])
  await ui.unmount()
})

test('the Skills tab hides a skill from the / menu', async ($, on) => {
  const calls: string[][] = []
  on('process.run', (_$, e) => {
    calls.push(e.argv.slice(1))
    return ran(e.argv[1] === 'status' ? JSON.stringify(STATUS) : 'ok')
  })
  on('ui.toast', () => ({ value: undefined }))
  on('ui.invalidate', () => ({ value: undefined }))
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'tab-skills' })
  await ui.press({ key: 'menu-beta:deploy' })
  expect(calls).toContainEqual(['menu', 'hide', 'beta:deploy'])
  await ui.unmount()
})

test('a warden command that will not run says so', async ($, on) => {
  on('process.run', () => ran('', 127, 'warden: not found'))
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect((await ui.find({ type: 'Text', text: /could not run/ }))?.text).toBe('warden could not run')
  await ui.unmount()
})

test('Mermaid round-trips a router with a nested sequence', async () => {
  const sk = (name: string, extra = {}) => ({ kind: 'skill' as const, name, plugin: 'h@m', ref: `h:${name}`, state: 'native' as const, ...extra })
  const skills = [
    sk('building', { runs: 'one', children: ['h:executing-plans', 'h:shipping-plans'] }),
    sk('executing-plans'),
    sk('shipping-plans', { runs: 'all', children: ['h:sandboxing-sessions', 'h:executing-plans'] }),
    sk('sandboxing-sessions'),
  ]
  const byRef = new Map(skills.map(s => [s.ref, s]))
  const text = toMermaid(skills[0]!, byRef)
  expect(text).toContain('n0{building}')
  const back = fromMermaid(text, skills, 'h@m')
  expect([...back.workflows]).toEqual([
    ['h:building', ['h:executing-plans', 'h:shipping-plans']],
    ['h:shipping-plans', ['h:sandboxing-sessions', 'h:executing-plans']],
  ])
  expect([...back.routers]).toEqual(['h:building'])
  expect(fromMermaid('flowchart LR\n  a[x] --> b[nope]', skills).unknown).toEqual(['x', 'nope'])
})
