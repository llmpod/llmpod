<script setup lang="ts">
import { getActivePinia } from 'pinia'
import { message, useConfirm, useDialog } from '@repo/hooks'
import { useAuthStore } from '@/store/auth'
import { PERM_NODE_DELETE, resolveDecommissionPermissions } from '../decommission'
import {
  useStore,
  nodeStatusMap,
  nodeVersionStatusMap,
  networkModeMap,
  controlStateMap,
  tunnelStateMap,
  resolveNetworkMode,
  resolveControlState,
  resolveTunnelState,
  isUdockerNode,
  formatDateTime,
  formatUnixTimestamp,
  formatPercent,
  formatGbPair,
  buildMaintenanceConfirmText,
  buildUpgradeConfirmText,
  type ComputeNode,
  type NodeData,
} from '../useStore'
import NodeDecommissionDialog from './NodeDecommissionDialog.vue'

const props = defineProps<{
  show: boolean
  node: ComputeNode | null
}>()
const emit = defineEmits<{ 'update:show': [value: boolean] }>()

const authStore = getActivePinia() ? useAuthStore() : null
const { getDetail, toggleMaintenance, upgrade } = useStore()

const innerShow = computed({
  get: () => props.show,
  set: (value) => emit('update:show', value),
})

const detail = ref<NodeData>()
const loading = ref(false)
/** 操作进行中(升级/维护模式切换),防止重复点击 */
const operating = ref(false)

watch(
  () => props.show,
  async (visible) => {
    if (!visible || !props.node) return
    loading.value = true
    try {
      detail.value = await getDetail(props.node.id)
    }
    finally {
      loading.value = false
    }
  },
)

const networkMode = computed(() => (detail.value ? resolveNetworkMode(detail.value) : 'direct'))
const controlState = computed(() => resolveControlState(detail.value?.control_online))
const tunnelState = computed(() => (detail.value ? resolveTunnelState(detail.value) : null))
const installerLabel = computed(() => (detail.value && isUdockerNode(detail.value) ? 'udocker' : 'Docker'))
const canDeleteNode = computed(() => resolveDecommissionPermissions(authStore?.userInfo).canDeleteNode)

/** CPU 文案:核数 + 架构;空值显示 — */
const cpuText = computed(() => {
  if (!detail.value) return '—'
  const { cpu_cores, cpu_arch } = detail.value
  if (cpu_cores == null && !cpu_arch) return '—'
  return [cpu_cores != null ? `${cpu_cores} 核` : '', cpu_arch ?? '']
    .filter(Boolean)
    .join(' · ')
})

/** 实时资源使用(runtime 来自心跳缓冲;离线节点为 null,各字段渲染 —,不当 0 用) */
const runtime = computed(() => detail.value?.runtime ?? null)

/** 内存用量文案:已用/总量(使用率);总量取节点静态字段 memory_gb */
const memoryUsageText = computed(() => {
  const rt = runtime.value
  if (!rt || !detail.value) return '—'
  return `${formatGbPair(rt.memory_used_gb, detail.value.memory_gb)}（${formatPercent(rt.memory_percent)}）`
})

/** 磁盘用量文案:已用/总量(使用率) */
const diskUsageText = computed(() => {
  const rt = runtime.value
  if (!rt) return '—'
  return `${formatGbPair(rt.disk_used_gb, rt.disk_total_gb)}（${formatPercent(rt.disk_percent)}）`
})

/** 显存用量文案:已用/总量(逐卡求和);无 GPU 显示 — */
const vramUsageText = computed(() => {
  const rt = runtime.value
  if (!rt || !rt.gpu_count) return '—'
  return formatGbPair(rt.used_vram_gb, rt.total_vram_gb)
})

/** 维护模式切换:online ↔ maintenance,二次确认后执行,完成后刷新详情与列表 */
async function onToggleMaintenance() {
  if (!detail.value) return
  const entering = detail.value.status !== 'maintenance'
  try {
    await useConfirm({
      title: entering ? '进入维护模式' : '退出维护模式',
      content: buildMaintenanceConfirmText(detail.value, entering),
      confirmText: entering ? '进入维护' : '退出维护',
      cancelText: '取消',
    })
  }
  catch {
    return
  }
  operating.value = true
  try {
    const next = await toggleMaintenance(detail.value)
    detail.value = await getDetail(detail.value.id)
    message.success(next === 'maintenance' ? '已进入维护模式' : '已退出维护模式')
  }
  finally {
    operating.value = false
  }
}

/**
 * 升级节点:二次确认后下发升级指令,完成后刷新详情。
 * dispatched 仅表示指令是否下发；结果以 version_status、upgrade_message 和系统审计为准；
 * 回滚后同一版本需手动重试。
 */
async function onUpgrade() {
  if (!detail.value) return
  const { id } = detail.value
  try {
    await useConfirm({
      title: '升级节点',
      content: buildUpgradeConfirmText(detail.value),
      confirmText: '升级',
      cancelText: '取消',
    })
  }
  catch {
    return
  }
  operating.value = true
  try {
    const result = await upgrade(id)
    // reason 由后端给出中文原因,直接透出不改写
    if (result.dispatched) {
      message.success('升级指令已下发，请以版本状态、升级说明和系统审计为准')
    }
    else {
      message.warning(result.reason ?? '升级下发失败')
    }
    detail.value = await getDetail(id)
  }
  finally {
    operating.value = false
  }
}

/**
 * 注销节点:打开自治注销弹窗（内部重新获取最新详情，按 control_online 与 capabilities
 * 区分普通注销、清理模型/镜像、清理全部节点数据与离线强制移除）。
 */
function onRemove() {
  if (!detail.value || !canDeleteNode.value) return
  useDialog({
    title: '注销节点',
    component: NodeDecommissionDialog,
    area: 58,
    btn: false,
    dialogProps: { maskClosable: false },
    props: {
      nodeId: detail.value.id,
      initialNode: detail.value,
      onDeleted: () => {
        innerShow.value = false
      },
    },
  })
}
</script>

<template>
  <n-drawer
    v-model:show="innerShow"
    :width="680"
  >
    <n-drawer-content
      :title="`${node?.hostname ?? ''} · 节点详情`"
      closable
    >
      <n-spin :show="loading">
        <div
          v-if="detail"
          class="flex flex-col gap-[1rem]"
        >
          <!-- 基本信息 -->
          <section>
            <div class="drawer-subtitle">
              基本信息
            </div>
            <n-descriptions
              size="small"
              :column="1"
              bordered
              label-placement="left"
              label-class="w-[16rem]"
            >
              <n-descriptions-item label="主机名">
                {{ detail.hostname }}
              </n-descriptions-item>
              <n-descriptions-item label="IP">
                {{ detail.ip }}
              </n-descriptions-item>
              <n-descriptions-item label="所属集群">
                {{ detail.cluster_name ?? detail.cluster_id }}
              </n-descriptions-item>
              <n-descriptions-item label="节点状态">
                <n-tag
                  size="small"
                  :type="(nodeStatusMap[detail.status] ?? { label: detail.status, type: 'default' }).type"
                  :bordered="false"
                >
                  {{ (nodeStatusMap[detail.status] ?? { label: detail.status, type: 'default' }).label }}
                </n-tag>
              </n-descriptions-item>
              <n-descriptions-item label="安装方式">
                <n-tag size="small" :type="installerLabel === 'udocker' ? 'info' : 'default'" :bordered="false">
                  {{ installerLabel }}
                </n-tag>
              </n-descriptions-item>
              <n-descriptions-item label="接入模式">
                <n-tag
                  size="small"
                  :type="networkModeMap[networkMode].type"
                  :bordered="false"
                >
                  {{ networkModeMap[networkMode].label }}
                </n-tag>
              </n-descriptions-item>
              <n-descriptions-item label="控制连接">
                <n-tag
                  size="small"
                  :type="controlStateMap[controlState].type"
                  :bordered="false"
                >
                  {{ controlStateMap[controlState].label }}
                </n-tag>
              </n-descriptions-item>
              <n-descriptions-item v-if="tunnelState !== null" label="数据隧道">
                <div class="flex flex-col gap-[.4rem]">
                  <div class="flex items-center gap-[.8rem]">
                    <n-tag
                      size="small"
                      :type="tunnelStateMap[tunnelState].type"
                      :bordered="false"
                    >
                      {{ tunnelStateMap[tunnelState].label }}
                    </n-tag>
                    <span
                      v-if="detail.tunnel_observed_at != null"
                      class="text-small text-secondary"
                    >
                      最近观测：{{ formatUnixTimestamp(detail.tunnel_observed_at) }}
                    </span>
                  </div>
                  <n-alert
                    v-if="detail.tunnel_error"
                    type="error"
                    :bordered="false"
                    class="mt-[.2rem]"
                  >
                    {{ detail.tunnel_error }}
                  </n-alert>
                </div>
              </n-descriptions-item>
              <n-descriptions-item label="版本">
                <div class="flex flex-col gap-[.4rem]">
                  <span v-if="detail.version">
                    <span class="tabular-nums">{{ detail.version }}</span>
                    <n-tag
                      v-if="detail.version_status !== 'ok'"
                      size="small"
                      :bordered="false"
                      :type="nodeVersionStatusMap[detail.version_status]?.type ?? 'default'"
                      class="ml-[.4rem]"
                    >
                      {{ nodeVersionStatusMap[detail.version_status]?.label ?? detail.version_status }}
                    </n-tag>
                  </span>
                  <span
                    v-else
                    class="text-secondary"
                  >—</span>
                  <div
                    v-if="detail.upgrade_message"
                    class="text-small text-secondary break-all"
                  >
                    最近升级说明：{{ detail.upgrade_message }}
                  </div>
                </div>
              </n-descriptions-item>
              <!-- 备注:暂无此功能,先隐藏
              <n-descriptions-item label="备注">
                {{ detail.remark ?? '—' }}
              </n-descriptions-item>
              -->
              <n-descriptions-item label="CPU">
                {{ cpuText }}
              </n-descriptions-item>
              <n-descriptions-item label="内存">
                {{ detail.memory_gb != null ? `${detail.memory_gb} GB` : '—' }}
              </n-descriptions-item>
              <n-descriptions-item label="最近心跳">
                {{ formatDateTime(detail.last_heartbeat_at) }}
              </n-descriptions-item>
              <n-descriptions-item label="创建时间">
                {{ formatDateTime(detail.created_at) }}
              </n-descriptions-item>
            </n-descriptions>
          </section>

          <!-- 资源使用(实时,离线节点 runtime 为 null) -->
          <section>
            <div class="drawer-subtitle">
              资源使用
            </div>
            <n-descriptions
              size="small"
              :column="1"
              bordered
              label-placement="left"
              label-class="w-[16rem]"
            >
              <n-descriptions-item label="CPU 使用率">
                {{ runtime ? formatPercent(runtime.cpu_percent) : '—' }}
              </n-descriptions-item>
              <n-descriptions-item label="内存">
                {{ memoryUsageText }}
              </n-descriptions-item>
              <n-descriptions-item label="磁盘(根分区)">
                {{ diskUsageText }}
              </n-descriptions-item>
              <n-descriptions-item label="GPU 数量">
                {{ runtime ? runtime.gpu_count : '—' }}
              </n-descriptions-item>
              <n-descriptions-item label="GPU 利用率">
                {{ runtime && runtime.gpu_count ? formatPercent(runtime.gpu_utilization) : '—' }}
              </n-descriptions-item>
              <n-descriptions-item label="显存">
                {{ vramUsageText }}
              </n-descriptions-item>
            </n-descriptions>
          </section>

          <!-- 节点操作 -->
          <section>
            <div class="drawer-subtitle">
              节点操作
            </div>
            <div class="flex gap-[.5rem] border p-[1.6rem] rounded">
              <n-button
                v-if="detail.version_status === 'outdated'"
                tertiary
                type="primary"
                :loading="operating"
                @click="onUpgrade"
              >
                升级
              </n-button>
              <n-button
                tertiary
                :loading="operating"
                @click="onToggleMaintenance"
              >
                {{ detail.status === 'maintenance' ? '退出维护' : '维护模式' }}
              </n-button>
              <!-- 注销节点：打开自治注销弹窗（内部重拉详情，区分普通注销/清理/离线强制移除） -->
              <n-button
                tertiary
                type="error"
                :loading="operating"
                :disabled="!canDeleteNode"
                :title="canDeleteNode ? undefined : `缺少权限 ${PERM_NODE_DELETE}`"
                @click="onRemove"
              >
                注销节点
              </n-button>
            </div>
          </section>
        </div>
        <div
          v-else
          class="min-h-[320px]"
        />
      </n-spin>
    </n-drawer-content>
  </n-drawer>
</template>

<style scoped>
.drawer-subtitle {
  font-weight: 600;
  margin-bottom: 8px;
}
</style>
