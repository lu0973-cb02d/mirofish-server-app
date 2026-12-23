// App 和服务端的版本是否对得上
export const APP_API = 2

export const apiLevel = status => Number(status?.api_level) || 0
// 旧服务端没有自动步骤、平台选择、存档这些功能
export const isNewServer = status => apiLevel(status) >= 2

export function versionNotice(status, appVersion) {
  if (!status) return null
  const server = status.version || '未知'
  if (Number(status.min_app_api) > APP_API) return { key: `app:${appVersion}:${server}`, text: 'App 版本太旧，请更新 App。' }
  if (!isNewServer(status)) return { key: `server:${appVersion}:${server}`, text: '服务端版本较旧，部分新功能用不了。' }
  return null
}
