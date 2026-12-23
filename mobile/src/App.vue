<script setup>
import { ref, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import { App as CapApp } from '@capacitor/app'
import { alerts, session, setAuthLostHandler } from './api.js'
import { ui, toast } from './ui.js'
import TabBar from './components/TabBar.vue'

const router = useRouter()
const transition = ref('fade')
let lastPos = window.history.state?.position ?? 0

router.afterEach((to, from) => {
  const pos = window.history.state?.position ?? 0
  const tabSwitch = to.meta.depth === 0 && from.meta?.depth === 0
  transition.value = !from.matched.length || tabSwitch ? 'fade' : pos < lastPos ? 'pop' : 'push'
  lastPos = pos
})

setAuthLostHandler(() => { toast('登录已失效，请重新登录', 'bad'); router.replace('/login') })

onMounted(() => {
  // 点通知进来：冷启动时原生侧会留着事件，等这里订阅后再发
  alerts?.addListener('open', ({ id }) => router.isReady().then(() => router.push('/p/' + id)))
  CapApp.addListener('backButton', ({ canGoBack }) => {
    if (ui.confirm) { ui.confirm.resolve(false); ui.confirm = null; return }
    if (canGoBack && router.currentRoute.value.meta.depth > 0) router.back()
    else if (router.currentRoute.value.path !== '/' && router.currentRoute.value.path !== '/login') router.replace('/')
    else CapApp.minimizeApp()
  }).catch(() => {})
})

function answer(v) { const c = ui.confirm; ui.confirm = null; c?.resolve(v && c.input !== undefined ? c.input : v) }
</script>

<template>
  <div class="shell">
    <router-view v-slot="{ Component, route }">
      <transition :name="transition">
        <!-- 新建页切走再回来还是同一个：选好的文件、正在分析的进度都在。退出登录就丢掉 -->
        <keep-alive :include="session.token ? ['NewSim'] : []">
          <component :is="Component" :key="route.path" />
        </keep-alive>
      </transition>
    </router-view>

    <transition name="fade"><TabBar v-if="$route.meta.tab" :active="$route.meta.tab" /></transition>

    <transition name="fade">
      <div v-if="ui.toast" :key="ui.toast.id" class="toast" :class="ui.toast.kind" role="status">{{ ui.toast.text }}</div>
    </transition>

    <transition name="sheet">
      <div v-if="ui.confirm" class="scrim" @click.self="answer(false)">
        <div class="sheet" role="dialog" aria-modal="true">
          <div class="grip"></div>
          <h3>{{ ui.confirm.title }}</h3>
          <p v-if="ui.confirm.body">{{ ui.confirm.body }}</p>
          <input v-if="ui.confirm.input !== undefined" v-model="ui.confirm.input" class="input" :maxlength="ui.confirm.maxlength" @keydown.enter="$event.isComposing || answer(true)">
          <button class="btn" :class="{ danger: ui.confirm.danger }" @click="answer(true)">{{ ui.confirm.ok }}</button>
          <button v-if="ui.confirm.cancel" class="btn ghost" @click="answer(false)">{{ ui.confirm.cancel }}</button>
        </div>
      </div>
    </transition>
  </div>
</template>

<style>
.shell{position:relative;height:100%;overflow:hidden}
.toast{position:fixed;left:50%;top:calc(var(--safe-top) + 12px);transform:translateX(-50%);z-index:60;max-width:calc(100% - 32px);
  background:var(--hero);color:var(--hero-ink);padding:10px 16px;border-radius:14px;font-size:14px;box-shadow:var(--shadow)}
.toast.bad{background:var(--bad);color:#fff}
.scrim{position:fixed;inset:0;z-index:50;background:var(--scrim);display:flex;align-items:flex-end}
.sheet{width:100%;background:var(--surface);border-radius:24px 24px 0 0;padding:10px 18px calc(var(--safe-bottom) + 20px);display:flex;flex-direction:column;gap:12px}
.sheet .grip{width:40px;height:4px;border-radius:2px;background:var(--line);margin:0 auto 6px}
.sheet h3{margin:0;font-size:18px}
.sheet p{margin:0;color:var(--mute);font-size:14px;white-space:pre-line}
</style>
