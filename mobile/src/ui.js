// 全局界面状态：主题、提示条、确认弹层、轻触反馈
import { reactive } from 'vue'
import { Preferences } from '@capacitor/preferences'
import { Haptics, ImpactStyle } from '@capacitor/haptics'
import { Capacitor, registerPlugin } from '@capacitor/core'

export const ui = reactive({ theme: 'system', toast: null, confirm: null })

function effectiveDark() {
  if (ui.theme === 'dark') return true
  if (ui.theme === 'light') return false
  return window.matchMedia('(prefers-color-scheme: dark)').matches
}

// 安卓 App 铺满整块屏幕：状态栏、导航栏占多高由系统告诉页面，它们的图标颜色跟着页面的深浅色
const bars = Capacitor.getPlatform() === 'android' ? registerPlugin('SystemBars') : null

function keepClear({ top, bottom }) {
  document.documentElement.style.setProperty('--safe-top', `${top}px`)
  document.documentElement.style.setProperty('--safe-bottom', `${bottom}px`)
}
async function syncBars() {
  if (!bars) return
  const background = getComputedStyle(document.documentElement).getPropertyValue('--bg').trim()
  try { keepClear(await bars.paint({ dark: effectiveDark(), background })) } catch { /* 忽略 */ }
}

export async function loadTheme() {
  bars?.addListener('change', keepClear)
  const { value } = await Preferences.get({ key: 'theme' })
  await applyTheme(value || 'system', false)
  window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', syncBars)
}

export function applyTheme(mode, save = true) {
  ui.theme = mode
  const root = document.documentElement
  if (mode === 'system') root.removeAttribute('data-theme'); else root.setAttribute('data-theme', mode)
  if (save) Preferences.set({ key: 'theme', value: mode })
  return syncBars()
}

let toastTimer
export function toast(text, kind = 'ok') {
  ui.toast = { text, kind, id: Date.now() }
  clearTimeout(toastTimer)
  toastTimer = setTimeout(() => { ui.toast = null }, Math.max(2600, text.length * 130))   // 字多的多留一会儿
}

// 页面内确认：返回 Promise<boolean>；传了 input 时多一个输入框，确认后返回输入的文字
export function confirmSheet({ title, body, ok = '确定', cancel = '取消', danger = false, input, maxlength }) {
  return new Promise(resolve => { ui.confirm = { title, body, ok, cancel, danger, input, maxlength, resolve } })
}

export function tick(style = 'light') {
  if (!Capacitor.isNativePlatform()) return
  Haptics.impact({ style: style === 'heavy' ? ImpactStyle.Heavy : ImpactStyle.Light }).catch(() => {})
}

export function fmtTime(v) {
  if (!v) return ''
  const d = new Date(v)
  if (isNaN(d)) return String(v)
  const now = new Date()
  const hm = d.toTimeString().slice(0, 5)
  if (d.toDateString() === now.toDateString()) return '今天 ' + hm
  return `${d.getMonth() + 1}月${d.getDate()}日 ${hm}`
}
