<script setup lang="ts">
import { computed, h, onBeforeUnmount, ref, watch, type Component } from 'vue'
import {
  NAutoComplete,
  NButton,
  NIcon,
  NInput,
  NInputNumber,
  NSwitch,
  type SelectOption,
} from 'naive-ui'
import {
  AddOutline,
  CheckmarkOutline,
  CubeOutline,
  PricetagOutline,
  ShieldCheckmarkOutline,
  TrashOutline,
} from '@vicons/ionicons5'
import { LmFormItem } from '@repo/naive-ui'
import {
  useForm,
  FormInput,
  FormInputNumber,
  FormGroup,
  FormSelect,
  FormCustom,
  useDialog,
  useDialogClose,
  message,
} from '@repo/hooks'
import type { FormRenderContext } from '@repo/hooks'
import { listEndpoints, type EndpointData } from '@/api/endpoint'
import EndpointForm from '../endpoint/EndpointForm.vue'
import { useStore as useEndpointStore } from '../endpoint/useStore'
import {
  useStore,
  toModelNameOptions,
  toProviderOptions,
  defaultBindingEndpointIds,
  modelTypeMap,
  modelTypeOptions,
  modelTagOptions,
  toImagePriceTierFormItems,
  validateImageTiers,
  IMAGE_TIER_MAX_EDGE,
  type ImagePriceTierFormItem,
  type RouteFormValues,
  type RouteData,
} from './useStore'

const props = defineProps<{
  /** 编辑回填；新建时为 undefined */
  initial?: RouteData
}>()

const close = useDialogClose()
const { create, update } = useStore()
const isEdit = computed(() => !!props.initial?.id)

type RouteFormTab = 'basic' | 'pricing' | 'routing'
type RouteFormField = Exclude<keyof RouteFormValues, 'id'>

const TABS: { key: RouteFormTab; label: string; icon: Component }[] = [
  { key: 'basic', label: '基础信息', icon: CubeOutline },
  { key: 'pricing', label: '计费定价', icon: PricetagOutline },
  { key: 'routing', label: '容灾配置', icon: ShieldCheckmarkOutline },
]

/** 字段 → 所属 Tab；当前 model_type 不适用的计费字段不参与校验 */
const TAB_FIELDS: Record<RouteFormTab, RouteFormField[]> = {
  basic: ['name', 'model_type', 'context_length', 'binding_endpoint_ids', 'tags', 'description'],
  pricing: [
    'image_tiers',
    'stt_price_per_second',
    'input_price_per_mtok',
    'output_price_per_mtok',
    'cached_input_price_per_mtok',
  ],
  routing: ['failover_enabled', 'failover_max_retries'],
}
const FIELD_TAB_MAP = Object.fromEntries(
  (Object.keys(TAB_FIELDS) as RouteFormTab[]).flatMap((tab) =>
    TAB_FIELDS[tab].map((field) => [field, tab]),
  ),
) as Record<RouteFormField, RouteFormTab>
const TRACKED_FIELDS = Object.keys(FIELD_TAB_MAP) as RouteFormField[]

const activeTab = ref<RouteFormTab>(props.initial?.id ? 'pricing' : 'basic')
const invalidFields = ref<Set<string>>(new Set())

function selectTab(tab: RouteFormTab): void {
  activeTab.value = tab
}

const TAB_ORDER: RouteFormTab[] = ['basic', 'pricing', 'routing']

function hasTabError(tab: RouteFormTab): boolean {
  return TAB_FIELDS[tab].some((field) => invalidFields.value.has(field))
}

/** 校验失败后若当前 Tab 无错而其他隐藏 Tab 含错,自动切换到首个含错 Tab,避免用户停在当前页无从定位报错 */
function focusFirstErrorTab(): void {
  if (hasTabError(activeTab.value)) return
  const firstErrorTab = TAB_ORDER.find((tab) => hasTabError(tab))
  if (firstErrorTab) activeTab.value = firstErrorTab
}

/** 解析 Naive UI validate() 拒绝值（ValidateError[][] / ValidateError[]），提取错误字段 */
function syncInvalidFields(errors: unknown): void {
  const fields = new Set<string>()
  const collect = (node: unknown) => {
    if (Array.isArray(node)) {
      node.forEach(collect)
      return
    }
    if (!node || typeof node !== 'object') return
    const record = node as Record<string, unknown>
    for (const key of ['field', 'path']) {
      const value = record[key]
      if (typeof value === 'string') fields.add(value)
      else if (Array.isArray(value)) {
        for (const part of value) {
          if (typeof part === 'string') fields.add(part)
        }
      }
    }
  }
  collect(errors)
  invalidFields.value = fields
}

function panelAttrs(tab: RouteFormTab, gap = '0rem') {
  return {
    gap,
    attrs: {
      'data-tab-panel': tab,
      style: {
        display: activeTab.value === tab ? 'flex' : 'none',
        flexDirection: 'column',
      },
    },
  }
}

/** 当前模型类型（驱动计费字段显隐） */
const currentModelType = ref<RouteFormValues['model_type']>(props.initial?.model_type ?? 'llm')

const endpointList = ref<EndpointData[]>([])
const endpointNameOptions = ref<SelectOption[]>([])
const optionsLoading = ref(true)

const { subscribe: subscribeEndpoints } = useEndpointStore()

async function loadEndpointOptions() {
  try {
    const list = await listEndpoints()
    endpointList.value = list
    endpointNameOptions.value = toModelNameOptions(list)
  } catch {
    // 加载失败由 HTTP 层提示，选项留空
  } finally {
    optionsLoading.value = false
  }
}

void loadEndpointOptions()

const unsubscribeEndpoints = subscribeEndpoints(() => void loadEndpointOptions())
onBeforeUnmount(unsubscribeEndpoints)

const providerOptions = computed<SelectOption[]>(() => toProviderOptions(endpointList.value))

function openEndpointCreate() {
  useDialog({
    title: '接入端点',
    component: EndpointForm,
    area: 62,
    btn: { confirmText: '创建', cancelText: '取消' },
    dialogProps: { maskClosable: false },
  })
}

/** 非负数字校验（空串放行） */
const decimalRule = {
  validator: (_rule: unknown, value: string) => !value || /^\d+(\.\d+)?$/.test(value),
  message: '请输入非负数字',
  trigger: 'blur' as const,
}

/** 图片分档定价校验 */
const imageTiersRule = {
  validator: (_rule: unknown, value: ImagePriceTierFormItem[]) => {
    const error = validateImageTiers(value)
    return error ? new Error(error) : true
  },
  trigger: ['blur', 'change'],
}

/** 按输入/输出 Token 计费的模型类别（含语音合成） */
function usesTokenPricing(modelType: RouteFormValues['model_type']): boolean {
  return ['llm', 'multimodal', 'embedding', 'rerank', 'tts'].includes(modelType)
}

/** 缓存命中定价仅适用于生成/检索类 Token 计费模型 */
function usesCachedInputPricing(modelType: RouteFormValues['model_type']): boolean {
  return ['llm', 'multimodal', 'embedding', 'rerank'].includes(modelType)
}

/** 计费模式上下文说明（按当前模型类别给出单行提示） */
function pricingModeDescription(modelType: RouteFormValues['model_type']): string {
  switch (modelType) {
    case 'image':
      return '按输出图片长边像素分档计费，未配置档位则免费'
    case 'stt':
      return '按音频识别时长计费，留空则免费'
    case 'tts':
      return '按输入文本与输出音频 Token 计费，留空则免费'
    default:
      return '按每百万 Token 计费，留空则不计费'
  }
}

/** 输入框内嵌单位/货币前后缀 */
function renderAffix(text: string) {
  return () => h('span', { class: 'select-none text-xs text-secondary' }, text)
}

/** 选填字段标签：标题 + 轻量淡灰「选填」标识 */
function renderOptionalLabel(title: string) {
  return h('span', { class: 'inline-flex items-center gap-[.5rem]' }, [
    h('span', title),
    h('span', { class: 'text-xs font-normal text-tertiary' }, '选填'),
  ])
}

const PRICING_CARD_CLASS =
  'w-full rounded-[.8rem] border border-line-strong bg-fill-2 px-[1.6rem] pt-[1.6rem] pb-[.6rem]'

/** 计费定价顶部：模型类别徽标 + 当前计费模式说明 */
function renderPricingContext() {
  return h(
    'div',
    {
      class:
        'mb-[1.4rem] flex w-full items-center gap-[.8rem] rounded-[.8rem] border border-line bg-fill-2 px-[1.4rem] py-[1rem]',
    },
    [
      h(
        'span',
        {
          class:
            'shrink-0 rounded-[.4rem] border border-line-strong bg-fill-1 px-[.75rem] py-[.2rem] text-xs font-medium text-strong',
        },
        modelTypeMap[currentModelType.value],
      ),
      h(
        'span',
        {
          class: 'min-w-0 text-xs text-secondary',
          title: pricingModeDescription(currentModelType.value),
        },
        pricingModeDescription(currentModelType.value),
      ),
      h('span', { class: 'ml-auto shrink-0 text-xs text-tertiary' }, '均为选填'),
    ],
  )
}

/** 能力标签：可选中胶囊标签组（明暗自适应主色软底） */
function renderTags(ctx: FormRenderContext<RouteFormValues>) {
  const selected = new Set(ctx.model.tags ?? [])
  const toggleTag = (value: string) => {
    const next = selected.has(value)
      ? ctx.model.tags.filter((tag) => tag !== value)
      : [...ctx.model.tags, value]
    ctx.setValues({ tags: next })
  }
  return h(
    LmFormItem,
    { path: 'tags', showRequireMark: false },
    {
      label: () => renderOptionalLabel('能力标签'),
      default: () =>
        h(
          'div',
          { class: 'flex flex-wrap gap-[.8rem]', role: 'group', 'aria-label': '能力标签' },
          modelTagOptions.map((option) => {
            const active = selected.has(option.value)
            return h(
              'button',
              {
                key: option.value,
                type: 'button',
                'aria-pressed': String(active),
                'data-tag': option.value,
                class: [
                  'route-form__tag inline-flex cursor-pointer items-center gap-[.4rem] rounded-[.6rem] border px-[1.1rem] py-[.5rem] text-xs transition-colors',
                  active
                    ? 'route-form__tag--active font-medium'
                    : 'border-line-strong bg-fill-2 text-default hover:bg-fill-4 hover:text-strong',
                ],
                onClick: () => toggleTag(option.value),
              },
              active
                ? [
                    h(NIcon, { size: 13 }, { default: () => h(CheckmarkOutline) }),
                    h('span', option.label),
                  ]
                : [h('span', option.label)],
            )
          }),
        ),
    },
  )
}

/** 图片长边分档定价编辑器 */
function renderImageTiers(ctx: FormRenderContext<RouteFormValues>) {
  const rows = ctx.model.image_tiers ?? []
  const updateRows = (next: ImagePriceTierFormItem[]) => ctx.setValues({ image_tiers: next })
  const patchRow = (index: number, patch: Partial<ImagePriceTierFormItem>) => {
    updateRows(rows.map((row, i) => (i === index ? { ...row, ...patch } : row)))
  }
  const addRow = () => updateRows([...rows, { until_edge: null, price: '' }])
  const removeRow = (index: number) => {
    updateRows(rows.filter((_, i) => i !== index))
  }

  if (rows.length === 0) {
    return h('div', {
      class: 'w-full rounded-[.8rem] border border-line-strong bg-fill-2 p-[1.6rem]',
    }, [
      h(
        'div',
        {
          class:
            'flex w-full flex-col items-center justify-center gap-[.8rem] rounded-[.6rem] border border-dashed border-line-strong bg-fill-1 px-[1.6rem] py-[2.2rem]',
        },
        [
          h('span', { class: 'text-xs text-secondary' }, '当前为免费模式'),
          h(
            'button',
            {
              type: 'button',
              class:
                'inline-flex cursor-pointer items-center gap-[.35rem] rounded-[.6rem] border border-line-strong bg-fill-1 px-[1rem] py-[.5rem] text-xs font-medium text-default transition-colors hover:bg-fill-4 hover:text-strong',
              onClick: addRow,
            },
            [
              h(NIcon, { size: 13 }, { default: () => h(AddOutline) }),
              h('span', '添加计费档位'),
            ],
          ),
        ],
      ),
    ])
  }

  return h('div', {
    class:
      'w-full rounded-[.8rem] border border-line-strong bg-fill-2 px-[1.6rem] pt-[1.4rem] pb-[1rem]',
  }, [
    h(
      'div',
      {
        class:
          'grid grid-cols-[4rem_minmax(0,1fr)_minmax(0,1fr)_3rem] items-center gap-[.8rem] px-[.2rem] pb-[.6rem] text-xs font-medium text-secondary',
      },
      [
        h('span', '档位'),
        renderOptionalLabel('长边上限'),
        h('span', { class: 'inline-flex items-center' }, [
          h('span', { class: 'mr-[.25rem] text-error' }, '*'),
          h('span', '单价'),
        ]),
        h('span'),
      ],
    ),
    h(
      'div',
      { class: 'flex flex-col gap-[.6rem]' },
      rows.map((row, index) =>
        h(
          'div',
          {
            key: index,
            class:
              'grid grid-cols-[4rem_minmax(0,1fr)_minmax(0,1fr)_3rem] items-center gap-[.8rem]',
          },
          [
            h(
              'span',
              {
                class:
                  'inline-flex h-[2.4rem] items-center justify-center rounded-[.4rem] bg-fill-4 font-mono text-xs text-secondary',
              },
              `#${index + 1}`,
            ),
            h(
              NInputNumber,
              {
                value: row.until_edge,
                min: 1,
                max: IMAGE_TIER_MAX_EDGE,
                precision: 0,
                clearable: true,
                showButton: false,
                placeholder: '留空兜底',
                class: 'w-full',
                'onUpdate:value': (value: number | null) => {
                  patchRow(index, { until_edge: value ?? null })
                },
              },
              { suffix: renderAffix('px') },
            ),
            h(
              NInput,
              {
                value: row.price,
                placeholder: '0.10',
                class: 'w-full',
                'onUpdate:value': (value: string) => {
                  patchRow(index, { price: value })
                },
              },
              { prefix: renderAffix('¥'), suffix: renderAffix('/ 张') },
            ),
            h(
              NButton,
              {
                quaternary: true,
                size: 'small',
                title: '删除档位',
                'aria-label': '删除档位',
                class: 'justify-self-end',
                onClick: () => removeRow(index),
              },
              {
                icon: () =>
                  h(NIcon, { size: 16 }, { default: () => h(TrashOutline) }),
              },
            ),
          ],
        ),
      ),
    ),
    h(
      'div',
      {
        class:
          'mt-[1rem] flex items-center justify-between gap-[1.2rem] border-t border-line pt-[1rem] pb-[.6rem]',
      },
      [
        h(
          'button',
          {
            type: 'button',
            class:
              'inline-flex cursor-pointer items-center gap-[.35rem] rounded-[.5rem] border-0 bg-transparent px-[.4rem] py-[.25rem] text-xs font-medium text-[var(--c-primary-text)] transition-colors hover:bg-primary-soft',
            onClick: addRow,
          },
          [
            h(NIcon, { size: 13 }, { default: () => h(AddOutline) }),
            h('span', '添加档位'),
          ],
        ),
        h('span', { class: 'text-xs text-secondary' }, '按长边升序自动排序'),
      ],
    ),
  ])
}

/** 容灾配置：单张分割线设置卡片 */
function renderRoutingCard(ctx: FormRenderContext<RouteFormValues>) {
  const enabled = ctx.model.failover_enabled
  const rowClass =
    'flex items-center justify-between gap-[1.6rem] px-[1.6rem] py-[1.4rem]'
  const titleClass = 'text-sm font-medium text-strong'
  const descClass = 'mt-[.25rem] text-xs text-secondary'
  return h(
    'div',
    {
      class:
        'w-full overflow-hidden rounded-[.8rem] border border-line-strong bg-fill-2 divide-y divide-line',
    },
    [
      h('div', { class: rowClass }, [
        h('div', { class: 'min-w-0' }, [
          h('div', { class: titleClass }, '失败自动切换'),
          h('div', { class: descClass }, '主端点不可用或报错时，自动切至同协议备用端点'),
        ]),
        h(NSwitch, {
          value: enabled,
          'aria-label': '失败自动切换',
          'onUpdate:value': (value: boolean) => ctx.setValues({ failover_enabled: value }),
        }),
      ]),
      h(
        'div',
        {
          class: [rowClass, 'transition-opacity', { 'opacity-55': !enabled }],
          'aria-disabled': enabled ? undefined : 'true',
        },
        [
          h('div', { class: 'min-w-0' }, [
            h('div', { class: titleClass }, '最大切换次数'),
            h('div', { class: descClass }, '切换失败后最多尝试的备用端点次数'),
          ]),
          h(
            NInputNumber,
            {
              value: ctx.model.failover_max_retries,
              min: 0,
              precision: 0,
              showButton: false,
              disabled: !enabled,
              placeholder: '0 表示不切换',
              class: 'w-[12rem] shrink-0',
              'onUpdate:value': (value: number | null) =>
                ctx.setValues({ failover_max_retries: value }),
            },
            { suffix: renderAffix('次') },
          ),
        ],
      ),
    ],
  )
}

/**
 * 候选菜单仅用户真实交互后展示，避免弹窗入场自动聚焦时 follower 定位错位。
 */
const menuArmed = ref(false)

function filterNameOptions(keyword: string): { label: string; value: string }[] {
  const kw = keyword.trim().toLowerCase()
  const all = endpointNameOptions.value.map((o) => ({
    label: String(o.label),
    value: String(o.value),
  }))
  if (!kw) return all
  return all.filter((o) => o.label.toLowerCase().includes(kw))
}

const { LmForm, submit, params, formRef } = useForm<RouteFormValues>({
  data: () => ({
    id: props.initial?.id,
    name: props.initial?.name ?? '',
    model_type: props.initial?.model_type ?? 'llm',
    description: props.initial?.description ?? '',
    context_length: props.initial?.context_length ?? null,
    tags: props.initial?.tags ?? [],
    input_price_per_mtok: props.initial?.input_price_per_mtok ?? '',
    output_price_per_mtok: props.initial?.output_price_per_mtok ?? '',
    cached_input_price_per_mtok: props.initial?.cached_input_price_per_mtok ?? '',
    stt_price_per_second: props.initial?.stt_price_per_second ?? '',
    image_tiers: toImagePriceTierFormItems(props.initial?.image_tiers),
    failover_enabled: props.initial?.failover_enabled ?? true,
    failover_max_retries: props.initial?.failover_max_retries ?? 3,
    binding_endpoint_ids: [],
  }),
  options: () => [
    FormGroup(
      [
        FormCustom(
          (ctx) =>
            h(NAutoComplete, {
              value: ctx.model.name,
              'onUpdate:value': (v: string) => {
                menuArmed.value = true
                ctx.setValues({ name: v })
              },
              placeholder: '输入或选择模型名',
              clearable: true,
              loading: optionsLoading.value,
              getShow: () => menuArmed.value,
              onMousedown: () => {
                menuArmed.value = true
              },
              options: filterNameOptions(ctx.model.name ?? ''),
            }),
          {
            wrapFormItem: true,
            label: '对外模型名',
            field: 'name',
            rules: [{ required: true, message: '请输入对外模型名', trigger: ['blur', 'change'] }],
          },
        ),
        FormGroup(
          [
        FormSelect('模型类型', 'model_type', modelTypeOptions, {
          itemProps: { class: 'flex-1 min-w-0' },
          rules: [{ required: true, message: '请选择模型类型', trigger: ['change', 'blur'] }],
          attrs: { placeholder: '选择模型类型', clearable: false },
        }),
        FormInputNumber('最大上下文', 'context_length', {
          itemProps: { class: 'flex-1 min-w-0' },
          attrs: {
            placeholder: '留空不限',
            min: 1,
            precision: 0,
            clearable: true,
            class: 'w-full',
          },
          slots: {
            label: () => renderOptionalLabel('最大上下文'),
          },
          controlSlots: {
            suffix: renderAffix('tokens'),
          },
        }),
      ],
      { gap: '1.4rem' },
    ),
    FormSelect('挂载供应商', 'binding_endpoint_ids', providerOptions.value, {
      visible: !isEdit.value,
      itemProps: { class: 'route-form__item--full-label' },
      slots: {
        label: () =>
          h(
            'div',
            { class: 'flex w-full items-center justify-between gap-[.8rem]' },
            [
              renderOptionalLabel('挂载供应商'),
              h(
                'button',
                {
                      type: 'button',
                      class:
                        'route-form__link-btn inline-flex cursor-pointer items-center rounded-[.4rem] border-0 bg-transparent px-[.4rem] py-[.1rem] text-xs font-normal text-[var(--c-primary-text)] transition-colors hover:bg-primary-soft',
                      onClick: () => openEndpointCreate(),
                    },
                    '+ 接入端点',
                  ),
                ],
              ),
          },
          attrs: {
            placeholder: '选择供应商端点（可多选）',
            multiple: true,
            filterable: true,
            maxTagCount: 'responsive',
            loading: optionsLoading.value,
          },
          controlSlots: {
            action: () =>
              h('div', { class: 'flex items-center px-[1rem] py-[.6rem]' }, [
                h(
                  'button',
                  {
                    type: 'button',
                    class:
                      'route-form__link-btn cursor-pointer border-0 bg-transparent px-[0rem] py-[0rem] text-xs font-medium text-[var(--c-primary-text)] transition-opacity hover:opacity-80',
                    onClick: () => openEndpointCreate(),
                  },
                  '+ 接入端点',
                ),
              ]),
          },
        }),
        FormCustom(renderTags, {
          field: 'tags',
        }),
        FormInput('模型描述', 'description', {
          attrs: {
            placeholder: '展示在模型中心的简短介绍（可选）',
            type: 'textarea',
            maxlength: 500,
            showCount: true,
            rows: 2,
          },
          slots: {
            label: () => renderOptionalLabel('模型描述'),
          },
        }),
      ],
      panelAttrs('basic'),
    ),
    FormGroup(
      [
        FormCustom(() => renderPricingContext()),
        FormGroup(
          [
            FormGroup(
              [
                FormInput('输入单价', 'input_price_per_mtok', {
                  rules: [decimalRule],
                  itemProps: { class: 'flex-1 min-w-0' },
                  attrs: { placeholder: '留空免费', type: 'text' },
                  slots: {
                    label: () => renderOptionalLabel('输入单价'),
                  },
                  controlSlots: {
                    prefix: renderAffix('¥'),
                    suffix: renderAffix('/ 百万 token'),
                  },
                }),
                FormInput('输出单价', 'output_price_per_mtok', {
                  rules: [decimalRule],
                  itemProps: { class: 'flex-1 min-w-0' },
                  attrs: { placeholder: '留空免费', type: 'text' },
                  slots: {
                    label: () => renderOptionalLabel('输出单价'),
                  },
                  controlSlots: {
                    prefix: renderAffix('¥'),
                    suffix: renderAffix('/ 百万 token'),
                  },
                }),
              ],
              { gap: '1.4rem' },
            ),
            FormInput('缓存命中单价', 'cached_input_price_per_mtok', {
              visible: usesCachedInputPricing(currentModelType.value),
              rules: [decimalRule],
              attrs: { placeholder: '留空按输入全价', type: 'text' },
              slots: {
                label: () => renderOptionalLabel('缓存命中单价'),
              },
              controlSlots: {
                prefix: renderAffix('¥'),
                suffix: renderAffix('/ 百万 token'),
              },
            }),
          ],
          {
            visible: usesTokenPricing(currentModelType.value),
            gap: '0rem',
            attrs: {
              class: PRICING_CARD_CLASS,
              style: { flexDirection: 'column' },
            },
          },
        ),
        FormGroup(
          [
            FormInput('识别单价', 'stt_price_per_second', {
              visible: currentModelType.value === 'stt',
              rules: [decimalRule],
              attrs: { placeholder: '留空免费', type: 'text' },
              slots: {
                label: () => renderOptionalLabel('识别单价'),
              },
              controlSlots: {
                prefix: renderAffix('¥'),
                suffix: renderAffix('/ 秒'),
              },
            }),
          ],
          {
            visible: currentModelType.value === 'stt',
            gap: '0rem',
            attrs: {
              class: PRICING_CARD_CLASS,
              style: { flexDirection: 'column' },
            },
          },
        ),
        FormCustom(renderImageTiers, {
          visible: currentModelType.value === 'image',
          wrapFormItem: true,
          label: '图片分档定价',
          field: 'image_tiers',
          rules: [imageTiersRule],
        }),
      ],
      panelAttrs('pricing', '0rem'),
    ),
    FormGroup(
      [FormCustom(renderRoutingCard)],
      panelAttrs('routing', '0rem'),
    ),
  ],
  layout: { labelPlacement: 'top', requireMarkPlacement: 'left' },
  submit: async (model, validate) => {
    try {
      await validate()
      invalidFields.value = new Set()
    } catch (errors) {
      syncInvalidFields(errors)
      focusFirstErrorTab()
      throw errors
    }
    if (isEdit.value) {
      const { name } = await update(model)
      message.success(`已更新：${name}`)
    } else {
      const { name, bindingCount } = await create(model)
      message.success(
        bindingCount ? `已发布：${name}（挂载 ${bindingCount} 家供应商）` : `已发布：${name}`,
      )
    }
    close()
  },
})

// 用户修改字段后清除该字段的校验错误记录
watch(
  () => TRACKED_FIELDS.map((field) => JSON.stringify(params()[field])),
  (next, prev) => {
    if (!prev) return
    const changed = TRACKED_FIELDS.filter((_, index) => next[index] !== prev[index])
    if (!changed.length || invalidFields.value.size === 0) return
    const nextInvalid = new Set(invalidFields.value)
    for (const field of changed) nextInvalid.delete(field)
    invalidFields.value = nextInvalid
  },
)

// 切换模型类型：清理旧计费字段错误记录与校验态
watch(
  () => params().model_type,
  (modelType) => {
    currentModelType.value = modelType
    const nextInvalid = new Set(invalidFields.value)
    for (const field of TAB_FIELDS.pricing) nextInvalid.delete(field)
    invalidFields.value = nextInvalid
    formRef.value?.restoreValidation()
  },
  { flush: 'sync' },
)

// 创建模式：选中模型名后默认全选匹配端点
watch(
  [() => params().name, endpointList],
  ([name]) => {
    if (isEdit.value || !name) return
    params().binding_endpoint_ids = defaultBindingEndpointIds(endpointList.value, name)
  },
)

defineExpose({
  onConfirm: (dialogClose: () => void) => submit().then(dialogClose, () => {}),
})
</script>

<template>
  <div class="route-form flex flex-col">
    <div
      role="tablist"
      aria-label="模型发布配置分区"
      class="mb-[1.6rem] grid shrink-0 grid-cols-3 gap-[.4rem] rounded-[.8rem] border border-line-strong bg-fill-4 p-[.35rem]"
    >
      <button
        v-for="tab in TABS"
        :key="tab.key"
        type="button"
        role="tab"
        :aria-selected="activeTab === tab.key"
        :data-tab="tab.key"
        class="route-form__tab inline-flex h-[3.4rem] cursor-pointer items-center justify-center gap-[.5rem] rounded-[.6rem] border text-sm transition-colors"
        :class="
          activeTab === tab.key
            ? 'route-form__tab--active border-line-strong bg-fill-1 font-medium text-strong shadow-sm'
            : 'border-transparent bg-transparent text-secondary hover:text-default'
        "
        @click="selectTab(tab.key)"
      >
        <n-icon :size="15" :class="activeTab === tab.key ? 'text-primary' : 'text-icon'">
          <component :is="tab.icon" />
        </n-icon>
        <span>{{ tab.label }}</span>
        <span
          v-if="hasTabError(tab.key)"
          class="inline-block h-[.6rem] w-[.6rem] shrink-0 rounded-full bg-error"
          data-tab-error="true"
          :aria-label="`${tab.label}存在校验错误`"
        />
      </button>
    </div>
    <div class="min-h-[26rem] max-h-[calc(70vh-16rem)] overflow-y-auto pr-[.4rem]">
      <LmForm />
    </div>
  </div>
</template>

<style scoped>
.route-form__tab:focus-visible,
.route-form__tag:focus-visible,
.route-form__link-btn:focus-visible {
  outline: .2rem solid var(--c-primary-edge);
  outline-offset: -.1rem;
}

.route-form__tag--active {
  border-color: var(--c-primary-edge);
  background: var(--c-primary-tint);
  color: var(--c-primary-text);
}

.route-form :deep(.n-form-item-feedback-wrapper) {
  min-height: 1.8rem;
}

.route-form :deep(.n-form-item-label) {
  padding-bottom: .5rem;
  font-weight: 500;
}

.route-form :deep(.route-form__item--full-label .n-form-item-label__text) {
  width: 100%;
}
</style>
