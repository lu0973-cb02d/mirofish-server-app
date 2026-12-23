// 推演状态和开跑设置的判断，不依赖界面，方便单独测试。

const PLATFORMS = ['twitter', 'reddit']
const ACTIVE = ['starting', 'running', 'paused', 'stopping']

export const isActive = (status) => ACTIVE.includes(status)
export const isFinished = (status) => status === 'completed' || status === 'stopped'
export const canStop = (status) => isActive(status) && status !== 'stopping'
export const canRerun = (status) => isFinished(status) || status === 'failed'
export const canRetryGraph = (data) => isFinished(data.runner_status) && data.graph_missing_count > 0

export const visiblePlatforms = (platform) => PLATFORMS.includes(platform) ? [platform] : PLATFORMS

export const noticeLines = (notice) => String(notice || '').split('\n').map(line => line.trim()).filter(Boolean)

export const statusKind = (data) => {
  switch (data.runner_status) {
    case 'stopping': return 'organizing'
    case 'completed': return 'completed'
    case 'stopped': return data.error ? 'ended' : 'stopped'
    case 'failed': return 'error'
    default: return 'processing'
  }
}

export const runStatusText = (data) => {
  switch (data.runner_status) {
    case 'starting':
    case 'running':
    case 'paused': return '推演在后台继续运行。可以离开页面，稍后从工作台记录返回。'
    case 'stopping': return '正在整理图谱，可能要几分钟到几十分钟。整理完就能生成报告。'
    case 'completed': return '推演结果已保存，可以生成报告。刷新页面会继续查看本次记录。'
    case 'stopped': return data.error
      ? `提前结束：${data.error} 已有记录可以直接生成报告。`
      : '已手动停止。已有记录可以直接生成报告。'
    case 'failed': return data.error || '本次推演未能完成，请检查连接后再决定是否重新推演。'
    default: return '正在检查已有进度…'
  }
}

const positiveInt = (value) => {
  const number = Number(value)
  return Number.isInteger(number) && number > 0 ? number : null
}

// 开跑设置放在地址栏参数里，刷新页面不会丢
export const readRunSettings = (query = {}) => ({
  platform: ['parallel', ...PLATFORMS].includes(query.platform) ? query.platform : null,
  maxRounds: positiveInt(query.maxRounds),
  maxRequests: positiveInt(query.maxRequests),
  autoReport: query.autoReport !== '0'
})

export const settingsQuery = ({ platform, maxRounds, maxRequests, autoReport }) => ({
  platform: platform || 'parallel',
  ...(maxRounds && { maxRounds }),
  ...(maxRequests && { maxRequests }),
  ...(autoReport === false && { autoReport: '0' })
})

// 地址栏里有平台，说明是从第二步带过来的选择；否则沿用上一次推演的平台和轮数
export const rerunSettings = (settings, data) => settings.platform
  ? settings
  : { ...settings, platform: data.platform || 'parallel', maxRounds: settings.maxRounds || positiveInt(data.total_rounds) }

export const startParams = (simulationId, settings, force) => ({
  simulation_id: simulationId,
  platform: settings.platform || 'parallel',
  enable_graph_memory_update: true,
  auto_report: settings.autoReport,
  ...(settings.maxRounds && { max_rounds: settings.maxRounds }),
  ...(settings.maxRequests && { max_requests: settings.maxRequests }),
  ...(force && { force: true })
})

export const rerunConfirmText = ({ platform, maxRounds }) => {
  const platformText = { twitter: '只跑信息流平台', reddit: '只跑社区论坛' }[platform] || '两个平台都跑'
  return [
    '重新推演？',
    '旧记录会移到存档，不会删除。',
    '旧报告会标为过期，仍可查看。',
    '会重新产生模型费用。',
    '角色人设不用重做。',
    `沿用：${platformText}，${maxRounds ? `最多 ${maxRounds} 轮` : '全部轮次'}。`
  ].join('\n')
}
