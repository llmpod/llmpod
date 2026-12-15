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
