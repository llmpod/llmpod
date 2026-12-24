import { defineComponent, h, type Component, type VNode } from 'vue'
import type { ModelType } from '@/api/publish'

/** 构造 24×24 双层语义 SVG 图标组件(继承 currentColor,自动适配明暗与主题色) */
function createTypeIcon(name: string, renderChildren: () => VNode[]): Component {
  return defineComponent({
    name,
    render: () =>
      h(
        'svg',
        {
          viewBox: '0 0 24 24',
          fill: 'none',
          xmlns: 'http://www.w3.org/2000/svg',
        },
        renderChildren(),
      ),
  })
}

/** 语言模型:对话气泡 + 内嵌 AI 四角星芒 */
export const ModelIconLlm = createTypeIcon('ModelIconLlm', () => [
  h('path', {
    d: 'M4 5.5A3.5 3.5 0 0 1 7.5 2h9A3.5 3.5 0 0 1 20 5.5v7a3.5 3.5 0 0 1-3.5 3.5H11l-4.2 3.3a.8.8 0 0 1-1.3-.62V16A3.5 3.5 0 0 1 4 12.5v-7Z',
    fill: 'currentColor',
    'fill-opacity': '0.16',
    stroke: 'currentColor',
    'stroke-width': '1.7',
    'stroke-linejoin': 'round',
  }),
  h('path', {
    d: 'M12 5.4c.3 1.9 1.7 3.3 3.6 3.6-1.9.3-3.3 1.7-3.6 3.6-.3-1.9-1.7-3.3-3.6-3.6 1.9-.3 3.3-1.7 3.6-3.6Z',
    fill: 'currentColor',
  }),
])

/** 多模态:几何融合(方框 + 圆环) + 创意星芒 */
export const ModelIconMultimodal = createTypeIcon('ModelIconMultimodal', () => [
  h('rect', {
    x: '3',
    y: '3.2',
    width: '9.6',
    height: '9.6',
    rx: '2.4',
    fill: 'currentColor',
    'fill-opacity': '0.16',
    stroke: 'currentColor',
    'stroke-width': '1.7',
  }),
  h('circle', {
    cx: '15.2',
    cy: '15.4',
    r: '5',
    fill: 'currentColor',
    'fill-opacity': '0.22',
    stroke: 'currentColor',
    'stroke-width': '1.7',
  }),
  h('path', {
    d: 'M17.8 3c.24 1.65 1.55 2.96 3.2 3.2-1.65.24-2.96 1.55-3.2 3.2-.24-1.65-1.55-2.96-3.2-3.2 1.65-.24 2.96-1.55 3.2-3.2Z',
    fill: 'currentColor',
  }),
  h('circle', {
    cx: '6.2',
    cy: '17.6',
    r: '1.6',
    fill: 'currentColor',
    'fill-opacity': '0.75',
  }),
])

/** 图像生成:艺术调色画板 + 创意星辉(区分于通用缺图占位框) */
export const ModelIconImage = createTypeIcon('ModelIconImage', () => [
  h('path', {
    d: 'M12 3C6.8 3 3 6.9 3 11.8c0 4.6 3.6 8.2 8.2 8.2 1.3 0 2.3-.9 2.3-2.1 0-.6-.2-1.1-.6-1.5-.3-.3-.5-.7-.5-1.2 0-1 .8-1.7 1.8-1.7h2c2.7 0 4.8-2 4.8-4.7C21 5.4 17 3 12 3Z',
    fill: 'currentColor',
    'fill-opacity': '0.16',
    stroke: 'currentColor',
    'stroke-width': '1.7',
    'stroke-linejoin': 'round',
  }),
  h('circle', { cx: '7.8', cy: '10.8', r: '1.3', fill: 'currentColor' }),
  h('circle', { cx: '10.3', cy: '7.2', r: '1.3', fill: 'currentColor' }),
  h('circle', { cx: '14.5', cy: '7.3', r: '1.3', fill: 'currentColor' }),
  h('path', {
    d: 'M18.2 14.5c.22 1.52 1.43 2.73 2.95 2.95-1.52.22-2.73 1.43-2.95 2.95-.22-1.52-1.43-2.73-2.95-2.95 1.52-.22 2.73-1.43 2.95-2.95Z',
    fill: 'currentColor',
  }),
])

/** 语音合成:五柱律动声波 */
export const ModelIconTts = createTypeIcon('ModelIconTts', () => [
  h('rect', { x: '3.2', y: '9.6', width: '2.3', height: '4.8', rx: '1.15', fill: 'currentColor', 'fill-opacity': '0.45' }),
  h('rect', { x: '7', y: '6.4', width: '2.3', height: '11.2', rx: '1.15', fill: 'currentColor', 'fill-opacity': '0.82' }),
  h('rect', { x: '10.85', y: '3.8', width: '2.3', height: '16.4', rx: '1.15', fill: 'currentColor' }),
  h('rect', { x: '14.7', y: '7', width: '2.3', height: '10', rx: '1.15', fill: 'currentColor', 'fill-opacity': '0.82' }),
  h('rect', { x: '18.5', y: '9.4', width: '2.3', height: '5.2', rx: '1.15', fill: 'currentColor', 'fill-opacity': '0.45' }),
])

/** 语音识别:精雕麦克风 + 双侧拾音声弧 */
export const ModelIconStt = createTypeIcon('ModelIconStt', () => [
  h('rect', {
    x: '9',
    y: '3',
    width: '6',
    height: '10.2',
    rx: '3',
    fill: 'currentColor',
    'fill-opacity': '0.2',
    stroke: 'currentColor',
    'stroke-width': '1.7',
  }),
  h('path', {
    d: 'M6.5 11.4a5.5 5.5 0 0 0 11 0M12 16.9v3.6M9.2 20.5h5.6',
    stroke: 'currentColor',
    'stroke-width': '1.7',
    'stroke-linecap': 'round',
  }),
  h('path', {
    d: 'M4.2 8.8a6.8 6.8 0 0 0 0 5.2M19.8 8.8a6.8 6.8 0 0 1 0 5.2',
    stroke: 'currentColor',
    'stroke-width': '1.5',
    'stroke-opacity': '0.55',
    'stroke-linecap': 'round',
  }),
])

/** 向量:空间向量点阵拓扑 */
export const ModelIconEmbedding = createTypeIcon('ModelIconEmbedding', () => [
  h('path', {
    d: 'M12 4.8L18.5 16.6H5.5L12 4.8Z',
    fill: 'currentColor',
    'fill-opacity': '0.14',
    stroke: 'currentColor',
    'stroke-width': '1.5',
    'stroke-opacity': '0.5',
    'stroke-linejoin': 'round',
  }),
  h('path', {
    d: 'M12 4.8V12.4M12 12.4L5.5 16.6M12 12.4L18.5 16.6',
    stroke: 'currentColor',
    'stroke-width': '1.5',
    'stroke-opacity': '0.6',
    'stroke-linecap': 'round',
  }),
  h('circle', { cx: '12', cy: '4.8', r: '2.1', fill: 'currentColor' }),
  h('circle', { cx: '5.5', cy: '16.6', r: '2.1', fill: 'currentColor' }),
  h('circle', { cx: '18.5', cy: '16.6', r: '2.1', fill: 'currentColor' }),
  h('circle', { cx: '12', cy: '12.4', r: '2.3', fill: 'currentColor' }),
])

/** 重排:三层候选阶梯 + 置顶跃升箭头 */
export const ModelIconRerank = createTypeIcon('ModelIconRerank', () => [
  h('rect', { x: '3.2', y: '4.6', width: '11.2', height: '3.3', rx: '1.65', fill: 'currentColor' }),
  h('rect', { x: '3.2', y: '10.35', width: '9.2', height: '3.3', rx: '1.65', fill: 'currentColor', 'fill-opacity': '0.5' }),
  h('rect', { x: '3.2', y: '16.1', width: '7.2', height: '3.3', rx: '1.65', fill: 'currentColor', 'fill-opacity': '0.24' }),
  h('path', {
    d: 'M18.2 18.8V6.2M15.4 9L18.2 6.2L21 9',
    stroke: 'currentColor',
    'stroke-width': '1.8',
    'stroke-linecap': 'round',
    'stroke-linejoin': 'round',
  }),
])

/** 七类模型默认图标映射(每类图形与色系均独立区分) */
export const MODEL_TYPE_DEFAULT_ICONS: Record<ModelType, Component> = {
  llm: ModelIconLlm,
  multimodal: ModelIconMultimodal,
  image: ModelIconImage,
  tts: ModelIconTts,
  stt: ModelIconStt,
  embedding: ModelIconEmbedding,
  rerank: ModelIconRerank,
}
