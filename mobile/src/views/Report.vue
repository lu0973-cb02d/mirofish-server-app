<script setup>
import { ref, computed, onMounted, onUnmounted, nextTick } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { get } from '../api.js'
import { toast, tick } from '../ui.js'
import { canShare, copyText, shareText, saveMarkdown, reportMarkdown } from '../share.js'
import { renderMarkdown } from '../md.js'
import { readCache, writeCache } from '../cache.js'

const route = useRoute(), router = useRouter()
const rid = route.params.reportId
const report = ref(readCache('report:' + rid))   // 已完成的报告存在手机上，打开即显示
const log = ref([])
const showLog = ref(false)
const active = ref(0)
const pageEl = ref(null)
const stale = ref(false)          // 重新推演前的旧报告
let timer, alive = true, nextLine = 0

const done = computed(() => report.value?.status === 'completed')
const sections = computed(() => report.value?.outline?.sections || [])
const LOG_TEXT = { report_start: '开始生成报告', planning_start: '规划大纲', planning_complete: '大纲完成', section_start: '开始写章节', section_complete: '章节完成', tool_call: '调用工具', tool_result: '工具返回', report_complete: '报告完成', error: '出错' }

async function load() {
  try {
    report.value = await get(`/api/report/${rid}`)
    if (report.value?.status === 'completed') writeCache('report:' + rid, report.value)
    if (!done.value) {
      const l = await get(`/api/report/${rid}/agent-log`, { from_line: nextLine })
      if (l?.logs?.length) { log.value.push(...l.logs.filter(x => LOG_TEXT[x.action])); nextLine = l.next_line ?? (nextLine + l.logs.length) }
    }
  } catch (e) { if (e.status !== 404) toast(e.message, 'bad') }
  if (alive && !done.value && report.value?.status !== 'failed') timer = setTimeout(load, 2500)
  else if (done.value) nextTick(observe)
}
onMounted(() => {
  if (done.value) nextTick(observe)
  load()
  get('/studio-api/records').then(r => { stale.value = !!r.reports?.find(x => x.report_id === rid)?.stale }, () => {})
})
async function exportReport(kind) {
  const title = report.value.outline?.title || '分析报告', text = reportMarkdown(report.value)
  try {
    if (kind === 'copy') { await copyText(text); toast('已复制') }
    else if (kind === 'share') await shareText(title, text)
    else if (await saveMarkdown(title, text)) toast('已保存')
    tick()
  } catch (e) { toast(e.message || '操作失败', 'bad') }
}
onUnmounted(() => { alive = false; clearTimeout(timer); io?.disconnect() })

let io
function observe() {
  io?.disconnect()
  io = new IntersectionObserver(es => { for (const e of es) if (e.isIntersecting) active.value = +e.target.dataset.i }, { root: pageEl.value, rootMargin: '0px 0px -70% 0px' })
  pageEl.value?.querySelectorAll('section[data-i]').forEach(el => io.observe(el))
}
function jump(i) { pageEl.value?.querySelector(`section[data-i="${i}"]`)?.scrollIntoView({ behavior: 'smooth', block: 'start' }) }
const logLine = x => `${LOG_TEXT[x.action]}${x.details?.section_title || x.section_title ? '：' + (x.details?.section_title || x.section_title) : ''}${x.details?.tool_name ? '：' + x.details.tool_name : ''}`
</script>

<template>
  <main ref="pageEl" class="page bare">
    <button class="back" @click="router.back()">‹ 返回</button>
    <div class="h" style="margin-top:0"><h2>{{ report?.outline?.title || '分析报告' }}</h2></div>
    <div v-if="stale || report?.stale" class="card stale">这是重新推演前的报告</div>
    <div v-if="done" class="export">
      <button class="btn sm ghost" @click="exportReport('copy')">复制</button>
      <button v-if="canShare" class="btn sm ghost" @click="exportReport('share')">分享</button>
      <button class="btn sm ghost" @click="exportReport('save')">保存为 Markdown</button>
    </div>

    <template v-if="report && !done">
      <div class="card gen">
        <div style="display:flex;gap:10px;align-items:center"><span v-if="report.status !== 'failed'" class="spin" style="color:var(--run)"></span>
          <b>{{ report.status === 'failed' ? '报告生成失败' : '报告生成中' }}</b></div>
        <p class="muted">{{ report.status === 'failed' ? (report.error || '请回到详情页重新生成。') : '已完成的章节会先显示在下面。可以离开，生成在服务器上继续。' }}</p>
        <button class="btn sm ghost" @click="showLog = !showLog">{{ showLog ? '收起过程' : `查看过程（${log.length}）` }}</button>
        <transition name="grow"><ol v-if="showLog" class="log"><li v-for="(x, i) in log.slice(-40)" :key="i">{{ logLine(x) }}</li></ol></transition>
      </div>
    </template>
    <div v-if="!report" class="stack"><div class="skeleton" style="height:24px;width:60%"></div><div v-for="i in 6" :key="i" class="skeleton" style="height:16px"></div></div>

    <nav v-if="sections.length" class="toc">
      <button v-for="(sec, i) in sections" :key="i" :class="{ on: active === i }" @click="jump(i)">{{ sec.title }}</button>
    </nav>
    <p v-if="report?.outline?.summary" class="summary">{{ report.outline.summary }}</p>
    <article class="article">
      <section v-for="(sec, i) in sections" :key="i" :data-i="i" class="rise" :style="{ '--i': i }">
        <h3>{{ sec.title }}</h3>
        <div v-if="sec.content" v-html="renderMarkdown(sec.content)"></div>
        <div v-else class="stack"><div v-for="k in 3" :key="k" class="skeleton" style="height:14px"></div></div>
      </section>
      <div v-if="!sections.length && report?.markdown_content" v-html="renderMarkdown(report.markdown_content)"></div>
    </article>
    <button v-if="done" class="btn" style="margin-top:10px" @click="router.push('/chat/' + rid)">进入互动：追问报告或采访角色</button>
  </main>
</template>

<style scoped>
.stale{margin-bottom:10px;background:var(--run-soft);border-color:transparent;font-size:14px}
.export{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:10px}
.gen{display:flex;flex-direction:column;gap:8px;margin-bottom:12px;border-color:var(--run)}
.gen p{margin:0;font-size:13px}
.gen .btn{align-self:flex-start}
.log{margin:0;padding-left:1.2em;font-size:12px;color:var(--mute);max-height:220px;overflow:auto}
.toc{position:sticky;top:-10px;z-index:5;display:flex;gap:6px;overflow-x:auto;padding:8px 0;margin:0 -18px 8px;padding-inline:18px;background:var(--bg);background:color-mix(in srgb,var(--bg) 90%,transparent);backdrop-filter:blur(10px);scrollbar-width:none}
.toc button{flex:0 0 auto;font-size:13px;padding:6px 12px;border-radius:999px;background:var(--surface);border:1px solid var(--line);cursor:pointer;transition:all var(--t-mid) var(--ease)}
.toc button.on{background:var(--accent-soft);color:var(--accent);border-color:transparent;font-weight:600}
.summary{color:var(--mute);font-size:14px;margin:0 0 12px}
.article section{scroll-margin-top:calc(var(--safe-top) + 60px);margin-bottom:22px}
.article h3{font-size:19px;margin:6px 0 10px;text-wrap:balance}
.article :deep(p){margin:0 0 12px;line-height:1.8}
.article :deep(h3),.article :deep(h4){font-size:16px;margin:16px 0 8px}
.article :deep(blockquote){margin:0 0 12px;border-radius:12px;background:var(--accent-soft);padding:10px 12px;font-size:14px}
.article :deep(ul),.article :deep(ol){padding-left:1.3em;margin:0 0 12px}
.article :deep(li){margin-bottom:4px}
.article :deep(.tbl){overflow-x:auto;margin:0 0 12px}
.article :deep(table){border-collapse:collapse;font-size:13px;min-width:100%}
.article :deep(th),.article :deep(td){border:1px solid var(--line);padding:6px 8px;text-align:left}
.article :deep(code){font-family:var(--mono);font-size:13px;background:var(--sunk);padding:1px 4px;border-radius:4px}
</style>
