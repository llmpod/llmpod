<script setup lang="ts">
import { computed } from 'vue'
import {
  formatNumber,
  type BenchmarkDeploymentSnapshot,
  type BoundEndpointGroup,
  type BoundEndpointHealthTone,
  type BoundEndpointProtocolItem,
} from '../useStore'

const props = defineProps<{
  group: BoundEndpointGroup
  deployment?: BenchmarkDeploymentSnapshot | null
  landingMap?: ReadonlyMap<number, number>
}>()

const sourceFullLabel = computed(() => {
  if (props.group.upstreamType === 'local') return '本地部署'
  if (props.group.upstreamType === 'external') return '外部服务'
  return props.group.sourceLabel
})

const totalLandingRequests = computed<number | null>(() => {
  const map = props.landingMap
  if (!map || map.size === 0) return null
  let total = 0
  let matched = false
  for (const proto of props.group.protocols) {
    const count = map.get(proto.endpointId)
    if (count != null) {
      total += count
      matched = true
    }
  }
  return matched ? total : null
})

function dotClass(tone: BoundEndpointHealthTone): string {
  return `bench-ep-detail-dot--${tone}`
}

function healthTextClass(proto: BoundEndpointProtocolItem): string {
  if (proto.pillTone === 'down') return 'font-medium text-error-text'
  if (proto.pillTone === 'warn') return 'font-medium text-warning-text'
  if (proto.pillTone === 'muted' || !proto.enabled) return 'text-secondary'
  return 'text-default'
}

function formatPrimaryStatus(proto: BoundEndpointProtocolItem): string {
  if (!proto.enabled) {
    return proto.healthStatus === 'healthy' ? '已停用' : `${proto.healthLabel} · 已停用`
  }
  return proto.healthLabel
}

function formatEnabledDetail(proto: BoundEndpointProtocolItem): string {
  if (proto.bindingEnabled && proto.endpointEnabled) return '已启用'
  if (!proto.bindingEnabled && !proto.endpointEnabled) return '路由绑定与端点均已停用'
  if (!proto.bindingEnabled) return '路由绑定已停用'
  return '端点已停用'
}

function formatEligibilityDetail(proto: BoundEndpointProtocolItem): string {
  if (!proto.enabled) return '不参与压测（已停用）'
  if (proto.benchmarkable) return '可压测'
  return '不参与压测（非 OpenAI 协议）'
}

function landingCountOf(endpointId: number): number | null {
  return props.landingMap?.get(endpointId) ?? null
}

function formatTokenCount(value: number | null): string {
  return value != null ? `${formatNumber(value)} Token` : '—'
}
</script>

<template>
  <div class="flex flex-col gap-[1.8rem]">
    <!-- 端点基础信息 -->
    <section class="flex flex-col gap-[.8rem]">
      <div class="text-xs font-semibold text-strong">基础信息</div>
      <n-descriptions
        size="small"
        :column="2"
        bordered
        label-placement="left"
      >
        <n-descriptions-item label="端点名称" :span="2">
          <span class="break-all font-medium text-strong">{{ group.name }}</span>
        </n-descriptions-item>
        <n-descriptions-item label="来源类型">
          {{ sourceFullLabel }}
        </n-descriptions-item>
        <n-descriptions-item label="绑定协议">
          <span class="tabular-nums">
            共 {{ formatNumber(group.protocols.length) }} 个 · 可压测 {{ formatNumber(group.benchmarkableCount) }} 个
          </span>
        </n-descriptions-item>
        <n-descriptions-item v-if="group.providerName" label="供应商">
          {{ group.providerName }}
        </n-descriptions-item>
        <n-descriptions-item v-if="totalLandingRequests != null" label="本次命中请求">
          <span class="font-medium text-strong tabular-nums">
            {{ formatNumber(totalLandingRequests) }} 次
          </span>
        </n-descriptions-item>
        <template v-if="deployment">
          <n-descriptions-item label="所属部署">
            {{ deployment.name }}
          </n-descriptions-item>
          <n-descriptions-item v-if="deployment.cluster_name" label="所属集群">
            {{ deployment.cluster_name }}
          </n-descriptions-item>
          <n-descriptions-item v-if="deployment.engine" label="推理引擎">
            {{ deployment.engine }}
          </n-descriptions-item>
          <n-descriptions-item label="就绪副本">
            <span class="tabular-nums">
              {{ deployment.ready_replicas }} / {{ deployment.total_replicas }}
            </span>
          </n-descriptions-item>
        </template>
      </n-descriptions>
    </section>

    <!-- 协议绑定明细 -->
    <section class="flex flex-col gap-[.9rem]">
      <div class="text-xs font-semibold text-strong">
        协议绑定（{{ formatNumber(group.protocols.length) }}）
      </div>

      <div class="flex flex-col gap-[1rem]">
        <div
          v-for="proto in group.protocols"
          :key="proto.endpointId"
          class="rounded-[.8rem] border border-line bg-fill-2 px-[1.4rem] py-[1.2rem]"
        >
          <div class="flex flex-wrap items-center justify-between gap-[.8rem] border-b border-line pb-[.8rem]">
            <div class="flex items-baseline gap-[.6rem]">
              <span class="text-sm font-semibold text-strong">{{ proto.protocolLabel }}</span>
              <span class="text-xs text-secondary tabular-nums">#{{ proto.endpointId }}</span>
            </div>

            <div class="inline-flex items-center gap-[.45rem] text-xs tabular-nums">
              <span
                class="inline-block h-[.55rem] w-[.55rem] shrink-0 rounded-full"
                :class="dotClass(proto.pillTone)"
              />
              <span :class="healthTextClass(proto)">
                {{ formatPrimaryStatus(proto) }}
              </span>
              <template v-if="proto.benchmarkable">
                <span class="text-tertiary">·</span>
                <span class="font-medium text-[var(--c-primary-text)]">可压测</span>
              </template>
            </div>
          </div>

          <dl class="m-0 mt-[1rem] grid grid-cols-2 gap-x-[2rem] gap-y-[.9rem] text-xs">
            <div>
              <dt class="text-secondary">压测资格</dt>
              <dd class="m-0 mt-[.25rem] font-medium text-strong">
                {{ formatEligibilityDetail(proto) }}
              </dd>
            </div>
            <div>
              <dt class="text-secondary">启用状态</dt>
              <dd class="m-0 mt-[.25rem] font-medium text-strong">
                {{ formatEnabledDetail(proto) }}
              </dd>
            </div>
            <div>
              <dt class="text-secondary">权重 / 优先级</dt>
              <dd class="m-0 mt-[.25rem] font-medium text-strong tabular-nums">
                {{ proto.weight }} / {{ proto.priority }}
              </dd>
            </div>
            <div v-if="landingCountOf(proto.endpointId) != null">
              <dt class="text-secondary">本次命中请求</dt>
              <dd class="m-0 mt-[.25rem] font-medium text-strong tabular-nums">
                {{ formatNumber(landingCountOf(proto.endpointId)) }} 次
              </dd>
            </div>
            <div v-if="proto.engineType">
              <dt class="text-secondary">推理引擎</dt>
              <dd class="m-0 mt-[.25rem] font-medium text-strong">
                {{ proto.engineType }}
              </dd>
            </div>
            <div v-if="proto.servedModel">
              <dt class="text-secondary">上游模型</dt>
              <dd class="m-0 mt-[.25rem] break-all font-medium text-strong">
                {{ proto.servedModel }}
              </dd>
            </div>
            <div v-if="proto.runtimeContext != null">
              <dt class="text-secondary">运行时上下文</dt>
              <dd class="m-0 mt-[.25rem] font-medium text-strong tabular-nums">
                {{ formatTokenCount(proto.runtimeContext) }}
              </dd>
            </div>
            <div v-if="proto.contextWindow != null">
              <dt class="text-secondary">登记上下文</dt>
              <dd class="m-0 mt-[.25rem] font-medium text-strong tabular-nums">
                {{ formatTokenCount(proto.contextWindow) }}
              </dd>
            </div>
            <div v-if="proto.capabilities.length" class="col-span-2">
              <dt class="text-secondary">能力标签</dt>
              <dd class="m-0 mt-[.25rem] font-medium text-default">
                {{ proto.capabilities.join(' · ') }}
              </dd>
            </div>
          </dl>
        </div>
      </div>
    </section>
  </div>
</template>

<style scoped lang="scss">
.bench-ep-detail-dot--ok {
  background: rgb(var(--n-success-color));
}

.bench-ep-detail-dot--warn {
  background: rgb(var(--n-warning-color));
}

.bench-ep-detail-dot--down {
  background: rgb(var(--n-error-color));
}

.bench-ep-detail-dot--muted {
  background: var(--c-secondary);
}
</style>
