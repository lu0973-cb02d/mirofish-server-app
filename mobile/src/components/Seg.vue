<script setup>
import { computed } from 'vue'
import { tick } from '../ui.js'
const props = defineProps({ options: Array, modelValue: [String, Number] })
const emit = defineEmits(['update:modelValue'])
const idx = computed(() => Math.max(0, props.options.findIndex(o => o.value === props.modelValue)))
</script>
<template>
  <div class="seg">
    <span class="thumb" :style="{ width: `calc((100% - 6px) / ${options.length})`, transform: `translateX(${idx * 100}%)` }"></span>
    <button v-for="o in options" :key="o.value" :class="{ on: o.value === modelValue }" @click="tick(); emit('update:modelValue', o.value)">{{ o.label }}</button>
  </div>
</template>
