<script setup>
import { ref, onMounted } from 'vue'
import { get, post, del } from '../api.js'
import { toast, confirmSheet, fmtTime, tick } from '../ui.js'

const list = ref(null)
const busy = ref('')
async function load() { try { list.value = (await get('/studio-api/backups')).sort((a, b) => b.created_at.localeCompare(a.created_at)) } catch (e) { toast(e.message, 'bad') } }
onMounted(load)
const KIND = { manual: '手动', auto: '自动', 'pre-restore': '恢复前留底' }
// 旧服务端没有 kind，按文件名猜
const kindText = b => KIND[b.kind] || KIND[b.name.includes('auto') ? 'auto' : b.name.includes('pre-restore') ? 'pre-restore' : 'manual']
async function remove(b) {
  if (!(await confirmSheet({ title: '删除这份备份？', body: `${fmtTime(b.created_at)} 的手动备份会从服务器上删除，不能恢复。`, ok: '删除', danger: true }))) return
  busy.value = b.name
  try { await del('/studio-api/backups/' + encodeURIComponent(b.name)); toast('已删除'); load() }
  catch (e) { toast(e.message, 'bad') } finally { busy.value = '' }
}
const size = n => n > 1048576 ? (n / 1048576).toFixed(1) + ' MB' : Math.ceil(n / 1024) + ' KB'

async function create() {
  busy.value = 'create'
  try { const r = await post('/studio-api/backups/create', {}, { timeout: 300000 }); toast(r.message || '备份完成'); tick(); load() }
  catch (e) { toast(e.message, 'bad') } finally { busy.value = '' }
}
async function restore(b) {
  if (!(await confirmSheet({ title: '恢复这份备份？', body: `会用 ${fmtTime(b.created_at)} 的记录替换现在的记录。\n恢复前会自动把现在的记录另存一份。\n需要先在设置里停止推演引擎。`, ok: '恢复', danger: true }))) return
  busy.value = b.name
  try { const r = await post('/studio-api/backups/restore', { name: b.name }, { timeout: 300000 }); toast(r.message || '已恢复'); load() }
  catch (e) { toast(e.message, 'bad') } finally { busy.value = '' }
}
</script>
<template>
  <main class="page bare">
    <button class="back" @click="$router.back()">‹ 设置</button>
    <div class="h"><h2>记录备份</h2></div>
    <button class="btn" :disabled="busy === 'create'" @click="create">{{ busy === 'create' ? '正在备份并校验…' : '立即备份' }}</button>
    <p class="lbl">备份保存在服务器上，不含任何密钥。自动备份只保留最近 20 份。</p>
    <div v-if="list && !list.length" class="empty"><b>还没有备份</b></div>
    <div class="stack">
      <div v-for="(b, i) in list || []" :key="b.name" class="card rise" :style="{ '--i': i }" style="display:flex;align-items:center;gap:10px">
        <div style="flex:1;min-width:0"><b>{{ fmtTime(b.created_at) }}</b><div class="lbl">{{ kindText(b) }} · {{ size(b.size) }}</div></div>
        <button class="btn sm ghost" :disabled="!!busy" @click="restore(b)">{{ busy === b.name ? '处理中…' : '恢复' }}</button>
        <button v-if="b.kind === 'manual'" class="btn sm danger" :disabled="!!busy" @click="remove(b)">删除</button>
      </div>
    </div>
  </main>
</template>
