// 手机本地缓存：打开页面先显示上次的数据，再在后台刷新。
// 退出登录或换服务器时清空。
const P = 'mf.c.'

export function readCache(key) {
  try { const v = localStorage.getItem(P + key); return v ? JSON.parse(v) : null } catch { return null }
}

export function writeCache(key, value) {
  const text = JSON.stringify(value)
  try { localStorage.setItem(P + key, text) } catch {
    // 空间满了：清掉旧缓存再试一次，还不行就算了
    clearCache()
    try { localStorage.setItem(P + key, text) } catch { /* 忽略 */ }
  }
}

export function clearCache() {
  try { for (const k of Object.keys(localStorage)) if (k.startsWith(P)) localStorage.removeItem(k) } catch { /* 忽略 */ }
}
