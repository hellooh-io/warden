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

test('a warden skill can be hidden, and a plugin moved back to native', async ($, on) => {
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
  await ui.press({ key: 'tab-skills' })
  await ui.select({ key: 'place-skill-deploy', value: 'hidden' })
  expect(calls).toContainEqual(['hide', 'beta:deploy'])
  await ui.press({ key: 'tab-plugins' })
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

test("a native plugin's skill moves its whole plugin behind warden", async ($, on) => {
  const calls: string[][] = []
  const toasts: string[] = []
  on('process.run', (_$, e) => {
    calls.push(e.argv.slice(1))
    const status = {
      ...STATUS,
      items: [...STATUS.items, { kind: 'skill', name: 'lint', plugin: 'alpha@mkt', ref: 'alpha:lint', state: 'native' }],
    }
    return ran(e.argv[1] === 'status' ? JSON.stringify(status) : 'ok')
  })
  on('ui.toast', (_$, e) => {
    toasts.push(String(e.text))
    return { value: undefined }
  })
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'tab-skills' })
  await ui.select({ key: 'place-skill-lint', value: 'hidden' })
  expect(calls).toContainEqual(['migrate', '--plugins', 'alpha@mkt', '--apply'])
  expect(calls).toContainEqual(['hide', 'alpha:lint'])
  expect(toasts[0]).toContain('moved all 1 alpha skills with it')
  await ui.unmount()
})

test('a skill put in a workflow leaves the / menu and sits under it', async ($, on) => {
  const calls: string[][] = []
  let grouped = false
  on('process.run', (_$, e) => {
    calls.push(e.argv.slice(1))
    if (e.argv[1] === 'workflow') grouped = true
    const items = [
      { kind: 'skill', name: 'scoping', plugin: 'alpha@mkt', ref: 'alpha:scoping', state: 'native', children: grouped ? ['alpha:plan'] : [] },
      { kind: 'skill', name: 'plan', plugin: 'alpha@mkt', ref: 'alpha:plan', state: 'native', workflow: grouped ? 'alpha:scoping' : null },
    ]
    return ran(e.argv[1] === 'status' ? JSON.stringify({ registry: '/r', items }) : 'ok')
  })
  on('ui.toast', () => ({ value: undefined }))
  on('ui.invalidate', () => ({ value: undefined }))
  on('command.describe', (_$, e) => ({ description: e.description, isHidden: e.isHidden }))
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'tab-skills' })
  await ui.select({ key: 'flow-plan', value: 'alpha:scoping' })
  expect(calls).toContainEqual(['workflow', 'set', 'alpha:scoping', 'alpha:plan'])
  expect((await ui.find({ type: 'Text', text: /Step of scoping/ }))?.text).toContain('out of the / menu')
  await ui.unmount()
  const base = { description: 'd', isHidden: false, immediate: false, provider: { plugin: 'alpha', tier: 'user' } } as const
  expect((await $.command.describe({ ...base, command: 'alpha:plan' })).isHidden).toBe(true)
  expect((await $.command.describe({ ...base, command: 'alpha:scoping' })).isHidden).toBe(false)
})

test('a warden command that will not run says so', async ($, on) => {
  on('process.run', () => ran('', 127, 'warden: not found'))
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect((await ui.find({ type: 'Text', text: /could not run/ }))?.text).toBe('warden could not run')
  await ui.unmount()
})
