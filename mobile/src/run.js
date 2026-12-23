// 推演状态、开跑设置的文字和请求参数
export const PLATFORM_NAME = { twitter: '信息流平台', reddit: '社区论坛' }
export const PLATFORM_OPTIONS = [
  { value: 'parallel', label: '两个都跑' },
  { value: 'twitter', label: '只跑信息流平台' },
  { value: 'reddit', label: '只跑社区论坛' }
]

// 这次推演跑了哪些平台；旧服务端没有 platform 字段，按两个算
export const platformsOf = run => PLATFORM_NAME[run?.platform] ? [run.platform] : ['twitter', 'reddit']

// 旧服务端重跑会删记录，跑完的那次还会一直挂着旧报告、没法重写，所以只让失败的重来
export const canRerun = (state, newServer) => state === 'fail' || (state === 'done' && newServer)

// 重新推演先按上一次的设置填好；旧服务端缺的字段用默认值
export const lastSettings = (run, total) => ({
  platform: PLATFORM_NAME[run?.platform] ? run.platform : 'parallel',
  rounds: Math.min(run?.total_rounds || total || 0, total || 0),
  maxRequests: run?.max_requests ? String(run.max_requests) : '',
  autoReport: run?.auto_report !== false
})

// 第几轮是第几天几点；第 0 轮是开场帖。旧服务端没有 start_hour，那时的推演都从 0 点开始
export function roundTime(run, round) {
  const perRound = run?.total_simulation_hours && run?.total_rounds ? run.total_simulation_hours * 60 / run.total_rounds : 60
  const minutes = (run?.start_hour || 0) * 60 + Math.max(0, round - 1) * perRound
  return `第 ${Math.floor(minutes / 1440) + 1} 天 ${String(Math.floor(minutes % 1440 / 60)).padStart(2, '0')}:00`
}

export const noticeLines = text => String(text || '').split('\n').map(x => x.trim()).filter(Boolean)

export function endSuffix(run) {
  if (run?.runner_status !== 'stopped') return ''
  return run.error ? ' · 提前结束' : ' · 手动停止'
}

export function estimateText(e) {
  const low = Number(e?.low), high = Number(e?.high)
  if (e?.low == null || e?.high == null || !(low >= 0) || !(high >= low)) return ''
  if (!high) return '这几轮都不在角色的活跃时段，预计 0 次模型调用'
  return low === high ? `预计约 ${low} 次模型调用` : `预计 ${low}–${high} 次模型调用`
}

// 空着表示不设上限；填了但不是正整数返回 null
export function parseMaxRequests(value) {
  const text = String(value ?? '').trim()
  if (!text) return 0
  return /^\d+$/.test(text) && Number(text) > 0 ? Number(text) : null
}

export function startBody({ sid, platform, rounds, total, maxRequests, autoReport, force, newServer }) {
  return {
    simulation_id: sid,
    platform: newServer ? platform : 'parallel',
    force,
    enable_graph_memory_update: true,
    ...(rounds && rounds < total ? { max_rounds: rounds } : {}),
    ...(newServer && maxRequests ? { max_requests: maxRequests } : {}),
    ...(newServer ? { auto_report: autoReport } : {})
  }
}

export function startConfirm({ platform, rounds, total, maxRequests, autoReport, rerun, newServer, estimate }) {
  const n = rounds || total
  const where = !newServer || platform === 'parallel' ? '两个平台同时进行' : `只跑${PLATFORM_NAME[platform]}`
  const lines = [`${where}，轮数越多费用越高。`]
  if (estimate) lines.push(`${estimate}（不含写报告和出错重试）。`)
  if (newServer && maxRequests) lines.push(`最多调用 ${maxRequests} 次，到了就正常结束。`)
  if (newServer && autoReport) lines.push('跑完自动写报告，会另外产生模型费用。')
  if (rerun) lines.push(newServer
    ? '旧的动作记录会移到存档、不会删除；旧报告会标为过期（仍可查看）；会重新产生模型费用；角色人设不用重做。'
    : '服务端版本较旧：上一次的动作记录和数据库会被删除，不能恢复。会重新产生模型费用；角色人设不用重做。')
  lines.push('推演在服务器上运行，可以离开 App。')
  return { title: `${rerun ? '重新推演' : '开始推演'} ${n} 轮？`, body: lines.join('\n'), ok: rerun ? '重新推演' : '开始推演', danger: rerun && !newServer }
}
