import { expect, test } from 'claude-code/testing'

const STATUS = {
  registry: '/cfg/config.json',
  items: [
    { kind: 'plugin', name: 'alpha@mkt', state: 'native', migration: null },
    { kind: 'plugin', name: 'warden@mkt', state: 'native', migration: null },
  ],
}
const ran = (stdout: string) => ({ value: { exitCode: 0, stdout, stderr: '', isStdoutTruncated: false, isStderrTruncated: false } })

const host = {
  name: 'host',
  register(on: any) {
    on('ui.render', { component: 'Pane', requestId: 'host' }, async ($: any, e: any, next: any) => {
      const { Box, Text } = $.ui.resolve(e)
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
  await ui.unmount()
})
