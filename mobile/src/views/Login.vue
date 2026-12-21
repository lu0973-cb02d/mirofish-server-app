<script setup>
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import { session, login } from '../api.js'
import { scan } from '../pair.js'
import { Capacitor } from '@capacitor/core'
import { tick } from '../ui.js'

const router = useRouter()
const server = ref(session.server.replace(/^https:\/\//, ''))
const password = ref('')
const busy = ref(false)
const error = ref('')

async function pair(event) {
  password.value = ''
  try {
    const address = await scan(event.target.files[0])
    if (window.confirm('请核对服务器地址，确认可信后再输入密码。\n' + address)) {
      server.value = address
      error.value = ''
    }
  } catch (e) { error.value = e.message }
  finally { event.target.value = '' }
}

async function submit() {
  if (!password.value) { error.value = '请输入访问密码。'; return }
  busy.value = true; error.value = ''
  try {
    await login(server.value, password.value)
    password.value = ''
    tick('heavy')
    router.replace('/')
  } catch (e) {
    error.value = e.message
  } finally { busy.value = false }
}
</script>

<template>
  <main class="page bare login">
    <div class="mark rise"><svg width="36" height="36" viewBox="0 0 36 36" fill="none"><path d="M4 18c5-7 12-9 20-5l6-5v20l-6-5c-8 4-15 2-20-5Z" fill="var(--accent-ink)"/><circle cx="22" cy="16" r="1.8" fill="var(--accent)"/></svg></div>
    <div class="rise" style="--i:1"><h1>连接你的<br>MiroFish 服务器</h1><p class="muted">只需要登录一次，之后打开就能用。</p></div>
    <form class="stack rise" style="--i:2" @submit.prevent="submit">
      <label v-if="Capacitor.isNativePlatform()" class="btn ghost">拍照或选取工作区二维码<input hidden type="file" accept="image/*" @change="pair"></label>
      <div class="field"><label class="lbl" for="srv">服务器地址</label>
        <input id="srv" :readonly="!Capacitor.isNativePlatform()" v-model="server" class="input" inputmode="url" placeholder="例如 mirofish.example.com:8443" autocapitalize="off" autocomplete="off" spellcheck="false"></div>
      <div class="field"><label class="lbl" for="pw">访问密码</label>
        <input id="pw" v-model="password" class="input" type="password" autocomplete="current-password"></div>
      <transition name="grow"><p v-if="error" class="err" role="alert">{{ error }}</p></transition>
      <button class="btn" :disabled="busy">{{ busy ? '' : '登录' }}<span v-if="busy" class="spin"></span></button>
    </form>
    <p class="lbl rise" style="--i:3">密码是你在服务器上自己设置的。连续输错 5 次，会锁定 15 分钟。</p>
  </main>
</template>

<style scoped>
.login{display:flex;flex-direction:column;gap:20px;padding-top:calc(var(--safe-top) + 72px)}
.mark{width:64px;height:64px;border-radius:20px;background:var(--accent);display:grid;place-items:center;box-shadow:0 12px 28px -14px var(--accent)}
h1{font-size:28px;font-weight:900;margin:0 0 4px;line-height:1.25}
p{margin:0}
</style>
