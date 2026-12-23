// 聊天记录：本机格式、和服务器合并
export const threadName = key => key === 'report' || key === 'survey' ? key : 'agent-' + key

let seq = 0
export const newId = () => `${Date.now().toString(36)}-${(seq++).toString(36)}-${Math.random().toString(36).slice(2, 8)}`

export const message = (role, content, extra) => ({ id: newId(), role, content, time: new Date().toISOString(), pending: true, ...extra })

// 2.0 版的记录是 {me, text, note, who, error}，没有 id。补一次后存回本机，之后重传不会重复
export function upgrade(threads, now = Date.now()) {
  const out = {}
  for (const [key, list] of Object.entries(threads || {})) {
    out[key] = list.map((m, i) => {
      if (m.id) return m
      const { me, text, error, ...rest } = m
      return {
        ...rest, id: newId(), role: me ? 'user' : 'assistant', content: String(text ?? ''),
        time: new Date(now - list.length + i).toISOString(),
        ...(error ? { error: true, local: true } : { pending: true })
      }
    })
  }
  return out
}

// 以服务器为准；本机只留下还没传上去的和只在本机显示的出错提示
export function merge(local, remote) {
  const out = {}
  for (const key of new Set([...Object.keys(local), ...Object.keys(remote || {}).map(k => k.replace(/^agent-/, ''))])) {
    const theirs = remote?.[threadName(key)]
    // 服务器不认识问卷这一组时，保留本机的
    if (!theirs && key === 'survey') { out[key] = local[key]; continue }
    const ids = new Set((theirs || []).map(m => m.id))
    const mine = (local[key] || []).filter(m => (m.pending || m.local) && !ids.has(m.id))
    out[key] = [...(theirs || []), ...mine].sort((a, b) => String(a.time || '').localeCompare(String(b.time || '')))
  }
  return out
}

export const outgoing = list => list.filter(m => m.pending).slice(-500)
  .map(({ pending, local, error, failed, ...m }) => ({ ...m, content: String(m.content).slice(0, 20000) }))
