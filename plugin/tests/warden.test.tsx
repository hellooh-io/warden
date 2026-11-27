import { expect, test } from 'claude-code/testing'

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

test('a workflow step leaves the / menu and the skill list, and its workflow names it', async ($, on) => {
  const items = [
    { kind: 'skill', name: 'scoping', plugin: 'alpha@mkt', ref: 'alpha:scoping', state: 'native', runs: 'one', children: ['alpha:plan'], workflows: [], in_menu: true },
    { kind: 'skill', name: 'plan', plugin: 'alpha@mkt', ref: 'alpha:plan', state: 'native', children: [], workflows: ['alpha:scoping'], in_menu: false },
  ]
  on('process.run', (_$, e) => ran(e.argv[1] === 'status' ? JSON.stringify({ registry: '/r', items }) : 'ok'))
  on('command.describe', (_$, e) => ({ description: e.description, isHidden: e.isHidden }))
  on('prompt.attachment', (_$, e) => ({ text: e.text }))
  on('skill.prompt', (_$, e) => ({ text: e.text }))
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  await ui.unmount()
  const base = { description: 'd', isHidden: false, immediate: false, provider: { plugin: 'alpha', tier: 'user' } } as const
  expect((await $.command.describe({ ...base, command: 'alpha:plan' })).isHidden).toBe(true)
  expect((await $.command.describe({ ...base, command: 'alpha:scoping' })).isHidden).toBe(false)
  const listing = await $.prompt.attachment({ type: 'skill_listing', text: '- alpha:scoping: routes\n- alpha:plan: plans', origin: { kind: 'engine' } } as never)
  expect((listing as { text: string }).text).toBe('- alpha:scoping: routes')
  const loaded = await $.skill.prompt({ skill: 'alpha:scoping', text: 'Route the request.' })
  expect(loaded.text).toContain('load it by this exact name with the Skill tool:\n- alpha:plan')
})

// A host mod that calls $.warden from its own hook, as a settings pane does.
const host = {
  name: 'host',
  register(on: any) {
    on('command.run', { command: 'probe' }, async ($: any) => {
      const moved = await $.warden.move({ kind: 'plugin', name: 'alpha@mkt', to: 'off' })
      const up = await $.warden.up({})
      const allowed = await $.warden.up({ allow: true })
      return { text: JSON.stringify({ moved, up, allowed }) }
    })
  },
}

test("a repo's required plugin will not move, up asks for approval, and an on-demand skill leaves the listing", { plugins: [host] }, async ($, on) => {
  const items = [
    { kind: 'plugin', name: 'alpha@mkt', state: 'native', migration: null, group: 'required', source: 'repo' },
    { kind: 'skill', name: 'quiet', plugin: 'alpha@mkt', ref: 'alpha:quiet', state: 'native', workflows: [], children: [], in_menu: true, visibility: 'on-demand' },
  ]
  const calls: string[][] = []
  on('process.run', (_$, e) => {
    calls.push(e.argv.slice(1))
    if (e.argv[1] === 'status') return ran(JSON.stringify({ registry: '/r', repo: '/repo', items }))
    if (e.argv[1] === 'up') return ran('  ! [claude-code] install alpha@mkt for this repo', calls.some(c => c[0] === 'allow') ? 0 : 3)
    return ran('ok')
  })
  on('prompt.attachment', (_$, e) => ({ text: e.text }))
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  await ui.unmount()
  const r = JSON.parse(String((await $.command.run({ command: 'probe', args: '' } as never) as { text: string }).text))
  expect(r.moved.ok).toBe(false)
  expect(r.moved.message).toContain('required')
  expect(r.up.needsAllow).toBe(true)
  expect(r.up.plan).toContain('install alpha@mkt')
  expect(r.allowed.ok).toBe(true)
  expect(calls).toContainEqual(['allow'])
  const listing = await $.prompt.attachment({ type: 'skill_listing', text: '- alpha:quiet: q\n- other: o', origin: { kind: 'engine' } } as never)
  expect((listing as { text: string }).text).toBe('- other: o')
})
