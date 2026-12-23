import { test } from 'node:test'
import assert from 'node:assert/strict'
import { platformsOf, noticeLines, endSuffix, estimateText, parseMaxRequests, startBody, startConfirm, canRerun, lastSettings, roundTime } from './src/run.js'

test('status text', () => {
  assert.deepEqual(platformsOf({ platform: 'reddit' }), ['reddit'])
  assert.deepEqual(platformsOf({ platform: 'parallel' }), ['twitter', 'reddit'])
  assert.deepEqual(platformsOf(null), ['twitter', 'reddit'])
  assert.deepEqual(noticeLines('甲\n\n乙\n'), ['甲', '乙'])
  assert.deepEqual(noticeLines(undefined), [])
  assert.equal(endSuffix({ runner_status: 'stopped', error: null }), ' · 手动停止')
  assert.equal(endSuffix({ runner_status: 'stopped', error: '重启打断' }), ' · 提前结束')
  assert.equal(endSuffix({ runner_status: 'completed' }), '')
})

test('round time starts from the hour the run started at', () => {
  const run = { total_simulation_hours: 48, total_rounds: 48, start_hour: 8 }
  assert.deepEqual([0, 1, 2, 17, 41].map(r => roundTime(run, r)), ['第 1 天 08:00', '第 1 天 08:00', '第 1 天 09:00', '第 2 天 00:00', '第 3 天 00:00'])
  assert.equal(roundTime({ total_simulation_hours: 24, total_rounds: 48, start_hour: 0 }, 4), '第 1 天 01:00')
  assert.equal(roundTime(null, 3), '第 1 天 02:00')   // 旧服务端：从 0 点开始，每轮 1 小时
})

test('estimate and limit', () => {
  assert.equal(estimateText({ low: 210, high: 260 }), '预计 210–260 次模型调用')
  assert.equal(estimateText({ low: 5, high: 5 }), '预计约 5 次模型调用')
  for (const bad of [null, {}, { low: 1 }, { low: 9, high: 1 }]) assert.equal(estimateText(bad), '')
  assert.equal(parseMaxRequests(''), 0)
  assert.equal(parseMaxRequests(' 30 '), 30)
  for (const bad of ['0', '-1', '1.5', 'abc']) assert.equal(parseMaxRequests(bad), null)
})

test('start request', () => {
  const options = { sid: 's', platform: 'twitter', rounds: 10, total: 24, maxRequests: 100, autoReport: true, force: true }
  assert.deepEqual(startBody({ ...options, newServer: true }), { simulation_id: 's', platform: 'twitter', force: true, enable_graph_memory_update: true, max_rounds: 10, max_requests: 100, auto_report: true })
  // 旧服务端不认识新选项，单平台在那边会卡住进度
  assert.deepEqual(startBody({ ...options, rounds: 24, force: false, newServer: false }), { simulation_id: 's', platform: 'parallel', force: false, enable_graph_memory_update: true })
})

test('confirm text', () => {
  const rerun = startConfirm({ platform: 'reddit', rounds: 8, total: 24, rerun: true, newServer: true, estimate: '预计 3–4 次模型调用', autoReport: true })
  for (const part of ['只跑社区论坛', '预计 3–4 次模型调用', '移到存档、不会删除', '标为过期（仍可查看）', '重新产生模型费用', '人设不用重做']) assert.match(rerun.body, new RegExp(part))
  assert.equal(rerun.title, '重新推演 8 轮？')
  assert.match(startConfirm({ rounds: 8, total: 24, rerun: true, newServer: false }).body, /会被删除/)
})

test('old server only re-runs a failed run', () => {
  assert.equal(canRerun('done', false), false)
  assert.equal(canRerun('fail', false), true)
  assert.equal(canRerun('done', true), true)
  assert.equal(canRerun('run', true), false)
})

test('a rerun starts from the last settings', () => {
  assert.deepEqual(lastSettings({ platform: 'reddit', total_rounds: 8, max_requests: 300, auto_report: false }, 72),
    { platform: 'reddit', rounds: 8, maxRequests: '300', autoReport: false })
  assert.deepEqual(lastSettings(null, 72), { platform: 'parallel', rounds: 72, maxRequests: '', autoReport: true })
})
