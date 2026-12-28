<script setup lang="ts">
import { useController } from './useController'

const {
  LmTableGroup,
  LmTable,
  LmPage,
  LmRefresh,
  LmColumn,
  LmSearch,
  CopyOutline,
  CheckmarkOutline,
  OpenOutline,
  GlobeOutline,
  ChevronDownOutline,
  apiDocsUrl,
  proxyBaseUrl,
  apiBaseUrls,
  copiedBaseUrlKey,
  baseUrlPopoverShow,
  onBaseUrlPopoverShow,
  copyBaseUrl,
  param,
  statusFilterOptions,
  onStatusChange,
  hasActiveQuery,
  reset,
  openCreate,
} = useController()
</script>

<template>
  <div class="flex flex-col gap-[.75rem]">
    <!-- 安全提示 -->
    <n-alert
      type="warning"
      :bordered="false"
    >
      请妥善保管您的 API
      Key，不要将其泄露给他人或在客户端代码中明文存储。建议定期轮换密钥，仅授予必要的模型访问权限。
    </n-alert>

    <n-card>
      <LmTableGroup>
        <template #header-left>
          <n-button
            type="primary"
            @click="openCreate"
          >
            创建API Key
          </n-button>
        </template>
        <template #header-right>
          <!-- API 地址 Popover：点击右侧工具栏文字按钮展开 OpenAI / Claude 协议 Base URL 与文档详情入口 -->
          <n-popover
            :show="baseUrlPopoverShow"
            trigger="click"
            placement="bottom-start"
            :show-arrow="false"
            @update:show="onBaseUrlPopoverShow"
          >
            <template #trigger>
              <n-button
                text
                class="shrink-0"
              >
                <template #icon>
                  <n-icon :component="GlobeOutline" />
                </template>
                <span class="inline-flex items-center gap-[.25rem]">
                  <span>API 地址</span>
                  <n-icon
                    :size="14"
                    :component="ChevronDownOutline"
                    class="transition-transform duration-200"
                    :class="baseUrlPopoverShow ? 'rotate-180' : ''"
                  />
                </span>
              </n-button>
            </template>

            <div class="flex w-[38rem] max-w-[90vw] flex-col gap-[1rem] p-[.2rem]">
              <div class="flex items-center justify-between gap-[.75rem] border-b border-line pb-[.8rem]">
                <span class="text-sm font-semibold text-strong">API 地址</span>
                <a
                  :href="apiDocsUrl"
                  target="_blank"
                  rel="noopener noreferrer"
                  class="inline-flex shrink-0 items-center gap-[.3rem] text-xs font-medium text-primary no-underline transition-opacity hover:opacity-80"
                >
                  <span>查看详情</span>
                  <n-icon
                    :size="13"
                    :component="OpenOutline"
                  />
                </a>
              </div>

              <div class="flex flex-col gap-[1rem]">
                <div
                  v-for="item in apiBaseUrls"
                  :key="item.key"
                  class="flex flex-col gap-[.45rem]"
                >
                  <div class="flex items-center justify-between gap-[.75rem]">
                    <n-tag
                      size="small"
                      :color="item.tagColor"
                      class="shrink-0 font-medium"
                    >
                      <template
                        v-if="item.icon"
                        #icon
                      >
                        <n-icon
                          :size="13"
                          :component="item.icon"
                        />
                      </template>
                      {{ item.label }}
                    </n-tag>
                    <div class="flex flex-col items-end gap-[.15rem]">
                      <span
                        v-for="hint in item.endpointHints"
                        :key="hint"
                        class="font-mono text-xs text-secondary"
                      >{{ hint }}</span>
                    </div>
                  </div>
                  <div class="flex items-center justify-between gap-[.8rem] rounded-md border border-line-strong bg-fill-4 px-[1rem] py-[.6rem]">
                    <code
                      class="min-w-0 flex-1 break-all font-mono text-sm font-medium"
                      :class="proxyBaseUrl ? 'text-strong' : 'text-secondary'"
                    >{{ item.value }}</code>
                    <n-button
                      quaternary
                      size="tiny"
                      :type="copiedBaseUrlKey === item.key ? 'primary' : 'default'"
                      :disabled="!proxyBaseUrl"
                      :title="copiedBaseUrlKey === item.key ? '已复制' : '复制'"
                      :aria-label="`复制 ${item.label} Base URL`"
                      class="shrink-0"
                      @click="copyBaseUrl(item)"
                    >
                      <template #icon>
                        <n-icon
                          :size="15"
                          :component="copiedBaseUrlKey === item.key ? CheckmarkOutline : CopyOutline"
                        />
                      </template>
                      <span v-if="copiedBaseUrlKey === item.key">已复制</span>
                    </n-button>
                  </div>
                </div>
              </div>
            </div>
          </n-popover>
          <LmSelect
            :value="param.status"
            :options="statusFilterOptions"
            placeholder="全部状态"
            class="!w-[11rem]"
            @update:value="onStatusChange"
          />
          <LmSearch
            placeholder="搜索名称"
            class="!w-[18rem]"
          />
          <LmRefresh />
          <LmColumn />
        </template>
        <template #content>
          <LmTable>
            <template #empty>
              <LmTableEmpty
                v-if="!hasActiveQuery"
                description="还没有 API Key,创建一个开始使用"
                action-text="创建API Key"
                @action="openCreate"
              />
              <LmTableEmpty
                v-else
                description="未找到匹配的结果"
                action-text="清空筛选"
                @action="reset"
              />
            </template>
          </LmTable>
        </template>
        <template #footer-right>
          <LmPage />
        </template>
      </LmTableGroup>
    </n-card>
  </div>
</template>
