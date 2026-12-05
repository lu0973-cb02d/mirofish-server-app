<script setup>
import { ref, onMounted, onUnmounted, reactive, computed, watch } from 'vue'
import { get, post, del, poll } from '../api.js'
import { toast, confirmSheet, tick, fmtTime } from '../ui.js'
import Seg from '../components/Seg.vue'
import ChainEditor from '../components/ChainEditor.vue'

const cfg = ref(null)
const pool = ref(null)             // 当前生效 Vertex 配置的多 key 状态
const editing = ref(null)
const found = ref([])
const busy = ref('')
const result = ref('')
const keyTests = ref([])
const listNote = ref('')

const router = ref(null)            // 本机模型路由的状态：各来源是否暂停、各工作最近由谁接手
const draft = ref(null)             // 正在编辑的顺序 { default: [], tasks: { id: [] | null } }
const saved = ref('')
const tasks = computed(() => cfg.value?.route_tasks || [])
const copyRouting = r => ({ default: (r?.default || []).map(x => ({ source: x.source, model: x.model || '' })),
  tasks: Object.fromEntries(tasks.value.map(t => [t.id, r?.tasks?.[t.id] ? r.tasks[t.id].map(x => ({ source: x.source, model: x.model || '' })) : null])) })
const dirty = computed(() => !!draft.value && JSON.stringify(draft.value) !== saved.value)

function takeRouting(r, force = false) {
  if (dirty.value && !force) return   // 不覆盖还没保存的拖动
  draft.value = copyRouting(r); saved.value = JSON.stringify(draft.value)
}
async function load(force = false) {
  try {
    const [c, s] = await Promise.all([get('/studio-api/config'), get('/studio-api/status')])
    cfg.value = c; pool.value = s.vertex_pool || null; router.value = s.router || null
    takeRouting(c.routing, force)
  } catch (e) { toast(e.message, 'bad') }
}
let stop = null
onMounted(() => { load(true); stop = poll(async () => { const s = await get('/studio-api/status'); router.value = s.router || null; pool.value = s.vertex_pool || null }, 5000, { immediate: false }) })
onUnmounted(() => stop?.())

const srcHealth = computed(() => Object.fromEntries((router.value?.sources || []).map(h => [h.id, h])))
const lastOf = id => router.value?.routes?.[id]?.last || null
function custom(id) { return !!draft.value?.tasks[id] }
function setCustom(id, on) { draft.value.tasks[id] = on ? draft.value.default.map(x => ({ ...x })) : null }
function routingBody() {
  const b = { default: draft.value.default }
  for (const t of tasks.value) if (draft.value.tasks[t.id]?.length) b[t.id] = draft.value.tasks[t.id]
  return b
}
async function saveRouting() {
  if (!draft.value.default.length && cfg.value?.models?.length) { toast('默认顺序里至少要放一个模型', 'bad'); return }
  busy.value = 'routing'
  try { const r = await post('/studio-api/routing', routingBody()); takeRouting(r, true); toast('顺序已保存，下一次调用就按新顺序'); tick(); load() }
  catch (e) { toast(e.message, 'bad') } finally { busy.value = '' }
}
function discard() { draft.value = JSON.parse(saved.value); tick() }
const inDefault = id => !!draft.value?.default.some(x => x.source === id)

const isVertex = computed(() => editing.value?.provider === 'vertex')
const providerModel = computed({
  get: () => editing.value?.provider || 'openai',
  set: v => { editing.value.provider = v; found.value = []; keyTests.value = []; if (v === 'vertex' && !/^gemini-/.test(editing.value.model)) editing.value.model = '' }
})

function edit(item) {
  found.value = []; result.value = ''; keyTests.value = []; listNote.value = ''
  const v = item?.provider === 'vertex'
  editing.value = reactive(item
    ? { id: item.id, provider: item.provider || 'openai', name: item.name, base_url: item.base_url, model: item.model, key: '', enabled: item.enabled, hint: item.key_hint,
        vertex_project: item.vertex_project || '', vertex_location: item.vertex_location || 'global',
        keys: v ? (item.keys || []).map(k => ({ ...k })) : [], newKeys: '', removed: [], advanced: !!item.vertex_project }
    : { provider: 'openai', name: '', base_url: '', model: '', key: '', enabled: true, hint: '', vertex_project: '', vertex_location: 'global', keys: [], newKeys: '', removed: [], advanced: false })
  if (v) discover()
}
function usePreset(p) { if (p.id === 'vertex') { providerModel.value = 'vertex'; if (!editing.value.name) editing.value.name = 'Vertex Gemini'; return } Object.assign(editing.value, { name: editing.value.name || p.name, base_url: p.base_url, model: p.model || editing.value.model }) }
const VERTEX_BUILTIN = ['gemini-4-argon', 'gemini-4-carbon', 'gemini-4-hydrogen', 'gemini-4-neon', 'gemini-3.8-flash', 'gemini-3.7-flash',
  'gemini-3.5-flash', 'gemini-3.5-flash-lite', 'gemini-3.1-flash-lite', 'gemini-3.1-pro-preview', 'gemini-3-flash-preview']
const VERTEX_DEFAULT = 'gemini-3.8-flash'
// 下拉框里的说明文字；谷歌 2026-11-29 官方模型页
const VERTEX_NOTES = { 'gemini-3.8-flash': '推荐 · 正式版', 'gemini-3.7-flash': '2027-01-28 退役', 'gemini-4-carbon': '短期可用',
  'gemini-4-hydrogen': '短期可用', 'gemini-3.5-flash-lite': '便宜', 'gemini-3.1-flash-lite': '便宜' }
const optionText = m => m + (VERTEX_NOTES[m] ? `（${VERTEX_NOTES[m]}）` : /preview/.test(m) ? '（预览版）' : '')
watch(found, () => { if (isVertex.value && editing.value && !editing.value.model) { const opts = vertexOptions.value; editing.value.model = opts.includes(VERTEX_DEFAULT) ? VERTEX_DEFAULT : (opts[0] || '') } })
const vertexOptions = computed(() => {
  const list = (found.value.length ? found.value : VERTEX_BUILTIN).map(m => m.id || m).filter(m => /^gemini-/.test(m))
  const cur = editing.value?.model
  return [...new Set(cur && /^gemini-/.test(cur) ? [cur, ...list] : list)]
})
watch(isVertex, v => { if (v && !found.value.length && busy.value !== 'discover') discover() })
const newKeyList = () => editing.value.newKeys.split(/[\s,;]+/).map(s => s.trim()).filter(Boolean)
const vertexModelOk = computed(() => !isVertex.value || /^gemini-[A-Za-z0-9._-]+$/.test(editing.value.model))

function body() {
  const e = editing.value
  const b = { name: e.name, model: e.model, enabled: e.enabled, provider: e.provider }
  if (e.id) b.id = e.id
  if (e.provider === 'vertex') {
    b.base_url = 'https://aiplatform.googleapis.com'
    b.vertex_project = e.advanced ? e.vertex_project.trim() : ''
    b.vertex_location = e.advanced ? (e.vertex_location.trim() || 'global') : 'global'
    const add = newKeyList(); if (add.length) b.add_keys = add
    if (e.removed.length) b.remove_key_ids = e.removed
    b.key_enabled = Object.fromEntries(e.keys.map(k => [k.id, k.enabled]))
  } else {
    b.base_url = e.base_url
    if (e.key) b.key = e.key
  }
  return b
}

async function discover() {
  busy.value = 'discover'
  try { const r = await post('/studio-api/models/discover', body(), { timeout: 95000 }); found.value = Array.isArray(r) ? r : (r?.models || []); listNote.value = r?.source === 'builtin' ? (r.message || '') : (r?.source === 'upstream' ? r.message : ''); if (!found.value.length) toast(r?.message || (isVertex.value ? '没有拿到模型列表，已显示内置列表' : '服务商没有返回模型列表，可以手动填写'), 'bad') }
  catch (e) { toast(e.message, 'bad') } finally { busy.value = '' }
}
async function test() {
  busy.value = 'test'; result.value = ''; keyTests.value = []
  try {
    const r = await post('/studio-api/models/test', body(), { timeout: 180000 })
    const list = Array.isArray(r) ? r : (r?.keys || r?.results || null)
    if (list) { keyTests.value = list; result.value = `${list.filter(x => x.ok).length}/${list.length} 把 key 可用` }
    else result.value = r?.message || '连接正常'
    tick()
  } catch (e) { toast(e.message, 'bad') } finally { busy.value = '' }
}
async function save() {
  if (!vertexModelOk.value) { toast('Vertex 只能使用 gemini- 开头的模型', 'bad'); return }
  busy.value = 'save'
  try {
    const item = await post('/studio-api/models', body()); editing.value = null
    // 第一个来源自动排进默认顺序，省得再去排
    const before = saved.value ? JSON.parse(saved.value) : { default: [], tasks: {} }
    if (item?.id && item.enabled && !before.default.length) {
      const b = { default: [{ source: item.id, model: '' }] }
      for (const [id, list] of Object.entries(before.tasks || {})) if (list?.length) b[id] = list
      await post('/studio-api/routing', b).catch(() => {})
    }
    toast('已保存'); load(true)
  }
  catch (e) { toast(e.message, 'bad') } finally { busy.value = '' }
}
function addToDefault(m) {
  if (draft.value.default.length >= 8) { toast('一条顺序最多放 8 个', 'bad'); return }
  draft.value.default.push({ source: m.id, model: '' }); tick()
}
async function remove() {
  const e = editing.value
  if (!(await confirmSheet({ title: `删除“${e.name}”？`, body: '这个模型配置和它的全部密钥会从服务器上删除，不能恢复。', ok: '删除', danger: true }))) return
  try { await del(`/studio-api/models/${encodeURIComponent(e.id)}`); editing.value = null; toast('已删除'); load(true) } catch (err) { toast(err.message, 'bad') }
}
function dropKey(k) { editing.value.removed.push(k.id); editing.value.keys = editing.value.keys.filter(x => x.id !== k.id) }

const health = id => (pool.value || []).find?.(h => h.id === id) || (pool.value?.keys || []).find?.(h => h.id === id)
function keyState(k) {
  const h = health(k.id)
  if (!k.enabled) return ['idle', '已停用']
  if (!h) return ['idle', '未使用']
  if (h.state === 'bad') return ['bad', '密钥无效或无权限']
  if (h.state === 'cooldown') { const left = Math.max(0, Math.ceil((h.cooldown_until * (h.cooldown_until < 1e12 ? 1000 : 1) - Date.now()) / 1000)); return ['run', `限流冷却 ${left}s`] }
  return ['ok', `正常 · ${h.requests} 次 · 处理中 ${h.in_flight}`]
}
const testOf = id => keyTests.value.find(t => t.id === id)
function vertexSummary(m) {
  const keys = m.keys || []
  const on = keys.filter(k => k.enabled).length
  return `${on}/${keys.length} 把 key 启用`
}
</script>

<template>
  <main class="page bare">
    <button class="back" @click="editing ? (editing = null) : $router.back()">‹ {{ editing ? '模型列表' : '设置' }}</button>
    <transition name="fade" mode="out-in">
      <div v-if="!editing" key="list">
        <div class="h"><h2>模型</h2><button class="btn sm" @click="edit(null)">添加来源</button></div>
        <div v-if="cfg && !cfg.models.length" class="empty"><b>还没有模型</b>可以用兼容 OpenAI 接口的服务商，或谷歌 Vertex AI 的 API Key。</div>

        <template v-if="cfg?.models.length && draft">
          <div class="card note rise">排在前面的先用。它限流、报错、超时或 key 不可用时，这一次请求自动换下一个；下一次请求还是先试第一个，备用不会一直顶着。</div>

          <p class="section-t">默认顺序</p>
          <div class="card rise" style="--i:1">
            <ChainEditor v-model="draft.default" :sources="cfg.models" :health="srcHealth" />
            <transition name="grow"><p v-if="lastOf('default')?.fallback" class="lbl handoff">最近一次由 {{ lastOf('default').name }} 接手（{{ fmtTime(lastOf('default').at * 1000) }}）</p></transition>
          </div>

          <p class="section-t">按工作指定</p>
          <div class="stack">
            <div v-for="(t, i) in tasks" :key="t.id" class="card rise task" :class="{ open: custom(t.id) }" :style="{ '--i': i + 2 }">
              <div class="th"><div style="min-width:0"><b>{{ t.name }}</b><div class="lbl">{{ t.desc }}</div></div></div>
              <Seg :model-value="custom(t.id) ? 'own' : 'def'" :options="[{ value: 'def', label: '沿用默认' }, { value: 'own', label: '单独排序' }]" @update:model-value="v => setCustom(t.id, v === 'own')" />
              <transition name="grow">
                <div v-if="custom(t.id)" class="tbody"><ChainEditor v-model="draft.tasks[t.id]" :sources="cfg.models" :health="srcHealth" /></div>
              </transition>
              <transition name="grow"><p v-if="lastOf(t.id)?.fallback" class="lbl handoff">最近一次由 {{ lastOf(t.id).name }} 接手（{{ fmtTime(lastOf(t.id).at * 1000) }}）</p></transition>
            </div>
          </div>
        </template>

        <p class="section-t">模型来源</p>
        <div class="stack">
          <div v-for="(m, i) in cfg?.models || []" :key="m.id" class="card rise" :style="{ '--i': i }">
            <div style="display:flex;justify-content:space-between;gap:8px;align-items:center">
              <div style="min-width:0"><b>{{ m.name }}</b>
                <div class="lbl"><span v-if="m.provider === 'vertex'" class="tag">Vertex</span>{{ m.model || '未选模型' }} · {{ m.provider === 'vertex' ? vertexSummary(m) : '密钥 ' + (m.key_hint || '未填') }}</div></div>
              <span v-if="draft?.default[0]?.source === m.id" class="pill ok">首选</span>
              <span v-else-if="!m.enabled" class="pill idle">已停用</span>
              <span v-else-if="srcHealth[m.id]?.state === 'paused'" class="pill run"><span class="dot"></span>暂停 {{ srcHealth[m.id].paused_for }}s</span>
            </div>
            <div v-if="m.provider === 'vertex' && m.id === cfg.active_model_id && m.keys?.length" class="keybar">
              <i v-for="k in m.keys" :key="k.id" :class="keyState(k)[0]" :title="keyState(k)[1]"></i>
            </div>
            <div class="row2" style="margin-top:10px">
              <button class="btn sm ghost" style="flex:1" @click="edit(m)">编辑</button>
              <button v-if="draft && !inDefault(m.id)" class="btn sm ghost" style="flex:1" :disabled="!m.enabled" @click="addToDefault(m)">加入默认顺序</button>
            </div>
          </div>
        </div>

        <transition name="dock">
          <div v-if="dirty" class="savebar">
            <button class="btn ghost" @click="discard">放弃改动</button>
            <button class="btn" :disabled="busy === 'routing'" @click="saveRouting">{{ busy === 'routing' ? '保存中…' : '保存顺序' }}</button>
          </div>
        </transition>
      </div>

      <form v-else key="form" class="stack" @submit.prevent="save">
        <div class="h"><h2>{{ editing.id ? '编辑模型' : '添加模型' }}</h2></div>
        <Seg v-if="!editing.id" v-model="providerModel" :options="[{ value: 'openai', label: 'OpenAI 兼容' }, { value: 'vertex', label: 'Vertex AI' }]" />
        <div v-if="!editing.id && !isVertex" class="chips"><button v-for="p in cfg?.presets || []" :key="p.id" type="button" class="chip" @click="usePreset(p)">{{ p.name }}</button></div>
        <div class="field"><label class="lbl" for="mn">名称</label><input id="mn" v-model="editing.name" class="input" :placeholder="isVertex ? '例如：Vertex Gemini' : '例如：百炼 qwen-plus'"></div>

        <transition name="fade" mode="out-in">
          <!-- OpenAI 兼容 -->
          <div v-if="!isVertex" key="o" class="stack">
            <div class="field"><label class="lbl" for="mu">接口地址</label><input id="mu" v-model="editing.base_url" class="input" inputmode="url" autocapitalize="off" placeholder="https://api.example.com/v1"></div>
            <div class="field"><label class="lbl" for="mk">API Key</label><input id="mk" v-model="editing.key" class="input" type="password" autocomplete="off" :placeholder="editing.hint ? `已保存 ${editing.hint}，留空表示不改` : '填入你的密钥'"></div>
          </div>
          <!-- Vertex AI -->
          <div v-else key="v" class="stack">
            <div class="card note">用谷歌 Vertex AI 的 API Key 调用 Gemini。可以放多把 key：每次请求挑正在处理最少的那把；被限流的 key 自动冷却，换下一把。</div>
            <div class="field"><span class="lbl">已保存的 key（{{ editing.keys.length }}）</span>
              <div v-if="editing.keys.length" class="group">
                <div v-for="k in editing.keys" :key="k.id" class="row keyrow">
                  <div class="t"><b class="num">{{ k.key_hint }}</b><span><span class="pill" :class="keyState(k)[0]">{{ keyState(k)[1] }}</span>
                    <span v-if="testOf(k.id)" class="pill" :class="testOf(k.id).ok ? 'ok' : 'bad'" style="margin-left:4px">{{ testOf(k.id).ok ? '测试通过' : (testOf(k.id).message || '测试失败') }}</span></span></div>
                  <input v-model="k.enabled" type="checkbox" class="sw" :aria-label="'启用 ' + k.key_hint">
                  <button type="button" class="x" aria-label="删除这把 key" @click="dropKey(k)">×</button>
                </div>
              </div>
              <p v-else class="lbl">还没有 key</p>
            </div>
            <div class="field"><label class="lbl" for="nk">添加 key（可以一次粘贴多把，一行一把）</label>
              <textarea id="nk" v-model="editing.newKeys" class="input" rows="3" autocapitalize="off" spellcheck="false" autocomplete="off" placeholder="AQ.… 或 AIza…"></textarea>
              <span v-if="newKeyList().length" class="lbl">将新增 {{ newKeyList().length }} 把，保存后只显示末尾几位</span></div>
            <button type="button" class="link" @click="editing.advanced = !editing.advanced">{{ editing.advanced ? '收起高级设置' : '高级设置：项目 ID 和区域（快速模式的 key 不用填）' }}</button>
            <transition name="grow"><div v-if="editing.advanced" class="row2">
              <div class="field" style="flex:2"><label class="lbl" for="vp">项目 ID</label><input id="vp" v-model="editing.vertex_project" class="input" autocapitalize="off" placeholder="可不填"></div>
              <div class="field" style="flex:1"><label class="lbl" for="vl">区域</label><input id="vl" v-model="editing.vertex_location" class="input" autocapitalize="off" placeholder="global"></div>
            </div></transition>
          </div>
        </transition>

        <div v-if="isVertex" class="field"><label class="lbl" for="mv">模型</label>
          <div class="row2"><select id="mv" v-model="editing.model" class="input">
              <option value="" disabled>{{ busy === 'discover' ? '正在获取模型列表…' : '请选择 Gemini 模型' }}</option>
              <option v-for="m in vertexOptions" :key="m" :value="m">{{ optionText(m) }}</option>
            </select>
            <button type="button" class="btn sm ghost" :disabled="busy === 'discover'" @click="discover">{{ busy === 'discover' ? '获取中…' : '刷新' }}</button></div>
          <transition name="grow"><p v-if="listNote" class="lbl">{{ listNote }}</p></transition>
        </div>
        <div v-else class="field"><label class="lbl" for="mm">模型名称</label>
          <div class="row2"><input id="mm" v-model="editing.model" class="input" autocapitalize="off" placeholder="qwen-plus">
            <button type="button" class="btn sm ghost" :disabled="busy === 'discover'" @click="discover">{{ busy === 'discover' ? '获取中…' : '获取' }}</button></div>
          <transition name="grow"><p v-if="found.length && listNote" class="lbl">{{ listNote }}</p></transition>
          <transition name="grow"><div v-if="found.length" class="chips"><button v-for="m in found.slice(0, 40)" :key="m.id || m" type="button" class="chip" :class="{ on: editing.model === (m.id || m) }" @click="editing.model = m.id || m">{{ m.id || m }}</button></div></transition>
        </div>
        <label class="toggle"><input v-model="editing.enabled" type="checkbox"> 启用</label>
        <transition name="grow"><p v-if="result" class="pill ok" style="align-self:flex-start">{{ result }}</p></transition>
        <button type="button" class="btn ghost" :disabled="busy === 'test'" @click="test">{{ busy === 'test' ? '测试中…（会产生少量费用）' : isVertex ? '逐把测试 key' : '测试连接' }}</button>
        <button class="btn" :disabled="busy === 'save' || !vertexModelOk">保存</button>
        <button v-if="editing.id" type="button" class="btn danger" @click="remove">删除这个模型</button>
      </form>
    </transition>
  </main>
</template>
<style scoped>
.chips{display:flex;flex-wrap:wrap;gap:6px}
.chip{border:1px solid var(--line);background:var(--surface);border-radius:999px;padding:6px 12px;font-size:13px;cursor:pointer;transition:background-color var(--t-fast),border-color var(--t-fast)}
.chip.on{border-color:var(--accent);background:var(--accent-soft);color:var(--accent)}
.toggle{display:flex;gap:8px;align-items:center}
.toggle input,.sw{width:20px;height:20px;accent-color:var(--accent)}
.tag{display:inline-block;font-size:10px;font-weight:700;letter-spacing:.06em;padding:1px 6px;border-radius:6px;background:var(--accent-soft);color:var(--accent);margin-right:6px}
.note{background:var(--accent-soft);border-color:transparent;font-size:13px}
.keyrow{cursor:default}
.keyrow .t span{display:flex;flex-wrap:wrap;gap:4px;margin-top:3px}
.x{border:0;background:var(--sunk);border-radius:50%;width:28px;height:28px;color:var(--mute);cursor:pointer;flex:0 0 auto}
.link{background:none;border:0;color:var(--accent);text-align:left;padding:2px 0;cursor:pointer;font-size:13px}
.input.bad{border-color:var(--bad)}
.keybar{display:flex;gap:4px;margin-top:10px}
.task{display:flex;flex-direction:column;gap:10px;transition:border-color var(--t-mid),box-shadow var(--t-mid)}
.task.open{border-color:var(--accent);box-shadow:0 0 0 3px var(--accent-soft)}
.task .th b{display:block;font-weight:600}
.tbody{padding-top:2px}
.handoff{margin:10px 0 0;color:var(--run)}
.savebar{position:sticky;bottom:calc(var(--safe-bottom) + 10px);z-index:5;display:flex;gap:10px;margin-top:18px;padding:10px;border-radius:18px;
  background:color-mix(in srgb,var(--surface) 88%,transparent);backdrop-filter:blur(12px);-webkit-backdrop-filter:blur(12px);border:1px solid var(--line);box-shadow:var(--shadow)}
.dock-enter-active,.dock-leave-active{transition:opacity var(--t-mid) var(--ease),transform var(--t-slow) var(--ease-out)}
.dock-enter-from,.dock-leave-to{opacity:0;transform:translateY(24px)}
.keybar i{flex:1;height:5px;border-radius:3px;background:var(--line);transition:background-color var(--t-slow)}
.keybar i.ok{background:var(--ok)}.keybar i.run{background:var(--run)}.keybar i.bad{background:var(--bad)}
</style>
