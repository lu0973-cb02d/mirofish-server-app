<script setup>
import { ref, computed, onMounted, onUnmounted } from 'vue'
import { useRouter } from 'vue-router'
import { get, post, del, poll } from '../api.js'
import { toast, fmtTime, tick, confirmSheet } from '../ui.js'
import { isNewServer, versionNotice } from '../compat.js'
import { stageOf } from '../flow.js'
import Ring from '../components/Ring.vue'
import { readCache, writeCache, removeCache } from '../cache.js'

const router = useRouter()
const cached = readCache('home')            // 先显示上次的数据
const status = ref(cached?.status || null)
const records = ref(cached?.records || null)
const error = ref('')
const starting = ref(false)
const q = ref('')
const menu = ref('')                        // 正在管理哪个项目
const questions = ref({})                   // records 里没有问题原文，搜索时另外取
const DISMISS = 'mf.dismissed-version'
const dismissed = ref(localStorage.getItem(DISMISS))
const appVersion = __APP_VERSION__

async function load() {
  try {
    const [s, r] = await Promise.all([get('/studio-api/status'), get('/studio-api/records')])
    status.value = s; records.value = r; error.value = ''
    writeCache('home', { status: s, records: r })
  } catch (e) { error.value = e.message }
}
let stop
onMounted(() => { stop = poll(load, 6000) })
onUnmounted(() => stop?.())

const simOf = p => records.value?.simulations?.find(s => s.simulation_id === p.simulation_id)
const projects = computed(() => (records.value?.projects || [])
  .map(p => ({ ...p, stage: stageOf(p, simOf(p)) }))
  .sort((a, b) => String(b.updated_at || b.created_at).localeCompare(String(a.updated_at || a.created_at))))
const live = computed(() => {
  const p = projects.value.find(x => x.stage.cls === 'run')
  if (!p) return null
  return { ...p, sim: simOf(p) || {} }
})
const shown = computed(() => {
  const k = q.value.trim().toLowerCase()
  return !k ? projects.value : projects.value.filter(p => `${p.name || ''}\n${questions.value[p.project_id] || ''}`.toLowerCase().includes(k))
})
const notice = computed(() => { const n = versionNotice(status.value, appVersion); return n && n.key !== dismissed.value ? n : null })
function dismiss() { dismissed.value = notice.value.key; localStorage.setItem(DISMISS, dismissed.value) }
async function loadQuestions() {
  try {
    const list = await get('/api/graph/project/list', { limit: 500 })
    questions.value = Object.fromEntries((list || []).map(p => [p.project_id, p.simulation_requirement]))
  } catch { /* 取不到时只按名称搜 */ }
}
async function rename(p) {
  const name = await confirmSheet({ title: '改名', input: p.name || '', maxlength: 60, ok: '保存' })
  if (name === false) return
  if (!name.trim()) { toast('名字不能为空', 'bad'); return }
  try { await post(`/api/graph/project/${p.project_id}/rename`, { name: name.trim() }); menu.value = ''; toast('已改名'); load() }
  catch (e) { toast(e.status === 404 || e.status === 405 ? '服务端版本较旧，不能改名' : e.message, 'bad') }
}
async function remove(p) {
  const body = isNewServer(status.value)
    ? '会删掉项目、图谱、推演记录和报告，不能恢复。'
    : '服务端版本较旧：只删项目和图谱，推演记录和报告会留在服务器上。删掉后不能恢复。'
  if (!(await confirmSheet({ title: `删除「${p.name || '未命名推演'}」？`, body, ok: '删除', danger: true }))) return
  try {
    const result = await del(`/api/graph/project/${p.project_id}`, { timeout: 180000 })
    removeCache('detail:' + p.project_id); menu.value = ''; toast('已删除'); tick(); load()
    if (result?.warning) await confirmSheet({ title: '项目已删除', body: result.warning, ok: '知道了', cancel: '' })
  } catch (e) { toast(e.message, 'bad') }
}

async function startEngine() {
  starting.value = true
  try { await post('/studio-api/engine/start', {}, { timeout: 95000 }); toast('推演引擎已启动'); tick(); load() }
  catch (e) { toast(e.message, 'bad') } finally { starting.value = false }
}
</script>

<template>
  <main class="page">
    <div class="h"><h1>推演</h1></div>
    <div v-if="notice" class="card notice"><span>{{ notice.text }}</span><button class="btn sm ghost" @click="dismiss">知道了</button></div>

    <div class="engine rise">
      <template v-if="status">
        <span class="pill" :class="status.engine.healthy ? 'ok' : 'bad'"><span class="dot"></span>{{ status.engine.healthy ? '引擎运行中' : '引擎未运行' }}</span>
        <span class="pill idle">模型 · {{ status.active_model.model || '未选择' }}</span>
        <span class="pill idle">Zep · {{ status.zep.available }} 个可用</span>
      </template>
      <template v-else-if="!error"><span class="skeleton" style="width:220px;height:24px"></span></template>
    </div>

    <transition name="grow">
      <div v-if="error" class="card notice">{{ error }}<button class="btn sm ghost" @click="load">重试</button></div>
      <div v-else-if="status && !status.engine.healthy" class="card notice">
        <span>推演引擎没有运行，新建和推演都需要先启动它。</span>
        <button class="btn sm" :disabled="starting || !status.active_model.model" @click="startEngine">{{ starting ? '启动中…' : '启动' }}</button>
      </div>
      <div v-else-if="status && !status.active_model.model" class="card notice">
        <span>还没有选择模型。先在设置里添加模型和 Zep 连接。</span><button class="btn sm" @click="router.push('/settings/models')">去设置</button>
      </div>
    </transition>

    <transition name="fade">
      <div v-if="live" class="card live tap rise" @click="router.push('/p/' + live.project_id)">
        <Ring v-if="live.stage.step === 2" :value="live.sim.current_round || 0" :total="live.sim.total_rounds || 0" />
        <div v-else class="spinner-box"><span class="spin"></span></div>
        <div style="min-width:0">
          <span class="lbl">正在进行 · 第 {{ live.stage.step + 1 }} 步</span>
          <h3>{{ live.name }}</h3>
          <small>{{ live.stage.label }} · 点开查看进度</small>
        </div>
      </div>
    </transition>

    <div class="section-t">全部记录</div>
    <input v-if="projects.length" id="search" v-model="q" class="input search" type="search" placeholder="搜索名称或问题" autocomplete="off" @focus.once="loadQuestions">
    <div v-if="projects.length && !shown.length" class="empty"><b>没有找到匹配的项目</b></div>
    <div v-if="!records && !error" class="stack"><div v-for="i in 3" :key="i" class="skeleton" style="height:82px"></div></div>
    <div v-else-if="records && !projects.length" class="empty"><b>还没有推演</b>点下面的“+”上传材料，开始第一次推演。</div>
    <div class="stack">
      <div v-for="(p, i) in shown" :key="p.project_id" class="card rec tap rise" :style="{ '--i': i }" @click="router.push('/p/' + p.project_id)">
        <b>{{ p.name || '未命名推演' }}</b><span class="pill" :class="p.stage.cls"><span v-if="p.stage.cls === 'run'" class="dot"></span>{{ p.stage.label }}</span>
        <span class="sub">{{ fmtTime(p.updated_at || p.created_at) }}</span>
        <button class="more" :aria-expanded="menu === p.project_id" @click.stop="menu = menu === p.project_id ? '' : p.project_id">管理</button>
        <div v-if="menu === p.project_id" class="ops" @click.stop><button class="btn sm ghost" @click="rename(p)">改名</button><button class="btn sm danger" @click="remove(p)">删除</button></div>
        <div class="stages"><i v-for="(m, k) in p.stage.marks" :key="k" :class="m"></i></div>
      </div>
    </div>
  </main>
</template>

<style scoped>
.engine{display:flex;flex-wrap:wrap;gap:6px;margin-bottom:14px;min-height:24px}
.notice{display:flex;gap:10px;align-items:center;font-size:14px;margin-bottom:12px;background:var(--run-soft);border-color:transparent;color:var(--ink)}
.notice span{flex:1}
.live{display:flex;gap:14px;align-items:center;background:var(--hero);color:var(--hero-ink);border:0;box-shadow:var(--shadow)}
.live .lbl{color:var(--hero-ink);color:color-mix(in srgb,var(--hero-ink) 70%,transparent)}
.live h3{margin:2px 0 4px;font-size:17px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.live small{color:var(--hero-ink);color:color-mix(in srgb,var(--hero-ink) 75%,transparent)}
.spinner-box{width:74px;height:74px;display:grid;place-items:center;flex:0 0 auto}
.spinner-box .spin{width:34px;height:34px;border-width:4px;color:var(--accent)}
.rec{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:4px 10px;align-items:center}
.rec b{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.rec .sub{color:var(--mute);font-size:12px}
.more{border:0;background:none;color:var(--accent);font-size:13px;min-height:40px;min-width:48px;cursor:pointer}
.ops{grid-column:1/-1;display:flex;gap:8px;justify-content:flex-end}
.search{margin-bottom:10px}
.stages{grid-column:1/-1;display:grid;grid-template-columns:repeat(5,1fr);gap:4px;margin-top:4px}
.stages i{height:4px;border-radius:2px;background:var(--line);transition:background-color var(--t-slow)}
.stages i.d{background:var(--ok)} .stages i.r{background:var(--run);animation:pulse 1.6s ease-in-out infinite} .stages i.x{background:var(--bad)}
</style>
