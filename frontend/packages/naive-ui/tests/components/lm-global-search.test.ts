// @vitest-environment happy-dom
import { mount } from '@vue/test-utils'
import { nextTick } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'
import LmGlobalSearch from '../../src/components/global-search/LmGlobalSearch.vue'
import type { GlobalSearchItem } from '../../src/components/global-search/types'

const items: GlobalSearchItem[] = [
  { key: 'p1', label: '总览大屏', group: '监控', onSelect: vi.fn() },
  { key: 'p2', label: '节点列表', group: '资源', onSelect: vi.fn() },
  { key: 'p3', label: '模型部署', group: '模型', onSelect: vi.fn() },
]

afterEach(() => {
  document.body.innerHTML = ''
  vi.clearAllMocks()
})

describe('LmGlobalSearch 键鼠隔离与 ARIA 语义', () => {
  it('键盘 ↑/↓ 导航期间静止鼠标同坐标 mousemove 不抢高亮,真实移动指针才恢复悬停', async () => {
    const wrapper = mount(LmGlobalSearch, {
      props: { items, hotkey: false },
      attachTo: document.body,
    })

    ;(wrapper.vm as unknown as { open: () => void }).open()
    await nextTick()
    await nextTick()

    const input = document.body.querySelector<HTMLInputElement>('input.lm-global-search-input')!
    expect(input).not.toBeNull()
    expect(input.getAttribute('role')).toBe('combobox')
    expect(input.getAttribute('aria-controls')).toBe('lm-global-search-listbox')

    const listbox = document.body.querySelector('#lm-global-search-listbox')
    expect(listbox?.getAttribute('role')).toBe('listbox')

    const options = [...document.body.querySelectorAll<HTMLElement>('[role="option"]')]
    expect(options).toHaveLength(3)

    // 先移动鼠标到第 0 项建立初始坐标 (100, 100)
    options[0].dispatchEvent(new MouseEvent('mousemove', { bubbles: true, clientX: 100, clientY: 100 }))
    await nextTick()
    expect(options[0].getAttribute('aria-selected')).toBe('true')
    expect(input.getAttribute('aria-activedescendant')).toBe('lm-global-search-option-0')

    // 键盘向下到第 1 项
    input.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true }))
    await nextTick()
    expect(options[1].getAttribute('aria-selected')).toBe('true')
    expect(input.getAttribute('aria-activedescendant')).toBe('lm-global-search-option-1')

    // 静止鼠标在原坐标 (100, 100) 触发伪事件:不得把高亮拉回第 0 项
    options[0].dispatchEvent(new MouseEvent('mousemove', { bubbles: true, clientX: 100, clientY: 100 }))
    await nextTick()
    expect(options[1].getAttribute('aria-selected')).toBe('true')

    // 鼠标真实位移到新坐标 (120, 160) 落在第 2 项:恢复鼠标悬停高亮
    options[2].dispatchEvent(new MouseEvent('mousemove', { bubbles: true, clientX: 120, clientY: 160 }))
    await nextTick()
    expect(options[2].getAttribute('aria-selected')).toBe('true')
    expect(input.getAttribute('aria-activedescendant')).toBe('lm-global-search-option-2')

    wrapper.unmount()
  })
})

describe('LmGlobalSearch 跳转与取消后的焦点归属', () => {
  it('Ctrl+K 打开后按 Enter 跳转:不会把焦点拉回侧栏搜索框', async () => {
    const onSelect = vi.fn()
    const wrapper = mount(LmGlobalSearch, {
      props: {
        items: [{ key: 'p1', label: '总览大屏', group: '监控', onSelect }],
        variant: 'bar',
        hotkey: true,
      },
      global: { stubs: { transition: false } },
      attachTo: document.body,
    })

    const triggerBtn = wrapper.find('button').element as HTMLButtonElement
    triggerBtn.focus()
    expect(document.activeElement).toBe(triggerBtn)

    // Ctrl+K 打开全局搜索
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'k', ctrlKey: true, bubbles: true }))
    await nextTick()
    await nextTick()

    const input = document.body.querySelector<HTMLInputElement>('input.lm-global-search-input')!
    expect(input).not.toBeNull()
    expect(document.activeElement).toBe(input)

    // 按 Enter 选中跳转
    input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))
    await nextTick()
    await nextTick()

    expect(onSelect).toHaveBeenCalledTimes(1)
    expect(document.activeElement).not.toBe(triggerBtn)
    expect(document.activeElement).not.toBe(input)

    wrapper.unmount()
  })

  it('鼠标点击侧栏搜索框打开后按 Enter 跳转,及后续再 Ctrl+K 跳转,均不会回焦侧栏搜索框', async () => {
    const onSelect = vi.fn()
    const wrapper = mount(LmGlobalSearch, {
      props: {
        items: [{ key: 'p1', label: '节点列表', group: '资源', onSelect }],
        variant: 'bar',
        hotkey: true,
      },
      global: { stubs: { transition: false } },
      attachTo: document.body,
    })

    const triggerBtn = wrapper.find('button').element as HTMLButtonElement
    triggerBtn.focus()
    triggerBtn.dispatchEvent(new MouseEvent('click', { detail: 1, bubbles: true }))
    await nextTick()
    await nextTick()

    const input = document.body.querySelector<HTMLInputElement>('input.lm-global-search-input')!
    expect(document.activeElement).toBe(input)

    input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))
    await nextTick()
    await nextTick()

    expect(onSelect).toHaveBeenCalledTimes(1)
    expect(document.activeElement).not.toBe(triggerBtn)

    // 再次按 Ctrl+K 并按 Enter 跳转
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'k', ctrlKey: true, bubbles: true }))
    await nextTick()
    await nextTick()
    const input2 = document.body.querySelector<HTMLInputElement>('input.lm-global-search-input')!
    input2.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))
    await nextTick()
    await nextTick()

    expect(onSelect).toHaveBeenCalledTimes(2)
    expect(document.activeElement).not.toBe(triggerBtn)

    // 点击搜索结果行跳转同样不回焦侧栏搜索框
    triggerBtn.focus()
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'k', ctrlKey: true, bubbles: true }))
    await nextTick()
    await nextTick()
    const option = document.body.querySelector<HTMLElement>('[role="option"]')!
    option.click()
    await nextTick()
    await nextTick()

    expect(onSelect).toHaveBeenCalledTimes(3)
    expect(document.activeElement).not.toBe(triggerBtn)

    wrapper.unmount()
  })

  it('Ctrl+K 打开后按 Esc 或再按 Ctrl+K 取消关闭:焦点恢复回原页面输入框', async () => {
    const pageInput = document.createElement('input')
    document.body.appendChild(pageInput)
    pageInput.focus()
    expect(document.activeElement).toBe(pageInput)

    const wrapper = mount(LmGlobalSearch, {
      props: { items, variant: 'bar', hotkey: true },
      global: { stubs: { transition: false } },
      attachTo: document.body,
    })

    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'k', ctrlKey: true, bubbles: true }))
    await nextTick()
    await nextTick()

    const searchInput = document.body.querySelector<HTMLInputElement>('input.lm-global-search-input')!
    expect(document.activeElement).toBe(searchInput)

    // 按 Escape 取消关闭(不选中条目)
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', code: 'Escape', bubbles: true }))
    await nextTick()
    await nextTick()
    expect(document.activeElement).toBe(pageInput)

    // 再次 Ctrl+K 打开后再按 Ctrl+K 取消关闭
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'k', ctrlKey: true, bubbles: true }))
    await nextTick()
    await nextTick()
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'k', ctrlKey: true, bubbles: true }))
    await nextTick()
    await nextTick()

    expect(document.activeElement).toBe(pageInput)

    wrapper.unmount()
  })

  it('鼠标点击侧栏搜索框打开后取消关闭:不回焦侧栏搜索框;键盘触发打开后取消关闭:保留回焦', async () => {
    const wrapper = mount(LmGlobalSearch, {
      props: { items, variant: 'bar', hotkey: true },
      global: { stubs: { transition: false } },
      attachTo: document.body,
    })

    const triggerBtn = wrapper.find('button').element as HTMLButtonElement

    // 1. 鼠标点击打开(detail=1) -> 取消关闭:不留残留焦点框
    triggerBtn.focus()
    triggerBtn.dispatchEvent(new MouseEvent('click', { detail: 1, bubbles: true }))
    await nextTick()
    await nextTick()
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'k', ctrlKey: true, bubbles: true }))
    await nextTick()
    await nextTick()
    expect(document.activeElement).not.toBe(triggerBtn)

    // 2. 键盘触发打开(detail=0) -> 取消关闭:回到触发按钮
    triggerBtn.focus()
    triggerBtn.dispatchEvent(new MouseEvent('click', { detail: 0, bubbles: true }))
    await nextTick()
    await nextTick()
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'k', ctrlKey: true, bubbles: true }))
    await nextTick()
    await nextTick()
    expect(document.activeElement).toBe(triggerBtn)

    wrapper.unmount()
  })
})
