<script setup>
import { ref, computed, onMounted, onUnmounted } from 'vue'
import { useRouter } from 'vue-router'
import { get, post, poll } from '../api.js'
import { toast, fmtTime, tick } from '../ui.js'
import { stageOf } from '../flow.js'
import Ring from '../components/Ring.vue'
import { readCache, writeCache } from '../cache.js'

const router = useRouter()
const cached = readCache('home')            // 先显示上次的数据
const status = ref(cached?.status || null)
const records = ref(cached?.records || null)
const error = ref('')
const starting = ref(false)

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

const projects = computed(() => (records.value?.projects || [])
  .map(p => ({ ...p, stage: stageOf(p) }))
  .sort((a, b) => String(b.updated_at || b.created_at).localeCompare(String(a.updated_at || a.created_at))))
const live = computed(() => {
  const p = projects.value.find(x => x.stage.cls === 'run')
  if (!p) return null
  const sim = records.value.simulations.find(s => s.simulation_id === p.simulation_id) || {}
  return { ...p, sim }
})

async function startEngine() {
  starting.value = true
  try { await post('/studio-api/engine/start', {}, { timeout: 95000 }); toast('推演引擎已启动'); tick(); load() }
  catch (e) { toast(e.message, 'bad') } finally { starting.value = false }
}
</script>

<template>
  <main class="page">
    <div class="h"><h1>推演</h1></div>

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
    <div v-if="!records && !error" class="stack"><div v-for="i in 3" :key="i" class="skeleton" style="height:82px"></div></div>
    <div v-else-if="records && !projects.length" class="empty"><b>还没有推演</b>点下面的“+”上传材料，开始第一次推演。</div>
    <div class="stack">
      <div v-for="(p, i) in projects" :key="p.project_id" class="card rec tap rise" :style="{ '--i': i }" @click="router.push('/p/' + p.project_id)">
        <b>{{ p.name || '未命名推演' }}</b><span class="pill" :class="p.stage.cls"><span v-if="p.stage.cls === 'run'" class="dot"></span>{{ p.stage.label }}</span>
        <span class="sub">{{ fmtTime(p.updated_at || p.created_at) }}</span>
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
.live .lbl{color:color-mix(in srgb,var(--hero-ink) 70%,transparent)}
.live h3{margin:2px 0 4px;font-size:17px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.live small{color:color-mix(in srgb,var(--hero-ink) 75%,transparent)}
.spinner-box{width:74px;height:74px;display:grid;place-items:center;flex:0 0 auto}
.spinner-box .spin{width:34px;height:34px;border-width:4px;color:var(--accent)}
.rec{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:4px 10px;align-items:center}
.rec b{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.rec .sub{grid-column:1/-1;color:var(--mute);font-size:12px}
.stages{grid-column:1/-1;display:grid;grid-template-columns:repeat(5,1fr);gap:4px;margin-top:4px}
.stages i{height:4px;border-radius:2px;background:var(--line);transition:background-color var(--t-slow)}
.stages i.d{background:var(--ok)} .stages i.r{background:var(--run);animation:pulse 1.6s ease-in-out infinite} .stages i.x{background:var(--bad)}
</style>
