// 和服务器通信。登录凭证存在手机本地（Capacitor Preferences），密码不保存。
import { Preferences } from '@capacitor/preferences'
import { Capacitor, registerPlugin } from '@capacitor/core'
import { endpoint } from './pair.js'
import { reactive } from 'vue'
import { clearCache } from './cache.js'

export const alerts = Capacitor.getPlatform() === 'android' ? registerPlugin('RunAlerts') : null

export const session = reactive({ server: '', token: '', ready: false })

export function normalizeServer(input) {
  let s = String(input || '').trim().replace(/\/+$/, '')
  if (!s) return ''
  if (!/^https?:\/\//i.test(s)) s = 'https://' + s
  return s
}

export async function loadSession() {
  const [srv, tok] = await Promise.all([Preferences.get({ key: 'server' }), Preferences.get({ key: 'session' })])
  // 默认地址只在本机打包时从 mobile/.env.local 的 VITE_DEFAULT_SERVER 读取，不写进代码仓库
  session.server = Capacitor.isNativePlatform() ? (srv.value || normalizeServer(import.meta.env.VITE_DEFAULT_SERVER || '')) : location.origin
  session.token = tok.value || ''
  session.ready = true
}

async function saveSession() {
  await Preferences.set({ key: 'server', value: session.server })
  if (session.token) await Preferences.set({ key: 'session', value: session.token })
  else await Preferences.remove({ key: 'session' })
}

export class ApiError extends Error {
  constructor(message, status = 0, code = '', data = null) { super(message); this.status = status; this.code = code; this.data = data }
}

let onAuthLost = () => {}
export function setAuthLostHandler(fn) { onAuthLost = fn }

export async function request(path, { method = 'GET', body, form, params, timeout = 60000, signal } = {}) {
  const url = new URL(session.server + path)
  if (params) for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null) url.searchParams.set(k, v)
  const headers = { 'X-MiroFish-Studio': '1', Accept: 'application/json' }
  if (session.token) headers.Authorization = 'Bearer ' + session.token
  let payload
  if (form) payload = form
  else if (body !== undefined) { headers['Content-Type'] = 'application/json'; payload = JSON.stringify(body) }
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), timeout)
  if (signal) signal.addEventListener('abort', () => controller.abort(), { once: true })
  let res
  try {
    res = await fetch(url, { method, headers, body: payload, signal: controller.signal })
  } catch (e) {
    if (signal?.aborted) throw new ApiError('已取消', 0, 'aborted')
    throw new ApiError(controller.signal.aborted ? '服务器响应超时。任务可能仍在运行，请稍后刷新查看。' : '连不上服务器，请检查网络。', 0, 'network')
  } finally { clearTimeout(timer) }
  let data = null
  try { data = await res.json() } catch { /* 非 JSON */ }
  if (res.status === 401 && data?.code === 'auth' && path !== '/studio-api/auth/login') {
    session.token = ''; clearCache(true); await saveSession(); onAuthLost()
  }
  if (!res.ok || data?.success === false) {
    const error = new ApiError(data?.error || data?.message || `请求失败（HTTP ${res.status}）`, res.status, data?.code || '', data?.data)
    error.pending = data?.pending === true   // 请求已接受，事情还在做，不算失败
    throw error
  }
  return data && 'data' in data ? data.data : data
}

export const get = (p, params, o) => request(p, { ...o, params })
export const post = (p, body, o) => request(p, { ...o, method: 'POST', body })
export const del = (p, o) => request(p, { ...o, method: 'DELETE' })

export async function login(server, password) {
  session.server = endpoint(normalizeServer(server))
  session.token = ''
  const data = await request('/studio-api/auth/login', { method: 'POST', body: { password, device: 'Android' }, timeout: 20000 })
  session.token = data.session
  clearCache(true)
  await saveSession()
}

export async function logout() {
  if (alerts) await alerts.cancel().catch(() => {})
  try { await post('/studio-api/auth/logout', {}) } catch { /* 本地照样退出 */ }
  session.token = ''
  clearCache()
  await saveSession()
}

export const alertsEnabled = async () => (await Preferences.get({ key: 'alerts' })).value !== 'off'
export async function setAlertsEnabled(on) {
  await Preferences.set({ key: 'alerts', value: on ? 'on' : 'off' })
  if (!on) await alerts?.cancel()
}
// 后台盯着这个项目，有进展时发通知。没开提醒或没给权限时什么也不做
export async function watchProject(id, autoReport = false) {
  if (!alerts || !(await alertsEnabled())) return false
  try { await alerts.watch({ id, autoReport }); return true } catch { return false }
}

// 轮询助手：直到 check 返回真或出错；返回停止函数
export function poll(fn, ms, { immediate = true } = {}) {
  let stopped = false, timer = null
  const loop = async () => {
    if (stopped) return
    try { const done = await fn(); if (done || stopped) return } catch { /* 下次再试 */ }
    timer = setTimeout(loop, ms)
  }
  if (immediate) loop(); else timer = setTimeout(loop, ms)
  return () => { stopped = true; clearTimeout(timer) }
}
