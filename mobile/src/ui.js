// 全局界面状态：主题、提示条、确认弹层、轻触反馈
import { reactive } from 'vue'
import { Preferences } from '@capacitor/preferences'
import { Haptics, ImpactStyle } from '@capacitor/haptics'
import { StatusBar, Style } from '@capacitor/status-bar'
import { Capacitor } from '@capacitor/core'

export const ui = reactive({ theme: 'system', toast: null, confirm: null })

function effectiveDark() {
  if (ui.theme === 'dark') return true
  if (ui.theme === 'light') return false
  return window.matchMedia('(prefers-color-scheme: dark)').matches
}

async function syncStatusBar() {
  if (!Capacitor.isNativePlatform()) return
  try { await StatusBar.setStyle({ style: effectiveDark() ? Style.Dark : Style.Light }) } catch { /* 忽略 */ }
}

export async function loadTheme() {
  const { value } = await Preferences.get({ key: 'theme' })
  applyTheme(value || 'system', false)
  window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', syncStatusBar)
}

export function applyTheme(mode, save = true) {
  ui.theme = mode
  const root = document.documentElement
  if (mode === 'system') root.removeAttribute('data-theme'); else root.setAttribute('data-theme', mode)
  syncStatusBar()
  if (save) Preferences.set({ key: 'theme', value: mode })
}

let toastTimer
export function toast(text, kind = 'ok') {
  ui.toast = { text, kind, id: Date.now() }
  clearTimeout(toastTimer)
  toastTimer = setTimeout(() => { ui.toast = null }, 2600)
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
