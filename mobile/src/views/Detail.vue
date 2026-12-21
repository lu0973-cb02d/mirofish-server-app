<script setup>
import { ref, reactive, computed, onMounted, onUnmounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { alerts, get, post } from '../api.js'
import { toast, confirmSheet, tick } from '../ui.js'
import { readCache, writeCache } from '../cache.js'

async function watchRun() {
  try { await alerts.watch({ id: sid.value }); toast('已开启后台提醒，系统省电时可能延迟') }
  catch (e) { toast(e.message, 'bad') }
}

const route = useRoute(), router = useRouter()
const pid = route.params.projectId
const CK = 'detail:' + pid
// 先显示上次的数据，再在后台刷新
const s = reactive({ project: null, rec: {}, graph: null, gtask: null, sim: null, prep: null, cfg: null, run: null, report: null, reportStep: '', ...readCache(CK) })
let logFrom = 0                        // 报告日志已读到第几行，只取新增部分
const busy = ref('')
const error = ref('')
const rounds = ref(0)
const open = ref(-1)                   // 手动展开的已完成步骤

const sid = computed(() => s.rec.simulation_id || s.sim?.simulation_id || '')
const rid = computed(() => s.rec.report_id || s.report?.report_id || '')

// 每一步的状态：wait | run | done | fail
const steps = computed(() => {
  const p = s.project
  // 服务重启后构建任务会被标成失败，项目却还写着"正在构建"：按失败处理，给出重试
  const g = !p ? 'wait' : p.status === 'graph_completed' ? 'done' : p.status === 'failed' ? 'fail'
    : p.status === 'graph_building' ? (s.gtask?.status === 'failed' ? 'fail' : 'run') : 'wait'
  let e = 'wait'
  if (g === 'done' && sid.value) {
    const st = s.sim?.status
    // 推演失败时后端也会把整个模拟标成 failed；环境已经生成好的，不算第 2 步失败
    e = st === 'failed' ? (s.sim.config_generated ? 'done' : 'fail') : st === 'preparing' ? 'run' : (st && st !== 'created') ? 'done' : 'wait'
  }
  let r = 'wait'
  const rs = s.run?.runner_status
  if (e === 'done' && rs && rs !== 'idle') r = ['completed', 'stopped'].includes(rs) ? 'done' : rs === 'failed' ? 'fail' : 'run'
  let rep = 'wait'
  if (r === 'done' && rid.value) rep = s.report?.status === 'completed' ? 'done' : s.report?.status === 'failed' ? 'fail' : 'run'
  const chat = rep === 'done' ? 'done' : 'wait'
  return [g, e, r, rep, chat]
})
const current = computed(() => { const i = steps.value.findIndex(x => x !== 'done'); return i < 0 ? 4 : i })
const totalRounds = computed(() => {
  const t = s.cfg?.config?.time_config
  return t?.total_simulation_hours && t?.minutes_per_round ? Math.floor(t.total_simulation_hours * 60 / t.minutes_per_round) : 0
})
const anyRunning = computed(() => steps.value.includes('run'))

async function refresh() {
  try {
    const [project, records] = await Promise.all([get(`/api/graph/project/${pid}`), get('/studio-api/records')])
    s.project = project
    s.rec = records.projects.find(x => x.project_id === pid) || {}
    error.value = ''
    const jobs = []
    if (project.status === 'graph_building' && project.graph_build_task_id) {
      jobs.push(get(`/api/graph/task/${project.graph_build_task_id}`).then(v => { s.gtask = v }, () => {}))
    }
    const gid = project.graph_id
    if (project.status === 'graph_completed' && gid && s.graph?.gid !== gid) {
      // 图谱建好后不会再变，数字存在手机上，不用每次下载整张图
      const c = readCache('graph:' + gid)
      if (c) s.graph = c
      else jobs.push(get(`/api/graph/data/${gid}`).then(d => {
        if (!d) return
        s.graph = { gid, nodes: d.node_count, edges: d.edge_count, types: project.ontology?.entity_types?.length || 0 }
        writeCache('graph:' + gid, s.graph)
      }, () => {}))
    }
    if (sid.value) jobs.push((async () => {
      const [sim, run] = await Promise.all([get(`/api/simulation/${sid.value}`), get(`/api/simulation/${sid.value}/run-status`).catch(() => null)])
      s.sim = sim; s.run = run
      if (sim.status === 'preparing') {
        s.cfg = null; rounds.value = 0     // 重新准备后要读新参数
        s.prep = await post('/api/simulation/prepare/status', { simulation_id: sid.value }).catch(() => null)
      } else if (sim.status !== 'created' && !s.cfg?.config) {
        s.cfg = await get(`/api/simulation/${sid.value}/config/realtime`).catch(() => null)
      }
      if (totalRounds.value && !rounds.value) rounds.value = totalRounds.value
    })())
    if (rid.value) jobs.push((async () => {
      s.report = await get(`/api/report/${rid.value}`).catch(() => s.report)
      if (s.report?.status === 'completed') return
      const log = await get(`/api/report/${rid.value}/agent-log`, { from_line: logFrom }).catch(() => null)
      const logs = log?.logs || []
      logFrom = log?.next_line ?? (logFrom + logs.length)
      const last = logs.filter(l => l.action === 'section_start' || l.action === 'planning_start').pop()
      if (last) s.reportStep = last.action === 'planning_start' ? '正在规划大纲' : '正在写：' + (last.details?.section_title || last.section_title || `第 ${(last.section_index ?? 0) + 1} 章`)
      else if (!s.reportStep) s.reportStep = '正在准备'
    })())
    await Promise.all(jobs)
    const { project: pj, rec, graph, sim, cfg, run, report } = s
    writeCache(CK, { project: pj, rec, graph, sim, cfg, run, report })
  } catch (e) { error.value = e.message }
}

let timer, alive = true
async function loop() { await refresh(); if (alive) timer = setTimeout(loop, anyRunning.value ? 3000 : 10000) }
onMounted(loop)
onUnmounted(() => { alive = false; clearTimeout(timer) })
async function act(name, fn) {
  busy.value = name
  try { await fn(); tick(); await refresh() } catch (e) { toast(e.message, 'bad') } finally { busy.value = '' }
}

// 不强制从头重建：后端会先看 Zep 里的数据能不能接着用（服务重启或等待超时后常常已经处理完）
const buildGraph = () => act('graph', async () => {
  const send = () => post('/api/graph/build', { project_id: pid, force: false }, { timeout: 120000 })
  try { await send() } catch (e) {
    if (e.status === 409) await send()   // 中断的构建已被标为失败，再发一次就会重新构建
    else throw e
  }
})
// 材料分析（生成本体）就失败了：没有本体，构建图谱不可能成功
const ontologyFailed = computed(() => s.project?.status === 'failed' && !s.project?.ontology?.entity_types?.length)
const graphError = computed(() => {
  const e = s.project?.error || (s.gtask?.status === 'failed' ? s.gtask?.error || s.gtask?.message : '') || ''
  if (/did not finish within/.test(e)) return 'Zep 处理太久，等待超时了。点重试会接着用 Zep 已经处理好的数据，不用重新上传。'
  if (/HTTP 404|NotFound/i.test(e)) return '调用模型时返回"找不到"（404），通常是模型名称或接口地址填错了。'
  return e || '图谱构建失败'
})
async function prepare() {
  if (!(await confirmSheet({ title: '准备推演环境？', body: '会调用模型为每个角色写人设、生成推演参数，产生模型费用，通常要几分钟到十几分钟。', ok: '开始准备' }))) return
  act('env', async () => {
    let id = sid.value
    if (!id) {
      const c = await post('/api/simulation/create', { project_id: pid, graph_id: s.project.graph_id, enable_twitter: true, enable_reddit: true })
      id = c.simulation_id; s.sim = { simulation_id: id, status: 'created' }
    }
    await post('/api/simulation/prepare', { simulation_id: id, use_llm_for_profiles: true, parallel_profile_count: 5, force_regenerate: steps.value[1] === 'fail' }, { timeout: 120000 })
  })
}
async function start() {
  const n = rounds.value || totalRounds.value
  if (!(await confirmSheet({ title: `开始推演 ${n} 轮？`, body: `两个平台同时进行，每一轮都会调用模型，轮数越多费用越高。\n推演在服务器上运行，可以离开 App。`, ok: '开始推演' }))) return
  act('run', () => post('/api/simulation/start', { simulation_id: sid.value, platform: 'parallel', force: steps.value[2] === 'fail', enable_graph_memory_update: true, ...(n && n < totalRounds.value ? { max_rounds: n } : {}) }, { timeout: 120000 }))
}
async function stopRun() {
  if (!(await confirmSheet({ title: '停止这次推演？', body: `已经跑完的 ${s.run?.current_round || 0} 轮会保留，可以直接生成报告。\n停止后不能从下一轮接着跑，已经花掉的模型费用不会退回。`, ok: '停止推演', cancel: '继续推演', danger: true }))) return
  act('stop', () => post('/api/simulation/stop', { simulation_id: sid.value }))
}
const genReport = () => act('report', async () => {
  const r = await post('/api/report/generate', { simulation_id: sid.value, force_regenerate: steps.value[3] === 'fail' }, { timeout: 120000 })
  s.report = { report_id: r.report_id, status: r.status === 'completed' ? 'completed' : 'generating' }
})

const pct = v => Math.max(2, Math.min(100, Math.round(v || 0))) + '%'
const hours = h => h >= 24 ? `${Math.round(h / 24 * 10) / 10} 天` : `${h} 小时`
const NAMES = ['图谱', '环境', '推演', '报告', '互动']
const PILL = { wait: ['idle', '等待'], run: ['run', '进行中'], done: ['ok', '完成'], fail: ['bad', '失败'] }
</script>

<template>
  <main class="page">
    <button class="back" @click="router.back()">‹ 推演</button>
    <div class="h" style="margin-top:0"><h2>{{ s.project?.name || '…' }}</h2></div>
    <p v-if="s.project?.simulation_requirement" class="question">{{ s.project.simulation_requirement }}</p>
    <transition name="grow"><div v-if="error" class="card err-card">{{ error }}</div></transition>

    <div v-if="!s.project" class="stack"><div v-for="i in 5" :key="i" class="skeleton" style="height:70px"></div></div>
    <ol v-else class="tl">
      <li v-for="(name, i) in NAMES" :key="i" class="st rise" :class="[steps[i], { now: i === current }]" :style="{ '--i': i }">
        <div class="ic"><span v-if="steps[i] === 'done'">✓</span><span v-else-if="steps[i] === 'fail'">!</span><span v-else>{{ i + 1 }}</span></div>
        <div class="card" :class="{ tap: steps[i] === 'done' && i < 3 }" @click="steps[i] === 'done' && i < 3 && (open = open === i ? -1 : i)">
          <h4>{{ name }}<span class="pill" :class="PILL[steps[i]][0]"><span v-if="steps[i] === 'run'" class="dot"></span>{{ i === 2 && steps[2] === 'run' && s.run ? `第 ${s.run.current_round}/${s.run.total_rounds} 轮` : PILL[steps[i]][1] }}</span></h4>

          <!-- 1 图谱 -->
          <template v-if="i === 0">
            <div v-if="steps[0] === 'done'" class="kv"><div><b class="num">{{ s.graph?.nodes ?? '…' }}</b><span>实体</span></div><div><b class="num">{{ s.graph?.edges ?? '…' }}</b><span>关系</span></div><div><b class="num">{{ s.graph?.types ?? '…' }}</b><span>类型</span></div></div>
            <template v-else-if="steps[0] === 'run'"><p>{{ s.gtask?.message || '正在把材料写入知识图谱' }}</p><div class="bar"><i :style="{ width: pct(s.gtask?.progress) }"></i></div></template>
            <template v-else-if="steps[0] === 'fail' && ontologyFailed"><p class="err">材料分析失败：{{ graphError }}</p><p>这个项目没能分析出材料结构，没法继续。检查模型设置后，重新新建一次。</p><div class="row-btns"><button class="btn sm" @click.stop="router.push('/settings/models')">模型设置</button><button class="btn sm ghost" @click.stop="router.push('/new')">重新新建</button></div></template>
            <template v-else-if="steps[0] === 'fail'"><p class="err">{{ graphError }}</p><button class="btn sm" :disabled="busy === 'graph'" @click.stop="buildGraph">重试</button></template>
            <template v-else><p>材料已分析完，下一步把它写进知识图谱。</p><button class="btn sm" :disabled="busy === 'graph'" @click.stop="buildGraph">构建图谱</button></template>
          </template>

          <!-- 2 环境 -->
          <template v-if="i === 1">
            <template v-if="steps[1] === 'done'">
              <p v-if="s.cfg?.config">{{ s.cfg.summary?.total_agents || s.cfg.config.agent_configs?.length || '?' }} 个角色 · 模拟 {{ hours(s.cfg.config.time_config.total_simulation_hours) }} · 每轮 {{ s.cfg.config.time_config.minutes_per_round }} 分钟 · 共 {{ totalRounds }} 轮</p>
              <p v-else>环境已准备好</p>
            </template>
            <template v-else-if="steps[1] === 'run'"><p>{{ s.prep?.progress_detail?.current_stage_name || s.prep?.message || '正在生成角色和推演参数' }}<span v-if="s.prep?.progress_detail?.total_items"> · {{ s.prep.progress_detail.current_item }}/{{ s.prep.progress_detail.total_items }}</span></p><div class="bar"><i :style="{ width: pct(s.prep?.progress) }"></i></div></template>
            <template v-else-if="steps[1] === 'fail'"><p class="err">{{ s.sim?.error || '环境准备失败' }}</p><button class="btn sm" :disabled="busy === 'env'" @click.stop="prepare">重试</button></template>
            <template v-else-if="steps[0] === 'done'"><p>为图谱里的人物生成角色和人设，并设置推演参数。</p><button class="btn sm" :disabled="busy === 'env'" @click.stop="prepare">准备环境</button></template>
            <p v-else>图谱完成后才能开始</p>
          </template>

          <!-- 3 推演 -->
          <template v-if="i === 2">
            <template v-if="steps[2] === 'run'">
              <button v-if="alerts" class="btn sm ghost" @click.stop="watchRun">推演结束时通知我</button>
              <p>信息流平台 {{ s.run.twitter_actions_count || 0 }} 个动作 · 社区论坛 {{ s.run.reddit_actions_count || 0 }} 个动作</p>
              <div class="bar"><i :style="{ width: pct(s.run.progress_percent) }"></i></div>
              <div class="row2" style="margin-top:10px"><button class="btn sm" style="flex:1" @click.stop="router.push(`/p/${pid}/feed/${sid}`)">看实时动态</button><button class="btn sm ghost" :disabled="busy === 'stop'" @click.stop="stopRun">停止</button></div>
            </template>
            <template v-else-if="steps[2] === 'done'">
              <p>跑完 {{ s.run.current_round }}/{{ s.run.total_rounds }} 轮 · 共 {{ s.run.total_actions_count }} 个动作{{ s.run.runner_status === 'stopped' ? ' · 手动停止' : '' }}</p>
              <transition name="grow"><button v-if="open === 2" class="btn sm ghost" @click.stop="router.push(`/p/${pid}/feed/${sid}`)">回看动态</button></transition>
            </template>
            <template v-else-if="steps[2] === 'fail'"><p class="err">{{ s.run?.error || '推演失败' }}</p><button class="btn sm" :disabled="busy === 'run'" @click.stop="start">重新开始</button></template>
            <template v-else-if="steps[1] === 'done'">
              <label class="lbl" for="rounds">推演轮数：<b class="num">{{ rounds }}</b> / {{ totalRounds }}（可以先少跑几轮试试）</label>
              <input id="rounds" v-model.number="rounds" type="range" min="1" :max="totalRounds || 1" class="range" @click.stop>
              <button class="btn sm" :disabled="busy === 'run'" @click.stop="start">开始推演</button>
            </template>
            <p v-else>环境准备好后才能开始</p>
          </template>

          <!-- 4 报告 -->
          <template v-if="i === 3">
            <template v-if="steps[3] === 'done'"><p>{{ s.report.outline?.title || '报告已完成' }}</p><button class="btn sm" @click.stop="router.push('/report/' + rid)">阅读报告</button></template>
            <template v-else-if="steps[3] === 'run'"><p>{{ s.reportStep || '正在生成' }}</p><div class="bar indeterminate"><i></i></div><button class="btn sm ghost" style="margin-top:10px" @click.stop="router.push('/report/' + rid)">查看生成过程</button></template>
            <template v-else-if="steps[3] === 'fail'"><p class="err">{{ s.report?.error || '报告生成失败' }}</p><button class="btn sm" :disabled="busy === 'report'" @click.stop="genReport">重新生成</button></template>
            <template v-else-if="steps[2] === 'done'"><p>报告助手会查阅推演记录和图谱，写一份分析报告。</p><button class="btn sm" :disabled="busy === 'report'" @click.stop="genReport">生成报告</button></template>
            <p v-else>推演结束后可以生成</p>
          </template>

          <!-- 5 互动 -->
          <template v-if="i === 4">
            <template v-if="steps[4] === 'done'"><p>追问报告助手、采访任意角色，或给多个角色发问卷。</p><button class="btn sm" @click.stop="router.push('/chat/' + rid)">进入互动</button></template>
            <p v-else>可以和报告助手、任意角色对话，或发问卷</p>
          </template>
        </div>
      </li>
    </ol>
  </main>
</template>

<style scoped>
.row-btns{display:flex;gap:8px;margin-top:10px;flex-wrap:wrap}
.question{margin:-6px 0 14px;color:var(--mute);font-size:14px}
.err-card{background:var(--bad-soft);color:var(--bad);border-color:transparent;margin-bottom:10px;font-size:14px}
.tl{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:12px;position:relative}
.tl::before{content:"";position:absolute;left:14px;top:24px;bottom:24px;width:2px;background:var(--line)}
.st{display:grid;grid-template-columns:30px minmax(0,1fr);gap:10px;position:relative}
.ic{width:30px;height:30px;border-radius:50%;display:grid;place-items:center;font:600 13px var(--mono);background:var(--sunk);color:var(--mute);border:1px solid var(--line);z-index:1;transition:all var(--t-slow) var(--ease-out)}
.done .ic{background:var(--ok-soft);color:var(--ok);border-color:transparent}
.run .ic{background:var(--run);color:var(--surface);border-color:transparent;box-shadow:0 0 0 6px var(--run-soft)}
.fail .ic{background:var(--bad);color:#fff;border-color:transparent}
.st .card{padding:12px 14px;display:flex;flex-direction:column;gap:8px}
.st.now .card{border-color:var(--accent);box-shadow:var(--shadow)}
.st.run .card{border-color:var(--run)}
.st.fail .card{border-color:var(--bad)}
.wait:not(.now) .card{opacity:.72}
h4{margin:0;font-size:15px;display:flex;justify-content:space-between;gap:8px;align-items:center}
.st p{margin:0;color:var(--mute);font-size:13px}
.st .btn.sm{align-self:flex-start}
.kv{display:grid;grid-template-columns:repeat(3,1fr);gap:6px}
.kv div{background:var(--sunk);border-radius:10px;padding:8px}
.kv b{display:block;font-size:16px}
.kv span{font-size:11px;color:var(--mute)}
.bar{height:6px;border-radius:3px;background:var(--line);overflow:hidden}
.bar i{display:block;height:100%;background:var(--run);border-radius:3px;transition:width 800ms var(--ease-out)}
.bar.indeterminate i{width:35%;animation:slide 1.4s var(--ease) infinite}
@keyframes slide{from{transform:translateX(-100%)}to{transform:translateX(300%)}}
.range{width:100%;accent-color:var(--accent)}
</style>
