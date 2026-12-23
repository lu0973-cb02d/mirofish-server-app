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

// 文字在 locales 里，t 由界面传进来
export const runStatusText = (data, t) => {
  switch (data.runner_status) {
    case 'starting':
    case 'running':
    case 'paused': return t('step3.statusActive')
    case 'stopping': return t('step3.statusOrganizing')
    case 'completed': return t('step3.statusCompleted')
    case 'stopped': return data.error
      ? t('step3.statusEndedEarly', { error: data.error })
      : t('step3.statusStoppedByUser')
    case 'failed': return data.error || t('step3.statusFailed')
    default: return t('step3.statusChecking')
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

// 地址栏里有平台，说明是从第二步带过来的选择；否则沿用上一次推演的设置
export const rerunSettings = (settings, data) => settings.platform
  ? settings
  : {
      platform: data.platform || 'parallel',
      maxRounds: settings.maxRounds || positiveInt(data.total_rounds),
      maxRequests: settings.maxRequests || positiveInt(data.max_requests),
      autoReport: settings.autoReport && data.auto_report !== false
    }

export const startParams = (simulationId, settings, force) => ({
  simulation_id: simulationId,
  platform: settings.platform || 'parallel',
  enable_graph_memory_update: true,
  auto_report: settings.autoReport,
  ...(settings.maxRounds && { max_rounds: settings.maxRounds }),
  ...(settings.maxRequests && { max_requests: settings.maxRequests }),
  ...(force && { force: true })
})

export const rerunConfirmText = ({ platform, maxRounds, maxRequests }, t) => t('step3.rerunConfirm', {
  settings: [
    t({ twitter: 'step2.platformTwitterOnly', reddit: 'step2.platformRedditOnly' }[platform] || 'step2.platformBoth'),
    maxRounds ? t('step3.rerunRounds', { rounds: maxRounds }) : t('step3.rerunAllRounds'),
    ...(maxRequests ? [t('step3.rerunRequests', { count: maxRequests })] : [])
  ].join(' · ')
})
