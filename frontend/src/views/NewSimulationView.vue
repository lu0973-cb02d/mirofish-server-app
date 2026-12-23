<template>
  <div class="new-workspace">
    <header><RouterLink to="/" class="brand"><img src="/icon.png" alt="" />MiroFish <span>Studio</span></RouterLink><div class="header-actions"><LanguageSwitcher /><RouterLink to="/" class="back-link"><Icon name="arrow" />{{ $t('newRun.backToStudio') }}</RouterLink></div></header>
    <main>
      <div class="intro"><span class="eyebrow">NEW SIMULATION</span><h1>{{ $t('newRun.title') }}</h1><p>{{ $t('newRun.intro') }}</p></div>
      <div class="create-grid">
        <form @submit.prevent="submit">
          <section class="name-section"><label for="project-name">{{ $t('newRun.name') }} <span class="optional">{{ $t('newRun.optional') }}</span></label><input id="project-name" v-model.trim="name" maxlength="100" :placeholder="$t('newRun.namePlaceholder')" /></section>
          <section><div class="section-heading"><span class="number">01</span><div><h2>{{ $t('newRun.materialsTitle') }}</h2><p>{{ $t('newRun.materialsDesc') }}</p></div></div>
            <label for="seed">{{ $t('newRun.seedLabel') }} <span class="optional">{{ $t('newRun.optional') }}</span></label>
            <textarea id="seed" v-model="seed" rows="7" :placeholder="$t('newRun.seedPlaceholder')" maxlength="200000"></textarea>
            <div class="field-meta"><span>{{ $t('newRun.bothSupported') }}</span><span>{{ seed.length.toLocaleString() }} / 200,000</span></div>
            <div class="dropzone" :class="{ over: dragging }" @dragover.prevent="dragging = true" @dragleave.prevent="dragging = false" @drop.prevent="drop">
              <svg width="25" height="25" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M12 16V4m-4 4 4-4 4 4M4 16v4h16v-4"/></svg>
              <div><strong>{{ $t('newRun.dropOr') }} <button type="button" class="text-button" @click="input?.click()">{{ $t('newRun.chooseFiles') }}</button></strong><p>{{ $t('newRun.fileLimits') }}</p></div>
              <input ref="input" type="file" accept=".pdf,.txt,.md,.markdown,.json" multiple hidden @change="selectFiles" />
            </div>
            <div v-if="taken" class="tip" role="status">{{ taken }}</div>
            <TransitionGroup name="file-item" tag="ul" class="files"><li v-for="(file, i) in files" :key="file.name + file.size"><Icon name="file" /><span>{{ file.name }}</span><small>{{ formatSize(file.size) }}</small><button type="button" :aria-label="$t('newRun.removeFile', { name: file.name })" @click="files.splice(i,1)"><Icon name="close" /></button></li></TransitionGroup>
          </section>
          <section><div class="section-heading"><span class="number">02</span><div><h2>{{ $t('newRun.goalTitle') }}</h2><p>{{ $t('newRun.goalDesc') }}</p></div></div>
            <label for="requirement">{{ $t('newRun.goalLabel') }}</label>
            <textarea id="requirement" v-model="requirement" rows="5" required maxlength="15000" :placeholder="$t('newRun.goalPlaceholder')"></textarea>
            <div class="tip">{{ $t('newRun.tip') }}</div>
          </section>
          <Transition name="feedback"><div v-if="error" class="error" role="alert"><Icon name="info" />{{ error }}</div></Transition>
          <div class="submit-row"><span>{{ $t('newRun.disclaimer') }}</span><button type="submit" class="primary" :disabled="!canSubmit || submitting || !engineReady"><Icon :name="submitting ? 'loader' : 'spark'" :class="{ spinning: submitting }" />{{ submitting ? $t('newRun.entering') : $t('newRun.startBuild') }}<Icon v-if="!submitting" name="arrow" /></button></div>
        </form>
        <aside>
          <div class="connection"><span class="eyebrow">{{ $t('newRun.thisRun') }}</span><h3>{{ status?.active_model?.name || $t('newRun.noModel') }}</h3><p class="model-name">{{ status?.active_model?.model || $t('newRun.configureInStudio') }}</p><div class="badge" :class="{ ready: engineReady }">{{ engineReady ? $t('newRun.engineReady') : $t('newRun.engineNotReady') }}</div><p v-if="!engineReady">{{ $t('newRun.checkStudio') }}</p><RouterLink to="/">{{ $t('newRun.manageConnections') }}</RouterLink></div>
          <div class="journey"><h3>{{ $t('newRun.journeyTitle') }}</h3><ol><li><strong>{{ $t('newRun.stepGraph') }}</strong><span>{{ $t('newRun.stepGraphDesc') }}</span></li><li><strong>{{ $t('newRun.stepWorld') }}</strong><span>{{ $t('newRun.stepWorldDesc') }}</span></li><li><strong>{{ $t('newRun.stepRun') }}</strong><span>{{ $t('newRun.stepRunDesc') }}</span></li><li><strong>{{ $t('newRun.stepReport') }}</strong><span>{{ $t('newRun.stepReportDesc') }}</span></li></ol><p>{{ $t('newRun.trayNote') }}</p></div>
        </aside>
      </div>
    </main>
  </div>
</template>

<script setup>
import { computed, onMounted, ref, toRef, onBeforeUnmount } from 'vue'
import { useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { setPendingUpload, newProjectDraft } from '../store/pendingUpload'
import { readSetupFile } from '../../../mobile/src/pocketSetup.js'
import LanguageSwitcher from '../components/LanguageSwitcher.vue'
import Icon from '../components/studio/StudioIcon.vue'

const { t } = useI18n()
const router = useRouter()
const seed = toRef(newProjectDraft, 'seed'), requirement = toRef(newProjectDraft, 'requirement')
const files = toRef(newProjectDraft, 'files'), name = toRef(newProjectDraft, 'name'), input = ref(null)
const dragging = ref(false), error = ref(''), taken = ref(''), submitting = ref(false), status = ref(null)
const engineReady = computed(() => !!status.value?.engine?.healthy && status.value.engine.configuration_synced !== false)
const maxSize = 50 * 1024 * 1024
const canSubmit = computed(() => requirement.value.trim() && (seed.value.trim() || files.value.length))
const formatSize = value => value < 1024 * 1024 ? `${Math.ceil(value / 1024)} KB` : `${(value / 1024 / 1024).toFixed(1)} MB`
const add = list => {
  error.value = ''
  for (const f of list) {
    if (/\.json$/i.test(f.name)) { takeSetup(f); continue }
    if (!/\.(pdf|txt|md|markdown)$/i.test(f.name)) { error.value = t('newRun.unsupportedType'); continue }
    if (files.value.some(old => old.name === f.name && old.size === f.size)) continue
    if (files.value.length >= 20 || files.value.reduce((s,v) => s+v.size, 0) + f.size > maxSize) { error.value = t('newRun.tooManyFiles'); break }
    files.value.push(f)
  }
}
// What is already written stays; the background text is added below it.
const takeSetup = async file => {
  const setup = await readSetupFile(file, { characters: t('newRun.setupCharacters'), stance: t('newRun.setupStance'), relation: t('newRun.setupRelation'), events: t('newRun.setupEvents') })
  if (!setup) { error.value = t('newRun.notPocketSetup'); return }
  name.value ||= setup.name
  requirement.value ||= setup.question
  if (!seed.value.includes(setup.background)) seed.value = [seed.value.trim(), setup.background].filter(Boolean).join('\n\n')
  taken.value = t(setup.complete ? 'newRun.setupTaken' : 'newRun.setupWithoutMaterial', { name: setup.name, characters: setup.characters, events: setup.events })
}
const selectFiles = e => { add(Array.from(e.target.files)); e.target.value = '' }
const drop = e => { dragging.value = false; add(Array.from(e.dataTransfer.files)) }
let statusTimer = null, closed = false
const refreshStatus = async () => {
  try { const r = await fetch('/studio-api/status', {headers:{'X-MiroFish-Studio':'1'}}); const body = await r.json(); status.value = body.data }
  catch { error.value = t('newRun.cannotConnect') }
  if (!closed) statusTimer = window.setTimeout(refreshStatus, 5000)
}
onMounted(refreshStatus)
onBeforeUnmount(() => { closed = true; window.clearTimeout(statusTimer) })
const submit = () => {
  if (!canSubmit.value || submitting.value || !engineReady.value) return
  const upload = [...files.value]
  if (seed.value.trim()) upload.push(new File([seed.value], t('newRun.seedFileName'), {type:'text/plain'}))
  if (upload.reduce((sum,f) => sum+f.size, 0) > maxSize) { error.value = t('newRun.tooLarge'); return }
  submitting.value = true
  setPendingUpload(upload, requirement.value.trim(), name.value || requirement.value.trim().slice(0,30))
  router.push({name:'Process',params:{projectId:'new'}})
}
</script>

<style scoped src="../assets/studio-creation.css"></style>
