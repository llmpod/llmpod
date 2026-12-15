// @vitest-environment happy-dom
import { mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import LmTableSearch from '../../src/components/table/LmTableSearch.vue'

afterEach(() => {
  vi.useRealTimers()
})

describe('LmTableSearch IME 组词保护与卸载清理', () => {
  it('IME 组词中按 Enter 不误触发 search;正常 Enter 立即触发', async () => {
    const onSearch = vi.fn()
    const wrapper = mount(LmTableSearch, {
      props: { modelValue: '测试', debounce: 300, onSearch },
    })

    const input = wrapper.find('input')
    await input.trigger('keyup.enter', { isComposing: true })
    expect(onSearch).not.toHaveBeenCalled()

    await input.trigger('keyup.enter', { keyCode: 229 })
    expect(onSearch).not.toHaveBeenCalled()

    await input.trigger('keyup.enter', { isComposing: false })
    expect(onSearch).toHaveBeenCalledTimes(1)
    expect(onSearch).toHaveBeenCalledWith('测试')

    wrapper.unmount()
  })

  it('防抖计时器未触发前卸载组件:自动清理计时器,不再回调 search', async () => {
    vi.useFakeTimers()
    const onSearch = vi.fn()
    const wrapper = mount(LmTableSearch, {
      props: { modelValue: '', debounce: 300, onSearch },
    })

    await wrapper.find('input').setValue('deepseek')
    wrapper.unmount()
    await vi.advanceTimersByTimeAsync(500)

    expect(onSearch).not.toHaveBeenCalled()
  })
})
