# 在线调试与多模态网关对接清单

2026-12-15 核对。网关基线为 `b0016e29` 和 `c5856b8c`，含本次上传限额和自动尺寸计费调整，前端基线为 `origin/image` 的 `705364ef`。完整调用示例见 [API 接入](../usage/api.md)。

**结论**　当前可见的五项多模态功能中，文生图、文件或录音转写、语音合成可直接对接已配置的端点。音色设计、音色复刻调用的两个 POST 路径均返回 405。Realtime 已从本期范围删除，普通录音上传与 HTTP 流式响应继续保留。

## 网关与前端逐项对照

本期新增 5 个推理操作和 3 个音色管理接口。表中路径均相对网关的 `/v1`，状态码来自本地模拟上游联调。前端的实际请求以 `frontend/packages/naive-ui/src/components/playground/` 下的 `*-sender.ts` 为准。

| 前端功能 | 方法与路径 | 端点 operations | 对接结果 |
| --- | --- | --- | --- |
| 文本对话（已有） | `POST /chat/completions` | `openai.chat` | 200。执行非流式用例，前端也支持 SSE |
| 文生图 | `POST /images/generations` | `openai.images_generations` | 200。网关支持整包和 SSE。当前页面只读 JSON 的 `data[].b64_json` 或 `url` |
| 图生图（入口隐藏） | `POST /images/edits` | `openai.images_edits` | 200。发送器用 multipart 传 `image` 文件和 `prompt` 等，单图路径已通 |
| 语音识别 | `POST /audio/transcriptions` | `openai.audio_transcriptions` | 200。multipart 传 `model` 和一个 `file`。默认 `verbose_json`，请求 `timestamp_granularities[]=segment`，也能读纯文本 |
| 语音合成 | `POST /audio/speech` | `openai.audio_speech` | 200。JSON 传 `model/input/voice/response_format/speed` 等。页面整包读取音频，未消费 SSE |
| 音频翻译 | `POST /audio/translations` | `openai.audio_translations` | 网关有，前端无入口。按转写表单上传，目标语言为英语 |
| 音色设计 | `POST /audio/voices/design` | 无此操作 | 405。改用下方的注册与试听流程，文字建声依赖上游 |
| 音色复刻 | `POST /audio/voices/clone` | 无此操作 | 405。改用下方的注册与试听流程，样本字段改为 `audio_sample` |
| 注册音色 | `POST /audio/voices` | 选用 `openai.audio_speech` 端点 | 200。前端尚未调用。成功仅返回 `id/name` |
| 查询音色 | `GET /audio/voices?model=别名` | 带模型时选用 `openai.audio_speech` 端点 | 200。返回预置 `voices` 与当前 Key 的 `uploaded_voices`，前端目前用静态预设与会话内记录 |
| 删除音色 | `DELETE /audio/voices/{id}` | 按注册记录定位 | 直连网关 200。前端尚未调用，管理端调试转发不支持 DELETE |
| 视频生成（入口隐藏） | `POST /videos`、`GET /videos/{id}`、`GET /videos/{id}/content?variant=video` | 无 | 网关未提供创建、轮询和下载接口，保持隐藏 |

`b0016e29` 已经移除语音 WebSocket。迁移 `0029_retire_realtime` 清理旧操作声明，保留历史对账数据。前端需同步删除实时转录页、搜索词、客户端、代码示例与类型，旧的 `realtime` 页面记忆应回退到可用子页。管理大屏的 `/api/v1/admin/dashboard/realtime` 是独立接口。

### 生图预览与终图

用 OpenAI Python SDK 2.45.0 请求本地网关，`stream=True, partial_images=2` 已传到模拟上游。上游等待客户端收到首张预览后继续发送，客户端依次收到两次 `image_generation.partial_image` 和一次 `image_generation.completed`。实际预览能力取决于上游模型，见 [流式生图](../usage/api.md#流式生图)。

`origin/image` 的 `image-sender.ts` 没有发送这两个参数，`shared/media-utils.ts` 的 `fetchOpenAIJson` 直接调用 `response.json()`。页面若要展示预览，需按响应类型分别处理 SSE 和整包 JSON。预览事件更新当前画面，终图事件才写入成品列表。此功能使用 HTTP SSE，与语音 Realtime 的移除相互独立。

## 先确认端点能被选中

1. **登记上游。** `POST /api/v1/admin/endpoints` 在每个 `models[]` 项内指定 `operations`。省略时 OpenAI 端点默认只有 `openai.chat`。在 `origin/image` 中，`EndpointForm.vue` 隐藏了“支持操作”，`components/endpoint/useStore.ts` 的 `normalizeModels` 只保留上游名和展示名，编辑也未提交操作。用管理 API 登记或修正，随后再发布。当前内置部署适配器的 `supported_categories` 尚未声明 `image/stt/tts`，可先用外部端点联调。
2. **检查探测。** `c5856b8c` 按首个声明操作探测。批量登记仅对第一个模型执行推理探测，其余核对上游模型清单。只声明上游实际支持的操作。存量外部端点可通过 `POST /api/v1/admin/endpoints/{id}/update` 提交完整 `operations` 数组。
3. **发布模型。** 在 `/api/v1/admin/publishes` 绑定端点，选择 `image`、`stt` 或 `tts` 并发布。前端按 `model_type` 分页，网关按 `operations` 选端点。若模型可选但返回 503 `no_available_endpoint`，先核对两者以及绑定启用状态。网关请求的 `model` 填发布别名。
4. **核对定价。** 发布接口支持 `image_tiers`（按最长边分档，自动尺寸按最高单价预扣、按终图逐张结算，最多 `n` 张）和 `stt_price_per_second`（转写及翻译按时长计费），合成沿用输入与输出 token 单价。前端发布表单未配置前两项。收费前应核对实际路由定价和日志，图片未匹配价格档、转写无法确定时长时不扣费。

以下为外部端点登记请求体示例，假设同一服务的识别模型同时支持转写和翻译。

```json
{
  "protocol": "openai",
  "api_base": "https://engine.example.com/v1",
  "models": [
    {
      "served_model": "speech-recognizer",
      "operations": ["openai.audio_transcriptions", "openai.audio_translations"]
    }
  ]
}
```

## 音色设计和复刻如何改接

两个旧路径都落在 `/audio/voices/{id}` 的路径形状上，那里只接受 DELETE，所以 POST 返回 405。只改 URL 仍会缺少正确的建声参数和试听结果。

1. 在 `audio-sender.ts` 中统一调用 `POST /audio/voices`。设计使用 JSON，例如 `{"model":"tts-alias","name":"demo","type":"prompt","prompt":"低沉舒缓的男声"}`，把 `voice_description` 映射到 `prompt`。网关把标量转为表单提交，实际引擎须支持文字建声。复刻用 multipart 传 `model`、`name` 和 `audio_sample`。参考文本、降噪等扩展参数须逐个验证上游支持情况。
2. 保存注册响应的 `id` 和 `name`。有试听文本时再调用 `POST /audio/speech`，传相同的模型别名、`voice: id`、`input: previewText` 及所选输出格式。试听是独立合成请求，按合成规则计费。试听失败时保留注册结果，只重试合成，避免同一 Key 重名注册返回 409。同步修改 `shared/code-snippets.ts` 及测试。
3. 自定义音色归属 API Key，合成时限定在注册部署或外部端点。切换 Key 后清理旧选项并重载列表。删除本地生成记录不会注销网关音色。管理端调试使用共享平台 Key，不能据此判断不同管理员的个人音色归属。

## 自动尺寸对账

请求日志的 `image_size` 保留请求原值，未传时为空。`image_size_tier` 记录实际命中档的最长边上界，跨档、无上界或未命中时为空。自动尺寸的租户钱包结算元数据 `image_sizes` 记录各尺寸的张数，空字符串键表示缺失尺寸，按最长边 1024 估算。预览帧、重复编号的终图不重复计费。

## 两端调用差异与验收

| 检查项 | 实际行为与建议 |
| --- | --- |
| 租户端 | 从 `GET /api/v1/proxy-endpoint` 读取 `base_url` 并补一次 `/v1`，使用选中的 Bearer API Key。模型下拉来自 `/api/v1/tenant/models`，还须满足选中 Key 的模型授权 |
| 管理端 | 登录令牌请求 `/api/v1/admin/inference/{path}`，服务端换平台 Key 并补 `/v1`。转发支持 GET、POST 和 multipart，但丢弃查询串，导致音色列表缺少预置项。若接入完整音色管理，需透传 `model` 并支持音色删除 |
| 上传体积 | 前端音频上限 25 MiB，参考图上限 10 MiB。管理端分块转发上传内容。网关默认整包上限为图片编辑 64 MiB，转写、翻译、音色注册 32 MiB，其他推理请求 10 MiB。表单边界和编码开销计入总量 |
| 响应与调试 | 跨源时现有 CORS 未暴露 `x-request-id`，浏览器脚本可能读不到请求号。用真实引擎确认图片 JSON 格式、`quality/seed/guidance_scale`、转写时间戳、TTS 的 `alloy` 预设及所选音频编码 |

**验证范围**　使用两个前端发送路径请求本地网关，管理端经过实际转发路由。数据库、Redis、管理登录与上游引擎使用测试替身。已验证两端表中五个直接调用、两个 405、上传超限，以及直连网关的样本注册、列举、按 ID 合成和删除。未验证实际部署的推理效果、浏览器跨域环境或真实扣费。
