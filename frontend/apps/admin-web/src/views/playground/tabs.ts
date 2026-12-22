import type { SubTab } from '@repo/naive-ui'

/** 在线调试页子工坊全局搜索声明:点击直达对应 ?tab= */
export const searchTabs: SubTab[] = [
  {
    label: '图像生成调试',
    tab: 'image',
    keywords: ['image', '生图', '文生图', '画图', '图生图', '图片编辑'],
  },
  {
    label: '语音调试',
    tab: 'audio',
    keywords: [
      'audio',
      'voice',
      'speech',
      'stt',
      'tts',
      'asr',
      '语音',
      '语音识别',
      '语音合成',
      '语音翻译',
      '音色设计',
      '音色复刻',
      '音色上传',
      '音色管理',
      '参考音频',
    ],
  },
  {
    label: '向量调试',
    tab: 'embedding',
    keywords: ['embedding', 'embeddings', '向量', '向量调试', '嵌入', '文本向量'],
  },
  {
    label: '重排调试',
    tab: 'rerank',
    keywords: ['rerank', 'reranker', '重排', '重排调试', '相关性排序', '文档重排'],
  },
]
