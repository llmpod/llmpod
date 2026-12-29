<script setup lang="ts">
import { getActivePinia } from 'pinia'
import { isHttpError } from '@repo/http-client'
import { useDialogClose } from '@repo/hooks'
import { RefreshOutline } from '@vicons/ionicons5'
import { useAuthStore } from '@/store/auth'
import {
  PERM_MODEL_DELETE,
  PERM_NODE_DELETE,
  analyzeDecommissionState,
  buildDeleteNodeOptions,
  describeIrreversibleScope,
  resolveDecommissionPermissions,
  summarizeDecommissionResult,
  validateDecommissionSelection,
  type DecommissionMode,
  type DecommissionResultSummary,
  type DecommissionSelection,
} from '../decommission'
import {
  controlStateMap,
  networkModeMap,
  notify,
  resolveControlState,
  resolveNetworkMode,
  resolveTunnelState,
  tunnelStateMap,
  nodeStatusMap,
  useStore,
  type DeleteNodeOptions,
  type NodeData,
} from '../useStore'

const props = defineProps<{
  nodeId: string
  initialNode?: NodeData | null
  onDeleted?: () => void
}>()

const close = useDialogClose()
const authStore = getActivePinia() ? useAuthStore() : null
const { getDetail, remove, forceRemove } = useStore()

/** 最新节点详情（打开弹窗即重新拉取，不依赖抽屉旧快照） */
const detail = ref<NodeData | null>(props.initialNode ?? null)
const fetching = ref(true)
const fetchError = ref<string | null>(null)
const nodeAlreadyGone = ref(false)

/** 当前用户注销/删除模型权限 */
const permissions = computed(() => resolveDecommissionPermissions(authStore?.userInfo))

/** 基于最新详情 + 权限的能力与前置条件分析 */
const state = computed(() =>
  detail.value ? analyzeDecommissionState(detail.value, permissions.value) : null,
)

/** 用户选择的操作与清理项（每次打开或刷新默认回到最安全的普通注销） */
const mode = ref<DecommissionMode>('normal')
const deleteModels = ref(false)
const deleteImages = ref(false)
/** 不可恢复范围二次确认（每次打开与切换清理范围都会重置为 false） */
const confirmed = ref(false)

/** 提交态与错误保留（409 原样保留后端原因，绝不报告注销成功） */
const submitting = ref(false)
const submitError = ref<{ title: string; detail: string } | null>(null)
/** 超时后的核实结果说明 */
const timeoutVerifyNote = ref<string | null>(null)
/** 成功回执摘要（存在时切换为回执结果视图） */
const resultSummary = ref<DecommissionResultSummary | null>(null)

const selection = computed<DecommissionSelection>(() => ({
  mode: mode.value,
  deleteModels: deleteModels.value,
  deleteImages: deleteImages.value,
}))

const selectionError = computed(() =>
  state.value ? validateDecommissionSelection(selection.value, state.value) : '正在获取节点最新状态',
)

const confirmLabel = computed(() => {
  if (!state.value || !detail.value) return ''
  return describeIrreversibleScope(selection.value, state.value, detail.value.hostname)
})

const canSubmit = computed(
  () =>
    !fetching.value &&
    !submitting.value &&
    !nodeAlreadyGone.value &&
    Boolean(detail.value && state.value) &&
    !selectionError.value &&
    confirmed.value,
)

/** 等待时间提示（udocker 普通卸载最长 45s，含数据清理最长 150s） */
const waitHint = computed(() => {
  if (!state.value) return ''
  if (mode.value === 'cleanup_partial' || mode.value === 'cleanup_all') {
    return '含数据清理时后端最长等待 150 秒，请勿关闭页面；如遇超时或刷新，请重新核实节点状态。'
  }
  if (mode.value === 'normal' && state.value.installer === 'udocker' && state.value.controlState === 'online') {
    return '后端等待 udocker 卸载回执最长 45 秒，请耐心等待；如遇超时或刷新，请重新核实节点状态。'
  }
  return ''
})

/** 每次切换清理范围强制重置不可恢复确认复选框 */
watch([mode, deleteModels, deleteImages], () => {
  confirmed.value = false
  submitError.value = null
})

/** 节点最新能力刷新后，自动清理已不再允许的勾选项并回退合法模式 */
watch(state, (next) => {
  if (!next) return
  if (mode.value === 'force' && !next.force.allowed) mode.value = 'normal'
  if (mode.value === 'cleanup_all' && !next.deleteAll.allowed) mode.value = 'normal'
  if (mode.value === 'cleanup_partial') {
    if (!next.deleteModels.allowed) deleteModels.value = false
    if (!next.deleteImages.allowed) deleteImages.value = false
    if (!next.deleteModels.allowed && !next.deleteImages.allowed) mode.value = 'normal'
  }
})

/** 重新获取节点详情（注销前核实 & 刷新/超时后复核共用） */
async function refreshDetail(forTimeoutVerify = false): Promise<void> {
  fetching.value = true
  fetchError.value = null
  try {
    const latest = await getDetail(props.nodeId)
    detail.value = latest
    nodeAlreadyGone.value = false
    if (forTimeoutVerify) {
      const statusLabel = nodeStatusMap[latest.status]?.label ?? latest.status
      const ctrlLabel = controlStateMap[resolveControlState(latest.control_online)].label
      timeoutVerifyNote.value = `核实结果：节点仍在管理端存在（节点状态：${statusLabel}，控制连接：${ctrlLabel}）。请登录目标机器核实清理进度后再决定是否重试。`
    }
  } catch (err) {
    if (isHttpError(err) && err.status === 404) {
      nodeAlreadyGone.value = true
      notify()
      props.onDeleted?.()
      if (forTimeoutVerify) {
        timeoutVerifyNote.value =
          '核实结果：管理端节点记录已删除，但未收到完整清理回执，请登录目标机器核实卸载与清理情况。'
      } else {
        fetchError.value = '该节点在管理端已不存在，节点列表已刷新。'
      }
    } else {
      const msg = isHttpError(err) ? err.message : '获取节点最新详情失败，请重试'
      if (forTimeoutVerify) {
        timeoutVerifyNote.value = `超时后自动核实失败（${msg}），请手动刷新页面核实节点状态。`
      } else {
        fetchError.value = msg
      }
    }
  } finally {
    fetching.value = false
  }
}

onMounted(() => {
  void refreshDetail()
})

/** 执行注销提交 */
async function onSubmit(): Promise<void> {
  if (!detail.value || !state.value || !canSubmit.value) return
  const options: DeleteNodeOptions | undefined = buildDeleteNodeOptions(selection.value, state.value)
  submitting.value = true
  submitError.value = null
  timeoutVerifyNote.value = null
  try {
    const receipt = options?.force
      ? await forceRemove(detail.value.id, { silentError: true })
      : await remove(detail.value.id, options, { silentError: true })
    const summary = summarizeDecommissionResult(receipt, options)
    resultSummary.value = summary
    if (summary.deleted) {
      props.onDeleted?.()
    }
  } catch (err) {
    if (isHttpError(err)) {
      if (err.type === 'timeout') {
        submitError.value = {
          title: '注销请求超时，正在重新核实节点状态',
          detail: `${err.message}。后端可能仍在等待机器回执或已完成删除，请以核实结果与机器侧状态为准。`,
        }
        await refreshDetail(true)
        return
      }
      if (err.status === 409) {
        // 409 冲突：原样保留后端原因，绝不报告注销成功
        submitError.value = {
          title: '无法注销节点（409 冲突）',
          detail: err.message || '节点存在冲突条件，请处理后刷新状态重试。',
        }
        return
      }
      if (err.status === 403) {
        submitError.value = {
          title: '权限不足',
          detail:
            err.message ||
            `注销节点需要 ${PERM_NODE_DELETE} 权限，删除模型或清理全部节点数据另需 ${PERM_MODEL_DELETE} 权限。`,
        }
        return
      }
      submitError.value = {
        title: '注销请求失败',
        detail: err.message || '请稍后刷新节点状态重试。',
      }
      return
    }
    submitError.value = {
      title: '注销请求失败',
      detail: err instanceof Error ? err.message : '未知错误，请刷新节点状态后核实。',
    }
  } finally {
    submitting.value = false
  }
}

/** 当前模式是否为数据清理模式（用于控制部分清理复选框区） */
const isPartialCleanup = computed(() => mode.value === 'cleanup_partial')

/** 隧道状态展示（仅隧道模式） */
const tunnelState = computed(() => (detail.value ? resolveTunnelState(detail.value) : null))
</script>

<template>
  <!-- 回执结果态：展示管理端删除结果、机器卸载确认、cleanup 明细与需核实项 -->
  <div v-if="resultSummary" class="flex flex-col gap-[1.4rem]">
    <n-alert
      :type="resultSummary.severity"
      :title="resultSummary.headline"
      :bordered="false"
    >
      <div class="flex flex-col gap-[.4rem]">
        <div>
          管理端记录：{{ resultSummary.deleted ? '已删除' : '未删除' }}
          · 机器侧卸载回执：{{ resultSummary.cleaned ? '已确认' : '未确认' }}
        </div>
        <div v-for="notice in resultSummary.notices" :key="notice">
          {{ notice }}
        </div>
      </div>
    </n-alert>

    <!-- 数据清理回执统计（请求了清理且后端返回 cleanup 时展示） -->
    <div
      v-if="resultSummary.cleanup"
      class="rounded-md border border-line bg-fill-2 p-[1.2rem] flex flex-col gap-[.8rem]"
    >
      <div class="text-strong font-medium">数据清理结果</div>
      <div class="grid grid-cols-2 gap-[.8rem] text-small">
        <div>已删除模型：{{ resultSummary.cleanup.models_removed }}</div>
        <div>保留模型：{{ resultSummary.cleanup.models_retained }}</div>
        <div>已删除推理镜像：{{ resultSummary.cleanup.images_removed }}</div>
        <div>保留推理镜像：{{ resultSummary.cleanup.images_retained }}</div>
      </div>
      <div v-if="resultSummary.cleanup.warnings.length" class="flex flex-col gap-[.4rem]">
        <div class="text-small font-medium text-warning">清理警告</div>
        <ul class="m-0 pl-[1.6rem] text-small text-secondary flex flex-col gap-[.2rem]">
          <li v-for="warning in resultSummary.cleanup.warnings" :key="warning">
            {{ warning }}
          </li>
        </ul>
      </div>
    </div>

    <!-- 强制移除级联删除的部署 ID 列表 -->
    <div
      v-if="resultSummary.deletedDeployments.length"
      class="rounded-md border border-line bg-fill-2 p-[1.2rem] flex flex-col gap-[.6rem]"
    >
      <div class="text-strong font-medium">
        受影响的级联删除部署（{{ resultSummary.deletedDeployments.length }}）
      </div>
      <div class="flex flex-wrap gap-[.6rem]">
        <n-tag
          v-for="depId in resultSummary.deletedDeployments"
          :key="depId"
          size="small"
          type="warning"
          :bordered="false"
        >
          <span class="font-mono">{{ depId }}</span>
        </n-tag>
      </div>
    </div>

    <div class="flex justify-end pt-[.4rem]">
      <n-button type="primary" @click="close?.()"> 完成 </n-button>
    </div>
  </div>

  <!-- 配置与确认态 -->
  <n-spin v-else :show="fetching">
    <div class="flex flex-col gap-[1.4rem]">
      <!-- 顶部节点最新状态栏 + 手动刷新入口 -->
      <div
        v-if="detail"
        class="rounded-md border border-line bg-fill-2 px-[1.2rem] py-[1rem] flex flex-col gap-[.6rem]"
      >
        <div class="flex items-center justify-between gap-[.8rem]">
          <div class="flex items-center gap-[.8rem] min-w-0">
            <span class="text-strong font-semibold truncate">{{ detail.hostname }}</span>
            <span class="font-mono text-small text-secondary">{{ detail.ip }}</span>
          </div>
          <n-button
            size="tiny"
            quaternary
            :disabled="fetching || submitting"
            @click="refreshDetail()"
          >
            <template #icon>
              <n-icon :component="RefreshOutline" />
            </template>
            刷新状态
          </n-button>
        </div>
        <div v-if="state" class="flex flex-wrap items-center gap-[.8rem] text-small">
          <span class="inline-flex items-center gap-[.4rem]">
            <span class="text-secondary">安装方式</span>
            <n-tag size="small" :bordered="false" :type="state.installer === 'udocker' ? 'info' : 'default'">
              {{ state.installer === 'udocker' ? 'udocker' : 'Docker' }}
            </n-tag>
          </span>
          <span class="inline-flex items-center gap-[.4rem]">
            <span class="text-secondary">接入模式</span>
            <n-tag size="small" :bordered="false" :type="networkModeMap[resolveNetworkMode(detail)].type">
              {{ networkModeMap[resolveNetworkMode(detail)].label }}
            </n-tag>
          </span>
          <span class="inline-flex items-center gap-[.4rem]">
            <span class="text-secondary">节点状态</span>
            <n-tag
              size="small"
              :bordered="false"
              :type="(nodeStatusMap[detail.status] ?? { label: detail.status, type: 'default' }).type"
            >
              {{ (nodeStatusMap[detail.status] ?? { label: detail.status, type: 'default' }).label }}
            </n-tag>
          </span>
          <span class="inline-flex items-center gap-[.4rem]">
            <span class="text-secondary">控制连接</span>
            <n-tag size="small" :bordered="false" :type="controlStateMap[state.controlState].type">
              {{ controlStateMap[state.controlState].label }}
            </n-tag>
          </span>
          <span v-if="tunnelState" class="inline-flex items-center gap-[.4rem]">
            <span class="text-secondary">数据隧道</span>
            <n-tag size="small" :bordered="false" :type="tunnelStateMap[tunnelState].type">
              {{ tunnelStateMap[tunnelState].label }}
            </n-tag>
          </span>
        </div>
      </div>

      <!-- 获取最新详情失败提示 -->
      <n-alert v-if="fetchError" type="warning" :bordered="false">
        {{ fetchError }}
      </n-alert>

      <!-- 提交错误（409 冲突原因 / 403 / 超时等，绝不报告成功） -->
      <n-alert
        v-if="submitError"
        type="error"
        :title="submitError.title"
        :bordered="false"
      >
        {{ submitError.detail }}
      </n-alert>

      <!-- 超时后的自动核实结果 -->
      <n-alert v-if="timeoutVerifyNote" type="warning" :bordered="false">
        {{ timeoutVerifyNote }}
      </n-alert>

      <template v-if="detail && state && !nodeAlreadyGone">
        <!-- udocker 在线关联部署阻断提示（含已停止部署） -->
        <n-alert
          v-if="state.installer === 'udocker' && state.controlState === 'online' && state.udockerDeployments.length"
          type="warning"
          title="存在关联部署，需先解除后才可注销 udocker 节点"
          :bordered="false"
        >
          <div class="flex flex-col gap-[.6rem]">
            <div>以下关联部署（含已停止的部署）必须全部解除后，才可在线卸载该 udocker 节点：</div>
            <div class="flex flex-wrap gap-[.6rem]">
              <n-tag
                v-for="depId in state.udockerDeployments"
                :key="depId"
                size="small"
                type="warning"
                :bordered="false"
              >
                <span class="font-mono">{{ depId }}</span>
              </n-tag>
            </div>
          </div>
        </n-alert>

        <!-- 控制离线说明（维护或已排空节点也可能断开控制连接） -->
        <n-alert
          v-if="state.controlState === 'offline'"
          type="info"
          :bordered="false"
        >
          当前节点控制连接已断开（维护或已排空的节点也可能断开控制连接），无法远程清理模型或推理镜像；若机器报废/失联且仍有未停止实例，可选择强制移除。
        </n-alert>

        <!-- 控制未知说明 -->
        <n-alert
          v-else-if="state.controlState === 'unknown'"
          type="warning"
          :bordered="false"
        >
          当前节点控制连接状态未知，无法下发数据清理或强制移除，请点击上方「刷新状态」核实后再操作。
        </n-alert>

        <!-- 操作选项区 -->
        <n-radio-group v-model:value="mode" class="flex flex-col gap-[1rem]">
          <!-- 1. 普通注销 -->
          <div class="rounded-md border border-line p-[1.2rem] flex flex-col gap-[.4rem]">
            <n-radio value="normal" :disabled="!state.normal.allowed">
              <span class="font-medium text-strong">普通注销（默认，保留模型和推理镜像）</span>
            </n-radio>
            <div class="pl-[2.2rem] text-small text-secondary leading-[1.6]">
              <template v-if="state.installer === 'udocker'">
                在线卸载将移除节点程序、运行环境和身份，保留模型和推理镜像；需先解除所有关联部署（含已停止部署）。
              </template>
              <template v-else>
                在线注销将移除节点容器、托管推理容器和空闲专用具名数据卷，保留模型和推理镜像；请先停止或迁移未停止的实例。
              </template>
            </div>
            <div v-if="!state.normal.allowed && state.normal.reason" class="pl-[2.2rem] text-small text-error">
              不可用：{{ state.normal.reason }}
            </div>
          </div>

          <!-- 2. 在线清理选项：删除模型或推理镜像 -->
          <div
            v-if="state.controlState === 'online'"
            class="rounded-md border border-line p-[1.2rem] flex flex-col gap-[.6rem]"
          >
            <n-radio
              value="cleanup_partial"
              :disabled="!state.deleteModels.allowed && !state.deleteImages.allowed"
            >
              <span class="font-medium text-strong">注销并删除模型或推理镜像</span>
            </n-radio>
            <div class="pl-[2.2rem] flex flex-col gap-[.6rem]">
              <div class="flex flex-col gap-[.4rem]">
                <n-checkbox
                  v-model:checked="deleteModels"
                  :disabled="!isPartialCleanup || !state.deleteModels.allowed"
                >
                  删除本节点独占下载的模型副本（需 {{ PERM_MODEL_DELETE }} 权限）
                </n-checkbox>
                <div
                  v-if="!state.deleteModels.allowed && state.deleteModels.reason"
                  class="pl-[2.2rem] text-small text-warning"
                >
                  {{ state.deleteModels.reason }}
                </div>
                <n-checkbox
                  v-model:checked="deleteImages"
                  :disabled="!isPartialCleanup || !state.deleteImages.allowed"
                >
                  删除本节点拉取且未使用的推理镜像
                </n-checkbox>
                <div
                  v-if="!state.deleteImages.allowed && state.deleteImages.reason"
                  class="pl-[2.2rem] text-small text-warning"
                >
                  {{ state.deleteImages.reason }}
                </div>
              </div>
              <div class="text-small text-secondary leading-[1.6]">
                仅清理可核实为本节点独占的下载副本；保留从节点导入的原有模型、用户挂载目录、共享及归属不明的数据。
              </div>
            </div>
          </div>

          <!-- 3. 在线清理选项：清理全部节点数据 -->
          <div
            v-if="state.controlState === 'online'"
            class="rounded-md border border-line p-[1.2rem] flex flex-col gap-[.4rem]"
          >
            <n-radio value="cleanup_all" :disabled="!state.deleteAll.allowed">
              <span class="font-medium text-strong">
                注销并清理全部节点数据（已包含模型和推理镜像，需 {{ PERM_MODEL_DELETE }} 权限）
              </span>
            </n-radio>
            <div class="pl-[2.2rem] text-small text-secondary leading-[1.6]">
              <template v-if="state.installer === 'udocker'">
                除卸载节点程序、运行环境和身份外，还会移除本次安装的配置、日志、状态、工具及空目录，并清理本节点独占下载的模型副本和未使用推理镜像；保留手动实例、专用账号、导入模型、用户挂载目录、共享及归属不明的数据。
              </template>
              <template v-else>
                移除节点容器、托管推理容器和空闲专用具名数据卷，并清理本节点独占下载的模型副本和未使用推理镜像；保留从节点导入的原有模型、用户挂载目录、共享及归属不明的数据。
              </template>
            </div>
            <div
              v-if="!state.deleteAll.allowed && state.deleteAll.reason"
              class="pl-[2.2rem] text-small text-warning"
            >
              不可用：{{ state.deleteAll.reason }}
            </div>
          </div>

          <!-- 4. 控制离线选项：强制移除 -->
          <div
            v-if="state.controlState === 'offline'"
            class="rounded-md border border-line p-[1.2rem] flex flex-col gap-[.4rem]"
          >
            <n-radio value="force" :disabled="!state.force.allowed">
              <span class="font-medium text-error">强制移除（跳过未停止实例守卫）</span>
            </n-radio>
            <div class="pl-[2.2rem] text-small text-secondary leading-[1.6]">
              仅控制离线时可用。会级联删除在该节点有实例的所有部署（含其他节点上的多机分片），原节点身份 7 天内无法重新接入，原机器需人工清理，节点导入的模型记录保留。
            </div>
          </div>
        </n-radio-group>

        <!-- 耗时提示 -->
        <div v-if="waitHint" class="text-small text-secondary">
          {{ waitHint }}
        </div>

        <!-- 不可恢复范围二次确认（每次打开和切换清理范围均重置） -->
        <div class="rounded-md border border-line bg-fill-2 p-[1.2rem]">
          <n-checkbox v-model:checked="confirmed" :disabled="Boolean(selectionError) || submitting">
            <span class="text-small text-default leading-[1.5]">{{ confirmLabel }}</span>
          </n-checkbox>
          <div v-if="selectionError" class="mt-[.4rem] text-small text-error">
            {{ selectionError }}
          </div>
        </div>
      </template>

      <!-- 底部操作栏 -->
      <div class="flex justify-end gap-[.8rem] pt-[.4rem]">
        <n-button :disabled="submitting" @click="close?.()">
          {{ nodeAlreadyGone ? '关闭' : '取消' }}
        </n-button>
        <n-button
          v-if="!nodeAlreadyGone"
          type="error"
          :loading="submitting"
          :disabled="!canSubmit"
          @click="onSubmit"
        >
          {{ mode === 'force' ? '确认强制移除' : '确认注销' }}
        </n-button>
      </div>
    </div>
  </n-spin>
</template>
