// 手机本地缓存：打开页面先显示上次的数据，再在后台刷新。
// 退出登录时清空。聊天记录可能还没传到服务器，写了一半的推演也只在手机上，只有主动退出才删。
const P = 'mf.c.'
const unsent = key => key === P + 'draft' || key.startsWith(P + 'chat:')

export function readCache(key) {
  try { const v = localStorage.getItem(P + key); return v ? JSON.parse(v) : null } catch { return null }
}

export function writeCache(key, value) {
  const text = JSON.stringify(value)
  try { localStorage.setItem(P + key, text) } catch {
    // 空间满了：清掉旧缓存再试一次，还不行就算了
    clearCache(true)
    try { localStorage.setItem(P + key, text) } catch { /* 忽略 */ }
  }
}

export function removeCache(key) {
  try { localStorage.removeItem(P + key) } catch { /* 忽略 */ }
}

export function clearCache(keepUnsent = false) {
  try { for (const k of Object.keys(localStorage)) if (k.startsWith(P) && !(keepUnsent && unsent(k))) localStorage.removeItem(k) } catch { /* 忽略 */ }
}
