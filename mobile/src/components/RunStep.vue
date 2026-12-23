<script setup>
// 五步进度里的「推演」一步
import { ref, computed, watch, onUnmounted } from 'vue'
import { useRouter } from 'vue-router'
import { alerts, get, post, watchProject } from '../api.js'
import { toast, confirmSheet, tick } from '../ui.js'
import { copyText } from '../share.js'
import { PLATFORM_NAME, PLATFORM_OPTIONS, platformsOf, noticeLines, endSuffix, estimateText, parseMaxRequests, canRerun, lastSettings, startBody, startConfirm } from '../run.js'

const props = defineProps({ pid: String, sid: String, run: Object, state: String, ready: Boolean, total: Number, newServer: Boolean, open: Boolean })
const emit = defineEmits(['started', 'changed'])
const router = useRouter()

const busy = ref('')
const rerun = ref(false)
const platform = ref('parallel')
const rounds = ref(props.total || 0)
const maxRequests = ref('')
const autoReport = ref(true)
const estimate = ref('')

const stopping = computed(() => props.run?.runner_status === 'stopping')
const ended = computed(() => props.state === 'done' || props.state === 'fail')
const panel = computed(() => (props.state === 'wait' && props.ready) || (ended.value && rerun.value))
const notices = computed(() => noticeLines(props.run?.notice))
watch(() => props.total, v => { rounds.value = v || 0 })
watch(() => props.state, v => { if (v === 'run') rerun.value = false })

function openRerun() {
  const last = lastSettings(props.run, props.total)
  platform.value = last.platform
  rounds.value = last.rounds
  maxRequests.value = last.maxRequests
  autoReport.value = last.autoReport
  rerun.value = true
}

// 估算拿不到就不显示，不拦着开跑
let estKey = '', estValue = '', timer
async function loadEstimate() {
  const params = { platform: platform.value, max_rounds: rounds.value || undefined }
  const key = JSON.stringify([props.sid, params])
  if (key !== estKey) {
    const value = await get(`/api/simulation/${props.sid}/estimate`, params, { timeout: 8000 }).then(estimateText, () => '')
    if (value) { estKey = key; estValue = value }
    return value
  }
  return estValue
}
watch([panel, platform, rounds, () => props.newServer], () => {
  clearTimeout(timer); estimate.value = ''
  if (!panel.value || !props.newServer) return
  timer = setTimeout(async () => {
    const want = `${platform.value}/${rounds.value}`
    const text = await loadEstimate()
    if (want === `${platform.value}/${rounds.value}`) estimate.value = text
  }, 400)
}, { immediate: true })
onUnmounted(() => clearTimeout(timer))

async function act(name, fn) {
  busy.value = name
  try { await fn(); tick(); emit('changed') } catch (e) {
    toast(e.message, e.pending ? 'ok' : 'bad')
    if (e.pending) emit('changed')
  } finally { busy.value = '' }
}

async function start() {
  const max = parseMaxRequests(maxRequests.value)
  if (props.newServer && max === null) { toast('最多调用次数要填正整数', 'bad'); return }
  const options = { sid: props.sid, platform: platform.value, rounds: rounds.value, total: props.total, maxRequests: max, autoReport: autoReport.value, newServer: props.newServer }
  const again = ended.value
  busy.value = 'run'
  const text = props.newServer ? await loadEstimate() : ''
  busy.value = ''
  if (!(await confirmSheet(startConfirm({ ...options, rerun: again, estimate: text })))) return
  act('run', async () => {
    await post('/api/simulation/start', startBody({ ...options, force: again }), { timeout: 120000 })
    rerun.value = false
    emit('started')
    watchProject(props.pid, props.newServer && autoReport.value)
  })
}
async function stop() {
  if (!(await confirmSheet({ title: '停止这次推演？', body: `已经跑完的 ${props.run?.current_round || 0} 轮会保留，可以直接生成报告。\n停止后不能从下一轮接着跑，已经花掉的模型费用不会退回。`, ok: '停止推演', cancel: '继续推演', danger: true }))) return
  act('stop', () => post('/api/simulation/stop', { simulation_id: props.sid }))
}
const retryGraph = () => act('graph', () => post(`/api/simulation/${props.sid}/graph/retry`, {}, { timeout: 120000 }))
async function notifyMe() {
  if (await watchProject(props.pid, props.newServer && autoReport.value)) toast('已开启后台提醒，系统省电时可能延迟')
  else toast('没有开启：请在设置里打开推演提醒，并允许通知', 'bad')
}
async function copyDetail() {
  try { await copyText(props.run.error_detail); toast('已复制') } catch (e) { toast(e.message, 'bad') }
}
</script>

<template>
  <ul v-if="notices.length && state !== 'wait'" class="notices"><li v-for="(n, i) in notices" :key="i">{{ n }}</li></ul>

  <template v-if="state === 'run'">
    <p v-if="stopping">正在整理图谱，可能要几分钟到几十分钟。可以离开 App。</p>
    <button v-if="alerts" class="btn sm ghost" @click.stop="notifyMe">结束后通知我</button>
    <p><template v-for="(k, i) in platformsOf(run)" :key="k">{{ i ? ' · ' : '' }}{{ PLATFORM_NAME[k] }} {{ run[k + '_actions_count'] || 0 }} 个动作</template></p>
    <div v-if="!stopping" class="bar"><i :style="{ width: Math.max(2, Math.min(100, run.progress_percent || 0)) + '%' }"></i></div>
    <div class="row2"><button class="btn sm" style="flex:1" @click.stop="router.push(`/p/${pid}/feed/${sid}`)">看实时动态</button><button v-if="!stopping" class="btn sm ghost" :disabled="busy === 'stop'" @click.stop="stop">停止</button></div>
  </template>

  <template v-if="ended">
    <p v-if="state === 'done'">跑完 {{ run.current_round }}/{{ run.total_rounds }} 轮 · 共 {{ run.total_actions_count }} 个动作{{ endSuffix(run) }}</p>
    <p v-if="state === 'fail' || run.error" class="err">{{ run.error || '推演失败' }}</p>
    <details v-if="run.error_detail" class="detail" @click.stop>
      <summary>详情</summary>
      <pre>{{ run.error_detail }}</pre>
      <button class="btn sm ghost" @click.stop="copyDetail">复制</button>
    </details>
    <template v-if="run.graph_missing_count > 0">
      <p class="err">有 {{ run.graph_missing_count }} 条动作没写进图谱，报告可能缺少这部分</p>
      <button class="btn sm ghost" :disabled="busy === 'graph'" @click.stop="retryGraph">补写</button>
    </template>
    <button v-if="state === 'done' && open" class="btn sm ghost" @click.stop="router.push(`/p/${pid}/feed/${sid}`)">回看动态</button>
    <button v-if="ready && !rerun && canRerun(state, newServer)" class="btn sm ghost" @click.stop="openRerun">重新推演</button>
  </template>

  <div v-if="panel" class="panel" @click.stop>
    <template v-if="newServer">
      <label class="lbl" for="platform">平台（只跑一个约省一半模型调用）</label>
      <select id="platform" v-model="platform" class="input"><option v-for="o in PLATFORM_OPTIONS" :key="o.value" :value="o.value">{{ o.label }}</option></select>
    </template>
    <label class="lbl" for="rounds">推演轮数：<b class="num">{{ rounds }}</b> / {{ total }}（可以先少跑几轮试试）</label>
    <input id="rounds" v-model.number="rounds" type="range" min="1" :max="total || 1" class="range">
    <template v-if="newServer">
      <label class="lbl" for="max-requests">最多调用次数（可不填）</label>
      <input id="max-requests" v-model="maxRequests" class="input" inputmode="numeric" placeholder="不限">
      <label class="check"><input id="auto-report" v-model="autoReport" type="checkbox">跑完自动写报告</label>
      <p v-if="estimate" class="estimate">{{ estimate }}</p>
    </template>
    <div class="row2">
      <button id="start-run" class="btn sm" :disabled="!!busy" @click="start">{{ ended ? '重新推演' : '开始推演' }}</button>
      <button v-if="ended" class="btn sm ghost" @click="rerun = false">收起</button>
    </div>
  </div>
  <p v-else-if="state === 'wait'">环境准备好后才能开始</p>
</template>

<style scoped>
p{margin:0;color:var(--mute);font-size:13px}
.err{color:var(--bad);white-space:pre-line}
.btn.sm{align-self:flex-start}
.panel{display:flex;flex-direction:column;gap:8px}
.check{display:flex;align-items:center;gap:8px;min-height:40px;font-size:14px}
.check input{width:20px;height:20px;accent-color:var(--accent)}
.estimate{color:var(--ink)}
.range{width:100%;accent-color:var(--accent)}
.notices{margin:0;padding:8px 10px 8px 24px;border-radius:10px;background:var(--run-soft);font-size:13px;overflow-wrap:anywhere}
.detail summary{min-height:40px;display:flex;align-items:center;cursor:pointer;color:var(--accent);font-size:13px}
.detail pre{margin:0 0 8px;padding:8px;max-height:220px;overflow:auto;background:var(--sunk);border-radius:10px;font:12px/1.5 var(--mono);white-space:pre-wrap;overflow-wrap:anywhere;user-select:text}
.bar{height:6px;border-radius:3px;background:var(--line);overflow:hidden}
.bar i{display:block;height:100%;background:var(--run);border-radius:3px;transition:width 800ms var(--ease-out)}
</style>
