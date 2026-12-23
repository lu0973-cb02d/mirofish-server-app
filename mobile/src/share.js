// 复制、分享、保存文字。安卓用自带插件，网页用浏览器能力
import { Capacitor, registerPlugin } from '@capacitor/core'

const native = Capacitor.getPlatform() === 'android' ? registerPlugin('Exporter') : null
export const canShare = !!native || !!globalThis.navigator?.share

export async function copyText(text) {
  if (native) return native.copy({ text })
  try { await navigator.clipboard.writeText(text) } catch {
    const area = Object.assign(document.createElement('textarea'), { value: text })
    document.body.append(area); area.select()
    const ok = document.execCommand('copy')
    area.remove()
    if (!ok) throw new Error('复制失败')
  }
}

export async function shareText(title, text) {
  if (native) return native.share({ title, text })
  try { await navigator.share({ title, text }) } catch (e) { if (e.name !== 'AbortError') throw new Error('分享失败') }
}

export const fileName = title => (String(title || '').replace(/[\\/:*?"<>|\n]+/g, ' ').trim().slice(0, 60) || '分析报告') + '.md'

// 返回 false 表示用户取消了
export async function saveMarkdown(title, text) {
  if (native) return (await native.save({ name: fileName(title), text })).saved
  const url = URL.createObjectURL(new Blob([text], { type: 'text/markdown;charset=utf-8' }))
  const a = Object.assign(document.createElement('a'), { href: url, download: fileName(title) })
  document.body.append(a); a.click(); a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 10000)
  return true
}

export function reportMarkdown(report) {
  if (report?.markdown_content) return report.markdown_content
  const o = report?.outline || {}
  return [`# ${o.title || '分析报告'}`, o.summary && `> ${o.summary}`, ...(o.sections || []).map(s => `## ${s.title}\n\n${s.content || ''}`)].filter(Boolean).join('\n\n')
}
