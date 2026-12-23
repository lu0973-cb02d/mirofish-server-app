<script setup>
import { tick } from '../ui.js'
defineProps({ active: String })
</script>
<template>
  <nav class="tabbar">
    <router-link to="/" replace :class="{ on: active === 'home' }" @click="tick()">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M4 6h16M4 12h16M4 18h10"/></svg>推演
    </router-link>
    <router-link to="/new" replace class="plus" :class="{ on: active === 'new' }" aria-label="新建推演" @click="tick()">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6"><path d="M12 5v14M5 12h14"/></svg>
    </router-link>
    <router-link to="/settings" replace :class="{ on: active === 'settings' }" @click="tick()">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3M4.9 4.9l2.1 2.1M17 17l2.1 2.1M4.9 19.1 7 17M17 7l2.1-2.1"/></svg>设置
    </router-link>
  </nav>
</template>
<style scoped>
.tabbar{position:fixed;left:0;right:0;bottom:0;z-index:20;display:flex;justify-content:space-around;align-items:center;
  padding:8px 10px calc(var(--safe-bottom) + 10px);background:var(--surface);background:color-mix(in srgb,var(--surface) 92%,transparent);
  backdrop-filter:blur(14px);-webkit-backdrop-filter:blur(14px);border-top:1px solid var(--line)}
a{flex:1;display:flex;flex-direction:column;align-items:center;gap:3px;color:var(--mute);font-size:11px;font-weight:500;text-decoration:none;padding:4px;transition:color var(--t-mid)}
a.on{color:var(--accent)}
a svg{width:22px;height:22px;transition:transform var(--t-mid) var(--ease-out)}
a.on svg{transform:translateY(-1px) scale(1.08)}
.plus{flex:0 0 auto;width:54px;height:54px;border-radius:18px;background:var(--accent);color:var(--accent-ink)!important;margin-top:-26px;
  justify-content:center;box-shadow:0 8px 18px -8px var(--accent);transition:transform var(--t-fast) var(--ease)}
.plus:active{transform:scale(.92)}
.plus svg{width:26px;height:26px}
.plus.on svg{transform:rotate(90deg)}
</style>
