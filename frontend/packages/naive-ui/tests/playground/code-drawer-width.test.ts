import { describe, expect, it } from 'vitest'
import {
  CODE_DRAWER_CHROME_PX,
  DEFAULT_VIEWPORT_WIDTH,
  clampCodeDrawerWidth,
  estimateCodeContentWidth,
  estimateLinePixelWidth,
  resolveCodeDrawerAutoWidth,
  resolveCodeDrawerBounds,
} from '../../src/components/playground/shared/code-drawer-width'

describe('playground 请求代码抽屉宽度估算 (code-drawer-width)', () => {
  describe('estimateLinePixelWidth', () => {
    it('ASCII 按半角估算,空字符串为 0', () => {
      expect(estimateLinePixelWidth('')).toBe(0)
      expect(estimateLinePixelWidth('abc')).toBeCloseTo(3 * 7.8)
      expect(estimateLinePixelWidth('const a = 1')).toBeCloseTo(11 * 7.8)
    })

    it('CJK 与全角标点按全角估算', () => {
      expect(estimateLinePixelWidth('你好，世界')).toBe(5 * 13)
      expect(estimateLinePixelWidth('，')).toBe(13)
      // 韩文音节区(0x1100-0x11ff)同样按全角
      expect(estimateLinePixelWidth('\u1100')).toBe(13)
    })

    it('制表符按两个半角宽度估算', () => {
      expect(estimateLinePixelWidth('\t')).toBeCloseTo(7.8 * 2)
      expect(estimateLinePixelWidth('a\tb')).toBeCloseTo(7.8 * 4)
    })

    it('多字节 emoji 按单个宽字符估算', () => {
      expect(estimateLinePixelWidth('😀')).toBe(13)
      expect(estimateLinePixelWidth('😀a')).toBeCloseTo(13 + 7.8)
    })
  })

  describe('estimateCodeContentWidth', () => {
    it('空输入返回 0', () => {
      expect(estimateCodeContentWidth([])).toBe(0)
      expect(estimateCodeContentWidth([''])).toBe(0)
      expect(estimateCodeContentWidth(['\n\n'])).toBe(0)
    })

    it('跨行与多变体取最长行并加上固定 chrome 占位', () => {
      const longLine = 'x'.repeat(20)
      const variants = [`short\n${longLine}\nend`, `中文\n${'中'.repeat(4)}`]
      expect(estimateCodeContentWidth(variants)).toBe(
        Math.ceil(estimateLinePixelWidth(longLine)) + CODE_DRAWER_CHROME_PX,
      )

      // 对照校验:10 个 ASCII(78px)所需宽度大于 4 个中文(52px)
      expect(estimateCodeContentWidth(['x'.repeat(10)])).toBeGreaterThan(
        estimateCodeContentWidth(['中'.repeat(4)]),
      )
    })
  })

  describe('resolveCodeDrawerBounds', () => {
    it('按视口宽度计算自动宽度与拖拽边界', () => {
      expect(resolveCodeDrawerBounds(1920)).toEqual({
        minAutoWidth: 640,
        maxAutoWidth: 1200,
        minResizeWidth: 480,
        maxResizeWidth: 1766,
      })
      expect(resolveCodeDrawerBounds(1680)).toEqual({
        minAutoWidth: 640,
        maxAutoWidth: 1140,
        minResizeWidth: 480,
        maxResizeWidth: 1545,
      })
      expect(resolveCodeDrawerBounds(1440)).toEqual({
        minAutoWidth: 640,
        maxAutoWidth: 900,
        minResizeWidth: 480,
        maxResizeWidth: 1324,
      })
      expect(resolveCodeDrawerBounds(1280)).toEqual({
        minAutoWidth: 640,
        maxAutoWidth: 740,
        minResizeWidth: 480,
        maxResizeWidth: 1177,
      })
      expect(resolveCodeDrawerBounds(1024)).toEqual({
        minAutoWidth: 640,
        maxAutoWidth: 640,
        minResizeWidth: 480,
        maxResizeWidth: 942,
      })
      expect(resolveCodeDrawerBounds(800)).toEqual({
        minAutoWidth: 640,
        maxAutoWidth: 640,
        minResizeWidth: 480,
        maxResizeWidth: 736,
      })
    })

    it('非法或 0 视口回退到默认 1440 宽度', () => {
      const fallback = resolveCodeDrawerBounds(DEFAULT_VIEWPORT_WIDTH)
      expect(resolveCodeDrawerBounds(0)).toEqual(fallback)
      expect(resolveCodeDrawerBounds(-100)).toEqual(fallback)
      expect(resolveCodeDrawerBounds(Number.NaN)).toEqual(fallback)
      expect(resolveCodeDrawerBounds(Number.POSITIVE_INFINITY)).toEqual(fallback)
    })
  })

  describe('resolveCodeDrawerAutoWidth', () => {
    it('1920px 下短代码片段保持 640px 最小自动宽度,不过度膨胀', () => {
      expect(resolveCodeDrawerAutoWidth(['const ok = await run()'], 1920)).toBe(640)
      expect(resolveCodeDrawerAutoWidth([], 1920)).toBe(640)
    })

    it('1920px 下长中文提示词 / 真实图片与 TTS 代码片段扩宽到 1000~1200px', () => {
      const prompt = '请帮我分析一下这张图片中的全部细节，并给出专业摄影风格建议。'.repeat(3)
      const imageSnippet = `curl -X POST https://api.example.com/v1/images/generations \\\n  -d '{"prompt":"${prompt}","size":"1536x1024"}'`
      const ttsSnippet = `curl -X POST https://api.example.com/v1/audio/speech \\\n  -d '{"model":"qwen3-tts","input":"${prompt}","voice":"alloy"}'`

      const imageWidth = resolveCodeDrawerAutoWidth([imageSnippet], 1920)
      const ttsWidth = resolveCodeDrawerAutoWidth([ttsSnippet], 1920)
      expect(imageWidth).toBeGreaterThanOrEqual(1000)
      expect(imageWidth).toBeLessThanOrEqual(1200)
      expect(ttsWidth).toBeGreaterThanOrEqual(1000)
      expect(ttsWidth).toBeLessThanOrEqual(1200)
    })

    it('1440px 与 1280px 下超长单行收敛到视口安全上限(保留左侧参数面板)', () => {
      const ultraLongLine = `curl -d '{"prompt":"${'x'.repeat(400)}"}'`
      expect(resolveCodeDrawerAutoWidth([ultraLongLine], 1440)).toBe(900)
      expect(resolveCodeDrawerAutoWidth([ultraLongLine], 1280)).toBe(740)
    })

    it('自动宽度按 40px 阶梯量化,避免逐键抖动', () => {
      const widthAt80 = resolveCodeDrawerAutoWidth(['x'.repeat(80)], 1920)
      const widthAt84 = resolveCodeDrawerAutoWidth(['x'.repeat(84)], 1920)
      const widthAt85 = resolveCodeDrawerAutoWidth(['x'.repeat(85)], 1920)

      expect(widthAt80).toBe(800)
      expect(widthAt84).toBe(800)
      expect(widthAt85).toBe(840)
      expect(widthAt80 % 40).toBe(0)
      expect(widthAt85 % 40).toBe(0)
    })
  })

  describe('clampCodeDrawerWidth', () => {
    it('低于最小拖拽宽度时收敛到 480px', () => {
      expect(clampCodeDrawerWidth(100, 1440)).toBe(480)
      expect(clampCodeDrawerWidth(-20, 1440)).toBe(480)
    })

    it('高于当前视口最大拖拽宽度时收敛到上限', () => {
      expect(clampCodeDrawerWidth(5000, 1440)).toBe(1324)
      expect(clampCodeDrawerWidth(5000, 800)).toBe(736)
    })

    it('非有限输入回退到最小自动宽度并取整', () => {
      expect(clampCodeDrawerWidth(Number.NaN, 1440)).toBe(640)
      expect(clampCodeDrawerWidth(Number.POSITIVE_INFINITY, 1440)).toBe(640)
      expect(clampCodeDrawerWidth(Number.NEGATIVE_INFINITY, 1440)).toBe(640)
      expect(clampCodeDrawerWidth(700.6, 1440)).toBe(701)
    })
  })
})
