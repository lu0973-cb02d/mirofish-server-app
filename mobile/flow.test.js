import { test } from 'node:test'
import assert from 'node:assert/strict'
import { stageOf } from './src/flow.js'

const run = (status, extra) => ({ status: 'graph_completed', simulation_id: 's', simulation_status: status, simulation_run_status: status, ...extra })

test('home labels for run states', () => {
  assert.equal(stageOf(run('running')).label, '推演中')
  assert.equal(stageOf(run('stopping')).label, '正在整理图谱')
  assert.equal(stageOf(run('stopped'), { error: '模型额度用完' }).label, '提前结束，待生成报告')
  assert.equal(stageOf(run('stopped'), { error: null }).label, '待生成报告')
  assert.equal(stageOf(run('stopped')).label, '待生成报告')
  assert.equal(stageOf(run('failed')).label, '推演失败')
})
