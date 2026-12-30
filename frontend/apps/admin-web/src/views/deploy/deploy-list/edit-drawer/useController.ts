import { getActivePinia } from 'pinia'
import { message } from '@repo/hooks'
import {
  getDeploymentEditConfig,
  inspectDeploymentEdit,
  normalizedTopology,
  submitDeploymentEdit,
  type DeploymentEditConfigOut,
  type DeploymentEditInspectOut,
  type DeploymentEditInspectPayload,
  type DeploymentEditSubmitOut,
} from '@/api/deployment'
import { useAuthStore } from '@/store/auth'
import { useStore as useListStore, type DeployRecord } from '../useStore'
import {
  buildInspectSummary,
  buildKvSelectOptions,
  createEditDraft,
  EDIT_INSPECT_DEBOUNCE_MS,
  editSubmitLabel,
  evaluateEditDraft,
  extractEditErrorMessage,
  GPU_UTIL_STEP,
  isCanceledError,
  isDeploymentEditable,
  isGpuUtilEditable,
  isKvDtypeEditable,
  isVersionConflictError,
  MAX_MODEL_LEN_PRESETS,
  nextEditRowId,
  type EditDeploymentDraft,
  type EditDraftEvaluation,
  type EditInspectSummary,
} from './editDeployment'

export type InspectPhase = 'idle' | 'debouncing' | 'loading' | 'success' | 'error'

export interface EditDrawerProps {
  show: boolean
  record: DeployRecord | null
}

export interface EditDrawerCallbacks {
  onUpdateShow: (value: boolean) => void
  onSubmitted: (result: DeploymentEditSubmitOut) => void
}

/**
 * 编辑部署共享抽屉控制器:
 * 负责 GET /edit 回填与重载、独立草稿维护、350ms 防抖自动预检与过期响应丢弃、
 * 警告确认弹窗、提交期间抽屉锁定、版本冲突处理与成功后通知。
 */
export function useEditController(props: EditDrawerProps, callbacks: EditDrawerCallbacks) {
  const activePinia = getActivePinia()
  const authStore = activePinia ? useAuthStore(activePinia) : null
  const { notify } = useListStore()

  const baseline = shallowRef<DeploymentEditConfigOut | null>(null)
  const loadingConfig = ref(false)
  const loadError = ref<string | null>(null)
  const draft = ref<EditDeploymentDraft | null>(null)
  /** 启动参数/环境变量折叠面板展开键(进入编辑时默认同时展开) */
  const DEFAULT_EXPANDED_GROUPS = ['args', 'env']
  const expandedGroups = ref<string[]>([...DEFAULT_EXPANDED_GROUPS])

  const inspectStatus = ref<InspectPhase>('idle')
  const inspectResult = shallowRef<DeploymentEditInspectOut | null>(null)
  const inspectError = ref<string | null>(null)
  /** 版本冲突标记:置位后禁用旧版本重试与提交,必须重新调用 GET /edit 获取新版本 */
  const versionConflict = ref(false)
  /** 当前 inspectResult 对应的请求签名,用于提交前核对改动一致 */
  const inspectedSignature = ref<string | null>(null)

  const forceConfirmOpen = ref(false)
  const submitting = ref(false)

  /** 确认弹窗打开或提交请求进行期间锁定底层抽屉(禁止修改/关闭/重复提交) */
  const drawerLocked = computed(() => forceConfirmOpen.value || submitting.value)

  // === 头部摘要信息(优先采用 GET /edit 最新返回,回退列表/详情记录) ===
  const displayName = computed(() => baseline.value?.name ?? props.record?.name ?? '--')
  const displayEngine = computed(() => baseline.value?.engine ?? props.record?.engine ?? '--')
  const displayCopies = computed(
    () =>
      baseline.value?.copies ??
      baseline.value?.replicas ??
      normalizedTopology(props.record?.spec?.topology).copies,
  )
  const displayStatus = computed(() => baseline.value?.status ?? props.record?.status)
  const displayStopPending = computed(
    () => baseline.value?.stop_pending ?? props.record?.stop_pending ?? false,
  )
  const displayLastError = computed(() => {
    if (baseline.value && Object.prototype.hasOwnProperty.call(baseline.value, 'last_error')) {
      return baseline.value.last_error ?? null
    }
    return props.record?.last_error ?? null
  })

  const editableNow = computed(() => {
    if (!displayStatus.value) return false
    return isDeploymentEditable(
      { status: displayStatus.value, stop_pending: displayStopPending.value },
      authStore?.userInfo,
    )
  })

  // === 可改能力(完全以本次 GET /edit 返回为准) ===
  const supportsContext = computed(() => baseline.value?.supports_context === true)
  const kvEditable = computed(() => isKvDtypeEditable(baseline.value))
  const kvSelectOptions = computed(() =>
    baseline.value ? buildKvSelectOptions(baseline.value) : [],
  )
  const gpuUtilEditable = computed(() => isGpuUtilEditable(baseline.value))

  // === 实时校验与增量评估 ===
  const evaluation = computed<EditDraftEvaluation | null>(() => {
    if (!baseline.value || !draft.value) return null
    return evaluateEditDraft(baseline.value, draft.value, displayEngine.value)
  })

  const inspectSummary = computed<EditInspectSummary | null>(() => {
    if (!baseline.value || !evaluation.value || !inspectResult.value) return null
    if (inspectedSignature.value !== evaluation.value.signature) return null
    return buildInspectSummary(baseline.value, evaluation.value.payload, inspectResult.value)
  })

  const hasWarnings = computed(() => (inspectSummary.value?.warnings.length ?? 0) > 0)
  const submitButtonLabel = computed(() => editSubmitLabel(displayStatus.value, hasWarnings.value))

  const hasArgErrors = computed(() =>
    Boolean(evaluation.value && Object.keys(evaluation.value.argRowErrors).length > 0),
  )
  const hasEnvErrors = computed(() =>
    Boolean(evaluation.value && Object.keys(evaluation.value.envRowErrors).length > 0),
  )

  const canSubmit = computed(() =>
    Boolean(
      baseline.value &&
        !loadingConfig.value &&
        !loadError.value &&
        editableNow.value &&
        evaluation.value?.valid &&
        evaluation.value?.hasChanges &&
        inspectStatus.value === 'success' &&
        inspectResult.value &&
        inspectedSignature.value === evaluation.value.signature &&
        !versionConflict.value &&
        !submitting.value &&
        !forceConfirmOpen.value,
    ),
  )

  const canReinspect = computed(() =>
    Boolean(
      baseline.value &&
        !loadingConfig.value &&
        !loadError.value &&
        editableNow.value &&
        !drawerLocked.value &&
        !versionConflict.value &&
        evaluation.value?.valid &&
        evaluation.value?.hasChanges &&
        inspectStatus.value === 'error',
    ),
  )

  // === 请求取消与序号守卫 ===
  let loadAbort: AbortController | null = null
  let loadSeq = 0
  let inspectTimer: ReturnType<typeof setTimeout> | null = null
  let inspectAbort: AbortController | null = null
  let inspectSeq = 0

  function cancelPendingInspect() {
    if (inspectTimer) {
      clearTimeout(inspectTimer)
      inspectTimer = null
    }
    if (inspectAbort) {
      inspectAbort.abort()
      inspectAbort = null
    }
    inspectSeq += 1
  }

  function clearInspectResultOnly() {
    inspectResult.value = null
    inspectedSignature.value = null
    if (!versionConflict.value) {
      inspectError.value = null
      inspectStatus.value = 'idle'
    }
  }

  function clearAllInspectState() {
    inspectResult.value = null
    inspectedSignature.value = null
    inspectError.value = null
    versionConflict.value = false
    inspectStatus.value = 'idle'
  }

  function resetAll() {
    cancelPendingInspect()
    if (loadAbort) {
      loadAbort.abort()
      loadAbort = null
    }
    loadSeq += 1
    baseline.value = null
    draft.value = null
    loadingConfig.value = false
    loadError.value = null
    expandedGroups.value = [...DEFAULT_EXPANDED_GROUPS]
    forceConfirmOpen.value = false
    submitting.value = false
    clearAllInspectState()
  }

  /** 调用 GET /edit 加载最新可编辑配置与版本号 */
  async function loadConfig() {
    if (drawerLocked.value) return
    const deploymentId = props.record?.deployment_id
    if (!deploymentId) return

    cancelPendingInspect()
    clearAllInspectState()
    if (loadAbort) {
      loadAbort.abort()
      loadAbort = null
    }
    const seq = ++loadSeq
    const controller = new AbortController()
    loadAbort = controller
    loadingConfig.value = true
    loadError.value = null

    try {
      const config = await getDeploymentEditConfig(deploymentId, controller.signal)
      if (seq !== loadSeq || controller.signal.aborted) return
      baseline.value = config
      draft.value = createEditDraft(config)
    } catch (error) {
      if (seq !== loadSeq || controller.signal.aborted || isCanceledError(error)) return
      baseline.value = null
      draft.value = null
      loadError.value = extractEditErrorMessage(error, '加载部署配置失败，请重新加载')
    } finally {
      if (seq === loadSeq) {
        loadingConfig.value = false
        if (loadAbort === controller) loadAbort = null
      }
    }
  }

  /** 发起单次 POST /edit/inspect 并带序号 + 签名双校验丢弃过期结果 */
  async function executeInspect(
    expectedSeq: number,
    payload: DeploymentEditInspectPayload,
    signature: string,
  ) {
    const deploymentId = props.record?.deployment_id
    if (!deploymentId || expectedSeq !== inspectSeq || drawerLocked.value || versionConflict.value) {
      return
    }
    const controller = new AbortController()
    inspectAbort = controller
    inspectStatus.value = 'loading'
    inspectError.value = null

    try {
      const result = await inspectDeploymentEdit(deploymentId, payload, controller.signal)
      if (expectedSeq !== inspectSeq || controller.signal.aborted) return
      // 只采纳与当前草稿一致的最新结果
      if (evaluation.value?.signature !== signature) return
      inspectResult.value = result
      inspectedSignature.value = signature
      inspectStatus.value = 'success'
    } catch (error) {
      if (expectedSeq !== inspectSeq || controller.signal.aborted || isCanceledError(error)) return
      inspectResult.value = null
      inspectedSignature.value = null
      inspectStatus.value = 'error'
      if (isVersionConflictError(error)) {
        versionConflict.value = true
        inspectError.value = extractEditErrorMessage(error, '配置版本已失效，请重新加载最新配置')
      } else {
        inspectError.value = extractEditErrorMessage(error, '预检失败，请调整参数后重试')
      }
    } finally {
      if (inspectAbort === controller) inspectAbort = null
    }
  }

  /** 任意草稿改动入口:立即清空上次预检并取消在途请求,合法且有改动时 350ms 后自动预检 */
  function handleDraftChange() {
    if (drawerLocked.value || !baseline.value || !draft.value) return
    cancelPendingInspect()
    clearInspectResultOnly()
    // 版本已失效时禁止再以旧 version 自动发预检
    if (versionConflict.value) return

    const current = evaluation.value
    if (!current || !current.hasChanges || !current.valid || !editableNow.value) {
      inspectStatus.value = 'idle'
      return
    }
    const expectedSeq = inspectSeq
    const payload = current.payload
    const signature = current.signature
    inspectStatus.value = 'debouncing'
    inspectTimer = setTimeout(() => {
      inspectTimer = null
      void executeInspect(expectedSeq, payload, signature)
    }, EDIT_INSPECT_DEBOUNCE_MS)
  }

  /** 手动重新预检(不会自动提交) */
  function reinspect() {
    if (!canReinspect.value || !evaluation.value) return
    cancelPendingInspect()
    inspectResult.value = null
    inspectedSignature.value = null
    inspectError.value = null
    const expectedSeq = inspectSeq
    void executeInspect(expectedSeq, evaluation.value.payload, evaluation.value.signature)
  }

  // === 草稿修改操作 ===
  function setMaxModelLen(value: number | null) {
    if (drawerLocked.value || !draft.value) return
    draft.value.max_model_len = value
    handleDraftChange()
  }

  function setKvCacheDtype(value: string | null) {
    if (drawerLocked.value || !draft.value) return
    draft.value.kv_cache_dtype = value
    handleDraftChange()
  }

  function setGpuUtil(value: number | null) {
    if (drawerLocked.value || !draft.value) return
    draft.value.gpu_memory_utilization =
      typeof value === 'number' && Number.isFinite(value) ? Number(value.toPrecision(12)) : value
    handleDraftChange()
  }

  function addArgRow() {
    if (drawerLocked.value || !draft.value) return
    draft.value.args.push({ id: nextEditRowId(), name: '', value: '' })
    if (!expandedGroups.value.includes('args')) expandedGroups.value = [...expandedGroups.value, 'args']
    handleDraftChange()
  }

  function updateArgName(rowId: number, value: string) {
    if (drawerLocked.value || !draft.value) return
    const row = draft.value.args.find((item) => item.id === rowId)
    if (!row) return
    row.name = value
    handleDraftChange()
  }

  function updateArgValue(rowId: number, value: string) {
    if (drawerLocked.value || !draft.value) return
    const row = draft.value.args.find((item) => item.id === rowId)
    if (!row) return
    row.value = value
    handleDraftChange()
  }

  function removeArgRow(rowId: number) {
    if (drawerLocked.value || !draft.value) return
    draft.value.args = draft.value.args.filter((item) => item.id !== rowId)
    handleDraftChange()
  }

  function addEnvRow() {
    if (drawerLocked.value || !draft.value) return
    draft.value.env.push({ id: nextEditRowId(), name: '', value: '', revealed: false })
    if (!expandedGroups.value.includes('env')) expandedGroups.value = [...expandedGroups.value, 'env']
    handleDraftChange()
  }

  function updateEnvName(rowId: number, value: string) {
    if (drawerLocked.value || !draft.value) return
    const row = draft.value.env.find((item) => item.id === rowId)
    if (!row) return
    row.name = value
    handleDraftChange()
  }

  function updateEnvValue(rowId: number, value: string) {
    if (drawerLocked.value || !draft.value) return
    const row = draft.value.env.find((item) => item.id === rowId)
    if (!row) return
    row.value = value
    handleDraftChange()
  }

  function toggleEnvReveal(rowId: number) {
    if (drawerLocked.value || !draft.value) return
    const row = draft.value.env.find((item) => item.id === rowId)
    if (!row) return
    row.revealed = !row.revealed
  }

  function removeEnvRow(rowId: number) {
    if (drawerLocked.value || !draft.value) return
    draft.value.env = draft.value.env.filter((item) => item.id !== rowId)
    handleDraftChange()
  }

  // === 提交与确认弹窗 ===
  async function executeSubmit(force: boolean) {
    const deploymentId = props.record?.deployment_id
    const current = evaluation.value
    if (
      !deploymentId ||
      !current ||
      !current.valid ||
      !current.hasChanges ||
      !inspectResult.value ||
      inspectedSignature.value !== current.signature ||
      submitting.value ||
      versionConflict.value ||
      !editableNow.value
    ) {
      return
    }

    submitting.value = true
    try {
      const result = await submitDeploymentEdit(deploymentId, {
        ...current.payload,
        force,
      })
      forceConfirmOpen.value = false
      submitting.value = false
      cancelPendingInspect()
      message.success('已提交修改，正在重新部署')
      callbacks.onSubmitted(result)
      notify()
      callbacks.onUpdateShow(false)
    } catch (error) {
      forceConfirmOpen.value = false
      submitting.value = false
      // 提交失败:保留草稿,清空可提交的预检结果,显示失败原因
      inspectResult.value = null
      inspectedSignature.value = null
      inspectStatus.value = 'error'
      if (isVersionConflictError(error)) {
        versionConflict.value = true
        inspectError.value = extractEditErrorMessage(error, '配置版本已失效，请重新加载最新配置')
      } else {
        inspectError.value = extractEditErrorMessage(error, '提交失败，请检查失败原因后重试')
      }
    }
  }

  /** 抽屉主按钮点击:无警告直接提交(force=false),有警告打开确认弹窗 */
  function onPrimarySubmitClick() {
    if (!canSubmit.value || !evaluation.value) return
    if (hasWarnings.value) {
      forceConfirmOpen.value = true
      return
    }
    void executeSubmit(false)
  }

  /** 确认弹窗内「返回修改」或关闭:仅关闭弹窗,保留抽屉、草稿与预检结果 */
  function closeForceConfirm() {
    if (submitting.value) return
    forceConfirmOpen.value = false
  }

  /** 确认弹窗内「强制部署」:核对当前改动与最新预检一致后提交 force=true */
  function confirmForceSubmit() {
    if (submitting.value || !forceConfirmOpen.value) return
    const current = evaluation.value
    if (
      !current ||
      !current.valid ||
      !current.hasChanges ||
      !inspectResult.value ||
      inspectedSignature.value !== current.signature ||
      versionConflict.value ||
      !editableNow.value
    ) {
      forceConfirmOpen.value = false
      handleDraftChange()
      return
    }
    void executeSubmit(true)
  }

  /** 取消或关闭抽屉:锁定期间禁止关闭;未锁定时取消预检、丢弃草稿 */
  function requestClose() {
    if (drawerLocked.value) return
    resetAll()
    callbacks.onUpdateShow(false)
  }

  function handleDrawerUpdateShow(nextShow: boolean) {
    if (!nextShow) {
      requestClose()
    } else {
      callbacks.onUpdateShow(true)
    }
  }

  watch(
    () => [props.show, props.record?.deployment_id] as const,
    ([show, deploymentId], prev) => {
      if (show && deploymentId) {
        if (!prev || !prev[0] || prev[1] !== deploymentId) {
          void loadConfig()
        }
      } else if (!show && prev?.[0]) {
        resetAll()
      }
    },
    { immediate: true },
  )

  onBeforeUnmount(() => {
    resetAll()
  })

  return {
    MAX_MODEL_LEN_PRESETS,
    GPU_UTIL_STEP,
    baseline,
    loadingConfig,
    loadError,
    draft,
    expandedGroups,
    inspectStatus,
    inspectResult,
    inspectError,
    versionConflict,
    forceConfirmOpen,
    submitting,
    drawerLocked,
    displayName,
    displayEngine,
    displayCopies,
    displayLastError,
    editableNow,
    supportsContext,
    kvEditable,
    kvSelectOptions,
    gpuUtilEditable,
    evaluation,
    inspectSummary,
    hasWarnings,
    hasArgErrors,
    hasEnvErrors,
    submitButtonLabel,
    canSubmit,
    canReinspect,
    loadConfig,
    reinspect,
    setMaxModelLen,
    setKvCacheDtype,
    setGpuUtil,
    addArgRow,
    updateArgName,
    updateArgValue,
    removeArgRow,
    addEnvRow,
    updateEnvName,
    updateEnvValue,
    toggleEnvReveal,
    removeEnvRow,
    onPrimarySubmitClick,
    closeForceConfirm,
    confirmForceSubmit,
    requestClose,
    handleDrawerUpdateShow,
  }
}
