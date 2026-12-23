// 和手机端共用服务器上的同一份对话记录，按对象分组：report 是报告助手，agent-3 是 3 号角色，survey 是问卷

let count = 0
export const newMessage = (role, content, extra) => ({
  id: `${Date.now().toString(36)}-${(count++).toString(36)}-${Math.random().toString(36).slice(2, 8)}`,
  role,
  content,
  time: new Date().toISOString(),
  ...extra
})

// 读到服务器的记录时，这一页可能已经发过消息了
export const mergeThread = (saved = [], mine = []) => {
  const known = new Set(saved.map(message => message.id))
  return [...saved, ...mine.filter(message => !known.has(message.id))]
    .sort((a, b) => String(a.time).localeCompare(String(b.time)))
}

// 按顺序存到服务器。没存上的留着，和下一条一起再存；重复的 id 服务器会忽略
export function createSaver(post, remove) {
  const waiting = {}
  let queue = Promise.resolve()
  const drop = (thread, done) => { waiting[thread] = (waiting[thread] || []).filter(message => !done.includes(message)) }
  return {
    save(thread, ...messages) {
      waiting[thread] = [...(waiting[thread] || []), ...messages]
      queue = queue.then(async () => {
        const batch = waiting[thread]
        if (!batch.length) return
        try { await post(thread, batch); drop(thread, batch) } catch { /* 下次再存 */ }
      })
      return queue
    },
    // 排在前面的存完之后再清，之前没存上的也不再存
    clear(thread) {
      const before = waiting[thread] || []
      const cleared = queue.then(() => remove(thread)).then(() => drop(thread, before))
      queue = cleared.catch(() => {})
      return cleared
    }
  }
}

// 一个角色在采访结果里的回答；没答上来时是原因
export const interviewAnswer = (data, agentIndex) => {
  const { results, errors } = data?.result || {}
  const keys = [`reddit_${agentIndex}`, `twitter_${agentIndex}`]
  return {
    text: keys.map(key => results?.[key]?.response).find(Boolean) || '',
    reason: keys.map(key => errors?.[key]?.error).find(Boolean) || ''
  }
}

// 最近一次问卷：最后一个问题和它的回答
export const lastSurvey = (messages = []) => {
  const start = messages.findLastIndex(message => message.role === 'user')
  return start < 0 ? [] : messages.slice(start + 1).filter(message => message.who).map(message => ({
    agent_name: message.who, question: messages[start].content, answer: message.content
  }))
}
