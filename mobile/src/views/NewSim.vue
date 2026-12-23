<script setup>
import { ref, computed, watch, onActivated } from 'vue'
import { useRouter } from 'vue-router'
import { request, post, get, session, watchProject } from '../api.js'
import { isNewServer } from '../compat.js'
import { readSetupFile } from '../pocketSetup.js'
import { readCache, writeCache, removeCache } from '../cache.js'
import { toast, tick } from '../ui.js'

const router = useRouter()
// 去别的 App 抄材料时，系统可能把这个 App 结束掉。写了一半的先存在手机上；选好的文件存不了，太长的材料也不存
const draft = readCache('draft')
const name = ref(draft?.name || '')
const question = ref(draft?.question || '')
const files = ref([])
const pasting = ref(false)
const pasted = ref(draft?.pasted || '')
const restored = ref(!draft ? ''
  : (draft.sent ? '这是上次提交的内容，当时没等到服务器回应。先到首页看看有没有新项目，有就不用再提交了。' : '接着上次没写完的内容。')
    + (draft.files ? `当时选好的 ${draft.files} 个文件要重新选。` : '') + (draft.long ? '粘贴的材料太长，没有存下来，要重新粘贴。' : ''))
function keep(sent) {
  const long = pasted.value.length > 1e6
  if (!name.value && !question.value && !pasted.value && !files.value.length) removeCache('draft')
  else writeCache('draft', { name: name.value, question: question.value, pasted: long ? '' : pasted.value, long, files: files.value.length, sent })
}
watch([name, question, pasted, () => files.value.length], () => keep(false))
function clear() {
  name.value = question.value = pasted.value = restored.value = ''
  files.value = []
  pasting.value = false
  removeCache('draft')
}
const phase = ref('')          // '' | analyzing | building
const error = ref('')
const model = ref('')
const auto = ref(false)        // 新服务端会自动建图谱、准备环境
const fileInput = ref(null)

onActivated(async () => {
  try {
    const s = await get('/studio-api/status')
    auto.value = isNewServer(s)
    model.value = s.active_model.model
  } catch { /* 忽略 */ }
})

const OK_EXT = /\.(pdf|md|markdown|txt)$/i
const isSetup = f => /\.json$/i.test(f.name) || f.type === 'application/json'
function pick(e) {
  const picked = [...e.target.files], list = picked.filter(f => !isSetup(f))
  const bad = list.filter(f => !OK_EXT.test(f.name))
  if (bad.length) toast('只支持 PDF、Markdown 和 TXT 文件', 'bad')
  files.value.push(...list.filter(f => OK_EXT.test(f.name)))
  e.target.value = ''
  picked.filter(isSetup).forEach(takeSetup)
}

/** 已经写好的名称和问题保留，背景文字接在后面 */
async function takeSetup(file) {
  const setup = await readSetupFile(file)
  if (!setup) return toast('这个 JSON 不是 MiroFish Pocket 导出的设定', 'bad')
  name.value ||= setup.name
  question.value ||= setup.question
  if (!pasted.value.includes(setup.background)) pasted.value = [pasted.value.trim(), setup.background].filter(Boolean).join('\n\n')
  pasting.value = true
  toast(setup.complete ? '已带入 Pocket 的设定，请检查一遍再开始' : '旧版 Pocket 导出的设定没有资料全文，请自己补上')
}
const size = n => n > 1048576 ? (n / 1048576).toFixed(1) + ' MB' : Math.ceil(n / 1024) + ' KB'
const total = computed(() => files.value.reduce((s, f) => s + f.size, 0) + new Blob([pasted.value]).size)
const ready = computed(() => question.value.trim() && (files.value.length || pasted.value.trim()) && total.value < 50 * 1048576)

const here = () => router.currentRoute.value.path === '/new'
async function submit() {
  error.value = ''
  phase.value = 'analyzing'
  // 要交的内容先装好，后面等着的时候可能又改了
  const title = name.value.trim() || question.value.trim().slice(0, 30)
  const form = new FormData()
  for (const f of files.value) form.append('files', f, f.name)
  if (pasted.value.trim()) form.append('files', new File([pasted.value], '粘贴的材料.txt', { type: 'text/plain' }))
  form.append('simulation_requirement', question.value.trim())
  form.append('project_name', title)
  keep(true)
  let cut = false   // 上传后断了线，不知道服务器收到没有
  try {
    try { await get('/studio-api/status', {}, { timeout: 15000 }) }
    catch (e) { throw e.code === 'network' || e.status > 501 ? new Error('连不上服务器，还没有提交。请检查网络后再试。') : e }
    let res
    try {
      res = await request('/api/graph/ontology/generate', { method: 'POST', form, timeout: 330000 })
    } catch (e) {
      // 分析材料要一两分钟，手机切后台或网络晃一下连接就会断，但服务器多半还在处理
      cut = e.code === 'network' || e.status === 502 || e.status === 504
      throw cut ? new Error('连接中断了，服务器可能还在分析材料。请过一两分钟回首页查看：出现新项目就点进去继续，不用重新上传。') : e
    }
    if (readCache('draft')?.sent) removeCache('draft')
    phase.value = 'building'
    try { await post('/api/graph/build', { project_id: res.project_id, auto_prepare: true }, { timeout: 120000 }) }
    catch (e) { toast(`“${title}”的材料已分析好，但开始构建时出错：${e.message.replace(/。$/, '')}。请打开这个项目，点“构建图谱”。`, 'bad') }
    watchProject(res.project_id)
    tick('heavy')
    if (!readCache('draft')) clear()   // 等的时候又改过，就是在写下一个，留着
    if (here()) router.replace('/p/' + res.project_id)
  } catch (e) {
    error.value = e.message
    if (!cut && readCache('draft')) keep(false)   // 退出登录时已经删掉的不再写回去
    if (!here() && session.token) toast(cut ? '连接中断了，服务器可能还在分析材料，过一两分钟到首页看看' : '新建推演没有成功，回到新建页看原因', 'bad')
  } finally { phase.value = '' }
}
</script>

<template>
  <main class="page">
    <div class="h"><h1>新建推演</h1></div>
    <form class="stack" @submit.prevent="submit">
      <transition name="grow"><div v-if="restored" class="card hint kept"><span>{{ restored }}</span><button type="button" class="btn ghost sm" @click="clear">清空</button></div></transition>
      <div class="field rise"><label class="lbl" for="nn">项目名称（可不填）</label><input id="nn" v-model="name" class="input" maxlength="60" placeholder="例如：校园食堂调价舆论走向"></div>
      <div class="field rise" style="--i:1"><label class="lbl" for="nq">想研究的问题</label>
        <textarea id="nq" v-model="question" class="input" rows="4" placeholder="例如：如果食堂平均涨价 12%，两周内学生的讨论会怎样发展？"></textarea></div>
      <div class="field rise" style="--i:2"><span class="lbl">背景材料</span>
        <div class="card mats">
          <transition-group name="item" tag="div" class="stack" style="gap:6px">
            <div v-for="(f, i) in files" :key="f.name + i" class="mat"><span>📄 {{ f.name }}</span><span class="lbl num">{{ size(f.size) }}</span><button type="button" class="x" aria-label="移除" @click="files.splice(i, 1)">×</button></div>
            <div v-if="pasted.trim() && !pasting" key="pasted" class="mat"><span>📝 粘贴的文字</span><span class="lbl num">{{ pasted.length.toLocaleString() }} 字</span><button type="button" class="x" aria-label="移除" @click="pasted = ''">×</button></div>
          </transition-group>
          <transition name="grow"><textarea v-if="pasting" v-model="pasted" class="input" rows="7" placeholder="把材料文字粘贴在这里"></textarea></transition>
          <div class="row2">
            <button type="button" class="btn ghost sm" style="flex:1" @click="fileInput.click()">上传文件</button>
            <button type="button" class="btn ghost sm" style="flex:1" @click="pasting = !pasting">{{ pasting ? '收起' : '粘贴文字' }}</button>
          </div>
          <input ref="fileInput" type="file" multiple accept=".pdf,.md,.markdown,.txt,.json,application/pdf,text/plain,text/markdown,application/json" hidden @change="pick">
          <p class="lbl">选 MiroFish Pocket 导出的设定（JSON），会自动填好上面几项。</p>
        </div>
      </div>
      <div class="card hint rise" style="--i:3">会用当前模型 <b>{{ model || '（未选择）' }}</b>。第 1 步分析材料要几分钟，期间请保持 App 打开；之后的步骤可以离开 App，回来会接着显示进度。<template v-if="auto">分析完会自动构建图谱、准备环境（都会产生模型费用），准备好后停下，等你确认开跑。</template></div>
      <transition name="grow"><p v-if="error" class="err" role="alert">{{ error }}</p></transition>
      <button class="btn rise" style="--i:4" :disabled="!ready || !!phase">
        <span v-if="phase" class="spin"></span>{{ phase === 'analyzing' ? '正在分析材料…' : phase === 'building' ? '开始构建图谱…' : auto ? '开始：自动建图谱和准备环境' : '开始第 1 步：构建图谱' }}
      </button>
    </form>
  </main>
</template>

<style scoped>
.mats{display:flex;flex-direction:column;gap:8px;padding:12px}
.mat{display:flex;align-items:center;gap:8px;font-size:14px}
.mat span:first-child{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.x{border:0;background:var(--sunk);border-radius:50%;width:24px;height:24px;color:var(--mute);cursor:pointer}
.hint{background:var(--accent-soft);border-color:transparent;font-size:13px}
.kept{display:flex;align-items:center;gap:10px}
.kept span{flex:1}
</style>
