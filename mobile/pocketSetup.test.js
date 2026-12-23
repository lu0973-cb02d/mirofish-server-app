import test from 'node:test'
import assert from 'node:assert/strict'
import { readPocketSetup, readSetupFile } from './src/pocketSetup.js'

// 字段和 Pocket 的导出一致：Studio.java 建项目和角色，Scenario.java 排日程
const setup = {
  title: '夜间公交试行计划',
  material: '社区拟试行夜间公交。沿线住户担心噪音，费用约 1.5 元。这样划算吗？\n试行一个月后可能发生什么？',
  model: 'any', size: 3, rounds: 3, tools: false, split: true, scheduledMode: true, minutes: 60,
  actors: [
    { kind: '群体', source: '', name: '夜班员工', goal: '降低通勤费用', target: '公交公司', relation: '依赖',
      profile: { bio: '在工业区上夜班', stance: '支持', start: 20, end: 8, micro: 65, forum: 40, delay: 10, influence: 2 } },
    { kind: '机构', source: '', name: '公交公司', goal: '控制运营费用', target: '', relation: '', profile: { bio: '控制运营费用', stance: '中立' } },
    { kind: '角色', source: '', name: '沿线住户', goal: '控制夜间噪音', target: '', relation: '' }
  ],
  scheduled: [{ round: 3, text: '公布试行结果' }],
  news: [{ round: 1, text: '增加班次' }, { round: 3, scheduleId: 0, text: '模拟事件 · 公布试行结果' }]
}

test('a Pocket setup fills the three fields of the form', () => {
  const read = readPocketSetup(JSON.stringify(setup))
  assert.equal(read.name, '夜间公交试行计划')
  assert.equal(read.question, '试行一个月后可能发生什么？')
  assert.deepEqual([read.characters, read.events, read.complete], [3, 2, true])
  assert.equal(read.background, `${setup.material}

角色设定
- 夜班员工 (群体): 降低通勤费用 | 在工业区上夜班 | 立场: 支持 | 关系: 依赖 → 公交公司
- 公交公司 (机构): 控制运营费用 | 立场: 中立
- 沿线住户 (角色): 控制夜间噪音

接下来会发生的事
1. 增加班次
2. 公布试行结果`)
})

test('a setup from an older Pocket has no material, and headings can be English', () => {
  const { material, news, scheduled, ...old } = setup
  const read = readPocketSetup(JSON.stringify(old), { characters: 'Characters', stance: 'Stance', relation: 'Relation', events: 'Events' })
  assert.deepEqual([read.complete, read.question, read.events], [false, '', 0])
  assert.match(read.background, /^Characters\n- 夜班员工 \(群体\): .*\| Stance: 支持 \| Relation: 依赖 → 公交公司\n/)
})

test('an English question is found, and none is made up', () => {
  const ask = material => readPocketSetup(JSON.stringify({ ...setup, material })).question
  assert.equal(ask('The bus costs 1.5 a ride. What will residents say?'), 'What will residents say?')
  for (const nothing of ['只有资料，没有问题。', '资料见 https://a.example/list?id=3&page=2 。', '来源：a.example/list?id=3',
    'Will it work in the U.S. market next year?', '是吗？']) assert.equal(ask(nothing), '', nothing)
  assert.equal(ask('会涨价吗？参考 https://a.example/list?id=3'), '会涨价吗？')
  assert.equal(ask('居民会怎么看?\n资料：https://a.example'), '居民会怎么看?')
})

test('other files are refused', async () => {
  for (const text of ['', '{', 'null', '[]', '{"title":"x"}', '{"title":"x","actors":[]}', '{"actors":[{"name":"x"}]}', '{"title":"x","actors":[null,{"name":3}]}'])
    assert.equal(readPocketSetup(text), null, text)
  assert.equal(await readSetupFile(new Blob([' '.repeat(2e6 + 1)])), null)
  assert.equal((await readSetupFile(new Blob([JSON.stringify(setup)]))).characters, 3)
})
