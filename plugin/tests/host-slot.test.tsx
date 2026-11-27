import { expect, test } from 'claude-code/testing'

const STATUS = {
  registry: '/cfg/config.json',
  items: [
    { kind: 'plugin', name: 'alpha@mkt', state: 'native', migration: null },
    { kind: 'plugin', name: 'warden@mkt', state: 'native', migration: null },
    { kind: 'plugin', name: 'team@mkt', state: 'native', migration: null },
  ],
}
const ran = (stdout: string) => ({ value: { exitCode: 0, stdout, stderr: '', isStdoutTruncated: false, isStderrTruncated: false } })

const host = {
  name: 'host',
  register(on: any) {
    on('ui.render', { component: 'Pane', requestId: 'host' }, async ($: any, e: any, next: any) => {
      const { Box, Text } = $.ui.resolve(e)
      await $.warden.host({ requestId: e.requestId, shown: ['team@mkt'] })
      return h(Box, { flexDirection: 'column' }, h(Text, {}, 'Host settings'), h(Box, { key: 'warden-slot' }, await next(e)))
    })
  },
}

test("a host pane's warden-slot Box draws warden, its pickers work, and warden stays native", { plugins: [host] }, async ($, on) => {
  const calls: string[][] = []
  on('process.run', (_$, e) => {
    calls.push(e.argv.slice(1))
    return ran(e.argv[1] === 'status' ? JSON.stringify(STATUS) : 'ok')
  })
  on('ui.toast', () => ({ value: undefined }))
  const ui = await $.ui.mount({
    plugin: 'host', component: 'Pane', requestId: 'host', surface: 'desktop',
    props: { title: 'host', isFocused: false, bodyColumns: 80, placement: 'dock', scroll: { offset: 0, bodyRows: 40 }, view: {} },
  } as never)
  expect((await ui.find({ type: 'Text', text: /^alpha$/ }))?.text).toBe('alpha')
  expect((await ui.find({ type: 'Text', text: /runs this view/ }))?.text).toBe('mkt  ·  Native · runs this view')
  await ui.select({ plugin: 'warden', key: 'place-plugin-alpha@mkt', value: 'warden' } as never)
  expect(calls).toContainEqual(['migrate', '--plugins', 'alpha@mkt', '--apply'])
  // The host's own cards draw team@mkt, so warden leaves it out.
  expect(await ui.find({ type: 'Text', text: /^team$/ })).toBe(undefined)
  await ui.unmount()
})

const bystander = {
  name: 'bystander',
  register(on: any) {
    on('ui.render', { component: 'Pane', requestId: 'other' }, async (_$: any, e: any, next: any) => next(e))
  },
}

test("a pane that never asked keeps its own answer, even when it calls next", { plugins: [bystander] }, async ($, on) => {
  on('process.run', (_$, e) => ran(e.argv[1] === 'status' ? JSON.stringify(STATUS) : 'ok'))
  const ui = await $.ui.mount({
    plugin: 'bystander', component: 'Pane', requestId: 'other', surface: 'desktop',
    props: { title: 'other', isFocused: false, bodyColumns: 80, placement: 'dock', scroll: { offset: 0, bodyRows: 40 }, view: {} },
  } as never)
  expect(await ui.find({ type: 'Text', text: /^alpha$/ })).toBe(undefined)
  await ui.unmount()
})
