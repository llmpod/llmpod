<script setup lang="ts">
import {
  AddOutline,
  EyeOffOutline,
  EyeOutline,
  RefreshOutline,
  TrashOutline,
  WarningOutline,
} from '@vicons/ionicons5'
import type { DeploymentEditSubmitOut } from '@/api/deployment'
import type { DeployRecord } from '../useStore'
import { useEditController } from './useController'

const props = defineProps<{
  show: boolean
  record: DeployRecord | null
}>()

const emit = defineEmits<{
  'update:show': [value: boolean]
  submitted: [result: DeploymentEditSubmitOut]
}>()

const {
  MAX_MODEL_LEN_PRESETS,
  GPU_UTIL_STEP,
  baseline,
  loadingConfig,
  loadError,
  draft,
  expandedGroups,
  inspectStatus,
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
} = useEditController(props, {
  onUpdateShow: (value) => emit('update:show', value),
  onSubmitted: (result) => emit('submitted', result),
})
</script>

<template>
  <n-drawer
    :show="show"
    :width="680"
    :mask-closable="!drawerLocked"
    :close-on-esc="!drawerLocked"
    @update:show="handleDrawerUpdateShow"
  >
    <n-drawer-content :closable="!drawerLocked">
      <template #header>
        <div class="flex items-center gap-[.8rem]">
          <span class="text-lg font-semibold text-strong">编辑部署</span>
          <span class="text-small text-secondary truncate">{{ displayName }}</span>
        </div>
      </template>

      <div class="flex flex-col gap-[1.6rem]">
        <!-- 部署摘要与不可变范围说明 -->
        <div class="rounded-[.8rem] border border-line bg-fill-2 px-[1.2rem] py-[1rem] flex flex-col gap-[.6rem]">
          <div class="flex items-center flex-wrap gap-x-[1.6rem] gap-y-[.4rem] text-small">
            <span>
              <span class="text-secondary">部署名称：</span>
              <span class="text-strong font-medium">{{ displayName }}</span>
            </span>
            <span>
              <span class="text-secondary">引擎：</span>
              <n-tag size="small" :bordered="false">{{ displayEngine }}</n-tag>
            </span>
            <span>
              <span class="text-secondary">副本数：</span>
              <span class="text-strong font-medium">{{ displayCopies }} 份</span>
            </span>
          </div>
          <div class="text-xs text-secondary">
            本次仅修改推理参数，原算力（节点与 GPU）及并行配置保持不变；提交成功后将立即尝试重新部署。
          </div>
        </div>

        <!-- 上次失败原因(便于对照修改) -->
        <LmAlert v-if="displayLastError" type="error">
          <div class="flex flex-col gap-[.2rem]">
            <span class="font-medium">上次失败原因</span>
            <span class="break-all">{{ displayLastError }}</span>
          </div>
        </LmAlert>

        <!-- 状态不可编辑守卫(如读取到最新状态为 stop_pending 或非可编辑状态) -->
        <LmAlert v-if="baseline && !editableNow" type="warning">
          当前部署状态不可编辑（可能正在停止中或已切换状态），无法提交修改。
        </LmAlert>

        <!-- 配置加载失败态 -->
        <LmAlert v-if="loadError" type="error">
          <div class="flex items-center justify-between gap-[1rem]">
            <span class="break-all">{{ loadError }}</span>
            <n-button
              size="small"
              :disabled="drawerLocked"
              @click="loadConfig"
            >
              <template #icon>
                <n-icon :component="RefreshOutline" />
              </template>
              重新加载
            </n-button>
          </div>
        </LmAlert>

        <n-spin :show="loadingConfig">
          <div v-if="baseline && draft && evaluation" class="flex flex-col gap-[1.6rem]">
            <!-- 推理核心参数 -->
            <div class="flex flex-col gap-[1.2rem]">
              <div class="text-small font-semibold text-strong">推理参数</div>

              <!-- 最大上下文长度 -->
              <div v-if="supportsContext" class="flex flex-col gap-[.6rem]">
                <div class="flex items-baseline justify-between gap-[.8rem]">
                  <span class="text-small text-default">最大上下文长度（tokens）</span>
                  <span class="text-xs text-secondary">
                    原值：{{ baseline.max_model_len === null ? '引擎默认' : baseline.max_model_len }}
                  </span>
                </div>
                <n-input-number
                  :value="draft.max_model_len"
                  :disabled="drawerLocked"
                  :clearable="baseline.max_model_len === null"
                  :show-button="false"
                  placeholder="引擎默认"
                  class="w-full"
                  @update:value="setMaxModelLen"
                />
                <div class="flex items-center flex-wrap gap-[.6rem]">
                  <n-button
                    v-for="preset in MAX_MODEL_LEN_PRESETS"
                    :key="preset.label"
                    size="tiny"
                    :type="draft.max_model_len === preset.value ? 'primary' : 'default'"
                    :ghost="draft.max_model_len === preset.value"
                    :disabled="drawerLocked"
                    @click="setMaxModelLen(preset.value)"
                  >
                    {{ preset.label }}
                  </n-button>
                  <n-button
                    v-if="baseline.max_model_len === null && draft.max_model_len !== null"
                    size="tiny"
                    quaternary
                    :disabled="drawerLocked"
                    @click="setMaxModelLen(null)"
                  >
                    恢复引擎默认
                  </n-button>
                </div>
                <div v-if="evaluation.fieldErrors.max_model_len" class="text-xs text-error">
                  {{ evaluation.fieldErrors.max_model_len }}
                </div>
              </div>

              <!-- KV 缓存精度 -->
              <div v-if="kvEditable" class="flex flex-col gap-[.6rem]">
                <span class="text-small text-default">KV 缓存精度</span>
                <LmSelect
                  :value="draft.kv_cache_dtype"
                  :options="kvSelectOptions"
                  :disabled="drawerLocked"
                  placeholder="请选择 KV 缓存精度"
                  @update:value="setKvCacheDtype"
                />
                <div v-if="evaluation.fieldErrors.kv_cache_dtype" class="text-xs text-error">
                  {{ evaluation.fieldErrors.kv_cache_dtype }}
                </div>
              </div>

              <!-- 显存占比 -->
              <div v-if="gpuUtilEditable" class="flex flex-col gap-[.6rem]">
                <div class="flex items-baseline justify-between gap-[.8rem]">
                  <span class="text-small text-default">显存占比</span>
                  <span class="text-xs text-secondary">
                    原值：{{ baseline.gpu_memory_utilization }}
                  </span>
                </div>
                <n-input-number
                  :value="draft.gpu_memory_utilization"
                  :step="GPU_UTIL_STEP"
                  :disabled="drawerLocked"
                  placeholder="请输入大于 0 且不超过 1 的小数，如 0.8"
                  class="w-full"
                  @update:value="setGpuUtil"
                />
                <div class="text-xs text-secondary">
                  按小数填写（步长 0.05，大于 0 且不超过 1），具体设备上限由预检校验。
                </div>
                <div v-if="evaluation.fieldErrors.gpu_memory_utilization" class="text-xs text-error">
                  {{ evaluation.fieldErrors.gpu_memory_utilization }}
                </div>
              </div>

              <div
                v-if="!supportsContext && !kvEditable && !gpuUtilEditable"
                class="text-xs text-secondary rounded-[.8rem] border border-line bg-fill-2 px-[1.2rem] py-[.8rem]"
              >
                当前引擎或模型类别不支持修改最大上下文、KV 缓存精度与显存占比，可在下方调整启动参数和环境变量。
              </div>
            </div>

            <!-- 启动参数与环境变量分组(默认展示条目数,展开后逐行编辑) -->
            <div class="rounded-[.8rem] border border-line bg-fill-1 px-[1.2rem] py-[.8rem]">
              <n-collapse v-model:expanded-names="expandedGroups">
                <!-- 启动参数组 -->
                <n-collapse-item name="args">
                  <template #header>
                    <div class="flex items-center gap-[.8rem]">
                      <span class="text-small font-medium text-strong">启动参数</span>
                      <n-tag size="tiny" :bordered="false">{{ draft.args.length }} 项</n-tag>
                      <n-tag v-if="hasArgErrors" size="tiny" type="error" :bordered="false">
                        有输入错误
                      </n-tag>
                      <n-tag
                        v-else-if="evaluation.argsChanged"
                        size="tiny"
                        type="info"
                        :bordered="false"
                      >
                        已修改
                      </n-tag>
                    </div>
                  </template>

                  <div class="flex flex-col gap-[.8rem] pt-[.4rem]">
                    <div
                      v-for="row in draft.args"
                      :key="row.id"
                      class="flex flex-col gap-[.3rem]"
                    >
                      <div class="flex items-center gap-[.6rem]">
                        <n-input
                          :value="row.name"
                          :disabled="drawerLocked"
                          class="font-mono flex-[2] min-w-0"
                          placeholder="参数名，如 --max-num-seqs"
                          @update:value="updateArgName(row.id, $event)"
                        />
                        <n-input
                          :value="row.value"
                          :disabled="drawerLocked"
                          class="font-mono flex-[3] min-w-0"
                          placeholder="留空表示无值开关"
                          @update:value="updateArgValue(row.id, $event)"
                        />
                        <n-button
                          quaternary
                          type="error"
                          size="small"
                          class="shrink-0"
                          :disabled="drawerLocked"
                          :aria-label="`删除启动参数 ${row.name || row.id}`"
                          @click="removeArgRow(row.id)"
                        >
                          <template #icon>
                            <n-icon :component="TrashOutline" />
                          </template>
                        </n-button>
                      </div>
                      <div v-if="evaluation.argRowErrors[row.id]" class="text-xs text-error">
                        {{ evaluation.argRowErrors[row.id] }}
                      </div>
                    </div>

                    <div v-if="!draft.args.length" class="text-xs text-secondary">
                      暂无可编辑启动参数，可点击下方按钮新增。
                    </div>

                    <div>
                      <n-button
                        dashed
                        size="small"
                        :disabled="drawerLocked"
                        @click="addArgRow"
                      >
                        <template #icon>
                          <n-icon :component="AddOutline" />
                        </template>
                        添加启动参数
                      </n-button>
                    </div>
                    <div class="text-xs text-secondary">
                      保留前导 - 或 --，名称与值分开填写；留空表示无值开关，改名按删除旧键并新增新键处理。
                    </div>
                  </div>
                </n-collapse-item>

                <!-- 环境变量组 -->
                <n-collapse-item name="env">
                  <template #header>
                    <div class="flex items-center gap-[.8rem]">
                      <span class="text-small font-medium text-strong">环境变量</span>
                      <n-tag size="tiny" :bordered="false">{{ draft.env.length }} 项</n-tag>
                      <n-tag v-if="hasEnvErrors" size="tiny" type="error" :bordered="false">
                        有输入错误
                      </n-tag>
                      <n-tag
                        v-else-if="evaluation.envChanged"
                        size="tiny"
                        type="info"
                        :bordered="false"
                      >
                        已修改
                      </n-tag>
                    </div>
                  </template>

                  <div class="flex flex-col gap-[.8rem] pt-[.4rem]">
                    <div
                      v-for="row in draft.env"
                      :key="row.id"
                      class="flex flex-col gap-[.3rem]"
                    >
                      <div class="flex items-center gap-[.6rem]">
                        <n-input
                          :value="row.name"
                          :disabled="drawerLocked"
                          class="font-mono flex-[2] min-w-0"
                          placeholder="变量名，如 APP_LOG_LEVEL"
                          @update:value="updateEnvName(row.id, $event)"
                        />
                        <span class="text-secondary shrink-0">=</span>
                        <n-input
                          :value="row.value"
                          :type="row.revealed ? 'text' : 'password'"
                          :disabled="drawerLocked"
                          class="font-mono flex-[3] min-w-0"
                          placeholder="留空表示设为空字符串"
                          @update:value="updateEnvValue(row.id, $event)"
                        />
                        <n-button
                          quaternary
                          size="small"
                          class="shrink-0"
                          :disabled="drawerLocked"
                          :aria-label="row.revealed ? '隐藏环境变量值' : '查看环境变量值'"
                          @click="toggleEnvReveal(row.id)"
                        >
                          <template #icon>
                            <n-icon :component="row.revealed ? EyeOffOutline : EyeOutline" />
                          </template>
                        </n-button>
                        <n-button
                          quaternary
                          type="error"
                          size="small"
                          class="shrink-0"
                          :disabled="drawerLocked"
                          :aria-label="`删除环境变量 ${row.name || row.id}`"
                          @click="removeEnvRow(row.id)"
                        >
                          <template #icon>
                            <n-icon :component="TrashOutline" />
                          </template>
                        </n-button>
                      </div>
                      <div v-if="evaluation.envRowErrors[row.id]" class="text-xs text-error">
                        {{ evaluation.envRowErrors[row.id] }}
                      </div>
                    </div>

                    <div v-if="!draft.env.length" class="text-xs text-secondary">
                      暂无可编辑环境变量，可点击下方按钮新增。
                    </div>

                    <div>
                      <n-button
                        dashed
                        size="small"
                        :disabled="drawerLocked"
                        @click="addEnvRow"
                      >
                        <template #icon>
                          <n-icon :component="AddOutline" />
                        </template>
                        添加环境变量
                      </n-button>
                    </div>
                    <div class="text-xs text-secondary">
                      环境变量值默认遮蔽，点击眼睛图标可查看；值留空表示保留变量并设为空字符串，删除需移除整行。
                    </div>
                  </div>
                </n-collapse-item>
              </n-collapse>
            </div>

            <!-- 删除受保护项等组级错误 -->
            <LmAlert v-if="evaluation.removedProtectedErrors.length" type="error">
              <div v-for="err in evaluation.removedProtectedErrors" :key="err">{{ err }}</div>
            </LmAlert>

            <!-- 资源与配置预检区 -->
            <div class="rounded-[.8rem] border border-line bg-fill-2 px-[1.2rem] py-[1rem] flex flex-col gap-[1rem]">
              <div class="flex items-center justify-between gap-[.8rem]">
                <span class="text-small font-semibold text-strong">资源与配置预检</span>
                <n-button
                  v-if="canReinspect"
                  size="tiny"
                  @click="reinspect"
                >
                  <template #icon>
                    <n-icon :component="RefreshOutline" />
                  </template>
                  重新预检
                </n-button>
              </div>

              <!-- 版本冲突:禁止用旧版本重试或强制覆盖,引导重新加载 -->
              <LmAlert v-if="versionConflict" type="error">
                <div class="flex flex-col gap-[.8rem]">
                  <div class="break-all">{{ inspectError }}</div>
                  <div class="text-xs">
                    旧版本配置已失效，请重新加载最新配置与版本号，核对改动后再预检。
                  </div>
                  <div>
                    <n-button
                      size="small"
                      type="primary"
                      :disabled="drawerLocked"
                      @click="loadConfig"
                    >
                      <template #icon>
                        <n-icon :component="RefreshOutline" />
                      </template>
                      重新加载最新配置
                    </n-button>
                  </div>
                </div>
              </LmAlert>

              <!-- 未修改或全部改回原值 -->
              <div v-else-if="!evaluation.hasChanges" class="text-xs text-secondary">
                当前未做修改；调整至少一项配置后将自动发起资源预检。
              </div>

              <!-- 输入存在本地校验错误 -->
              <LmAlert v-else-if="!evaluation.valid" type="error">
                <div class="flex flex-col gap-[.3rem]">
                  <span class="font-medium">请先修正输入错误：</span>
                  <div v-for="err in evaluation.errors" :key="err">{{ err }}</div>
                </div>
              </LmAlert>

              <!-- 防抖等待或预检请求进行中 -->
              <div
                v-else-if="inspectStatus === 'debouncing' || inspectStatus === 'loading'"
                class="flex items-center gap-[.8rem] text-small text-secondary py-[.4rem]"
              >
                <n-spin size="small" />
                <span>正在预检当前改动，请稍候…</span>
              </div>

              <!-- 预检或提交失败(非版本冲突) -->
              <LmAlert v-else-if="inspectStatus === 'error'" type="error">
                <div class="flex items-center justify-between gap-[1rem]">
                  <span class="break-all">{{ inspectError }}</span>
                  <n-button
                    v-if="canReinspect"
                    size="small"
                    @click="reinspect"
                  >
                    重新预检
                  </n-button>
                </div>
              </LmAlert>

              <!-- 预检结果明细 -->
              <template v-else-if="inspectSummary">
                <div class="text-xs text-secondary">
                  预检不保存配置、不占用资源。预留量为预算值，实际用量以运行监控为准。
                </div>

                <!-- 上下文 / 显存占比变更前后对照 -->
                <div
                  v-if="inspectSummary.changedSpecs.length"
                  class="flex flex-col gap-[.4rem] rounded-[.6rem] border border-line bg-fill-1 px-[1rem] py-[.8rem] text-small"
                >
                  <div
                    v-for="item in inspectSummary.changedSpecs"
                    :key="item.label"
                    class="flex items-center justify-between gap-[.8rem]"
                  >
                    <span class="text-secondary">{{ item.label }}</span>
                    <span class="font-mono text-strong">
                      {{ item.before }} → {{ item.after }}
                    </span>
                  </div>
                </div>

                <!-- KV 缓存预计需求 -->
                <div
                  v-if="inspectSummary.showKvCache"
                  class="flex items-center justify-between rounded-[.6rem] border border-line bg-fill-1 px-[1rem] py-[.8rem] text-small"
                >
                  <span class="text-secondary">KV 缓存预计需求</span>
                  <span class="font-mono text-strong">{{ inspectSummary.kvCacheText }}</span>
                </div>

                <!-- 已分配 GPU:按 UUID 对照预计需求与预留显存 -->
                <div
                  v-if="inspectSummary.gpuRows.length"
                  class="flex flex-col gap-[.6rem]"
                >
                  <div class="text-xs font-medium text-secondary">已分配 GPU 显存对照</div>
                  <div class="rounded-[.6rem] border border-line bg-fill-1 overflow-hidden">
                    <div class="grid grid-cols-[1fr_9rem_9rem] gap-[.8rem] bg-fill-2 px-[1rem] py-[.6rem] text-xs text-secondary font-medium">
                      <span>GPU UUID</span>
                      <span class="text-right">预计需求</span>
                      <span class="text-right">预留显存</span>
                    </div>
                    <div
                      v-for="row in inspectSummary.gpuRows"
                      :key="row.uuid"
                      class="grid grid-cols-[1fr_9rem_9rem] gap-[.8rem] border-t border-line px-[1rem] py-[.6rem] text-xs font-mono"
                    >
                      <span class="truncate text-default" :title="row.uuid">{{ row.uuid }}</span>
                      <span
                        class="text-right"
                        :class="row.overReserved ? 'text-warning font-medium' : 'text-strong'"
                      >
                        {{ row.requiredText }}
                      </span>
                      <span class="text-right text-strong">{{ row.reservedText }}</span>
                    </div>
                  </div>
                </div>

                <!-- 已分配 CPU:按节点 ID 显示预留内存 -->
                <div
                  v-if="inspectSummary.cpuRows.length"
                  class="flex flex-col gap-[.6rem]"
                >
                  <div class="text-xs font-medium text-secondary">已分配 CPU 内存预留</div>
                  <div class="rounded-[.6rem] border border-line bg-fill-1 overflow-hidden">
                    <div class="grid grid-cols-[1fr_10rem] gap-[.8rem] bg-fill-2 px-[1rem] py-[.6rem] text-xs text-secondary font-medium">
                      <span>节点 ID</span>
                      <span class="text-right">预留内存</span>
                    </div>
                    <div
                      v-for="row in inspectSummary.cpuRows"
                      :key="row.nodeId"
                      class="grid grid-cols-[1fr_10rem] gap-[.8rem] border-t border-line px-[1rem] py-[.6rem] text-xs font-mono"
                    >
                      <span class="truncate text-default" :title="row.nodeId">{{ row.nodeId }}</span>
                      <span class="text-right text-strong">{{ row.reservedRamText }}</span>
                    </div>
                  </div>
                </div>

                <!-- 两份预留表均为空 -->
                <LmAlert v-if="inspectSummary.rescheduleOnSubmit" type="info">
                  上次未完成算力分配，提交后将按原配置重新调度。
                </LmAlert>

                <!-- 预检警告列表(仅抽屉内展示,不自动弹窗) -->
                <LmAlert v-if="inspectSummary.warnings.length" type="warning">
                  <div class="flex flex-col gap-[.3rem]">
                    <span class="font-medium">预检存在以下警告，如需继续请点击「强制部署」：</span>
                    <div v-for="warn in inspectSummary.warnings" :key="warn">{{ warn }}</div>
                  </div>
                </LmAlert>
                <LmAlert v-else type="success">
                  预检通过，无警告项。
                </LmAlert>
              </template>
            </div>
          </div>
        </n-spin>
      </div>

      <template #footer>
        <div class="flex items-center justify-end gap-[.8rem] w-full">
          <n-button :disabled="drawerLocked" @click="requestClose">
            取消
          </n-button>
          <n-button
            :type="hasWarnings ? 'warning' : 'primary'"
            :loading="submitting && !forceConfirmOpen"
            :disabled="!canSubmit"
            @click="onPrimarySubmitClick"
          >
            {{ submitButtonLabel }}
          </n-button>
        </div>
      </template>
    </n-drawer-content>
  </n-drawer>

  <!-- 仅当最新预检有警告且用户主动点击「强制部署」时弹出 -->
  <LmDialog
    :show="forceConfirmOpen"
    title="确认强制部署"
    :closable="!submitting"
    :close-on-esc="!submitting"
    :mask-closable="false"
    class="w-[48rem]"
    @update:show="!$event && closeForceConfirm()"
    @close="closeForceConfirm"
  >
    <div class="flex flex-col gap-[1.2rem]">
      <div class="flex items-start gap-[.8rem] text-small text-default">
        <n-icon :size="20" class="text-warning shrink-0 mt-[.2rem]">
          <WarningOutline />
        </n-icon>
        <span>
          最新预检返回以下警告，强制部署可能导致引擎启动失败，请确认是否继续？
        </span>
      </div>
      <div
        v-if="inspectSummary?.warnings.length"
        class="rounded-[.8rem] border border-line bg-fill-2 px-[1.2rem] py-[1rem] flex flex-col gap-[.4rem] text-small text-warning"
      >
        <div v-for="warn in inspectSummary.warnings" :key="warn">• {{ warn }}</div>
      </div>
    </div>

    <template #footer>
      <div class="flex items-center justify-end gap-[.8rem]">
        <n-button :disabled="submitting" @click="closeForceConfirm">
          返回修改
        </n-button>
        <n-button
          type="warning"
          :loading="submitting"
          :disabled="submitting"
          @click="confirmForceSubmit"
        >
          强制部署
        </n-button>
      </div>
    </template>
  </LmDialog>
</template>
