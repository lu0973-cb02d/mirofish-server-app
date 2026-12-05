<script setup>
// 一条“先后顺序”：拖动把手或用上下按钮排序；排在前面的先用，失败自动换下一个。
import { computed, reactive, ref } from 'vue'
import { post } from '../api.js'
import { tick, toast } from '../ui.js'

const props = defineProps({
  modelValue: { type: Array, default: () => [] },  // [{ source, model }]
  sources: { type: Array, default: () => [] },     // 配置里的 models
  health: { type: Object, default: () => ({}) },   // 来源 id -> 路由状态
  max: { type: Number, default: 8 },
})
const emit = defineEmits(['update:modelValue'])

const byId = computed(() => Object.fromEntries(props.sources.map(s => [s.id, s])))
const items = computed(() => props.modelValue.map((it, i) => ({ ...it, key: `${it.source}|${it.model || ''}`, i })))
const effective = it => it.model || byId.value[it.source]?.model || ''
function set(list) { emit('update:modelValue', list.map(({ source, model }) => ({ source, model: model || '' }))) }

// ---- 排序
function moveBy(i, d) {
  const j = i + d
  if (j < 0 || j >= props.modelValue.length) return
  const list = [...props.modelValue]; const [x] = list.splice(i, 1); list.splice(j, 0, x); set(list); tick()
}
function removeAt(i) { const list = [...props.modelValue]; list.splice(i, 1); set(list); tick() }

const box = ref(null)
const drag = reactive({ i: -1, y0: 0, dy: 0, h: 64 })
function down(e, i) {
  const row = e.currentTarget.closest('.crow')
  drag.h = row ? row.getBoundingClientRect().height + 8 : 64
  drag.i = i; drag.y0 = e.clientY; drag.dy = 0
  e.currentTarget.setPointerCapture?.(e.pointerId); tick()
}
function move(e) {
  if (drag.i < 0) return
  drag.dy = e.clientY - drag.y0
  const n = props.modelValue.length
  const target = Math.max(0, Math.min(n - 1, drag.i + Math.round(drag.dy / drag.h)))
  if (target !== drag.i) {
    const list = [...props.modelValue]; const [x] = list.splice(drag.i, 1); list.splice(target, 0, x)
    drag.y0 += (target - drag.i) * drag.h; drag.dy = e.clientY - drag.y0; drag.i = target
    set(list); tick()
  }
}
function up() { drag.i = -1; drag.dy = 0 }

// ---- 添加
const adding = ref(false)
const candidates = computed(() => props.sources.filter(s => !props.modelValue.some(it => it.source === s.id && !it.model)))
function add(s) { if (props.modelValue.length >= props.max) { toast(`一条顺序最多放 ${props.max} 个`, 'bad'); return } set([...props.modelValue, { source: s.id, model: '' }]); adding.value = false; tick() }

// ---- 换模型（同一个来源用别的模型，不用再填一次 key）
const open = ref(-1)
const draftModel = ref('')
const found = reactive({})
const finding = ref('')
function toggleModel(it) {
  if (open.value === it.i) { open.value = -1; return }
  open.value = it.i; draftModel.value = effective(it)
}
async function discover(it) {
  finding.value = it.source
  try {
    const r = await post('/studio-api/models/discover', { id: it.source }, { timeout: 95000 })
    found[it.source] = (Array.isArray(r) ? r : (r?.models || [])).map(m => m.id || m)
    if (!found[it.source].length) toast(r?.message || '没有拿到模型列表，可以手动填写', 'bad')
  } catch (e) { toast(e.message, 'bad') } finally { finding.value = '' }
}
function applyModel(it) {
  const src = byId.value[it.source]
  const name = draftModel.value.trim()
  if (src?.provider === 'vertex' && name && !/^gemini-[A-Za-z0-9._-]+$/.test(name)) { toast('Vertex 只能使用 gemini- 开头的模型', 'bad'); return }
  const model = name === src?.model ? '' : name
  const list = [...props.modelValue]
  if (list.some((x, k) => k !== it.i && x.source === it.source && (x.model || src?.model) === (model || src?.model))) { toast('这个模型已经在顺序里了', 'bad'); return }
  list[it.i] = { source: it.source, model }; set(list); open.value = -1; tick()
}

function state(id) {
  const s = byId.value[id]; const h = props.health[id]
  if (!s) return ['bad', '来源已删除']
  if (!s.enabled) return ['idle', '已停用']
  if (s.provider === 'vertex' ? !s.has_key : (!s.has_key && !/localhost|127\.0\.0\.1/.test(s.base_url || ''))) return ['bad', '缺少密钥']
  if (!h) return ['idle', '待命']
  if (h.state === 'paused') return ['run', `暂停 ${h.paused_for}s · ${h.last_error || '出错'}`]
  if (h.state === 'bad') return ['bad', h.last_error || '不可用']
  if (h.state === 'off') return ['idle', '已停用']
  return ['ok', h.requests ? `正常 · ${h.requests} 次` : '正常']
}
</script>

<template>
  <div ref="box" class="chain" :class="{ dragging: drag.i >= 0 }">
    <transition-group name="chain" tag="div" class="clist">
      <div v-for="it in items" :key="it.key" class="crow" :class="{ lifted: drag.i === it.i }">
        <div class="cin" :style="drag.i === it.i ? { transform: `translateY(${drag.dy}px) scale(1.02)` } : null">
          <button type="button" class="handle" aria-label="按住拖动排序" @pointerdown.prevent="down($event, it.i)" @pointermove="move" @pointerup="up" @pointercancel="up">
            <svg viewBox="0 0 12 18" width="12" height="18" aria-hidden="true"><g fill="currentColor"><circle cx="3" cy="3" r="1.6"/><circle cx="9" cy="3" r="1.6"/><circle cx="3" cy="9" r="1.6"/><circle cx="9" cy="9" r="1.6"/><circle cx="3" cy="15" r="1.6"/><circle cx="9" cy="15" r="1.6"/></g></svg>
          </button>
          <span class="rank num" :class="{ first: it.i === 0 }">{{ it.i + 1 }}</span>
          <div class="cmain">
            <b>{{ byId[it.source]?.name || '已删除的来源' }}<i v-if="it.model" class="ovr">换了模型</i></b>
            <button type="button" class="mname" @click="toggleModel(it)">{{ effective(it) || '未选模型' }} <span class="caret" :class="{ up: open === it.i }">›</span></button>
            <span class="pill" :class="state(it.source)[0]"><span class="dot"></span>{{ state(it.source)[1] }}</span>
          </div>
          <div class="cact">
            <button type="button" class="ic" :disabled="it.i === 0" aria-label="上移" @click="moveBy(it.i, -1)">↑</button>
            <button type="button" class="ic" :disabled="it.i === items.length - 1" aria-label="下移" @click="moveBy(it.i, 1)">↓</button>
            <button type="button" class="ic x" aria-label="移出顺序" @click="removeAt(it.i)">×</button>
          </div>
        </div>
        <transition name="grow">
          <div v-if="open === it.i" class="mpick">
            <div class="row2"><input v-model="draftModel" class="input" autocapitalize="off" spellcheck="false" placeholder="模型名称">
              <button type="button" class="btn sm ghost" :disabled="finding === it.source" @click="discover(it)">{{ finding === it.source ? '获取中…' : '获取' }}</button></div>
            <div v-if="found[it.source]?.length" class="chips"><button v-for="m in found[it.source].slice(0, 40)" :key="m" type="button" class="chip" :class="{ on: draftModel === m }" @click="draftModel = m">{{ m }}</button></div>
            <div class="row2"><button type="button" class="btn sm ghost" style="flex:1" @click="open = -1">取消</button><button type="button" class="btn sm" style="flex:1" @click="applyModel(it)">用这个模型</button></div>
          </div>
        </transition>
      </div>
    </transition-group>
    <p v-if="!items.length" class="lbl none">还没有放模型</p>
    <button v-if="!adding" type="button" class="addbtn" :disabled="!candidates.length" @click="adding = true; tick()">＋ 添加模型{{ candidates.length ? '' : '（来源都已在顺序里）' }}</button>
    <transition name="grow">
      <div v-if="adding" class="addbox">
        <span class="lbl">选一个来源，加到最后</span>
        <div class="chips"><button v-for="s in candidates" :key="s.id" type="button" class="chip" :disabled="!s.enabled" @click="add(s)">{{ s.name }} · {{ s.model || '未选模型' }}</button></div>
        <button type="button" class="link" @click="adding = false">收起</button>
      </div>
    </transition>
  </div>
</template>

<style scoped>
.chain{display:flex;flex-direction:column;gap:8px}
.clist{position:relative;display:flex;flex-direction:column;gap:8px}
.crow{border-radius:14px}
.cin{display:flex;align-items:center;gap:8px;background:var(--sunk);border:1px solid var(--line);border-radius:14px;padding:9px 8px 9px 4px;
  transition:transform var(--t-fast) var(--ease),box-shadow var(--t-mid),background-color var(--t-mid),border-color var(--t-mid)}
.crow.lifted{position:relative;z-index:3}
.crow.lifted .cin{transition:box-shadow var(--t-mid),background-color var(--t-mid);background:var(--surface);border-color:var(--accent);box-shadow:var(--shadow),0 0 0 3px var(--accent-soft)}
.chain.dragging{user-select:none;-webkit-user-select:none}
.handle{flex:0 0 auto;display:grid;place-items:center;width:30px;height:40px;border:0;background:none;color:var(--mute);cursor:grab;touch-action:none;border-radius:8px}
.handle:active{cursor:grabbing;color:var(--accent)}
.rank{flex:0 0 auto;display:grid;place-items:center;width:24px;height:24px;border-radius:50%;font-size:12px;font-weight:700;background:var(--surface);color:var(--mute);border:1px solid var(--line);transition:background-color var(--t-mid),color var(--t-mid)}
.rank.first{background:var(--accent);color:var(--accent-ink);border-color:var(--accent)}
.cmain{flex:1;min-width:0;display:flex;flex-direction:column;align-items:flex-start;gap:3px}
.cmain b{font-weight:600;font-size:14px;max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.mname{border:0;background:none;padding:0;color:var(--mute);font-size:12px;font-family:var(--mono);cursor:pointer;max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;text-align:left}
.ovr{font-style:normal;font-family:var(--sans);font-size:10px;font-weight:600;margin-left:6px;vertical-align:1px;padding:0 5px;border-radius:5px;background:var(--accent-soft);color:var(--accent)}
.caret{display:inline-block;transform:rotate(90deg);transition:transform var(--t-mid) var(--ease-out)}
.caret.up{transform:rotate(-90deg)}
.cmain .pill{font-size:11px;padding:2px 7px}
.cact{display:flex;gap:4px;flex:0 0 auto}
.ic{width:30px;height:30px;border-radius:9px;border:1px solid var(--line);background:var(--surface);color:var(--ink);cursor:pointer;font-size:14px;transition:background-color var(--t-fast),transform var(--t-fast)}
.ic:active{transform:scale(.9)}
.ic:disabled{opacity:.35;pointer-events:none}
.ic.x{color:var(--bad)}
.mpick{display:flex;flex-direction:column;gap:8px;padding:10px 4px 4px}
.chips{display:flex;flex-wrap:wrap;gap:6px}
.chip{border:1px solid var(--line);background:var(--surface);color:var(--ink);border-radius:999px;padding:6px 12px;font-size:13px;cursor:pointer;transition:background-color var(--t-fast),border-color var(--t-fast)}
.chip.on{border-color:var(--accent);background:var(--accent-soft);color:var(--accent)}
.chip:disabled{opacity:.45}
.addbtn{border:1.5px dashed var(--line);background:none;color:var(--accent);border-radius:14px;padding:11px;font-weight:600;cursor:pointer;transition:border-color var(--t-mid),background-color var(--t-mid)}
.addbtn:active{background:var(--accent-soft);border-color:var(--accent)}
.addbtn:disabled{color:var(--mute);opacity:.6}
.addbox{display:flex;flex-direction:column;gap:8px;padding:10px;border:1px solid var(--line);border-radius:14px;background:var(--surface)}
.link{background:none;border:0;color:var(--accent);text-align:left;padding:2px 0;cursor:pointer;font-size:13px}
.none{text-align:center;padding:6px 0}
/* 排序动效：其余条目平滑让位；拖着的那条跟手，不参与让位动画 */
.chain-move{transition:transform var(--t-mid) var(--ease-out)}
.crow.lifted.chain-move{transition:none}
.chain-enter-active{transition:opacity var(--t-slow) var(--ease-out),transform var(--t-slow) var(--ease-out)}
.chain-enter-from{opacity:0;transform:translateY(-8px) scale(.98)}
.chain-leave-active{position:absolute;left:0;right:0;transition:opacity var(--t-mid) var(--ease),transform var(--t-mid) var(--ease)}
.chain-leave-to{opacity:0;transform:translateX(24px)}
@media (prefers-reduced-motion: reduce){.chain-move,.chain-enter-active,.chain-leave-active,.cin{transition:none}}
</style>
