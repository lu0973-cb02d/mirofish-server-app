<script setup>
import { ref, computed, onMounted, nextTick, watch } from 'vue'
import { useRoute } from 'vue-router'
import { get, post } from '../api.js'
import { toast, tick } from '../ui.js'
import { initial } from '../flow.js'
import { renderMarkdown } from '../md.js'
import { readCache, writeCache } from '../cache.js'

const route = useRoute()
const rid = route.params.reportId
const META = 'chat-meta:' + rid, THREADS = 'chat:' + rid
const meta = readCache(META)                    // 先用上次的角色名单，打开即显示
const sid = ref(meta?.sid || '')
const profiles = ref(meta?.profiles || [])
const envAlive = ref(null)
const target = ref(readCache('chat-target:' + rid) ?? 'report')   // report | 角色下标 | survey；记住上次聊天的对象
const picked = ref(new Set())
const input = ref('')
const sending = ref(false)
const threads = ref(readCache(THREADS) || { report: [] })   // 各个对话的记录存在手机上
const listEl = ref(null)
const sheet = ref(false)                 // 选择对话对象的弹层
const q = ref('')

onMounted(async () => {
  try {
    if (!sid.value) { const r = await get(`/api/report/${rid}`); sid.value = r.simulation_id }
    const [p, env] = await Promise.all([
      get(`/api/simulation/${sid.value}/profiles/realtime`).catch(() => null),
      post('/api/simulation/env-status', { simulation_id: sid.value }).catch(() => null)])
    if (p?.profiles) { profiles.value = p.profiles; writeCache(META, { sid: sid.value, profiles: p.profiles }) }
    envAlive.value = !!env?.env_alive
  } catch (e) { toast(e.message, 'bad') }
  scroll()
})
watch(threads, v => writeCache(THREADS, v), { deep: true })
if (target.value === 'survey' || (typeof target.value === 'number' && !threads.value[target.value])) target.value = 'report'

const nameOf = (p, i) => p?.username || p?.name || `角色 ${i + 1}`
const roleOf = p => p?.profession || p?.occupation || ''
const msgs = computed(() => threads.value[target.value] || [])
const current = computed(() => target.value === 'report'
  ? { av: '报', name: '报告助手', sub: '查阅推演记录和知识图谱来回答' }
  : target.value === 'survey'
    ? { av: '问', name: '发问卷', sub: `同一个问题发给已选的 ${picked.value.size} 个角色`, alt: true }
    : { av: initial(nameOf(profiles.value[target.value], target.value)), name: nameOf(profiles.value[target.value], target.value), sub: roleOf(profiles.value[target.value]) || '推演中的角色' })
const roles = computed(() => {
  const k = q.value.trim().toLowerCase()
  return profiles.value.map((p, i) => ({ i, name: nameOf(p, i), role: roleOf(p) }))
    .filter(x => !k || x.name.toLowerCase().includes(k) || x.role.toLowerCase().includes(k))
})
const placeholder = computed(() => target.value === 'report' ? '问报告助手…' : target.value === 'survey' ? `发给已选的 ${picked.value.size} 个角色…` : `问 ${current.value.name}…`)
function choose(t) {
  target.value = t; sheet.value = false; q.value = ''; tick()
  writeCache('chat-target:' + rid, t)
  if (!threads.value[t]) threads.value[t] = []
  scroll()
}
function toggle(i) { const s = new Set(picked.value); s.has(i) ? s.delete(i) : s.add(i); picked.value = s }
async function scroll() { await nextTick(); (listEl.value?.$el || listEl.value)?.lastElementChild?.scrollIntoView?.({ behavior: 'smooth', block: 'end' }) }
const pick = (res, i) => { const r = res?.result?.results || {}; const x = r[`reddit_${i}`] || r[`twitter_${i}`]; return x?.response || x?.answer || '' }

async function send() {
  const text = input.value.trim(); if (!text || sending.value) return
  const t = target.value, list = threads.value[t]
  list.push({ me: true, text }); input.value = ''; sending.value = true; scroll()
  try {
    if (t === 'report') {
      const history = list.slice(0, -1).slice(-10).map(m => ({ role: m.me ? 'user' : 'assistant', content: m.text }))
      const r = await post('/api/report/chat', { simulation_id: sid.value, message: text, chat_history: history }, { timeout: 300000 })
      list.push({ text: r.response || r.answer || '（没有回答）', note: r.tool_calls?.length ? `用了 ${r.tool_calls.length} 次分析工具` : '' })
    } else if (t === 'survey') {
      const ids = [...picked.value]
      const r = await post('/api/simulation/interview/batch', { simulation_id: sid.value, interviews: ids.map(i => ({ agent_id: i, prompt: text })) }, { timeout: 300000 })
      for (const i of ids) list.push({ who: nameOf(profiles.value[i], i), text: pick(r, i) || '（没有回答）' })
    } else {
      const r = await post('/api/simulation/interview/batch', { simulation_id: sid.value, interviews: [{ agent_id: t, prompt: text }] }, { timeout: 300000 })
      list.push({ text: pick(r, t) || '（没有回答）' })
    }
    tick()
  } catch (e) { list.push({ text: e.message, error: true }) }
  finally { sending.value = false; scroll() }
}
</script>

<template>
  <main class="page docked chat">
    <button class="back" @click="$router.back()">‹ 报告</button>
    <!-- 顶部固定：正在和谁对话，点一下切换 -->
    <button class="who-bar" @click="sheet = true; tick()">
      <span class="av" :class="{ alt: current.alt }">{{ current.av }}</span>
      <span class="who-t"><b>{{ current.name }}</b><small>{{ current.sub }}</small></span>
      <span class="switch">切换对象<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4"><path d="M6 9l6 6 6-6"/></svg></span>
    </button>
    <p v-if="envAlive === false" class="lbl note">采访环境已经关闭，现在只能和报告助手对话。角色采访需要推演结束后环境仍在运行。</p>

    <transition name="sheet">
      <div v-if="sheet" class="scrim" @click.self="sheet = false">
        <div class="sheet pick-sheet" role="dialog" aria-modal="true" aria-label="选择对话对象">
          <div class="grip"></div>
          <h3>和谁对话</h3>
          <div class="pick-list">
            <button class="row" :class="{ on: target === 'report' }" @click="choose('report')"><span class="av">报</span><span class="who-t"><b>报告助手</b><small>查阅推演记录和知识图谱来回答</small></span></button>
            <button class="row" :class="{ on: target === 'survey' }" :disabled="!envAlive" @click="choose('survey')"><span class="av alt">问</span><span class="who-t"><b>发问卷</b><small>同一个问题发给多个角色</small></span></button>
            <div class="lbl sec">角色 · {{ profiles.length }} 个{{ envAlive === false ? ' · 采访环境已关闭' : envAlive === null ? ' · 正在检查采访环境' : '' }}</div>
            <input v-if="profiles.length > 6" v-model="q" class="search" placeholder="搜索名字或职业" autocomplete="off">
            <button v-for="r in roles" :key="r.i" class="row" :class="{ on: target === r.i }" :disabled="!envAlive" @click="choose(r.i)">
              <span class="av">{{ initial(r.name) }}</span><span class="who-t"><b>{{ r.name }}</b><small v-if="r.role">{{ r.role }}</small></span>
            </button>
            <p v-if="!roles.length" class="muted">{{ profiles.length ? '没有找到匹配的角色' : '还没有读到角色名单' }}</p>
          </div>
        </div>
      </div>
    </transition>

    <transition name="grow">
      <div v-if="target === 'survey'" class="card picker">
        <div class="lbl">选择调查对象 · 已选 {{ picked.size }} / {{ profiles.length }}</div>
        <div class="chips"><button v-for="(p, i) in profiles" :key="i" class="chip" :class="{ on: picked.has(i) }" @click="toggle(i)">{{ nameOf(p, i) }}</button></div>
      </div>
    </transition>
    <div v-if="typeof target === 'number' && (profiles[target]?.bio || profiles[target]?.persona)" class="card bio"><p>{{ profiles[target].bio || profiles[target].persona }}</p></div>

    <div v-if="!msgs.length" class="empty"><b>{{ target === 'report' ? '问问报告助手' : target === 'survey' ? '把同一个问题发给多个角色' : '采访这个角色' }}</b>{{ target === 'report' ? '它能查阅推演记录和知识图谱来回答。' : '回答来自推演里的这个角色本人。' }}</div>
    <transition-group ref="listEl" name="item" tag="div" class="msgs">
      <div v-for="(m, i) in msgs" :key="i" class="msg" :class="m.me ? 'me' : m.error ? 'bad' : 'ai'">
        <small v-if="m.who" class="who">{{ m.who }}</small>
        <div v-if="!m.me && !m.error" v-html="renderMarkdown(m.text)"></div><template v-else>{{ m.text }}</template>
        <small v-if="m.note">{{ m.note }}</small>
      </div>
      <div v-if="sending" key="typing" class="msg ai typing"><i></i><i></i><i></i></div>
    </transition-group>

    <form class="composer" @submit.prevent="send">
      <input id="ask" v-model="input" :placeholder="placeholder" autocomplete="off" enterkeyhint="send">
      <button :disabled="!input.trim() || sending || (target === 'survey' && !picked.size)" aria-label="发送"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4"><path d="M5 12h14M13 6l6 6-6 6"/></svg></button>
    </form>
  </main>
</template>

<style scoped>
.who-bar{position:sticky;top:calc(var(--safe-top) + 6px);z-index:5;width:100%;display:flex;align-items:center;gap:10px;margin:0 0 12px;padding:8px 12px 8px 8px;border:1px solid var(--line);border-radius:18px;background:var(--surface);color:var(--ink);text-align:left;cursor:pointer;box-shadow:var(--shadow);transition:border-color var(--t-mid) var(--ease)}
.who-bar:active{border-color:var(--accent)}
.who-t{flex:1;min-width:0;display:flex;flex-direction:column}
.who-t b{font-size:15px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.who-t small{color:var(--mute);font-size:12px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.switch{flex:0 0 auto;display:flex;align-items:center;gap:2px;color:var(--accent);font-size:13px;font-weight:600}
.who-bar .av,.row .av{width:34px;height:34px;border-radius:11px;font-size:14px;flex:0 0 auto}
.scrim{position:fixed;inset:0;z-index:50;background:var(--scrim);display:flex;align-items:flex-end}
.sheet{width:100%;background:var(--surface);border-radius:24px 24px 0 0;padding:10px 18px calc(var(--safe-bottom) + 16px);display:flex;flex-direction:column;gap:10px}
.sheet .grip{width:40px;height:4px;border-radius:2px;background:var(--line);margin:0 auto 6px}
.sheet h3{margin:0;font-size:18px}
.pick-sheet{max-height:78vh}
.pick-list{overflow-y:auto;display:flex;flex-direction:column;gap:4px;margin:0 -6px;padding:0 6px}
.row{display:flex;align-items:center;gap:10px;width:100%;padding:8px;border:1px solid transparent;border-radius:14px;background:none;color:var(--ink);text-align:left;cursor:pointer;transition:background-color var(--t-fast)}
.row:active{background:var(--sunk)}
.row.on{border-color:var(--accent);background:var(--accent-soft)}
.row:disabled{opacity:.45;cursor:default}
.sec{margin:8px 2px 2px}
.search{border:1px solid var(--line);background:var(--sunk);border-radius:12px;padding:9px 12px;margin-bottom:4px;color:var(--ink)}
.search:focus{outline:none;border-color:var(--accent)}
.muted{color:var(--mute);font-size:13px;margin:6px 2px}
.av{width:26px;height:26px;border-radius:9px;display:grid;place-items:center;font-size:12px;font-weight:700;background:var(--accent-soft);color:var(--accent)}
.av.alt{background:var(--run-soft);color:var(--run)}
.note{margin:0 0 10px}
.picker,.bio{margin-bottom:12px;display:flex;flex-direction:column;gap:8px;font-size:14px}
.bio p{margin:0;color:var(--mute);font-size:13px}
.chips{display:flex;flex-wrap:wrap;gap:6px;max-height:160px;overflow:auto}
.chip{border:1px solid var(--line);background:var(--surface);border-radius:999px;padding:5px 11px;font-size:13px;cursor:pointer;transition:all var(--t-fast)}
.chip.on{border-color:var(--accent);background:var(--accent-soft);color:var(--accent)}
.msgs{display:flex;flex-direction:column;gap:8px}
.msg{max-width:86%;padding:10px 13px;border-radius:16px;font-size:14px;overflow-wrap:anywhere}
.msg :deep(p){margin:0 0 6px}.msg :deep(p:last-child){margin:0}
.msg.me{align-self:flex-end;background:var(--accent);color:var(--accent-ink);border-bottom-right-radius:4px}
.msg.ai{align-self:flex-start;background:var(--surface);border:1px solid var(--line);border-bottom-left-radius:4px}
.msg.bad{align-self:flex-start;background:var(--bad-soft);color:var(--bad)}
.msg small{display:block;color:var(--mute);font-size:11px;margin-top:4px}
.msg .who{margin:0 0 2px;color:var(--accent);font-weight:600}
.typing{display:flex;gap:4px;padding:14px}
.typing i{width:7px;height:7px;border-radius:50%;background:var(--mute);animation:bob 1s infinite}
.typing i:nth-child(2){animation-delay:.15s}.typing i:nth-child(3){animation-delay:.3s}
@keyframes bob{50%{transform:translateY(-4px);opacity:.4}}
.composer{position:fixed;left:0;right:0;bottom:0;z-index:20;padding:10px 14px calc(var(--safe-bottom) + 12px);background:var(--surface);border-top:1px solid var(--line);display:flex;gap:8px}
.composer input{flex:1;min-width:0;border:1px solid var(--line);background:var(--sunk);border-radius:999px;padding:10px 14px}
.composer input:focus{outline:none;border-color:var(--accent)}
.composer button{border:0;border-radius:50%;width:42px;height:42px;background:var(--accent);color:var(--accent-ink);display:grid;place-items:center;cursor:pointer;transition:transform var(--t-fast),opacity var(--t-fast)}
.composer button:active{transform:scale(.9)}
.composer button:disabled{opacity:.4}
</style>
