// @vitest-environment happy-dom
import { defineComponent, type VNode } from 'vue'
import { mount } from '@vue/test-utils'
import { NPopover } from 'naive-ui'
import { describe, expect, it } from 'vitest'
import {
  renderEllipsisTag,
  renderEllipsisTagList,
  type EllipsisTagListOptions,
  type EllipsisTagOptions,
} from '../../src'

/** 把渲染函数挂到一个宿主组件上,便于断言最终 DOM */
function mountTag(text: string, options: EllipsisTagOptions = {}) {
  const Host = defineComponent({
    name: 'EllipsisTagHost',
    setup: () => () => renderEllipsisTag(text, options),
  })
  return mount(Host)
}

describe('renderEllipsisTag 超长省略标签', () => {
  it('标签自身是块级文本容器,text-overflow 才能作用到 naive 的内容层', () => {
    const wrapper = mountTag('qwen2.5-72b-instruct-20250101')
    const tag = wrapper.find('.n-tag')
    expect(tag.exists()).toBe(true)

    const style = tag.attributes('style') ?? ''
    expect(style).toContain('display: block')
    expect(style).toContain('width: fit-content')
    expect(style).toContain('overflow: hidden')
    expect(style).toContain('text-overflow: ellipsis')
    expect(style).toContain('white-space: nowrap')
    // inline-flex 的垂直居中改由 line-height 接管,贴合 naive 自身高度变量
    expect(style).toContain('line-height: var(--n-height)')
    wrapper.unmount()
  })

  it('默认最大宽度 12rem,并用 min(…, 100%) 兜住更窄的列/卡片', () => {
    const wrapper = mountTag('m')
    expect(wrapper.find('.n-tag').attributes('style')).toContain('max-width: min(12rem, 100%)')
    wrapper.unmount()

    const narrow = mountTag('m', { maxWidth: 8 })
    expect(narrow.find('.n-tag').attributes('style')).toContain('max-width: min(8rem, 100%)')
    narrow.unmount()
  })

  it('不再使用原生 title 属性(悬浮提示交给 NTooltip)', () => {
    const wrapper = mountTag('gpt-4o-mini')
    expect(wrapper.find('.n-tag').attributes('title')).toBeUndefined()
    wrapper.unmount()
  })

  it('未溢出时不弹 tooltip:短文案不产生提示噪音', () => {
    const wrapper = mountTag('gpt-4o-mini')
    // happy-dom 无真实排版(scrollWidth === clientWidth),此时应判定为「未溢出」
    expect(document.querySelector('.n-tooltip')).toBeNull()
    wrapper.unmount()
  })

  it('透传配色/尺寸/描边到标签', () => {
    const wrapper = mountTag('engine', {
      type: 'success',
      size: 'medium',
      bordered: true,
      color: { color: '#eee', textColor: '#111' },
    })
    const style = wrapper.find('.n-tag').attributes('style') ?? ''
    expect(style).toContain('--n-color: #eee')
    expect(style).toContain('--n-text-color: #111')
    wrapper.unmount()
  })
})

/** 把多标签折叠列表挂到宿主组件上便于断言 DOM */
function mountTagList(items: string[], options: EllipsisTagListOptions = {}) {
  const Host = defineComponent({
    name: 'EllipsisTagListHost',
    setup: () => () => renderEllipsisTagList(items, options),
  })
  return mount(Host)
}

/** 渲染列表 VNode 中 NPopover 的默认插槽(验证浮层完整列表内容与滚动样式) */
function mountPopoverContent(items: string[], options: EllipsisTagListOptions = {}) {
  const rootVNode = renderEllipsisTagList(items, options)
  const children = Array.isArray(rootVNode.children) ? (rootVNode.children as VNode[]) : []
  const popoverVNode = children.find((child) => child?.type === NPopover)
  expect(popoverVNode).toBeTruthy()
  const slots = popoverVNode!.children as { default: () => VNode }
  return mount({ render: () => slots.default() })
}

describe('renderEllipsisTagList 多标签折叠列表', () => {
  it('数量不超过 maxVisible 时直接平铺,不生成 Popover 与 +N 角标', () => {
    const wrapper = mountTagList(['sd-turbo', 'sdxl-turbo'])
    const tags = wrapper.findAll('.n-tag')
    expect(tags.map((tag) => tag.text())).toEqual(['sd-turbo', 'sdxl-turbo'])
    expect(wrapper.findComponent(NPopover).exists()).toBe(false)
    wrapper.unmount()
  })

  it('数量超出 maxVisible 时仅展示前 N 个标签并折叠其余为 +M 角标', () => {
    const models = ['sd-turbo', 'sdxl-turbo', 'flux-klein', 'z-image-turbo', 'dreamshaper-8']
    const wrapper = mountTagList(models, { popoverTitle: '授权模型' })

    const tags = wrapper.findAll('.n-tag')
    expect(tags.map((tag) => tag.text())).toEqual(['sd-turbo', 'sdxl-turbo', '+3'])
    expect(wrapper.findComponent(NPopover).exists()).toBe(true)

    const overflowBadge = tags[2]
    expect(overflowBadge.attributes('aria-label')).toBe('查看全部 5 项授权模型')
    expect(overflowBadge.attributes('style')).toContain('cursor: pointer')
    wrapper.unmount()
  })

  it('Popover 浮层展示标题、总数、可滚动容器以及全部不截断的完整标签', () => {
    const longModel = 'stable-diffusion-xl-base-1.0-refiner-fp16-very-long-alias'
    const models = ['sd-turbo', 'sdxl-turbo', longModel]
    const popover = mountPopoverContent(models, {
      popoverTitle: '授权模型',
      popoverMaxWidth: 40,
      popoverMaxHeight: 20,
      type: 'success',
    })

    expect(popover.text()).toContain('授权模型')
    expect(popover.text()).toContain('共 3 项')

    const popoverTags = popover.findAll('.n-tag')
    expect(popoverTags.map((tag) => tag.text())).toEqual(models)
    // Popover 内标签不截断、允许超长文本自然换行
    const fullTagStyle = popoverTags[2].attributes('style') ?? ''
    expect(fullTagStyle).toContain('white-space: normal')
    expect(fullTagStyle).toContain('overflow-wrap: anywhere')
    expect(fullTagStyle).toContain('height: auto')
    expect(fullTagStyle).not.toContain('text-overflow: ellipsis')

    // 外层最大宽度与内层纵向滚动区均按配置生效
    const outerStyle = popover.element.getAttribute('style') ?? ''
    expect(outerStyle).toContain('max-width: min(40rem, 85vw)')
    const scrollContainer = popover.findAll('div').find((node) => {
      const style = node.attributes('style') ?? ''
      return style.includes('overflow-y: auto')
    })
    expect(scrollContainer).toBeTruthy()
    expect(scrollContainer!.attributes('style')).toContain('max-height: 20rem')
    popover.unmount()
  })

  it('支持自定义 maxVisible,空列表与非法上限安全兜底', () => {
    const custom = mountTagList(['a', 'b', 'c', 'd'], { maxVisible: 3 })
    expect(custom.findAll('.n-tag').map((tag) => tag.text())).toEqual(['a', 'b', 'c', '+1'])
    custom.unmount()

    const empty = mountTagList([])
    expect(empty.findAll('.n-tag')).toHaveLength(0)
    expect(empty.findComponent(NPopover).exists()).toBe(false)
    empty.unmount()

    const zero = mountTagList(['a', 'b'], { maxVisible: -1 })
    expect(zero.findAll('.n-tag').map((tag) => tag.text())).toEqual(['+2'])
    zero.unmount()
  })
})
