import test from 'node:test'
import assert from 'node:assert/strict'
import { createSaver, interviewAnswer, lastSurvey, mergeThread, newMessage } from '../src/utils/chatThreads.js'

test('messages sent before the history arrived stay, in order and once', () => {
  const saved = [{ id: 'a', time: '2026-01-01T00:00:00Z' }, { id: 'c', time: '2026-01-01T00:00:02Z' }]
  const mine = [{ id: 'b', time: '2026-01-01T00:00:01Z' }, { id: 'c', time: '2026-01-01T00:00:02Z' }]
  assert.deepEqual(mergeThread(saved, mine).map(message => message.id), ['a', 'b', 'c'])
  assert.notEqual(newMessage('user', '问').id, newMessage('user', '问').id)
})

test('what could not be saved goes along with the next message', async () => {
  const sent = []
  let down = true
  const { save } = createSaver(async (thread, messages) => {
    if (down) throw new Error('offline')
    sent.push([thread, messages.map(message => message.content)])
  })
  await save('report', newMessage('user', '一'))
  down = false
  await Promise.all([save('report', newMessage('assistant', '二')), save('agent-1', newMessage('user', '三'))])
  await save('report')
  assert.deepEqual(sent, [['report', ['一', '二']], ['agent-1', ['三']]])
})

test('a cleared thread does not come back with the next message', async () => {
  const calls = []
  let down = true
  const { save, clear } = createSaver(async (thread, messages) => {
    if (down) throw new Error('offline')
    calls.push(messages.map(message => message.content))
  }, async () => {
    if (down) throw new Error('offline')
    calls.push('clear')
  })
  await save('report', newMessage('user', '旧'))
  await assert.rejects(clear('report'), /offline/)
  down = false
  const cleared = clear('report')
  await Promise.all([cleared, save('report', newMessage('user', '新'))])
  assert.deepEqual(calls, ['clear', ['新']])
})

test('an interview gives the answer, or the reason there is none', () => {
  const data = { result: { results: { twitter_0: { response: '支持' } }, errors: { reddit_0: { error: '限流' }, reddit_1: { error: '限流' } } } }
  assert.deepEqual(interviewAnswer(data, 0), { text: '支持', reason: '限流' })
  assert.deepEqual(interviewAnswer(data, 1), { text: '', reason: '限流' })
  assert.deepEqual(interviewAnswer(data, 2), { text: '', reason: '' })
  assert.deepEqual(interviewAnswer({}, 0), { text: '', reason: '' })
})

test('the last survey is shown again after a reload', () => {
  const thread = [
    { role: 'user', content: '旧问题' }, { role: 'assistant', content: '旧回答', who: '甲' },
    { role: 'user', content: '新问题' }, { role: 'assistant', content: '同意', who: '甲' }, { role: 'assistant', content: '反对', who: '乙' }
  ]
  assert.deepEqual(lastSurvey(thread).map(item => [item.agent_name, item.question, item.answer]),
    [['甲', '新问题', '同意'], ['乙', '新问题', '反对']])
  assert.deepEqual([lastSurvey(), lastSurvey(thread.slice(0, 1))], [[], []])
})
