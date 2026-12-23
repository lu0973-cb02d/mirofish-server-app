import { test } from 'node:test'
import assert from 'node:assert/strict'
import { upgrade, merge, outgoing, message, threadName } from './src/chat.js'

const old = { report: [{ me: true, text: '问' }, { text: '答', note: '用了 1 次分析工具' }, { text: '超时', error: true }], 2: [{ me: true, text: '你好' }] }

test('old history gets stable ids once', () => {
  const first = upgrade(old, 1000)
  assert.deepEqual(first.report.map(m => [m.role, m.content, !!m.pending, !!m.local]), [['user', '问', true, false], ['assistant', '答', true, false], ['assistant', '超时', false, true]])
  assert.deepEqual(upgrade(first), first)
  assert.equal(new Set(first.report.map(m => m.id)).size, 3)
  assert.equal(threadName('2'), 'agent-2')
})

test('server wins, unsent messages survive', () => {
  const local = upgrade(old, 1000)
  const sent = { ...local.report[0] }
  delete sent.pending
  const stale = { id: 'gone', role: 'user', content: '别处已清空' }
  const survey = [{ id: 'seen', role: 'user', content: '别处已清空的问卷' }, message('user', '问卷')]
  const out = merge({ report: [...local.report, stale], survey }, { report: [sent], 'agent-5': [{ id: 'x', role: 'user', content: '别的设备' }] })
  assert.deepEqual(out.report.map(m => m.content), ['问', '答', '超时'])
  assert.equal(out.report[0].pending, undefined)
  assert.equal(out[5][0].content, '别的设备')
  assert.deepEqual(out.survey.map(m => m.content), ['问卷'])
})

test('upload only unsent, without local fields', () => {
  const [m] = outgoing([message('user', 'a'.repeat(30000)), { id: 'done', content: 'x' }])
  assert.equal(m.content.length, 20000)
  assert.equal('pending' in m, false)
  assert.equal(outgoing(upgrade(old).report).length, 2)
  // “没答上来”的标记要跟着上传，重进后仍按出错显示
  assert.equal(outgoing([message('assistant', '没有答上来', { error: true })])[0].error, true)
})
