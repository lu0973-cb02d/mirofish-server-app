<script setup>
import { ref, computed, onMounted, onUnmounted } from 'vue'
import { useRoute } from 'vue-router'
import { get, post } from '../api.js'
import { toast, confirmSheet, tick } from '../ui.js'
import { ACTION_LABEL, initial } from '../flow.js'
import { PLATFORM_NAME, platformsOf, noticeLines } from '../run.js'
import Seg from '../components/Seg.vue'
import { readCache, writeCache } from '../cache.js'

const route = useRoute()
const sid = route.params.simulationId
const CK = 'feed:' + sid
const cached = readCache(CK)
const platform = ref(platformsOf(cached?.run)[0])
const run = ref(cached?.run || null)
const actions = ref(cached?.actions || { twitter: [], reddit: [] })   // 每个平台最近的动作，新的在前
const busy = ref(false)
let timer, alive = true

const platforms = computed(() => platformsOf(run.value))
const stopping = computed(() => run.value?.runner_status === 'stopping')
const running = computed(() => ['starting', 'running', 'paused', 'stopping'].includes(run.value?.runner_status))
async function load() {
  try {
    // 只取进度和每个平台最近 300 条动作，不再整份下载
    const recent = platform => get(`/api/simulation/${sid}/actions`, { platform, limit: 300 }).then(d => d.actions || [])
    const r = await get(`/api/simulation/${sid}/run-status`)
    const used = platformsOf(r)
    const [twitter, reddit] = await Promise.all(['twitter', 'reddit'].map(p => used.includes(p) ? recent(p) : []))
    run.value = r; actions.value = { twitter, reddit }
    if (!used.includes(platform.value)) platform.value = used[0]
    writeCache(CK, { run: r, actions: actions.value })
  } catch (e) { toast(e.message, 'bad') }
  // 推演结束后内容不会再变，不再反复刷新
  if (alive && running.value) timer = setTimeout(load, 4000)
}
onMounted(load)
onUnmounted(() => { alive = false; clearTimeout(timer) })

const text = a => {
  const g = a.action_args || {}
  return g.content || g.quote_content || g.query || g.comment || (g.post_id ? `#${g.post_id}` : '')
}
const groups = computed(() => {
  const list = (actions.value[platform.value] || []).filter(a => a.action_type !== 'DO_NOTHING')
  const map = new Map()
  for (const a of list) { const k = a.round_num ?? 0; if (!map.has(k)) map.set(k, []); map.get(k).push(a) }
  return [...map.entries()].slice(0, 30)
})
const roundTime = r => {
  const m = r * (run.value?.total_simulation_hours && run.value?.total_rounds ? run.value.total_simulation_hours * 60 / run.value.total_rounds : 60)
  return `第 ${Math.floor(m / 1440) + 1} 天 ${String(Math.floor(m % 1440 / 60)).padStart(2, '0')}:00`
}
const left = computed(() => {
  const r = run.value; if (!r?.started_at || !r.current_round) return ''
  const per = (Date.now() - new Date(r.started_at)) / r.current_round
  const min = Math.round(per * (r.total_rounds - r.current_round) / 60000)
  return min > 0 ? ` · 约 ${min} 分钟后完成` : ''
})
async function stop() {
  if (!(await confirmSheet({ title: '停止这次推演？', body: `已经跑完的 ${run.value?.current_round || 0} 轮会保留，可以直接生成报告。\n停止后不能接着跑，已经花掉的模型费用不会退回。`, ok: '停止推演', cancel: '继续推演', danger: true }))) return
  busy.value = true
  try { await post('/api/simulation/stop', { simulation_id: sid }); tick('heavy'); toast('已停止'); clearTimeout(timer); load() }
  catch (e) { toast(e.message, 'bad') } finally { busy.value = false }
}
</script>

<template>
  <main class="page" :class="running ? 'docked' : 'bare'">
    <button class="back" @click="$router.back()">‹ 详情</button>
    <Seg v-if="platforms.length > 1" v-model="platform" :options="platforms.map(value => ({ value, label: PLATFORM_NAME[value] }))" />
    <div v-else class="lbl">这次只跑了{{ PLATFORM_NAME[platforms[0]] }}</div>
    <p v-for="(n, i) in noticeLines(run?.notice)" :key="i" class="note">{{ n }}</p>
    <div v-if="!run" class="stack" style="margin-top:12px"><div v-for="i in 4" :key="i" class="skeleton" style="height:90px"></div></div>
    <div v-else-if="!groups.length" class="empty"><b>这个平台还没有动态</b>{{ running ? '角色们正在行动，稍等一下。' : '' }}</div>
    <transition name="fade" mode="out-in">
      <div :key="platform" class="stack" style="margin-top:12px">
        <template v-for="[r, list] in groups" :key="r">
          <div class="roundtag num">第 {{ r }} 轮 · {{ roundTime(r) }}</div>
          <transition-group name="item" tag="div" class="stack">
            <div v-for="a in list" :key="a.timestamp + a.agent_id + a.action_type" class="card post">
              <div class="av" :class="{ alt: a.agent_id % 3 === 1 }">{{ initial(a.agent_name) }}</div>
              <div style="min-width:0">
                <div class="who"><b>{{ a.agent_name || '角色 ' + a.agent_id }}</b><span class="pill idle">{{ ACTION_LABEL[a.action_type] || a.action_type }}</span></div>
                <p v-if="text(a)">{{ text(a) }}</p>
              </div>
            </div>
          </transition-group>
        </template>
      </div>
    </transition>
    <div v-if="running" class="dock">
      <div class="prog"><span class="lbl num">{{ stopping ? '正在整理图谱' : `第 ${run.current_round}/${run.total_rounds} 轮${left}` }}</span><div class="bar"><i :style="{ width: (run.progress_percent || 0) + '%' }"></i></div></div>
      <button v-if="!stopping" class="btn danger sm" :disabled="busy" @click="stop">停止</button>
    </div>
  </main>
</template>

<style scoped>
.note{margin:8px 0 0;padding:8px 10px;border-radius:10px;background:var(--run-soft);font-size:13px;overflow-wrap:anywhere}
.roundtag{font-size:11px;font-weight:600;color:var(--mute);text-align:center;margin:6px 0 0}
.post{display:grid;grid-template-columns:36px minmax(0,1fr);gap:10px}
.av{width:36px;height:36px;border-radius:12px;display:grid;place-items:center;font-weight:700;background:var(--accent-soft);color:var(--accent)}
.av.alt{background:var(--run-soft);color:var(--run)}
.who{display:flex;gap:6px;align-items:center;flex-wrap:wrap}
.post p{margin:3px 0 0;font-size:14px;overflow-wrap:anywhere}
.dock{position:fixed;left:0;right:0;bottom:0;z-index:20;padding:10px 18px calc(var(--safe-bottom) + 14px);background:var(--surface);border-top:1px solid var(--line);display:flex;gap:12px;align-items:center}
.prog{flex:1;min-width:0;display:flex;flex-direction:column;gap:6px}
.bar{height:6px;border-radius:3px;background:var(--line);overflow:hidden}
.bar i{display:block;height:100%;background:var(--run);transition:width 800ms var(--ease-out)}
</style>
