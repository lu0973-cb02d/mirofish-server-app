<script setup>
import { ref } from 'vue'
import { session } from '../api.js'
defineProps({ info: Object })
const qr = ref('')
async function toggle() {
  if (qr.value) { qr.value = ''; return }
  const { default: QR } = await import('qrcode')
  qr.value = await QR.toDataURL('mirofish:' + session.server, { width: 240 })
}
</script>
<template>
  <div class="section-t">工作区 · 资源与费用</div>
  <div class="group">
    <div v-if="info" class="row"><div class="t">
      <b>CPU {{ info.cpu }}% · 内存 {{ info.memory }}%</b>
      <span>数据盘剩余 {{ info.free_gib }} GiB · 打开设置时采样</span>
      <span v-if="!info.usage.length">暂无模型用量</span>
      <div v-for="m in info.usage" :key="m.model" style="margin-top:12px">
        <b>{{ m.model }} · {{ m.calls }} 次</b>
        <span>输入 {{ m.input }} · 输出 {{ m.output }} tokens</span>
        <span>估算 {{ m.usd == null ? '未设单价' : '$' + m.usd.toFixed(6) }} · 缺少用量 {{ m.unknown }} 次</span>
      </div>
    </div></div>
    <button class="row" @click="toggle">{{ qr ? '收起二维码' : '显示连接二维码（仅地址）' }}</button>
    <img v-if="qr" :src="qr" alt="工作区地址" style="display:block;margin:auto;max-width:100%">
  </div>
</template>
