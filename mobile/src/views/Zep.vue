<script setup>
import { ref, onMounted, reactive, computed } from 'vue'
import { get, post, del } from '../api.js'
import { toast, confirmSheet, tick } from '../ui.js'

const cfg = ref(null)
const status = ref(null)
const editing = ref(null)
const busy = ref('')

async function load() {
  try { [cfg.value, status.value] = await Promise.all([get('/studio-api/config'), get('/studio-api/status')]) } catch (e) { toast(e.message, 'bad') }
}
onMounted(load)
const health = computed(() => status.value?.zep?.health || {})
function healthOf(z) {
  const h = health.value[z.id] || {}
  const until = h.cooldown_until ? new Date(h.cooldown_until * (h.cooldown_until < 1e12 ? 1000 : 1)) : null
  if (until && until > new Date()) return { cls: 'run', text: `冷却中，还剩 ${Math.ceil((until - new Date()) / 60000)} 分钟` }
  if (!z.enabled) return { cls: 'idle', text: '已停用' }
  return { cls: 'ok', text: '可用' }
}
function edit(z) { editing.value = reactive(z ? { id: z.id, name: z.name, group: z.group, key: '', enabled: z.enabled, hint: z.key_hint } : { name: '', group: '', key: '', enabled: true, hint: '' }) }
function body() { const e = editing.value; const b = { name: e.name, group: e.group, enabled: e.enabled }; if (e.id) b.id = e.id; if (e.key) b.key = e.key; return b }
async function save() { busy.value = 'save'; try { await post('/studio-api/zep', body()); editing.value = null; toast('已保存'); load() } catch (e) { toast(e.message, 'bad') } finally { busy.value = '' } }
async function test() { busy.value = 'test'; try { const r = await post('/studio-api/zep/test', body(), { timeout: 95000 }); toast(r?.message || '连接正常'); tick() } catch (e) { toast(e.message, 'bad') } finally { busy.value = '' } }
async function activate(z) { busy.value = z.id; try { await post(`/studio-api/zep/${encodeURIComponent(z.id)}/activate`, {}, { timeout: 95000 }); toast(`已切换到 ${z.name}`); load() } catch (e) { toast(e.message, 'bad') } finally { busy.value = '' } }
async function setAuto(v) { try { cfg.value = await post('/studio-api/settings', { auto_zep: v }); tick() } catch (e) { toast(e.message, 'bad') } }
async function remove() {
  if (!(await confirmSheet({ title: `删除“${editing.value.name}”？`, body: '这个连接和它的密钥会从服务器上删除。用它建的云端图谱不会删除，但之后可能访问不到。', ok: '删除', danger: true }))) return
  try { await del(`/studio-api/zep/${encodeURIComponent(editing.value.id)}`); editing.value = null; load() } catch (e) { toast(e.message, 'bad') }
}
</script>

<template>
  <main class="page bare">
    <button class="back" @click="editing ? (editing = null) : $router.back()">‹ {{ editing ? 'Zep 连接' : '设置' }}</button>
    <transition name="fade" mode="out-in">
      <div v-if="!editing" key="list">
        <div class="h"><h2>Zep 记忆服务</h2><button class="btn sm" @click="edit(null)">添加</button></div>
        <label class="card toggle"><span style="flex:1"><b>自动切换</b><br><span class="lbl">一个连接被限流或暂时不可用时，换同组的下一个</span></span>
          <input type="checkbox" :checked="cfg?.auto_zep" @change="setAuto($event.target.checked)"></label>
        <div v-if="cfg && !cfg.zep.length" class="empty"><b>还没有 Zep 连接</b>到 Zep 官网申请密钥后填进来。</div>
        <div class="stack" style="margin-top:10px">
          <div v-for="(z, i) in cfg?.zep || []" :key="z.id" class="card rise" :style="{ '--i': i }">
            <div style="display:flex;justify-content:space-between;gap:8px;align-items:center">
              <div style="min-width:0"><b>{{ z.name }}</b><div class="lbl">{{ z.group ? '账号组 ' + z.group : '独立' }} · 密钥 {{ z.key_hint || '未填' }} · {{ healthOf(z).text }}</div></div>
              <span v-if="z.id === cfg.active_zep_id" class="pill ok">当前</span><span v-else class="pill" :class="healthOf(z).cls">{{ healthOf(z).cls === 'run' ? '冷却' : healthOf(z).text }}</span>
            </div>
            <div class="row2" style="margin-top:10px">
              <button class="btn sm ghost" style="flex:1" @click="edit(z)">编辑</button>
              <button v-if="z.id !== cfg.active_zep_id" class="btn sm" style="flex:1" :disabled="!z.enabled || busy === z.id" @click="activate(z)">设为当前</button>
            </div>
          </div>
        </div>
      </div>
      <form v-else key="form" class="stack" @submit.prevent="save">
        <div class="h"><h2>{{ editing.id ? '编辑连接' : '添加连接' }}</h2></div>
        <div class="field"><label class="lbl" for="zn">名称</label><input id="zn" v-model="editing.name" class="input" placeholder="例如：主账号"></div>
        <div class="field"><label class="lbl" for="zk">API Key</label><input id="zk" v-model="editing.key" class="input" type="password" autocomplete="off" :placeholder="editing.hint ? `已保存 ${editing.hint}，留空表示不改` : '填入 Zep 密钥'"></div>
        <div class="field"><label class="lbl" for="zg">账号组（同一个 Zep 账号的多把密钥填同一个组名）</label><input id="zg" v-model="editing.group" class="input"></div>
        <label class="toggle"><input v-model="editing.enabled" type="checkbox"> 启用</label>
        <button type="button" class="btn ghost" :disabled="busy === 'test'" @click="test">{{ busy === 'test' ? '测试中…' : '测试连接' }}</button>
        <button class="btn" :disabled="busy === 'save'">保存</button>
        <button v-if="editing.id" type="button" class="btn danger" @click="remove">删除这个连接</button>
      </form>
    </transition>
  </main>
</template>
<style scoped>
.toggle{display:flex;gap:10px;align-items:center}
.toggle input{width:20px;height:20px;accent-color:var(--accent)}
</style>
