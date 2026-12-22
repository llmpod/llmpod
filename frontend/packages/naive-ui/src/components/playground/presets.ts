/** 预设模版:点击后写入 system prompt。 */
export interface PlaygroundPreset {
  label: string
  prompt: string
}

export const PLAYGROUND_PRESETS: PlaygroundPreset[] = [
  {
    label: '通用对话',
    prompt: '你是一个乐于助人的 AI 助手,回答简洁、准确、友好。',
  },
  {
    label: '代码',
    prompt:
      '你是一名资深程序员,擅长编写和讲解代码。回答时优先给出可运行的代码示例,并附上简要说明。',
  },
  {
    label: '翻译',
    prompt:
      '你是一名专业翻译,请在中文与英文之间互译:输入中文则翻译成英文,输入英文则翻译成中文,只输出译文,保持原文语气与格式。',
  },
  {
    label: '摘要',
    prompt: '你擅长内容摘要,请提炼用户输入的核心要点,用简洁的分点列表输出。',
  },
  {
    label: '创意',
    prompt: '你是一名创意写作助手,思维活跃,擅长头脑风暴、文案创作与故事构思,回答富有想象力。',
  },
]

/** 图像调试冒烟测试用例(按模型能力验收维度归类,用于单行轻量测试 Chips 与「填入测试用例」)。 */
export interface PlaygroundImagePreset {
  title: string
  tag: string
  aspectRatio: string
  prompt: string
}

export const PLAYGROUND_IMAGE_PRESETS: PlaygroundImagePreset[] = [
  {
    title: '人像细节',
    tag: '人像细节',
    aspectRatio: '9:16',
    prompt:
      '影棚中景人像特写，亚洲年轻女性工程师自然微笑，清晰真实的皮肤纹理、发丝细节与眼神光，柔光箱 45 度侧逆光，浅景深 85mm 定焦摄影',
  },
  {
    title: '中文文字渲染',
    tag: '中文文字渲染',
    aspectRatio: '16:9',
    prompt:
      '现代科技峰会主视觉海报，深蓝灰极简几何背景，画面中央清晰醒目的无衬线中文大字“企业级大模型推理平台”，下方小字“低延迟 · 高吞吐 · 弹性部署”，字体工整无错别字',
  },
  {
    title: '复杂光影',
    tag: '复杂光影',
    aspectRatio: '16:9',
    prompt:
      '黄昏时分的现代玻璃幕墙实验室中庭，斜射暖金色夕阳与室内冷白照明交错，透明玻璃与拉丝金属表面呈现精确折射与倒影层次，高动态范围实景摄影',
  },
  {
    title: '产品白底图',
    tag: '产品白底图',
    aspectRatio: '1:1',
    prompt:
      '哑光阳极氧化铝材质极简蓝牙音箱，45 度商业产品视角，纯净 #FFFFFF 无缝白底棚拍，精准轮廓边缘与底部柔和自然接触阴影，高清工业产品主图',
  },
]

/** 视频调试冒烟测试用例(按模型能力验收维度归类,用于单行轻量测试 Chips 与「填入测试用例」)。 */
export interface PlaygroundVideoPreset {
  title: string
  tag: string
  aspectRatio: string
  duration: number
  prompt: string
}

export const PLAYGROUND_VIDEO_PRESETS: PlaygroundVideoPreset[] = [
  {
    title: '航拍大场景',
    tag: '航拍大场景',
    aspectRatio: '16:9',
    duration: 5,
    prompt:
      '无人机高空平稳航拍掠过清晨雪山脊线与辽阔翻涌云海，远景山脉轮廓稳定连续，柔和金色晨光逐渐照亮峰顶，自然写实纪录片画质',
  },
  {
    title: '高速运镜',
    tag: '高速运镜',
    aspectRatio: '16:9',
    duration: 5,
    prompt:
      '低机位高速跟拍一辆银色新能源跑车驶过雨后城市高架桥，镜头平滑推进并绕车头半周，湿润路面反射车灯与高楼霓虹，主体边缘清晰无拖影畸变',
  },
  {
    title: '微距细节',
    tag: '微距细节',
    aspectRatio: '9:16',
    duration: 5,
    prompt:
      '超微距慢动作固定机位，清晨翠绿叶片表面的晶莹露珠在重力作用下缓缓汇聚滑落，焦平面细腻过渡，阳光折射出清晰液滴高光与叶脉纹理',
  },
  {
    title: '复杂物理动态',
    tag: '复杂物理动态',
    aspectRatio: '16:9',
    duration: 8,
    prompt:
      '高速摄影机拍摄透明玻璃杯中倒入冰镇苏打水与冰块的全过程，水花四溅、气泡不断上升破裂，流体动力学运动轨迹自然连贯，柔和棚拍背光',
  },
]

// ============================================================
// 语音调试预设数据(语种 / 冒烟测试用例 / 音色描述特征标签)
// ============================================================

/** 语音识别语种选项。 */
export const PLAYGROUND_AUDIO_LANGUAGES: readonly { label: string; value: string }[] = [
  { label: '自动检测', value: 'auto' },
  { label: '中文 (zh)', value: 'zh' },
  { label: '英文 (en)', value: 'en' },
  { label: '粤语 (yue)', value: 'yue' },
  { label: '日语 (ja)', value: 'ja' },
  { label: '韩语 (ko)', value: 'ko' },
  { label: '法语 (fr)', value: 'fr' },
  { label: '德语 (de)', value: 'de' },
  { label: '西班牙语 (es)', value: 'es' },
]

/** 语音合成冒烟测试用例。 */
export interface PlaygroundTtsPreset {
  title: string
  instructions?: string
  input: string
}

export const PLAYGROUND_TTS_PRESETS: PlaygroundTtsPreset[] = [
  {
    title: '新闻播报',
    instructions: '语速平稳、吐字清晰，保持专业新闻播音员的停顿节奏。',
    input:
      '各位观众大家好，欢迎收看今天的科技简报。最新一代多模态大模型推理平台已完成弹性扩容，单集群吞吐性能提升百分之四十。',
  },
  {
    title: '中英混读',
    instructions: '自然流畅的中英文切换，专有名词发音准确清晰。',
    input:
      '通过 OpenAI 兼容的 Audio API，开发者只需几行 Python 或 TypeScript 代码，即可快速接入低延迟 Streaming TTS 与 Whisper ASR 服务。',
  },
  {
    title: '智能客服',
    instructions: '亲切温和、带一点微笑感，语速适中不急躁。',
    input:
      '您好，很高兴为您服务！您的 API Key 额度已刷新生效，如需进一步调整并发上限或绑定私有模型路由，请随时告诉我。',
  },
  {
    title: '有声叙事',
    instructions: '富有画面感与情绪起伏，句尾柔和收束。',
    input:
      '深秋的傍晚，细雨敲打着玻璃幕墙，远处的灯火在暮色中次第亮起，整座城市仿佛在一瞬间放慢了呼吸。',
  },
]

/** 音色设计快捷特征标签(点击可快速拼装音色描述)。 */
export const PLAYGROUND_VOICE_DESIGN_TRAITS: readonly { group: string; items: readonly string[] }[] = [
  { group: '声线', items: ['男声', '女声', '青年', '中年', '温和磁性', '清亮通透'] },
  { group: '风格', items: ['知性播客', '新闻播音', '温暖客服', '纪录片旁白', '轻松活泼', '沉稳专业'] },
  { group: '节奏', items: ['语速适中', '舒缓从容', '干练利落', '带轻微笑意'] },
]

/** 文字描述合成方式冒烟测试用例。 */
export interface PlaygroundVoiceDesignPreset {
  title: string
  voiceDescription: string
  input: string
}

export const PLAYGROUND_VOICE_DESIGN_PRESETS: PlaygroundVoiceDesignPreset[] = [
  {
    title: '知性播客女声',
    voiceDescription:
      '30岁左右知性女性声音，音色温暖通透，略带亲和笑意，吐字清晰，语速从容不迫，适合科技播客与深度访谈。',
    input:
      '欢迎来到今天的深度对谈，这一期我们一起来聊聊，当语音交互进入百毫秒级实时时代，人机协作会发生哪些意想不到的变化。',
  },
  {
    title: '磁性纪录片男声',
    voiceDescription:
      '35岁以上低沉磁性男声，胸腔共鸣厚实，情绪克制而富有张力，停顿富有节奏感，适合自然纪录片与品牌宣传片旁白。',
    input:
      '在海拔四千五百米的冰川边缘，风雪雕刻了亿万年的沉默，而每一缕晨光，都在为这片土地重新书写时间的刻度。',
  },
  {
    title: '元气客服助理',
    voiceDescription:
      '22岁青年女声，音色明亮清脆、富有朝气，语调上扬友好，发音标准干脆，适合智能语音助手与产品引导。',
    input:
      '你好呀！我已经帮你整理好了本周的模型调用账单和延迟统计，需要我现在为你逐项播报重点数据吗？',
  },
  {
    title: '双语演讲男声',
    voiceDescription:
      'Confident male keynote speaker in his early 30s, crisp articulation, warm baritone resonance, steady energetic pacing suitable for product launches.',
    input:
      'Welcome to the LLMPod Audio Studio. With unified voice design and realtime streaming, every application can speak with its own signature voice.',
  },
]

// ============================================================
// 向量调试 / 重排调试示例数据
// ============================================================

/** 向量调试默认示例文本(一行一条)。 */
export const PLAYGROUND_EMBEDDING_EXAMPLE =
  '今天天气怎么样\n帮我写一段产品介绍\n如何学习向量检索'

/** 向量调试多场景冒烟预设。 */
export interface PlaygroundEmbeddingPreset {
  title: string
  input: string
}

export const PLAYGROUND_EMBEDDING_PRESETS: PlaygroundEmbeddingPreset[] = [
  {
    title: '语义相似对照',
    input: [
      '如何学习向量检索与语义搜索',
      '向量数据库与 Embedding 入门实践指南',
      '今天下午海风很舒服，适合去江边散步',
    ].join('\n'),
  },
  {
    title: '中英跨语言',
    input: [
      '企业级大模型推理网关支持弹性扩缩容与多模型路由',
      'Enterprise LLM inference gateway with elastic autoscaling and routing',
      '周末露营需要准备哪些轻量化装备',
    ].join('\n'),
  },
  {
    title: '批量短句',
    input: PLAYGROUND_EMBEDDING_EXAMPLE,
  },
]

/** 重排调试默认示例查询与候选文档。 */
export const PLAYGROUND_RERANK_EXAMPLE = {
  query: '如何学习向量检索',
  documents: [
    '向量检索是通过将文本转化为向量，在向量数据库中查找最相似结果的技术。',
    '今天天气晴朗，适合出门散步。',
    '学习向量检索可以先理解 Embedding 原理，再实践相似度计算与召回排序。',
    '机器学习入门需要掌握线性代数和概率论基础。',
  ].join('\n'),
} as const

/** 重排调试多场景冒烟预设。 */
export interface PlaygroundRerankPreset {
  title: string
  query: string
  documents: string
}

export const PLAYGROUND_RERANK_PRESETS: PlaygroundRerankPreset[] = [
  {
    title: '技术文档检索',
    query: PLAYGROUND_RERANK_EXAMPLE.query,
    documents: PLAYGROUND_RERANK_EXAMPLE.documents,
  },
  {
    title: '含噪声干扰',
    query: '大模型推理网关如何做租户限流与配额控制',
    documents: [
      '前端开发常用 Vitest 进行单元测试与组件行为校验。',
      '对象存储适合存放静态图片、音频和离线备份文件。',
      '模型上线前建议通过压力测试评估首字延迟 TTFT 与吞吐上限。',
      'API 网关可基于租户 API Key 配置 RPM/TPM 速率限制与月度 Token 配额，超限时返回 429 错误。',
    ].join('\n'),
  },
  {
    title: '中英跨语言',
    query: 'How does KV cache speed up LLM decoding?',
    documents: [
      '注意力机制中的 KV Cache 通过缓存历史 Token 的键值矩阵，避免自回归解码阶段重复计算，大幅降低延迟。',
      'A relational database stores structured data in tables with primary keys.',
      'Continuous batching improves GPU utilization by dynamically scheduling incoming requests.',
      'Caching key and value tensors across decoding steps cuts redundant attention FLOPs linearly.',
    ].join('\n'),
  },
]

