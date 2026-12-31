import { getActivePinia } from 'pinia'
import { message } from '@repo/hooks'
import {
  getDeployment,
  getDeploymentEditConfig,
  inspectDeploymentEdit,
  normalizedTopology,
  submitDeploymentEdit,
  type DeploymentEditConfigOut,
  type DeploymentEditInspectOut,
  type DeploymentEditInspectPayload,
  type DeploymentEditSubmitOut,
  type DeploymentInstance,
  type DeploymentReplica,
  type ModelDeploymentOut,
} from '@/api/deployment'
import { useAuthStore } from '@/store/auth'
import { PLATFORM_PLACEHOLDERS } from '../create-wizard/commandTemplate'
import {
  buildEditArgNameSuggestions,
  buildEditArgValueSuggestions,
  parseParamSuggestions,
  type ArgSuggestionOption,
  type SplitArgSuggestionOption,
} from '../shared/paramSuggestions'
import { useStore as useListStore, type DeployRecord } from '../useStore'
import {
  applyGeneratedCommandForImageChange,
  applyManualCommandInput,
  buildKvSelectOptions,
  canonicalArgName,
  collectExcludedSuggestionFlags,
  collectProtectedArgCanons,
  createEditDraft,
  DEDICATED_KV_ARGS,
  EDIT_INSPECT_DEBOUNCE_MS,
  editSubmitLabel,
  evaluateEditDraft,
  extractEditErrorMessage,
  GPU_UTIL_STEP,
  isCanceledError,
  isDedicatedContextArg,
  isDedicatedGpuUtilArg,
  isDeploymentEditable,
  isImageEditable,
  isKvDtypeEditable,
  isNodeUnavailableError,
  isVersionConflictError,
  MAX_MODEL_LEN_PRESETS,
  nextEditRowId,
  resolveEditImage,
  restoreOriginalCommand,
  restoreOriginalImageDefaults,
  syncCommandFromFormPatch,
  syncContextToCommand,
  syncGpuUtilToCommand,
  syncKvToCommand,
  type EditArgRow,
  type EditDeploymentDraft,
  type EditDraftEvaluation,
} from './editDeployment'

export type InspectPhase = 'idle' | 'debouncing' | 'loading' | 'success' | 'error'

/** 提交确认弹窗类型:运行中重启 / 预检警告强制部署 / 运行中且带警告的强制保存并重启 */
export type ConfirmDialogMode = 'none' | 'restart' | 'force' | 'force_restart'

export interface EditDrawerProps {
  show: boolean
  record: DeployRecord | null
  /** 详情视图已加载的实例列表(可选,用于镜像名第 2 级 spec.resolved_image 回填) */
  instances?: DeploymentInstance[]
  /** 详情视图已加载的副本层(可选,用于多硬件变体镜像目录反查时的单架构消歧) */
  replicas?: DeploymentReplica[]
}

export interface EditDrawerCallbacks {
  onUpdateShow: (value: boolean) => void
  onSubmitted: (result: DeploymentEditSubmitOut) => void
}

/** 启动参数名同步守卫正则(与 editDeployment 保持一致) */
const SYNC_ARG_NAME_REGEX = /^--?[a-zA-Z0-9][a-zA-Z0-9_.-]*$/

/**
 * 编辑部署共享抽屉控制器:
 * 负责 GET /edit 回填与重载、独立草稿维护、参数补全与分栏写入、启动参数与完整命令双向实时同步、
 * 换镜像默认项更新、350ms 防抖后台预检(移除独立预检 UI 区块)、运行中重启确认(120s 超时与报错核对最新状态)、
 * 警告强制部署确认及版本冲突处理。
 */
export function useEditController(props: EditDrawerProps, callbacks: EditDrawerCallbacks) {
  const activePinia = getActivePinia()
  const authStore = activePinia ? useAuthStore(activePinia) : null
  const { notify, imageEntriesOf } = useListStore()

  const baseline = shallowRef<DeploymentEditConfigOut | null>(null)
  /** 运行中提交报错后通过 getDeployment 核对到的最新状态快照,优先覆盖界面状态展示 */
  const liveDeploymentState = shallowRef<
    Pick<ModelDeploymentOut, 'status' | 'phase' | 'stop_pending' | 'version' | 'last_error'> | null
  >(null)
  const loadingConfig = ref(false)
  const loadError = ref<string | null>(null)
  const draft = ref<EditDeploymentDraft | null>(null)

  /** 启动参数/环境变量折叠面板展开键(进入编辑时默认同时展开) */
  const DEFAULT_EXPANDED_GROUPS = ['args', 'env']
  const expandedGroups = ref<string[]>([...DEFAULT_EXPANDED_GROUPS])

  const inspectStatus = ref<InspectPhase>('idle')
  const inspectResult = shallowRef<DeploymentEditInspectOut | null>(null)
  /** 版本冲突标记:置位后禁用旧版本预检与提交,引导重新加载最新配置 */
  const versionConflict = ref(false)
  const versionConflictMessage = ref<string | null>(null)
  /** 当前 inspectResult 对应的请求签名,用于提交前核对改动一致 */
  const inspectedSignature = ref<string | null>(null)

  const confirmDialogMode = ref<ConfirmDialogMode>('none')
  const confirmDialogOpen = computed(() => confirmDialogMode.value !== 'none')
  const submitting = ref(false)

  /** 确认弹窗打开或提交请求进行期间锁定底层抽屉(禁止修改/关闭/重复提交) */
  const drawerLocked = computed(() => confirmDialogOpen.value || submitting.value)

  // === 头部摘要与最新部署状态(优先最新核对结果 → GET /edit 最新返回 → 列表/详情快照) ===
  const displayName = computed(() => baseline.value?.name ?? props.record?.name ?? '--')
  const displayEngine = computed(() => baseline.value?.engine ?? props.record?.engine ?? '--')
  const displayCopies = computed(
    () =>
      baseline.value?.copies ??
      baseline.value?.replicas ??
      normalizedTopology(props.record?.spec?.topology).copies,
  )
  const displayNnodes = computed(
    () =>
      baseline.value?.nnodes ??
      normalizedTopology(props.record?.spec?.topology).units[0]?.nnodes ??
      1,
  )
  const displayStatus = computed(
    () => liveDeploymentState.value?.status ?? baseline.value?.status ?? props.record?.status,
  )
  const displayPhase = computed(
    () => liveDeploymentState.value?.phase ?? baseline.value?.phase ?? props.record?.phase,
  )
  const displayStopPending = computed(
    () =>
      liveDeploymentState.value?.stop_pending ??
      baseline.value?.stop_pending ??
      props.record?.stop_pending ??
      false,
  )
  const displayLastError = computed(() => {
    if (liveDeploymentState.value) {
      return liveDeploymentState.value.last_error ?? null
    }
    if (baseline.value && Object.prototype.hasOwnProperty.call(baseline.value, 'last_error')) {
      return baseline.value.last_error ?? null
    }
    return props.record?.last_error ?? null
  })

  const isRunningDeployment = computed(() => displayStatus.value === 'running')

  const editableNow = computed(() => {
    if (!displayStatus.value) return false
    return isDeploymentEditable(
      {
        status: displayStatus.value,
        phase: displayPhase.value,
        stop_pending: displayStopPending.value,
      },
      authStore?.userInfo,
    )
  })

  // === 可改能力(完全以本次 GET /edit 返回为准) ===
  const imageEditable = computed(() => isImageEditable(baseline.value))
  const supportsContext = computed(() => baseline.value?.supports_context === true)
  const kvEditable = computed(() => isKvDtypeEditable(baseline.value))
  const kvSelectOptions = computed(() =>
    baseline.value ? buildKvSelectOptions(baseline.value, draft.value?.kv_cache_dtype) : [],
  )
  /** 上下文与 KV 精度均无可用项时整体隐藏,不加解释段落 */
  const showSpecControls = computed(() => supportsContext.value || kvEditable.value)

  // === 参数补全(直接取 GET /edit 返回的 param_suggestions,不额外发预检) ===
  const parsedSuggestions = computed(() =>
    parseParamSuggestions(baseline.value?.param_suggestions),
  )

  // === 实时校验与增量/命令评估 ===
  const evaluation = computed<EditDraftEvaluation | null>(() => {
    if (!baseline.value || !draft.value) return null
    return evaluateEditDraft(
      baseline.value,
      draft.value,
      displayEngine.value,
      displayNnodes.value,
    )
  })

  /** 逐行映射是否因自定义入口/Shell/引号不配对/清空命令而停用 */
  const commandLockReason = computed(() => evaluation.value?.commandLockReason ?? '')
  const formArgsLocked = computed(() => commandLockReason.value !== '')

  /** 是否启用「恢复原命令」按钮 */
  const canRestoreOriginalCommand = computed(() => {
    if (!baseline.value || !draft.value) return false
    return (
      draft.value.command !== (baseline.value.command ?? '') ||
      draft.value.commandMode === 'manual' ||
      draft.value.commandMode === 'cleared'
    )
  })

  /** 当前有效预检返回的警告列表(仅在签名匹配时生效) */
  const inspectWarnings = computed<string[]>(() => {
    if (!inspectResult.value || !evaluation.value) return []
    if (inspectedSignature.value !== evaluation.value.signature) return []
    return Array.isArray(inspectResult.value.warnings)
      ? inspectResult.value.warnings.filter(
          (item): item is string => typeof item === 'string' && item.trim() !== '',
        )
      : []
  })

  const hasWarnings = computed(() => inspectWarnings.value.length > 0)
  const submitButtonLabel = computed(() => editSubmitLabel(displayStatus.value))

  const hasArgErrors = computed(() =>
    Boolean(
      evaluation.value &&
        (Object.keys(evaluation.value.argRowErrors).length > 0 ||
          Boolean(evaluation.value.fieldErrors.gpu_memory_utilization)),
    ),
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
        !confirmDialogOpen.value,
    ),
  )

  // === 请求取消、序号守卫与 AutoComplete 分栏选中防重复覆盖 ===
  let loadAbort: AbortController | null = null
  let loadSeq = 0
  let inspectTimer: ReturnType<typeof setTimeout> | null = null
  let inspectAbort: AbortController | null = null
  let inspectSeq = 0
  let pendingAutoSelect: { rowId: number; rawValue: string } | null = null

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
      inspectStatus.value = 'idle'
    }
  }

  function clearAllInspectState() {
    inspectResult.value = null
    inspectedSignature.value = null
    versionConflict.value = false
    versionConflictMessage.value = null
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
    liveDeploymentState.value = null
    draft.value = null
    loadingConfig.value = false
    loadError.value = null
    expandedGroups.value = [...DEFAULT_EXPANDED_GROUPS]
    confirmDialogMode.value = 'none'
    submitting.value = false
    pendingAutoSelect = null
    clearAllInspectState()
  }

  /** 调用 GET /edit 加载最新可编辑配置与版本号 */
  async function loadConfig() {
    if (drawerLocked.value) return
    const deploymentId = props.record?.deployment_id
    if (!deploymentId) return

    cancelPendingInspect()
    clearAllInspectState()
    liveDeploymentState.value = null
    pendingAutoSelect = null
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

      // 当编辑接口未返回完整镜像名时,按 实例 resolved_image → 部署 spec.image → 镜像目录(image_tag) 逐级回填,
      // 回填结果同时作为表单初始值与变更比较基准(未修改时不提交 image 字段)
      let effectiveConfig = config
      if (!config.image?.trim()) {
        const effectiveEngine = config.engine ?? props.record?.engine
        let instances = props.instances
        let replicas = props.replicas
        let recordForImage = props.record

        if (instances === undefined) {
          const detail = await getDeployment(deploymentId, {
            signal: controller.signal,
            silentError: true,
          }).catch(() => null)
          if (seq !== loadSeq || controller.signal.aborted) return
          if (detail) {
            instances = detail.instances
            replicas = detail.replicas
            recordForImage = detail.deployment ?? recordForImage
          }
        }

        let fallbackImage = resolveEditImage({
          config,
          record: recordForImage,
          instances,
          replicas,
        })
        if (!fallbackImage && recordForImage?.spec?.image_tag?.trim() && effectiveEngine) {
          const entries = await imageEntriesOf(effectiveEngine)
          if (seq !== loadSeq || controller.signal.aborted) return
          fallbackImage = resolveEditImage({
            config,
            record: recordForImage,
            instances,
            replicas,
            imageEntries: entries,
          })
        }
        if (fallbackImage) {
          effectiveConfig = { ...config, image: fallbackImage }
        }
      }

      baseline.value = effectiveConfig
      draft.value = createEditDraft(
        effectiveConfig,
        effectiveConfig.engine ?? props.record?.engine,
      )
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

  /** 发起单次后台 POST /edit/inspect,校验部署 ID + 版本 + 序号 + 草稿签名完全匹配 */
  async function executeInspect(
    expectedDeploymentId: string,
    expectedVersion: number,
    expectedSeq: number,
    payload: DeploymentEditInspectPayload,
    signature: string,
  ) {
    if (
      props.record?.deployment_id !== expectedDeploymentId ||
      baseline.value?.version !== expectedVersion ||
      expectedSeq !== inspectSeq ||
      drawerLocked.value ||
      versionConflict.value
    ) {
      return
    }
    const controller = new AbortController()
    inspectAbort = controller
    inspectStatus.value = 'loading'

    try {
      const result = await inspectDeploymentEdit(expectedDeploymentId, payload, controller.signal)
      if (
        expectedSeq !== inspectSeq ||
        controller.signal.aborted ||
        props.record?.deployment_id !== expectedDeploymentId ||
        baseline.value?.version !== expectedVersion
      ) {
        return
      }
      if (evaluation.value?.signature !== signature) return

      // 换镜像后,若预检返回 generated_command,仅更新自动模式下未改动的默认项
      if (result.generated_command && baseline.value && draft.value) {
        applyGeneratedCommandForImageChange(
          draft.value,
          baseline.value,
          displayEngine.value,
          result.generated_command,
        )
      }

      inspectResult.value = result
      inspectedSignature.value = evaluation.value?.signature ?? signature
      inspectStatus.value = 'success'
    } catch (error) {
      if (
        expectedSeq !== inspectSeq ||
        controller.signal.aborted ||
        isCanceledError(error) ||
        props.record?.deployment_id !== expectedDeploymentId ||
        baseline.value?.version !== expectedVersion
      ) {
        return
      }
      inspectResult.value = null
      inspectedSignature.value = null
      inspectStatus.value = 'error'
      if (isVersionConflictError(error)) {
        versionConflict.value = true
        versionConflictMessage.value = extractEditErrorMessage(
          error,
          '配置版本已更新，请重新加载最新配置',
        )
        message.warning('配置版本已更新，请重新加载最新配置')
      } else if (isNodeUnavailableError(error)) {
        // 硬性限制:保留草稿、禁止提交,简短反馈原节点不可用,不在抽屉底部常驻原文
        message.error('原节点不可用，无法原地编辑')
      } else {
        message.error(extractEditErrorMessage(error, '配置校验未通过，请调整参数后重试'))
      }
    } finally {
      if (inspectAbort === controller) inspectAbort = null
    }
  }

  /** 任意草稿改动入口:立即作废上次预检并取消在途请求,合法且有改动时 350ms 后发起后台校验 */
  function handleDraftChange() {
    if (drawerLocked.value || !baseline.value || !draft.value) return
    cancelPendingInspect()
    clearInspectResultOnly()
    if (versionConflict.value) return

    const current = evaluation.value
    const deploymentId = props.record?.deployment_id
    if (
      !deploymentId ||
      !current ||
      !current.hasChanges ||
      !current.valid ||
      !editableNow.value
    ) {
      inspectStatus.value = 'idle'
      return
    }
    const expectedSeq = inspectSeq
    const expectedVersion = baseline.value.version
    const payload = current.payload
    const signature = current.signature
    inspectStatus.value = 'debouncing'
    inspectTimer = setTimeout(() => {
      inspectTimer = null
      void executeInspect(deploymentId, expectedVersion, expectedSeq, payload, signature)
    }, EDIT_INSPECT_DEBOUNCE_MS)
  }

  // === 参数补全查询 ===
  function getArgNameOptions(row: EditArgRow): SplitArgSuggestionOption[] {
    if (!baseline.value || !draft.value || row.kind !== 'custom') return []
    const excluded = collectExcludedSuggestionFlags(
      baseline.value,
      draft.value,
      row.id,
      displayEngine.value,
    )
    return buildEditArgNameSuggestions(parsedSuggestions.value, row.name, excluded)
  }

  function getArgValueOptions(row: EditArgRow): ArgSuggestionOption[] {
    if (row.kind !== 'inherited' && row.kind !== 'custom') return []
    return buildEditArgValueSuggestions(parsedSuggestions.value, row.name, row.value)
  }

  // === 判断参数行名/值是否可安全同步到完整命令(避免手输重名/受管项覆写原命令) ===
  function isRestrictedForCommandSync(name: string): boolean {
    if (!baseline.value || !draft.value) return true
    const canon = canonicalArgName(name)
    if (!canon) return true
    if (isDedicatedContextArg(canon, displayEngine.value)) return true
    if (DEDICATED_KV_ARGS.has(canon)) return true
    if (isDedicatedGpuUtilArg(canon, draft.value.memory_utilization_flag)) return true
    return collectProtectedArgCanons(baseline.value).has(canon)
  }

  function hasDuplicateCanonInOtherRows(excludeRowId: number, name: string): boolean {
    if (!draft.value) return false
    const canon = canonicalArgName(name)
    if (!canon) return false
    return draft.value.args.some(
      (item) => item.id !== excludeRowId && canonicalArgName(item.name) === canon,
    )
  }

  function isArgValueSafeForCommandSync(value: string): boolean {
    if (value === '') return true
    if (value.startsWith('-') || value.includes('\0')) return false
    return !PLATFORM_PLACEHOLDERS.some((token) => value.includes(token))
  }

  function syncCustomRowToCommand(prevName: string, row: EditArgRow) {
    if (!baseline.value || !draft.value) return
    const trimmedPrev = prevName.trim()
    const trimmedNext = row.name.trim()

    const prevRemovable =
      Boolean(trimmedPrev) &&
      SYNC_ARG_NAME_REGEX.test(trimmedPrev) &&
      !isRestrictedForCommandSync(trimmedPrev) &&
      !hasDuplicateCanonInOtherRows(row.id, trimmedPrev)

    const nextWritable =
      Boolean(trimmedNext) &&
      SYNC_ARG_NAME_REGEX.test(trimmedNext) &&
      !isRestrictedForCommandSync(trimmedNext) &&
      !hasDuplicateCanonInOtherRows(row.id, trimmedNext) &&
      isArgValueSafeForCommandSync(row.value)

    if (nextWritable) {
      const tokens = row.value === '' ? [trimmedNext] : [trimmedNext, row.value]
      const related =
        prevRemovable && canonicalArgName(trimmedPrev) !== canonicalArgName(trimmedNext)
          ? [trimmedPrev, trimmedNext]
          : [trimmedNext]
      syncCommandFromFormPatch(draft.value, baseline.value, displayEngine.value, related, tokens)
    } else if (prevRemovable) {
      syncCommandFromFormPatch(draft.value, baseline.value, displayEngine.value, [trimmedPrev], [])
    }
  }

  // === 草稿修改操作 ===
  function setImage(value: string) {
    if (drawerLocked.value || !baseline.value || !draft.value || !imageEditable.value) return
    draft.value.image = value
    const baseImage = (baseline.value.image ?? '').trim()
    if (value.trim() === baseImage && draft.value.mirrorAutoCommand !== null) {
      restoreOriginalImageDefaults(draft.value, baseline.value, displayEngine.value)
    }
    handleDraftChange()
  }

  function setMaxModelLen(value: number | null) {
    if (drawerLocked.value || formArgsLocked.value || !baseline.value || !draft.value) return
    draft.value.max_model_len = value
    syncContextToCommand(draft.value, baseline.value, displayEngine.value)
    handleDraftChange()
  }

  function setKvCacheDtype(value: string | null) {
    if (drawerLocked.value || formArgsLocked.value || !baseline.value || !draft.value) return
    draft.value.kv_cache_dtype = value
    syncKvToCommand(draft.value, baseline.value, displayEngine.value)
    handleDraftChange()
  }

  function setGpuUtil(value: number | null) {
    if (drawerLocked.value || formArgsLocked.value || !baseline.value || !draft.value) return
    const normalized =
      typeof value === 'number' && Number.isFinite(value) ? Number(value.toPrecision(12)) : value
    draft.value.gpu_memory_utilization = normalized
    const memRow = draft.value.args.find((item) => item.kind === 'memory_utilization')
    if (memRow) {
      memRow.value = normalized === null ? '' : String(normalized)
    }
    syncGpuUtilToCommand(draft.value, baseline.value, displayEngine.value)
    handleDraftChange()
  }

  function addArgRow() {
    if (drawerLocked.value || formArgsLocked.value || !draft.value) return
    draft.value.args.push({
      id: nextEditRowId(),
      kind: 'custom',
      name: '',
      value: '',
    })
    if (!expandedGroups.value.includes('args')) {
      expandedGroups.value = [...expandedGroups.value, 'args']
    }
    handleDraftChange()
  }

  function updateArgName(rowId: number, value: string) {
    if (drawerLocked.value || formArgsLocked.value || !draft.value) return
    if (
      pendingAutoSelect &&
      pendingAutoSelect.rowId === rowId &&
      pendingAutoSelect.rawValue === value
    ) {
      pendingAutoSelect = null
      return
    }
    const row = draft.value.args.find((item) => item.id === rowId)
    if (!row || row.kind !== 'custom') return
    const prevName = row.name
    row.name = value
    syncCustomRowToCommand(prevName, row)
    handleDraftChange()
  }

  /** 参数名补全下拉选中后分栏写入名称与值,并即时更新完整命令 */
  function selectArgNameSuggestion(rowId: number, selectedValue: string | number) {
    if (drawerLocked.value || formArgsLocked.value || !draft.value) return
    const rawStr = String(selectedValue)
    const row = draft.value.args.find((item) => item.id === rowId)
    if (!row || row.kind !== 'custom') return

    const options = getArgNameOptions(row)
    const matched = options.find((opt) => opt.value === rawStr)
    let nextName = rawStr.trim()
    let nextValue = ''
    if (matched) {
      nextName = matched.flagName
      nextValue = matched.argValue
    } else {
      const spaceIdx = rawStr.trim().search(/\s/)
      if (spaceIdx > 0) {
        nextName = rawStr.trim().slice(0, spaceIdx)
        nextValue = rawStr.trim().slice(spaceIdx + 1).trim()
      }
    }

    pendingAutoSelect = { rowId, rawValue: rawStr }
    queueMicrotask(() => {
      if (pendingAutoSelect?.rowId === rowId && pendingAutoSelect?.rawValue === rawStr) {
        pendingAutoSelect = null
      }
    })
    const prevName = row.name
    row.name = nextName
    row.value = nextValue
    syncCustomRowToCommand(prevName, row)
    handleDraftChange()
  }

  function updateArgValue(rowId: number, value: string) {
    if (drawerLocked.value || formArgsLocked.value || !baseline.value || !draft.value) return
    const row = draft.value.args.find((item) => item.id === rowId)
    if (!row || row.kind === 'managed' || row.kind === 'memory_utilization') return

    row.value = value
    if (row.kind === 'inherited') {
      const normalizedVal = value === '' ? null : value
      row.userOverridden = normalizedVal !== (row.defaultValue ?? null)
      if (isArgValueSafeForCommandSync(value)) {
        const tokens = normalizedVal === null ? [row.name] : [row.name, normalizedVal]
        syncCommandFromFormPatch(
          draft.value,
          baseline.value,
          displayEngine.value,
          [row.name],
          tokens,
        )
      }
    } else {
      syncCustomRowToCommand(row.name, row)
    }
    handleDraftChange()
  }

  function removeArgRow(rowId: number) {
    if (drawerLocked.value || formArgsLocked.value || !baseline.value || !draft.value) return
    const target = draft.value.args.find((item) => item.id === rowId)
    if (!target || target.kind !== 'custom') return
    const removedName = target.name.trim()
    draft.value.args = draft.value.args.filter((item) => item.id !== rowId)
    if (
      removedName &&
      SYNC_ARG_NAME_REGEX.test(removedName) &&
      !isRestrictedForCommandSync(removedName) &&
      !hasDuplicateCanonInOtherRows(rowId, removedName)
    ) {
      syncCommandFromFormPatch(draft.value, baseline.value, displayEngine.value, [removedName], [])
    }
    handleDraftChange()
  }

  function addEnvRow() {
    if (drawerLocked.value || !draft.value) return
    draft.value.env.push({ id: nextEditRowId(), name: '', value: '' })
    if (!expandedGroups.value.includes('env')) {
      expandedGroups.value = [...expandedGroups.value, 'env']
    }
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

  function removeEnvRow(rowId: number) {
    if (drawerLocked.value || !draft.value) return
    draft.value.env = draft.value.env.filter((item) => item.id !== rowId)
    handleDraftChange()
  }

  /** 手改完整启动命令:反向解析标准命令回填表单,非标准命令停用逐行映射并保留原文 */
  function setCommand(value: string) {
    if (drawerLocked.value || !baseline.value || !draft.value) return
    applyManualCommandInput(draft.value, baseline.value, displayEngine.value, value)
    handleDraftChange()
  }

  /** 恢复原命令:将命令与命令相关参数恢复到初始基线(区别于 command_override=true 下的清空自定义命令) */
  function handleRestoreOriginalCommand() {
    if (drawerLocked.value || !baseline.value || !draft.value) return
    restoreOriginalCommand(draft.value, baseline.value, displayEngine.value)
    handleDraftChange()
  }

  // === 提交与确认弹窗 ===
  /** 运行中提交报错后核对最新部署状态,同步刷新列表/详情,避免自动重发重启请求 */
  async function reconcileLatestStatusAfterRunningFailure(deploymentId: string) {
    try {
      const detail = await getDeployment(deploymentId)
      const latest = detail.deployment
      if (props.record?.deployment_id !== deploymentId) return
      liveDeploymentState.value = {
        status: latest.status,
        phase: latest.phase,
        stop_pending: latest.stop_pending,
        version: latest.version,
        last_error: latest.last_error,
      }
      if (
        baseline.value &&
        typeof latest.version === 'number' &&
        latest.version !== baseline.value.version
      ) {
        versionConflict.value = true
        versionConflictMessage.value = '部署状态或配置版本已更新，请重新加载最新配置'
      }
      notify()
    } catch {
      // 核对状态失败不覆盖原错误提示,且不自动重发重启请求
    }
  }

  async function executeSubmit(force: boolean, restartRunning: boolean) {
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
        ...(restartRunning ? { restart_running: true } : {}),
      })
      confirmDialogMode.value = 'none'
      submitting.value = false
      cancelPendingInspect()
      message.success(
        restartRunning ? '已提交修改，正在停止并重启部署' : '已提交修改，正在重新部署',
      )
      callbacks.onSubmitted(result)
      notify()
      callbacks.onUpdateShow(false)
    } catch (error) {
      confirmDialogMode.value = 'none'
      submitting.value = false
      // 提交失败:保留草稿,作废上次预检结果,绝不自动重发重启请求
      inspectResult.value = null
      inspectedSignature.value = null
      inspectStatus.value = 'error'
      if (isVersionConflictError(error)) {
        versionConflict.value = true
        versionConflictMessage.value = extractEditErrorMessage(
          error,
          '配置版本已更新，请重新加载最新配置',
        )
        message.warning('配置版本已更新，请重新加载最新配置')
      } else if (isNodeUnavailableError(error)) {
        message.error('原节点不可用，无法原地编辑')
      } else {
        message.error(extractEditErrorMessage(error, '提交失败，请检查原因后重试'))
      }
      if (restartRunning) {
        void reconcileLatestStatusAfterRunningFailure(deploymentId)
      }
    }
  }

  /** 抽屉主按钮点击:运行中需明示中断并确认;有可强制警告需确认后才传 force=true */
  function onPrimarySubmitClick() {
    if (!canSubmit.value || !evaluation.value) return
    const running = isRunningDeployment.value
    if (running && hasWarnings.value) {
      confirmDialogMode.value = 'force_restart'
      return
    }
    if (running) {
      confirmDialogMode.value = 'restart'
      return
    }
    if (hasWarnings.value) {
      confirmDialogMode.value = 'force'
      return
    }
    void executeSubmit(false, false)
  }

  /** 确认弹窗内「返回修改」或关闭:仅关闭弹窗,保留抽屉、草稿与预检结果 */
  function closeConfirmDialog() {
    if (submitting.value) return
    confirmDialogMode.value = 'none'
  }

  /** 确认弹窗内主操作点击:核对改动与最新预检签名一致后提交 */
  function confirmSubmit() {
    if (submitting.value || !confirmDialogOpen.value) return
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
      confirmDialogMode.value = 'none'
      handleDraftChange()
      return
    }
    const mode = confirmDialogMode.value
    const force = mode === 'force' || mode === 'force_restart'
    const restartRunning = mode === 'restart' || mode === 'force_restart'
    void executeSubmit(force, restartRunning)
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
    inspectWarnings,
    versionConflict,
    versionConflictMessage,
    confirmDialogMode,
    confirmDialogOpen,
    submitting,
    drawerLocked,
    displayName,
    displayEngine,
    displayCopies,
    displayStatus,
    displayLastError,
    isRunningDeployment,
    editableNow,
    imageEditable,
    supportsContext,
    kvEditable,
    kvSelectOptions,
    showSpecControls,
    evaluation,
    commandLockReason,
    formArgsLocked,
    canRestoreOriginalCommand,
    hasWarnings,
    hasArgErrors,
    hasEnvErrors,
    submitButtonLabel,
    canSubmit,
    loadConfig,
    getArgNameOptions,
    getArgValueOptions,
    setImage,
    setMaxModelLen,
    setKvCacheDtype,
    setGpuUtil,
    addArgRow,
    updateArgName,
    selectArgNameSuggestion,
    updateArgValue,
    removeArgRow,
    addEnvRow,
    updateEnvName,
    updateEnvValue,
    removeEnvRow,
    setCommand,
    handleRestoreOriginalCommand,
    onPrimarySubmitClick,
    closeConfirmDialog,
    confirmSubmit,
    requestClose,
    handleDrawerUpdateShow,
  }
}
