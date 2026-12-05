<script setup>
import { computed } from 'vue'
const props = defineProps({ value: { type: Number, default: 0 }, total: { type: Number, default: 0 }, size: { type: Number, default: 74 } })
const C = 2 * Math.PI * 32
const offset = computed(() => C * (1 - (props.total ? Math.min(1, props.value / props.total) : 0)))
</script>
<template>
  <svg :width="size" :height="size" viewBox="0 0 80 80" class="ring">
    <circle cx="40" cy="40" r="32" fill="none" stroke="currentColor" stroke-opacity=".2" stroke-width="8"/>
    <circle cx="40" cy="40" r="32" fill="none" stroke="var(--accent)" stroke-width="8" stroke-linecap="round"
      :stroke-dasharray="C" :stroke-dashoffset="offset" transform="rotate(-90 40 40)" class="arc"/>
    <text x="40" y="45" text-anchor="middle" class="num" font-size="15" font-weight="600" fill="currentColor">{{ total ? `${value}/${total}` : '…' }}</text>
  </svg>
</template>
<style scoped>
.ring{flex:0 0 auto}
.arc{transition:stroke-dashoffset 900ms var(--ease-out)}
</style>
