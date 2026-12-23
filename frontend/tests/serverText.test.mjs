import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createTranslator, isReadable, translateFields } from '../src/i18n/serverText.js'

const read = path => JSON.parse(readFileSync(new URL(path, import.meta.url), 'utf8'))
const zh = read('../../locales/zh.json'), en = read('../../locales/en.json')
const pairs = Object.keys(zh.progress).map(key => [zh.progress[key], en.progress[key]])
const translate = createTranslator({ ...Object.fromEntries(pairs), ...read('../src/i18n/server-en.json') })

test('sentences the server joins are translated one by one', () => {
  for (const [chinese, english] of [
    ['没有这场推演', 'There is no such simulation'],
    ['所有模型来源都失败了：阿里（限流）；备用（密钥不可用）。请到模型设置里检查这些来源。',
      'All model sources failed: 阿里 (rate limited); 备用 (key not usable). Please check these sources in the model settings.'],
    ['信息流平台没有跑完：连不上模型服务。请检查网络和接口地址。',
      'Feed platform did not finish: The model service cannot be reached. Check the network and the base URL.'],
    ['资料.pdf：文件是空的。\n说明.docx：不支持这种格式，请用 PDF、Markdown 或 TXT 文件。',
      '资料.pdf: The file is empty.\n说明.docx: This format is not supported. Please use a PDF, Markdown or TXT file.'],
    ['有 5 条动作没写进图谱（磁盘空间不够了），报告可能缺少这部分内容，可以稍后补写。',
      '5 actions are not in the graph (the disk is full), so the report may miss them. You can add them later.'],
    ['模型服务限流，5 分钟内自动重试。', 'The model service limits the request rate; retrying automatically within 5 minutes.'],
    ['连不上模型服务。请检查网络和接口地址。（HTTP 502，请求编号 req_1）',
      'The model service cannot be reached. Check the network and the base URL. (HTTP 502, request ID req_1)'],
    ['模型服务拒绝了请求（HTTP 400）：invalid model', 'The model service refused the request (HTTP 400): invalid model']
  ]) assert.equal(translate(chinese), english)
})

test('a sentence that arrived half in English, and a line of the run log', () => {
  assert.equal(translate('Build failed: 连不上模型服务。请检查网络和接口地址。'),
    'Build failed: The model service cannot be reached. Check the network and the base URL.')
  assert.equal(translate(`[07:12:09] INFO: ${zh.progress.startPreparingEnv}`), `[07:12:09] INFO: ${en.progress.startPreparingEnv}`)
})

test('what is not known stays as it is', () => {
  for (const text of ['这是我自己写的一句话，不在表里。', '用时 5 秒', 'all good', '', null, undefined, 7]) assert.equal(translate(text), text)
  assert.equal(translate('推演没能启动：没见过的原因.'), 'The simulation could not start: 没见过的原因.')
})

test('an unknown text of any length does not take long', () => {
  const start = performance.now()
  translate('没有见过的一句话，后面还有很多；'.repeat(400))
  translate('没有标点的一长段文字'.repeat(2000))
  translate('错误：'.repeat(40))
  translate(Array.from({ length: 30 }, (_, i) => `角色${i}：没见过的内容`).join('，'))
  assert.ok(performance.now() - start < 1000)
})

test('only the fields the server writes for the user change', () => {
  const data = { success: true, data: { name: '没有这场推演', error: '没有这场推演', logs: ['没有这场推演'],
    actions: [{ action_args: { message: '没有这场推演' }, message: '没有这场推演' }], text: '没有这场推演' } }
  assert.deepEqual(translateFields(data, translate), { success: true, data: { name: '没有这场推演', error: 'There is no such simulation',
    logs: ['There is no such simulation'], text: '没有这场推演',
    actions: [{ action_args: { message: '没有这场推演' }, message: 'There is no such simulation' }] } })
})

test('raw errors of the program are not shown', () => {
  assert.equal(isReadable('没有这场推演', 'zh'), true)
  assert.equal(isReadable('There is no such simulation', 'en'), true)
  for (const text of ['', undefined, 'Request failed with status code 500', "Error code: 400 - {'error': 1}"]) {
    assert.equal(isReadable(text, 'zh'), false)
    assert.equal(isReadable(text, 'en'), false)
  }
})
