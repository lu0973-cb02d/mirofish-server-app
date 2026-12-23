<template>
  <div class="main-view">
    <!-- Header -->
    <header class="app-header">
      <div class="header-left">
        <router-link class="brand" to="/">MiroFish <span>Studio</span></router-link>
      </div>
      
      <div class="header-center">
        <div class="view-switcher">
          <button 
            v-for="mode in ['graph', 'split', 'workbench']" 
            :key="mode"
            class="switch-btn"
            :class="{ active: viewMode === mode }"
            @click="viewMode = mode"
          >
            {{ { graph: $t('main.layoutGraph'), split: $t('main.layoutSideBySide'), workbench: $t('main.layoutProgress') }[mode] }}
          </button>
        </div>
      </div>

      <div class="header-right">
        <LanguageSwitcher />
        <div class="step-divider"></div>
        <div class="workflow-step">
          <span class="step-num">{{ $t('main.stepOf', { step: currentStep }) }}</span>
          <span class="step-name">{{ stepNames[currentStep - 1] }}</span>
        </div>
        <div class="step-divider"></div>
        <span class="status-indicator" :class="statusClass">
          <span class="dot"></span>
          {{ statusText }}
        </span>
      </div>
    </header>

    <section v-if="error || connectionWarning || needsGraphStart" class="recovery-panel" :class="{ 'is-error': error && !connectionWarning }" :role="error || connectionWarning ? 'alert' : 'status'">
      <div class="recovery-copy">
        <h2>{{ connectionWarning ? $t('main.progressUnconfirmed') : error ? $t('main.stepNeedsAttention') : $t('main.analysisDone') }}</h2>
        <p>{{ connectionWarning || error || $t('main.readyToBuild') }}</p>
        <p class="recovery-note">{{ recoveryHint }}</p>
      </div>
      <div class="recovery-actions">
        <button v-if="currentProjectId !== 'new'" :disabled="loading || buildSubmitting" @click="recoverView">{{ loading ? $t('main.reading') : $t('main.restoreView') }}</button>
        <button v-if="canRetryGraph" class="recovery-primary" :disabled="loading || buildSubmitting" @click="startBuildGraph">{{ buildSubmitting ? $t('main.submitting') : needsGraphStart ? $t('main.startGraphBuild') : $t('main.retryGraphBuild') }}</button>
        <button v-if="canRetryUpload" class="recovery-primary" :disabled="loading || buildSubmitting" @click="handleNewProject">{{ loading ? $t('main.submitting') : $t('main.resubmitMaterials') }}</button>
        <router-link v-if="uploadFailed || currentProjectId === 'new'" to="/?tab=records">{{ $t('main.viewSavedProjects') }}</router-link>
        <router-link v-if="uploadFailed || currentProjectId === 'new' || (error && !projectData?.ontology)" to="/new">{{ $t('main.backToNew') }}</router-link>
      </div>
    </section>

    <!-- Main Content Area -->
    <main class="content-area">
      <!-- Left Panel: Graph -->
      <div class="panel-wrapper left" :style="leftPanelStyle">
        <GraphPanel 
          :graphData="graphData"
          :loading="graphLoading"
          :currentPhase="currentPhase"
          @refresh="refreshGraph"
          @toggle-maximize="toggleMaximize('graph')"
        />
      </div>

      <!-- Right Panel: Step Components -->
      <div class="panel-wrapper right" :style="rightPanelStyle">
        <!-- Step 1: 图谱构建 -->
        <Step1GraphBuild 
          v-if="currentStep === 1"
          :currentPhase="currentPhase"
          :projectData="projectData"
          :ontologyProgress="ontologyProgress"
          :buildProgress="buildProgress"
          :graphData="graphData"
          :systemLogs="systemLogs"
          :taskError="error"
          :connectionWarning="connectionWarning"
          :busy="loading || buildSubmitting"
          @next-step="handleNextStep"
        />
        <!-- Step 2: 环境搭建 -->
        <Step2EnvSetup
          v-else-if="currentStep === 2"
          :projectData="projectData"
          :graphData="graphData"
          :systemLogs="systemLogs"
          @go-back="handleGoBack"
          @next-step="handleNextStep"
          @add-log="addLog"
        />
      </div>
    </main>
  </div>
</template>

<script setup>
import { ref, reactive, computed, onMounted, onUnmounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import GraphPanel from '../components/GraphPanel.vue'
import Step1GraphBuild from '../components/Step1GraphBuild.vue'
import Step2EnvSetup from '../components/Step2EnvSetup.vue'
import { generateOntology, getProject, buildGraph, getTaskStatus, getGraphData } from '../api/graph'
import { getPendingUpload, clearPendingUpload } from '../store/pendingUpload'
import LanguageSwitcher from '../components/LanguageSwitcher.vue'

const route = useRoute()
const router = useRouter()
const { t } = useI18n()

// Layout State
const viewMode = ref('split') // graph | split | workbench

// Step State
const currentStep = ref(1) // 1: 图谱构建, 2: 环境搭建, 3: 开始模拟, 4: 报告生成, 5: 深度互动
const stepNames = computed(() => [t('main.stepGraphBuild'), t('main.stepEnvSetup'), t('main.stepDualSimulation'), t('main.stepResultReport'), t('main.stepInteraction')])

// Data State
const currentProjectId = ref(route.params.projectId)
const loading = ref(false)
const graphLoading = ref(false)
const error = ref('')
const readErrors = reactive({ project: '', task: '', graph: '' })
const connectionWarning = computed(() => readErrors.project || readErrors.task || readErrors.graph)
const buildSubmitting = ref(false)
const uploadFailed = ref(false)
const taskUnavailable = ref(false)
const projectData = ref(null)
const graphData = ref(null)
const currentPhase = ref(-1) // -1: Upload, 0: Ontology, 1: Build, 2: Complete
const ontologyProgress = ref(null)
const buildProgress = ref(null)
const systemLogs = ref([])

// Polling timers
let pollTimer = null
let graphPollTimer = null
let pollGeneration = 0
let graphPollGeneration = 0
let disposed = false

const needsGraphStart = computed(() => !error.value && !connectionWarning.value && !buildSubmitting.value && projectData.value?.status === 'ontology_generated')
const canRetryGraph = computed(() => Boolean(projectData.value?.ontology && currentProjectId.value !== 'new' && (!connectionWarning.value || taskUnavailable.value) && (['ontology_generated', 'failed'].includes(projectData.value.status) || taskUnavailable.value)))
const canRetryUpload = computed(() => uploadFailed.value && getPendingUpload().isPending && getPendingUpload().files.length > 0)
const recoveryHint = computed(() => {
  if (uploadFailed.value) return canRetryUpload.value ? t('main.hintPendingUpload') : t('main.hintNoUpload')
  if (taskUnavailable.value) return t('main.hintTaskUnknown')
  if (readErrors.task) return t('main.hintRetrying')
  if (connectionWarning.value) return t('main.hintContentKept')
  if (error.value) return t('main.hintProjectKept')
  return t('main.hintNoNewTask')
})

// --- Computed Layout Styles ---
const leftPanelStyle = computed(() => {
  if (viewMode.value === 'graph') return { width: '100%', opacity: 1, transform: 'translateX(0)' }
  if (viewMode.value === 'workbench') return { width: '0%', opacity: 0, transform: 'translateX(-20px)' }
  return { width: '50%', opacity: 1, transform: 'translateX(0)' }
})

const rightPanelStyle = computed(() => {
  if (viewMode.value === 'workbench') return { width: '100%', opacity: 1, transform: 'translateX(0)' }
  if (viewMode.value === 'graph') return { width: '0%', opacity: 0, transform: 'translateX(20px)' }
  return { width: '50%', opacity: 1, transform: 'translateX(0)' }
})

// --- Status Computed ---
const statusClass = computed(() => {
  if (connectionWarning.value) return 'disconnected'
  if (error.value) return 'error'
  if (currentPhase.value >= 2) return 'completed'
  return 'processing'
})

const statusText = computed(() => {
  if (connectionWarning.value) return t('main.statusUnconfirmed')
  if (error.value) return t('step3.headerError')
  if (currentPhase.value >= 2) return t('main.statusGraphReady')
  if (buildSubmitting.value) return t('main.statusSubmittingBuild')
  if (needsGraphStart.value) return t('main.statusAwaitingBuild')
  if (currentPhase.value === 1) return t('main.statusBuilding')
  if (currentPhase.value === 0) return t('main.statusAnalyzing')
  return loading.value ? t('main.statusLoadingProject') : t('main.statusAwaitingMaterials')
})

// --- Helpers ---
const addLog = (msg) => {
  const time = new Date().toLocaleTimeString('en-US', { hour12: false, hour: '2-digit', minute: '2-digit', second: '2-digit' }) + '.' + new Date().getMilliseconds().toString().padStart(3, '0')
  systemLogs.value.push({ time, msg })
  // Keep last 100 logs
  if (systemLogs.value.length > 100) {
    systemLogs.value.shift()
  }
}

// --- Layout Methods ---
const toggleMaximize = (target) => {
  if (viewMode.value === target) {
    viewMode.value = 'split'
  } else {
    viewMode.value = target
  }
}

const handleNextStep = (params = {}) => {
  if (currentStep.value < 5) {
    currentStep.value++
    addLog(t('log.enterStep', { step: currentStep.value, name: stepNames.value[currentStep.value - 1] }))
    
    // 如果是从 Step 2 进入 Step 3，记录模拟轮数配置
    if (currentStep.value === 3 && params.maxRounds) {
      addLog(t('log.customSimRounds', { rounds: params.maxRounds }))
    }
  }
}

const handleGoBack = () => {
  if (currentStep.value > 1) {
    currentStep.value--
    addLog(t('log.returnToStep', { step: currentStep.value, name: stepNames.value[currentStep.value - 1] }))
  }
}

// --- Data Logic ---
// Only explicit user actions submit work. Loading a saved project only reads state.
const readableError = (value, fallback) => {
  const message = typeof value === 'string' ? value : value?.message || ''
  if (/401|invalid.?api.?key|authentication/i.test(message)) return t('main.errorAuth')
  if (/403|permission|forbidden/i.test(message)) return t('main.errorPermission')
  if (/429|quota|rate.?limit/i.test(message)) return t('main.errorQuota')
  if (/[\u3400-\u9fff]/.test(message)) return message
  return fallback
}

const clearReadErrors = () => {
  readErrors.project = ''
  readErrors.task = ''
  readErrors.graph = ''
}

const initProject = async () => {
  addLog(t('main.logOpening'))
  if (currentProjectId.value === 'new') await handleNewProject()
  else await loadProject()
}

const handleNewProject = async () => {
  if (loading.value || buildSubmitting.value || disposed) return
  const pending = getPendingUpload()
  if (!pending.isPending || !pending.files.length) {
    uploadFailed.value = true
    error.value = t('main.errorNoMaterials')
    currentPhase.value = -1
    return
  }

  loading.value = true
  error.value = ''
  uploadFailed.value = false
  taskUnavailable.value = false
  clearReadErrors()
  stopPolling()
  stopGraphPolling()
  currentPhase.value = 0
  ontologyProgress.value = { message: t('main.uploadingMaterials') }
  addLog(t('main.logUploadStart'))
  try {
    const formData = new FormData()
    pending.files.forEach(file => formData.append('files', file))
    formData.append('simulation_requirement', pending.simulationRequirement)
    formData.append('project_name', pending.projectName || pending.simulationRequirement.slice(0, 30) || t('main.defaultProjectName'))
    const res = await generateOntology(formData)
    if (disposed) return
    if (!res.success || !res.data?.project_id) throw new Error(res.error || t('main.errorNoAnalysis'))

    currentProjectId.value = res.data.project_id
    projectData.value = { ...res.data, status: 'ontology_generated' }
    clearPendingUpload()
    await router.replace({ name: 'Process', params: { projectId: currentProjectId.value } })
    ontologyProgress.value = null
    addLog(t('main.logAnalysisDone'))
    // This is the initial explicitly requested new-project flow.
    await startBuildGraph()
  } catch (err) {
    if (disposed) return
    uploadFailed.value = true
    const savedProjectId = err.response?.data?.data?.project_id
    const outcomeUnknown = !err.response || (err.response.status >= 502 && !savedProjectId)
    if (outcomeUnknown) {
      readErrors.project = t('main.analysisOutcomeUnknown')
    } else {
      error.value = readableError(err, t('main.analysisFailed'))
    }
    addLog(t('main.logAnalysisNoSuccess', { error: err.message || t('main.noReason') }))
    if (savedProjectId) {
      currentProjectId.value = savedProjectId
      await router.replace({ name: 'Process', params: { projectId: savedProjectId } })
      try {
        const saved = await getProject(savedProjectId)
        if (!disposed && saved.success) projectData.value = saved.data
      } catch { /* Keep the original error and pending files for an explicit retry. */ }
    }
  } finally {
    if (!disposed) {
      loading.value = false
      ontologyProgress.value = null
    }
  }
}

const loadProject = async () => {
  if (disposed || currentProjectId.value === 'new') return false
  loading.value = true
  stopPolling()
  stopGraphPolling()
  clearReadErrors()
  taskUnavailable.value = false
  try {
    const res = await getProject(currentProjectId.value)
    if (disposed) return false
    if (!res.success || !res.data) throw new Error(res.error || t('main.errorReadProject'))
    projectData.value = res.data
    error.value = ''
    ontologyProgress.value = null
    updatePhaseByStatus(res.data.status)
    addLog(t('main.logProjectStatus', { status: res.data.status }))

    if (res.data.status === 'graph_building') {
      if (res.data.graph_build_task_id) startPollingTask(res.data.graph_build_task_id)
      else {
        taskUnavailable.value = true
        readErrors.task = t('main.buildTaskMissing')
      }
    } else if (res.data.status === 'graph_completed' && res.data.graph_id) {
      buildProgress.value = { progress: 100, message: t('main.graphBuildDone') }
      await loadGraph(res.data.graph_id)
    } else if (res.data.status === 'graph_completed') {
      readErrors.project = t('main.completedNoGraph')
    } else if (res.data.status === 'created') {
      readErrors.project = t('main.noAnalysisYet')
    }
    // ontology_generated is intentionally left waiting for an explicit build.
    return true
  } catch (err) {
    if (!disposed) {
      readErrors.project = readableError(err, t('main.errorReadSaved'))
      addLog(t('main.logReadProjectFailed', { error: err.message || t('main.connectionLost') }))
    }
    return false
  } finally {
    if (!disposed) loading.value = false
  }
}

const recoverView = async () => {
  if (loading.value || buildSubmitting.value) return
  await loadProject()
}

const updatePhaseByStatus = (status) => {
  switch (status) {
    case 'created':
    case 'ontology_generated':
      currentPhase.value = 0
      buildProgress.value = null
      break
    case 'graph_building':
      currentPhase.value = 1
      break
    case 'graph_completed':
      currentPhase.value = 2
      break
    case 'failed':
      currentPhase.value = projectData.value?.ontology ? 1 : 0
      error.value = readableError(projectData.value?.error, projectData.value?.ontology ? t('main.graphBuildFailed') : t('main.analysisIncomplete'))
      break
    default:
      currentPhase.value = -1
  }
}

const startBuildGraph = async () => {
  if (buildSubmitting.value || disposed || currentProjectId.value === 'new') return
  buildSubmitting.value = true
  error.value = ''
  clearReadErrors()
  taskUnavailable.value = false
  stopPolling()
  stopGraphPolling()
  currentPhase.value = 1
  buildProgress.value = { progress: 0, message: t('main.submittingBuildRequest') }
  addLog(t('main.logSubmitBuild'))
  try {
    // Never force a rebuild on page recovery or on an ordinary retry.
    const res = await buildGraph({ project_id: currentProjectId.value })
    if (disposed) return
    if (!res.success) throw new Error(res.error || t('main.errorBuildRequest'))

    // reused + graph_id may also describe an active build. Persisted status is
    // the authority; a graph ID alone never means the build has completed.
    const restored = await loadProject()
    if (!restored && res.data?.task_id && !disposed) startPollingTask(res.data.task_id)
  } catch (err) {
    if (disposed) return
    const outcomeUnknown = !err.response || err.response.status >= 502
    if (outcomeUnknown) {
      readErrors.project = t('main.buildOutcomeUnknown')
    } else {
      error.value = readableError(err, t('main.buildRequestFailed'))
      if (err.response?.status === 409) taskUnavailable.value = true
    }
    addLog(t('main.logBuildNoSuccess', { error: err.message || t('main.noReason') }))
  } finally {
    if (!disposed) buildSubmitting.value = false
  }
}

const startGraphPolling = () => {
  stopGraphPolling()
  const generation = graphPollGeneration
  const tick = async () => {
    await fetchGraphData(generation)
    if (!disposed && generation === graphPollGeneration) graphPollTimer = setTimeout(tick, 10000)
  }
  tick()
}

const fetchGraphData = async (generation) => {
  try {
    const projRes = await getProject(currentProjectId.value)
    if (disposed || generation !== graphPollGeneration) return
    if (!projRes.success) throw new Error(projRes.error || t('main.errorReadGraphStatus'))
    if (projRes.data?.graph_id) {
      const res = await getGraphData(projRes.data.graph_id)
      if (disposed || generation !== graphPollGeneration) return
      if (!res.success) throw new Error(res.error || t('main.errorReadGraph'))
      graphData.value = res.data
    }
    readErrors.graph = ''
  } catch (err) {
    if (!disposed && generation === graphPollGeneration) readErrors.graph = t('main.previewRefreshFailed')
  }
}

const startPollingTask = (taskId) => {
  if (!taskId || disposed) return
  stopPolling()
  startGraphPolling()
  const generation = pollGeneration
  const tick = async () => {
    await pollTaskStatus(taskId, generation)
    if (!disposed && generation === pollGeneration) pollTimer = setTimeout(tick, 2000)
  }
  tick()
}

const progressMessage = (task) => {
  if (task.status === 'completed') return t('main.graphBuildDone')
  if (task.status === 'pending') return t('main.progressReceived')
  const progress = Number(task.progress) || 0
  if (progress < 5) return t('main.progressService')
  if (progress < 10) return t('main.progressMaterials')
  if (progress < 15) return t('main.progressCreating')
  if (progress < 55) return t('main.progressImporting')
  if (progress < 95) return t('main.progressProcessing')
  return t('main.progressFinishing')
}

const pollTaskStatus = async (taskId, generation) => {
  try {
    const res = await getTaskStatus(taskId)
    if (disposed || generation !== pollGeneration) return
    if (!res.success || !res.data) throw new Error(res.error || t('main.errorReadTask'))
    const task = res.data
    readErrors.task = ''
    taskUnavailable.value = false
    if (task.message && task.message !== buildProgress.value?.originalMessage) addLog(task.message)
    buildProgress.value = {
      progress: Math.min(100, Math.max(0, Number(task.progress) || 0)),
      message: progressMessage(task),
      originalMessage: task.message
    }

    if (task.status === 'completed') {
      stopPolling()
      stopGraphPolling()
      addLog(t('main.logBuildTaskDone'))
      await loadProject()
    } else if (task.status === 'failed') {
      stopPolling()
      stopGraphPolling()
      clearReadErrors()
      error.value = readableError(task.error, t('main.buildFailedKept'))
      if (projectData.value) projectData.value = { ...projectData.value, status: 'failed', error: task.error }
      addLog(t('main.logGraphTaskFailed', { error: task.error || t('main.noDetail') }))
    }
  } catch (err) {
    if (disposed || generation !== pollGeneration) return
    if (err.response?.status === 404) {
      stopPolling()
      stopGraphPolling()
      taskUnavailable.value = true
      readErrors.task = t('main.taskGone')
    } else {
      // A failed read is not a failed task and never triggers a write request.
      readErrors.task = t('main.taskReconnecting')
    }
  }
}

const loadGraph = async (graphId) => {
  graphLoading.value = true
  try {
    const res = await getGraphData(graphId)
    if (disposed) return
    if (!res.success) throw new Error(res.error || t('main.errorReadGraph'))
    graphData.value = res.data
    readErrors.graph = ''
    addLog(t('main.logGraphLoaded'))
  } catch (err) {
    if (!disposed) readErrors.graph = readableError(err, t('main.previewUnavailable'))
  } finally {
    if (!disposed) graphLoading.value = false
  }
}

const refreshGraph = () => {
  if (projectData.value?.graph_id) loadGraph(projectData.value.graph_id)
  else if (!loading.value && currentProjectId.value !== 'new') recoverView()
}

const stopPolling = () => {
  pollGeneration += 1
  if (pollTimer) clearTimeout(pollTimer)
  pollTimer = null
}

const stopGraphPolling = () => {
  graphPollGeneration += 1
  if (graphPollTimer) clearTimeout(graphPollTimer)
  graphPollTimer = null
}

onMounted(() => {
  initProject()
})

onUnmounted(() => { disposed = true
  stopPolling()
  stopGraphPolling()
})
</script>

<style scoped>
.main-view {
  height: 100vh;
  display: flex;
  flex-direction: column;
  background: #FFF;
  overflow: hidden;
  font-family: 'Space Grotesk', 'Noto Sans SC', system-ui, sans-serif;
}

/* Header */
.app-header {
  flex-shrink: 0;
  height: 60px;
  border-bottom: 1px solid #EAEAEA;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 24px;
  background: #FFF;
  z-index: 100;
  position: relative;
}

.header-center {
  position: absolute;
  left: 50%;
  transform: translateX(-50%);
}

.brand {
  font-family: 'JetBrains Mono', monospace;
  font-weight: 800;
  font-size: 18px;
  letter-spacing: 1px;
  cursor: pointer;
}

.view-switcher {
  display: flex;
  background: #F5F5F5;
  padding: 4px;
  border-radius: 6px;
  gap: 4px;
}

.switch-btn {
  border: none;
  background: transparent;
  padding: 6px 16px;
  font-size: 12px;
  font-weight: 600;
  color: #666;
  border-radius: 4px;
  cursor: pointer;
  transition: all 0.2s;
}

.switch-btn.active {
  background: #FFF;
  color: #000;
  box-shadow: 0 2px 4px rgba(0,0,0,0.05);
}

.status-indicator {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  color: #666;
  font-weight: 500;
}

.header-right {
  display: flex;
  align-items: center;
  gap: 16px;
}

.workflow-step {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 14px;
}

.step-num {
  font-family: 'JetBrains Mono', monospace;
  font-weight: 700;
  color: #999;
}

.step-name {
  font-weight: 700;
  color: #000;
}

.step-divider {
  width: 1px;
  height: 14px;
  background-color: #E0E0E0;
}

.dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: #CCC;
}

.status-indicator.processing .dot { background: #FF5722; animation: pulse 1s infinite; }
.status-indicator.completed .dot { background: #4CAF50; }
.status-indicator.error .dot { background: #F44336; }
.status-indicator.disconnected .dot { background: #ba812b; }

.recovery-panel { flex-shrink: 0; display: flex; align-items: center; gap: 24px; padding: 17px 24px; border-bottom: 1px solid #e5d9b8; background: #fff8e9; color: #796029; max-height: 245px; overflow-y: auto; }
.recovery-panel.is-error { background: #fff0eb; border-color: #e8cbbf; color: #923e30; }
.recovery-copy { flex: 1; min-width: 0; }
.recovery-copy h2 { font-size: 15px; line-height: 1.5; margin: 0 0 4px; font-weight: 650; }
.recovery-copy p { font-size: 13px; line-height: 1.75; margin: 0; overflow-wrap: anywhere; }
.recovery-copy .recovery-note { font-size: 12px; margin-top: 5px; color: #706a5c; }
.recovery-actions { display: flex; flex-wrap: wrap; gap: 9px; align-items: center; justify-content: flex-end; max-width: 460px; }
.recovery-actions button, .recovery-actions a { min-height: 39px; display: inline-flex; align-items: center; justify-content: center; border: 1px solid #d9dfd2; background: white; color: #425b48; border-radius: 7px; padding: 9px 13px; text-decoration: none; font-family: inherit; font-size: 12px; line-height: 1.5; white-space: nowrap; cursor: pointer; }
.recovery-actions .recovery-primary { background: #147d64; border-color: #147d64; color: white; }
.recovery-actions button:disabled { opacity: .5; cursor: wait; }
.recovery-actions :is(button, a):focus-visible { outline: 3px solid #79b09a; outline-offset: 3px; }
@media (max-width: 900px) { .recovery-panel { flex-direction: column; align-items: stretch; gap: 12px; padding: 15px 19px; } .recovery-actions { justify-content: flex-start; max-width: none; } }
@media (prefers-reduced-motion: reduce) { .status-indicator.processing .dot { animation: none; } .panel-wrapper { transition: none !important; } }

@keyframes pulse { 50% { opacity: 0.5; } }

/* Content */
.content-area {
  flex: 1;
  min-height: 0;
  display: flex;
  position: relative;
  overflow: hidden;
}

.panel-wrapper {
  height: 100%;
  overflow: hidden;
  transition: width 0.4s cubic-bezier(0.25, 0.8, 0.25, 1), opacity 0.3s ease, transform 0.3s ease;
  will-change: width, opacity, transform;
}

.panel-wrapper.left {
  border-right: 1px solid #EAEAEA;
}
</style>
