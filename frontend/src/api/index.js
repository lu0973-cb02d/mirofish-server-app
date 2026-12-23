import axios from 'axios'
import i18n, { localize } from '../i18n'

const { t } = i18n.global

const service = axios.create({
  baseURL: import.meta.env.VITE_API_BASE_URL || '',
  timeout: 300000, // 分析资料可能要几分钟
  headers: {
    'Content-Type': 'application/json',
    'X-MiroFish-Studio': '1'
  }
})

service.interceptors.request.use(config => {
  config.headers['Accept-Language'] = i18n.global.locale.value
  return config
})

service.interceptors.response.use(
  response => {
    const data = localize(response.data)
    if (data.success === false) {
      const error = new Error(data.error || data.message || t('studio.apiInvalidResponse'))
      // 202 + pending：请求已接受，事情还在做，调用方不当作失败
      error.pending = data.pending === true
      return Promise.reject(error)
    }
    return data
  },
  error => {
    // 服务器写明了原因就用它的话，否则说清楚是超时、连不上，还是服务器出错
    const { data, status } = error.response || {}
    const reason = localize(data?.error || data?.message)
    if (typeof reason === 'string' && reason) error.message = reason
    else if (status) error.message = t('studio.apiFailed', { status })
    else if (['ECONNABORTED', 'ETIMEDOUT'].includes(error.code)) error.message = t('studio.apiTimeout')
    else if (error.code !== 'ERR_CANCELED') error.message = t('studio.apiUnreachable')
    console.error('API error:', error.message)
    return Promise.reject(error)
  }
)

export default service
