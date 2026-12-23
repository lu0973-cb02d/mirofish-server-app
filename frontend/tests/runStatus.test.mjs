import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import {
  canRerun, canRetryGraph, canStop, isActive, isFinished, noticeLines, readRunSettings,
  rerunConfirmText, rerunSettings, runStatusText, settingsQuery, startParams, statusKind, visiblePlatforms
} from '../src/utils/runStatus.js'

const locale = (name) => JSON.parse(readFileSync(new URL(`../../locales/${name}.json`, import.meta.url), 'utf8'))
const translator = (messages) => (key, params = {}) => {
  const text = key.split('.').reduce((node, part) => node?.[part], messages)
  assert.equal(typeof text, 'string', `missing ${key}`)
  return text.replace(/\{(\w+)\}/g, (_, name) => params[name])
}
const t = translator(locale('zh'))

test('stopped runs say whether the user stopped them', () => {
  assert.match(runStatusText({ runner_status: 'stopped', error: null }, t), /^已手动停止/)
  const early = runStatusText({ runner_status: 'stopped', error: '模型额度用完。' }, t)
  assert.match(early, /^提前结束：模型额度用完。/)
  assert.doesNotMatch(early, /手动/)
  assert.equal(statusKind({ runner_status: 'stopped', error: 'x' }), 'ended')
  assert.equal(statusKind({ runner_status: 'stopped' }), 'stopped')
})

test('stopping is shown as organizing the graph, not as simulating', () => {
  assert.match(runStatusText({ runner_status: 'stopping' }, t), /^正在整理图谱/)
  assert.equal(statusKind({ runner_status: 'stopping' }), 'organizing')
  assert.equal(isActive('stopping'), true)
  assert.equal(canStop('stopping'), false)
})

test('buttons follow the run status', () => {
  for (const status of ['completed', 'stopped', 'failed']) assert.equal(canRerun(status), true)
  for (const status of ['idle', 'running', 'stopping', undefined]) assert.equal(canRerun(status), false)
  assert.equal(canStop('running'), true)
  assert.equal(isFinished('failed'), false)
  assert.equal(canRetryGraph({ runner_status: 'completed', graph_missing_count: 2 }), true)
  assert.equal(canRetryGraph({ runner_status: 'stopping', graph_missing_count: 2 }), false)
  assert.equal(canRetryGraph({ runner_status: 'completed' }), false)
})

test('only the chosen platform is shown; old servers show both', () => {
  assert.deepEqual(visiblePlatforms('reddit'), ['reddit'])
  assert.deepEqual(visiblePlatforms('twitter'), ['twitter'])
  assert.deepEqual(visiblePlatforms('parallel'), ['twitter', 'reddit'])
  assert.deepEqual(visiblePlatforms(undefined), ['twitter', 'reddit'])
})

test('notices are split into lines', () => {
  assert.deepEqual(noticeLines('甲\n\n乙\n'), ['甲', '乙'])
  assert.deepEqual(noticeLines(undefined), [])
})

test('run settings survive the round trip through the address bar', () => {
  const settings = { platform: 'reddit', maxRounds: 12, maxRequests: 300, autoReport: false }
  const query = JSON.parse(JSON.stringify(settingsQuery(settings)))
  assert.deepEqual(readRunSettings(Object.fromEntries(Object.entries(query).map(([k, v]) => [k, String(v)]))), settings)
  assert.deepEqual(readRunSettings({ platform: 'x', maxRounds: '-1', maxRequests: '1.5' }),
    { platform: null, maxRounds: null, maxRequests: null, autoReport: true })
})

test('start request carries the settings and force only when asked', () => {
  assert.deepEqual(startParams('sim_1', readRunSettings({}), false),
    { simulation_id: 'sim_1', platform: 'parallel', enable_graph_memory_update: true, auto_report: true })
  assert.deepEqual(startParams('sim_1', readRunSettings({ platform: 'twitter', maxRounds: '8', maxRequests: '90' }), true),
    { simulation_id: 'sim_1', platform: 'twitter', enable_graph_memory_update: true, auto_report: true, max_rounds: 8, max_requests: 90, force: true })
})

test('rerun keeps the settings of the last run', () => {
  const last = { platform: 'reddit', total_rounds: 24, max_requests: 300, auto_report: false }
  const again = rerunSettings(readRunSettings({}), last)
  assert.deepEqual(again, { platform: 'reddit', maxRounds: 24, maxRequests: 300, autoReport: false })
  assert.deepEqual(rerunSettings(readRunSettings({}), {}),
    { platform: 'parallel', maxRounds: null, maxRequests: null, autoReport: true })
  // A choice carried over from step two wins, including "all rounds".
  assert.equal(rerunSettings(readRunSettings({ platform: 'parallel' }), last).maxRounds, null)
  const text = rerunConfirmText(again, t)
  for (const part of ['存档', '不会删除', '过期', '费用', '不用重做', '只跑社区论坛', '24 轮', '300 次']) assert.ok(text.includes(part), part)
})

test('run status texts exist in both languages', () => {
  const en = translator(locale('en'))
  for (const status of ['idle', 'running', 'stopping', 'completed', 'stopped', 'failed']) runStatusText({ runner_status: status }, en)
  assert.match(runStatusText({ runner_status: 'stopped', error: 'Quota.' }, en), /^Ended early: Quota\./)
  assert.ok(rerunConfirmText({ platform: 'parallel', maxRounds: null }, en).includes('all rounds'))
})
