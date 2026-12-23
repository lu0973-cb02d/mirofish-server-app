<script setup>
import Operations from '../components/Operations.vue'
import { ref, onMounted, computed } from 'vue'
import { useRouter } from 'vue-router'
import { get, post, logout, session, alerts, alertsEnabled, setAlertsEnabled } from '../api.js'
import { versionNotice } from '../compat.js'
import { ui, applyTheme, toast, confirmSheet, tick, fmtTime } from '../ui.js'
import Seg from '../components/Seg.vue'

const router = useRouter()
const status = ref(null)
const busy = ref('')
const themeModel = computed({ get: () => ui.theme, set: v => applyTheme(v) })

async function load() { try { status.value = await get('/studio-api/status') } catch (e) { toast(e.message, 'bad') } }
onMounted(load)
const appVersion = __APP_VERSION__
const notice = computed(() => versionNotice(status.value, appVersion))

const alertsOn = ref(false)
onMounted(async () => { if (alerts) alertsOn.value = await alertsEnabled() })
async function toggleAlerts() {
  alertsOn.value = !alertsOn.value
  try {
    await setAlertsEnabled(alertsOn.value)
    if (alertsOn.value && !(await alerts.permission()).granted) toast('还没有通知权限，请到系统设置里允许 MiroFish 发通知', 'bad')
  } catch (e) { toast(e.message, 'bad') }
}

const engineText = computed(() => {
  const e = status.value?.engine
  if (!e) return '读取中…'
  if (e.healthy) return status.value.busy ? '运行中 · 有任务时不能重启' : '运行中'
  return e.state === 'starting' ? '正在启动' : '已停止'
})

async function engine(action) {
  const words = { start: '启动', stop: '停止', restart: '重启' }[action]
  if (action !== 'start' && !(await confirmSheet({ title: `${words}推演引擎？`, body: '正在进行的推演会中断，已保存的记录不受影响。', ok: words, danger: true }))) return
  busy.value = action
  try { await post('/studio-api/engine/' + action, {}, { timeout: 95000 }); toast(`引擎已${words}`); tick() }
  catch (e) { toast(e.message, 'bad') } finally { busy.value = ''; load() }
}

async function signOut() {
  if (!(await confirmSheet({ title: '退出登录？', body: '服务器上的推演和配置都会保留，再次登录需要输入访问密码。', ok: '退出登录', danger: true }))) return
  await logout(); router.replace('/login')
}
</script>

<template>
  <main class="page">
    <div class="h"><h1>设置</h1></div>

    <div class="section-t" style="margin-top:4px">外观</div>
    <Seg v-model="themeModel" :options="[{ value: 'system', label: '跟随系统' }, { value: 'light', label: '白天' }, { value: 'dark', label: '黑夜' }]" />

    <template v-if="alerts">
      <div class="section-t">提醒</div>
      <div class="group">
        <button class="row" role="switch" :aria-checked="alertsOn" @click="toggleAlerts">
          <div class="t"><b>推演提醒</b><span>准备好、推演结束、报告写好、出错时发通知</span></div><span class="pill" :class="alertsOn ? 'ok' : 'idle'">{{ alertsOn ? '已开' : '已关' }}</span></button>
      </div>
    </template>

    <div class="section-t">推演用的服务</div>
    <div class="group">
      <button class="row" @click="router.push('/settings/models')">
        <div class="t"><b>模型</b><span>{{ status?.active_model?.name ? `${status.active_model.name} · ${status.active_model.model}` : '还没有选择模型' }}</span></div><span class="chev">›</span></button>
      <button class="row" @click="router.push('/settings/zep')">
        <div class="t"><b>Zep 记忆服务</b><span>{{ status ? `${status.zep.available} 个可用 · 共 ${status.zep.total} 个 · 自动切换${status.zep.auto_rotate ? '开' : '关'}` : '读取中…' }}</span></div><span class="chev">›</span></button>
    </div>

    <div class="section-t">推演引擎</div>
    <div class="group">
      <div class="row" style="cursor:default"><div class="t"><b>状态</b><span>{{ engineText }}</span></div>
        <span class="pill" :class="status?.engine?.healthy ? 'ok' : 'idle'"><span class="dot"></span>{{ status?.engine?.healthy ? '运行中' : '未运行' }}</span></div>
      <div class="row" style="cursor:default;gap:8px">
        <button v-if="!status?.engine?.healthy" class="btn sm" :disabled="!!busy" @click="engine('start')">{{ busy === 'start' ? '启动中…' : '启动引擎' }}</button>
        <template v-else>
          <button class="btn sm ghost" :disabled="!!busy || status.busy" @click="engine('restart')">{{ busy === 'restart' ? '重启中…' : '重启' }}</button>
          <button class="btn sm danger" :disabled="!!busy || status.busy" @click="engine('stop')">{{ busy === 'stop' ? '停止中…' : '停止' }}</button>
        </template>
      </div>
    </div>

    <Operations :info="status?.operations" />
    <div class="section-t">记录与账号</div>
    <div class="group">
      <button class="row" @click="router.push('/settings/backups')">
        <div class="t"><b>记录备份</b><span>{{ status?.automatic_backup?.last_backup_at ? '上次自动备份 ' + fmtTime(status.automatic_backup.last_backup_at) : '每 15 分钟检查一次，有变化才备份' }}</span></div><span class="chev">›</span></button>
      <div class="row" style="cursor:default"><div class="t"><b>服务器</b><span class="num">{{ session.server.replace('https://', '') }}</span></div></div>
      <button class="row" @click="signOut"><div class="t" style="color:var(--bad)"><b>退出登录</b></div></button>
    </div>
    <p class="lbl" style="margin-top:12px">密钥只保存在服务器上，手机里不保存，页面上也不会显示原文。</p>
    <p class="lbl num">App 版本 {{ appVersion }} · 服务端版本 {{ status?.version || '未知' }}</p>
    <p v-if="notice" class="err">{{ notice.text }}</p>
  </main>
</template>
