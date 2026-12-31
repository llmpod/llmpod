<script setup lang="ts">
import {
  AddOutline,
  RefreshOutline,
  TrashOutline,
  WarningOutline,
} from '@vicons/ionicons5'
import type {
  DeploymentEditSubmitOut,
  DeploymentInstance,
  DeploymentReplica,
} from '@/api/deployment'
import { deployStatusMap, type DeployRecord } from '../useStore'
import { useEditController } from './useController'

const props = defineProps<{
  show: boolean
  record: DeployRecord | null
  instances?: DeploymentInstance[]
  replicas?: DeploymentReplica[]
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
} = useEditController(props, {
  onUpdateShow: (value) => emit('update:show', value),
  onSubmitted: (result) => emit('submitted', result),
})

const statusTagConf = computed(() => {
  const status = displayStatus.value
  if (!status) return null
  return deployStatusMap[status] ?? { label: status, type: 'default' as const }
})

const confirmDialogTitle = computed(() => {
  if (confirmDialogMode.value === 'force_restart') return '确认强制保存并重启'
  if (confirmDialogMode.value === 'restart') return '确认保存并重启'
  return '确认强制部署'
})

const confirmDialogActionLabel = computed(() => {
  if (confirmDialogMode.value === 'force_restart') return '强制保存并重启'
  if (confirmDialogMode.value === 'restart') return '保存并重启'
  return '强制部署'
})

const confirmDialogIsRestart = computed(
  () => confirmDialogMode.value === 'restart' || confirmDialogMode.value === 'force_restart',
)

const confirmDialogHasWarnings = computed(
  () => confirmDialogMode.value === 'force' || confirmDialogMode.value === 'force_restart',
)

const commandPlaceholder = computed(() => {
  if (baseline.value?.command_override) {
    return '多行完整启动命令；清空后提交将恢复平台自动生成'
  }
  return '留空将由后端按实例自动生成；可直接编辑完整启动命令，需保留 {port}'
})
</script>

<template>
  <n-drawer
    :show="show"
    :width="720"
    :mask-closable="!drawerLocked"
    :close-on-esc="!drawerLocked"
    @update:show="handleDrawerUpdateShow"
  >
    <n-drawer-content :closable="!drawerLocked">
      <template #header>
        <div class="flex items-center gap-[.8rem] min-w-0">
          <span class="text-lg font-semibold text-strong shrink-0">编辑部署</span>
          <span class="text-small text-secondary truncate">{{ displayName }}</span>
          <n-tag
            v-if="statusTagConf"
            :type="statusTagConf.type"
            size="small"
            :bordered="false"
            class="shrink-0"
          >
            {{ statusTagConf.label }}
          </n-tag>
        </div>
      </template>

      <div class="flex flex-col gap-[1.6rem]">
        <!-- 部署摘要 -->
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
            沿用原有算力（节点与 GPU）及并行配置，未分配实例时由后端重新规划；打开、输入和校验均不会停止服务。
          </div>
        </div>

        <!-- 运行中状态提示:明示推理会中断 -->
        <LmAlert v-if="isRunningDeployment && editableNow" type="warning">
          当前部署运行中，点击「保存并重启」会先停止服务并在原设备重启，期间推理服务会中断。
        </LmAlert>

        <!-- 上次失败原因(便于对照修正) -->
        <LmAlert v-if="displayLastError" type="error">
          <div class="flex flex-col gap-[.2rem]">
            <span class="font-medium">上次失败原因</span>
            <span class="break-all">{{ displayLastError }}</span>
          </div>
        </LmAlert>

        <!-- 状态不可编辑守卫(启动、停止、扩缩容中或 stop_pending) -->
        <LmAlert v-if="baseline && !editableNow" type="warning">
          当前部署状态不可编辑（可能正在启动、停止、扩缩容中或停止未完成），无法提交修改。
        </LmAlert>

        <!-- 乐观锁版本冲突提示(禁用旧版本提交,引导重新加载) -->
        <LmAlert v-if="versionConflict" type="warning">
          <div class="flex items-center justify-between gap-[1rem]">
            <span class="break-all">
              {{ versionConflictMessage || '配置版本已失效，请重新加载最新配置' }}
            </span>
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
            <!-- 镜像名 -->
            <div class="flex flex-col gap-[.6rem]">
              <div class="flex items-center gap-[.6rem]">
                <span class="text-small font-semibold text-strong">镜像名</span>
                <n-tag v-if="!imageEditable" size="tiny" :bordered="false">已锁定</n-tag>
              </div>
              <n-input
                :value="draft.image"
                :disabled="drawerLocked || !imageEditable"
                :clearable="imageEditable"
                class="font-mono"
                placeholder="完整镜像名（仓库/名称:标签），清空恢复自动选择"
                @update:value="setImage"
              />
              <div v-if="evaluation.fieldErrors.image" class="text-xs text-error">
                {{ evaluation.fieldErrors.image }}
              </div>
            </div>

            <!-- 上下文与 KV 精度(仅依据 supports_context / kv_options 展示可用项;无可用项时整体隐藏) -->
            <div v-if="showSpecControls" class="flex flex-col gap-[1.2rem]">
              <!-- 最大上下文长度 -->
              <div v-if="supportsContext" class="flex flex-col gap-[.6rem]">
                <span class="text-small text-default">最大上下文长度（tokens）</span>
                <n-input-number
                  :value="draft.max_model_len"
                  :disabled="drawerLocked || formArgsLocked"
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
                    :disabled="drawerLocked || formArgsLocked"
                    @click="setMaxModelLen(preset.value)"
                  >
                    {{ preset.label }}
                  </n-button>
                  <n-button
                    v-if="baseline.max_model_len === null && draft.max_model_len !== null"
                    size="tiny"
                    quaternary
                    :disabled="drawerLocked || formArgsLocked"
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
                  :disabled="drawerLocked || formArgsLocked"
                  placeholder="请选择 KV 缓存精度"
                  @update:value="setKvCacheDtype"
                />
                <div v-if="evaluation.fieldErrors.kv_cache_dtype" class="text-xs text-error">
                  {{ evaluation.fieldErrors.kv_cache_dtype }}
                </div>
              </div>
            </div>

            <!-- 启动参数与环境变量分组(默认展开) -->
            <div class="rounded-[.8rem] border border-line bg-fill-1 px-[1.2rem] py-[.8rem]">
              <n-collapse v-model:expanded-names="expandedGroups">
                <!-- 启动参数组:参数名、值、删除按钮三列对齐 -->
                <n-collapse-item name="args">
                  <template #header>
                    <div class="flex items-center gap-[.8rem] flex-wrap">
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
                      <span v-if="commandLockReason" class="text-xs text-warning">
                        {{ commandLockReason }}
                      </span>
                    </div>
                  </template>

                  <div class="flex flex-col gap-[.8rem] pt-[.4rem]">
                    <div
                      v-for="row in draft.args"
                      :key="row.id"
                      class="flex flex-col gap-[.3rem]"
                    >
                      <!-- 平台管理只读行:两格均为灰底只读输入框,不可删除 -->
                      <div
                        v-if="row.kind === 'managed'"
                        class="grid grid-cols-[minmax(0,2fr)_minmax(0,3fr)_3.2rem] items-center gap-[.6rem]"
                      >
                        <n-input
                          :value="row.name"
                          disabled
                          class="font-mono"
                        />
                        <n-input
                          :value="row.value"
                          disabled
                          class="font-mono"
                        />
                        <div class="w-[3.2rem]" />
                      </div>

                      <!-- 显存占比专用行:名称灰底只读,值数字输入框步长 0.05,仅出错时提示 -->
                      <template v-else-if="row.kind === 'memory_utilization'">
                        <div class="grid grid-cols-[minmax(0,2fr)_minmax(0,3fr)_3.2rem] items-center gap-[.6rem]">
                          <n-input
                            :value="row.name"
                            disabled
                            class="font-mono"
                          />
                          <n-input-number
                            :value="draft.gpu_memory_utilization"
                            :step="GPU_UTIL_STEP"
                            :disabled="drawerLocked || formArgsLocked"
                            placeholder="0 ~ 1 的小数，如 0.85"
                            class="w-full font-mono"
                            @update:value="setGpuUtil"
                          />
                          <div class="w-[3.2rem]" />
                        </div>
                        <div
                          v-if="evaluation.fieldErrors.gpu_memory_utilization"
                          class="text-xs text-error"
                        >
                          {{ evaluation.fieldErrors.gpu_memory_utilization }}
                        </div>
                      </template>

                      <!-- 引擎默认行(inherited_args):锁定名称,可改值,不可删除 -->
                      <template v-else-if="row.kind === 'inherited'">
                        <div class="grid grid-cols-[minmax(0,2fr)_minmax(0,3fr)_3.2rem] items-center gap-[.6rem]">
                          <n-input
                            :value="row.name"
                            disabled
                            class="font-mono"
                          />
                          <n-auto-complete
                            :value="row.value"
                            :options="getArgValueOptions(row)"
                            :get-show="() => getArgValueOptions(row).length > 0"
                            :disabled="drawerLocked || formArgsLocked"
                            class="font-mono min-w-0"
                            placeholder="留空表示无值开关"
                            @update:value="updateArgValue(row.id, $event)"
                          />
                          <div class="w-[3.2rem]" />
                        </div>
                        <div v-if="evaluation.argRowErrors[row.id]" class="text-xs text-error">
                          {{ evaluation.argRowErrors[row.id] }}
                        </div>
                      </template>

                      <!-- 普通可编辑启动参数:可增删改名,参数名与值均支持补全并保留手输 -->
                      <template v-else>
                        <div class="grid grid-cols-[minmax(0,2fr)_minmax(0,3fr)_3.2rem] items-center gap-[.6rem]">
                          <n-auto-complete
                            :value="row.name"
                            :options="getArgNameOptions(row)"
                            :get-show="() => getArgNameOptions(row).length > 0"
                            :disabled="drawerLocked || formArgsLocked"
                            class="font-mono min-w-0"
                            placeholder="参数名，如 --max-num-seqs"
                            @update:value="updateArgName(row.id, $event)"
                            @select="selectArgNameSuggestion(row.id, $event)"
                          />
                          <n-auto-complete
                            :value="row.value"
                            :options="getArgValueOptions(row)"
                            :get-show="() => getArgValueOptions(row).length > 0"
                            :disabled="drawerLocked || formArgsLocked"
                            class="font-mono min-w-0"
                            placeholder="留空表示无值开关"
                            @update:value="updateArgValue(row.id, $event)"
                          />
                          <n-button
                            quaternary
                            type="error"
                            size="small"
                            class="w-[3.2rem] shrink-0"
                            :disabled="drawerLocked || formArgsLocked"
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
                      </template>
                    </div>

                    <div v-if="!draft.args.length" class="text-xs text-secondary">
                      暂无启动参数，可点击下方按钮新增。
                    </div>

                    <div>
                      <n-button
                        dashed
                        size="small"
                        :disabled="drawerLocked || formArgsLocked"
                        @click="addArgRow"
                      >
                        <template #icon>
                          <n-icon :component="AddOutline" />
                        </template>
                        添加启动参数
                      </n-button>
                    </div>
                  </div>
                </n-collapse-item>

                <!-- 环境变量组:默认展开,明文直接显示,不放眼睛图标或长说明 -->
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
                      <div class="grid grid-cols-[minmax(0,2fr)_auto_minmax(0,3fr)_3.2rem] items-center gap-[.6rem]">
                        <n-input
                          :value="row.name"
                          :disabled="drawerLocked"
                          class="font-mono"
                          placeholder="变量名，如 APP_LOG_LEVEL"
                          @update:value="updateEnvName(row.id, $event)"
                        />
                        <span class="text-secondary shrink-0">=</span>
                        <n-input
                          :value="row.value"
                          :disabled="drawerLocked"
                          class="font-mono"
                          placeholder="留空表示空字符串"
                          @update:value="updateEnvValue(row.id, $event)"
                        />
                        <n-button
                          quaternary
                          type="error"
                          size="small"
                          class="w-[3.2rem] shrink-0"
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
                      暂无环境变量，可点击下方按钮新增。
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
                  </div>
                </n-collapse-item>
              </n-collapse>
            </div>

            <!-- 删除受保护项等组级错误 -->
            <LmAlert v-if="evaluation.removedProtectedErrors.length" type="error">
              <div v-for="err in evaluation.removedProtectedErrors" :key="err">{{ err }}</div>
            </LmAlert>

            <!-- 完整启动命令:多行可编辑,保留占位符和 JSON 引号,支持恢复原命令 -->
            <div class="flex flex-col gap-[.6rem]">
              <div class="flex items-center justify-between gap-[.8rem]">
                <div class="flex items-center gap-[.6rem]">
                  <span class="text-small font-semibold text-strong">完整启动命令</span>
                  <n-tag
                    v-if="draft.commandMode === 'manual'"
                    size="tiny"
                    type="warning"
                    :bordered="false"
                  >
                    已手改
                  </n-tag>
                  <n-tag
                    v-else-if="draft.commandMode === 'cleared'"
                    size="tiny"
                    type="info"
                    :bordered="false"
                  >
                    已清空自定义命令
                  </n-tag>
                </div>
                <n-button
                  size="tiny"
                  quaternary
                  :disabled="drawerLocked || !canRestoreOriginalCommand"
                  @click="handleRestoreOriginalCommand"
                >
                  恢复原命令
                </n-button>
              </div>
              <n-input
                :value="draft.command"
                type="textarea"
                :autosize="{ minRows: 4 }"
                :disabled="drawerLocked"
                class="font-mono"
                :placeholder="commandPlaceholder"
                @update:value="setCommand"
              />
              <div v-if="evaluation.fieldErrors.command" class="text-xs text-error">
                {{ evaluation.fieldErrors.command }}
              </div>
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
            :type="isRunningDeployment ? 'warning' : 'primary'"
            :loading="submitting && !confirmDialogOpen"
            :disabled="!canSubmit"
            @click="onPrimarySubmitClick"
          >
            {{ submitButtonLabel }}
          </n-button>
        </div>
      </template>
    </n-drawer-content>
  </n-drawer>

  <!-- 确认弹窗:运行中保存并重启明示中断 / 预检存在可强制警告时二次确认 -->
  <LmDialog
    :show="confirmDialogOpen"
    :title="confirmDialogTitle"
    :closable="!submitting"
    :close-on-esc="!submitting"
    :mask-closable="false"
    class="w-[48rem]"
    @update:show="!$event && closeConfirmDialog()"
    @close="closeConfirmDialog"
  >
    <div class="flex flex-col gap-[1.2rem]">
      <div class="flex items-start gap-[.8rem] text-small text-default">
        <n-icon :size="20" class="text-warning shrink-0 mt-[.2rem]">
          <WarningOutline />
        </n-icon>
        <div class="flex flex-col gap-[.4rem]">
          <span v-if="confirmDialogIsRestart">
            保存修改将先停止当前运行中的实例并在原设备重启，期间推理服务会中断。确认继续吗？
          </span>
          <span v-if="confirmDialogHasWarnings">
            当前配置存在以下警告，强制继续可能导致引擎启动失败，请确认是否继续？
          </span>
        </div>
      </div>
      <div
        v-if="confirmDialogHasWarnings && inspectWarnings.length"
        class="rounded-[.8rem] border border-line bg-fill-2 px-[1.2rem] py-[1rem] flex flex-col gap-[.4rem] text-small text-warning"
      >
        <div v-for="warn in inspectWarnings" :key="warn">• {{ warn }}</div>
      </div>
    </div>

    <template #footer>
      <div class="flex items-center justify-end gap-[.8rem]">
        <n-button :disabled="submitting" @click="closeConfirmDialog">
          返回修改
        </n-button>
        <n-button
          type="warning"
          :loading="submitting"
          :disabled="submitting"
          @click="confirmSubmit"
        >
          {{ confirmDialogActionLabel }}
        </n-button>
      </div>
    </template>
  </LmDialog>
</template>
