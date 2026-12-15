import type { SelectOption } from 'naive-ui'
import { h, type VNodeChild } from 'vue'
import type { PlaygroundModelHealthStatus, PlaygroundModelOption } from '../types'

export interface ModelHealthMeta {
  label: string
  dotColor: string
  warningText?: string
}

/** 部署实例运行状态语义映射(严格限定功能色:绿/黄/红/中性灰)。 */
export const MODEL_HEALTH_META: Record<PlaygroundModelHealthStatus, ModelHealthMeta> = {
  healthy: {
    label: '运行中',
    dotColor: 'rgb(var(--n-success-color))',
  },
  'cold-start': {
    label: '冷启动',
    dotColor: 'rgb(var(--n-warning-color))',
    warningText: '当前模型实例处于冷启动或降级状态，首请求耗时可能偏长',
  },
  error: {
    label: '异常',
    dotColor: 'rgb(var(--n-error-color))',
    warningText: '当前模型实例运行异常，调用可能失败，请先检查部署状态',
  },
  stopped: {
    label: '已停止',
    dotColor: 'var(--c-tertiary)',
    warningText: '当前模型无运行中实例，调用将不可用',
  },
}

/**
 * 渲染模型下拉选项(兼容列表项与已选回显):
 * 状态圆点(运行中/冷启动/异常) + 模型名 + 框架/版本中性灰标识。
 */
export function renderModelOptionLabel(option: SelectOption): VNodeChild {
  const model = option as unknown as PlaygroundModelOption
  const health = model.healthStatus ? MODEL_HEALTH_META[model.healthStatus] : null
  const badgeText = [model.framework, model.version].filter(Boolean).join(' · ')

  return h(
    'div',
    {
      class: 'lm-model-opt',
      style: {
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'space-between',
        gap: '0.8rem',
        width: '100%',
        minWidth: '0',
      },
    },
    [
      h(
        'span',
        {
          style: {
            display: 'inline-flex',
            alignItems: 'center',
            gap: '0.6rem',
            minWidth: '0',
            overflow: 'hidden',
          },
        },
        [
          health
            ? h('span', {
                title: `实例状态：${health.label}`,
                'aria-label': health.label,
                style: {
                  width: '0.7rem',
                  height: '0.7rem',
                  borderRadius: '50%',
                  flexShrink: '0',
                  backgroundColor: health.dotColor,
                },
              })
            : null,
          h(
            'span',
            {
              style: {
                overflow: 'hidden',
                textOverflow: 'ellipsis',
                whiteSpace: 'nowrap',
              },
            },
            model.label,
          ),
        ],
      ),
      badgeText
        ? h(
            'span',
            {
              style: {
                flexShrink: '0',
                padding: '0.1rem 0.5rem',
                fontSize: '1.1rem',
                lineHeight: '1.4',
                fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace',
                color: 'var(--c-secondary)',
                backgroundColor: 'var(--c-fill-4)',
                border: '1px solid var(--c-line-strong)',
                borderRadius: '0.4rem',
              },
            },
            badgeText,
          )
        : null,
    ],
  )
}
