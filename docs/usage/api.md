# API 接入

[文档目录](../README.md) · [部署指南](deployment.md) · [开发指南](../development/README.md)

调用前请先完成[模型部署并创建 API Key](../../README.md#快速开始)。

网关提供以下接口。同一别名下的端点按协议族和分流策略选择，网关不按 `model_type` 或端点声明的 `operations` 筛选，也不根据请求路径识别各端点是否支持该操作；上游能力由上游响应决定。

| 协议 / 能力 | 方法 | 路径 |
| --- | --- | --- |
| OpenAI Chat Completions | `POST` | `/v1/chat/completions` |
| OpenAI Responses | `POST` | `/v1/responses` |
| OpenAI Embeddings | `POST` | `/v1/embeddings` |
| 图像生成 | `POST` | `/v1/images/generations` |
| 图生图 | `POST` | `/v1/images/edits` |
| 语音合成 | `POST` | `/v1/audio/speech` |
| 音频转写 | `POST` | `/v1/audio/transcriptions` |
| 音频翻译为英文 | `POST` | `/v1/audio/translations` |
| 列出音色 | `GET` | `/v1/audio/voices` |
| 注册音色 | `POST` | `/v1/audio/voices` |
| 删除已注册音色 | `DELETE` | `/v1/audio/voices/{id}` |
| OpenAI 模型列表 | `GET` | `/v1/models` |
| Anthropic Messages | `POST` | `/v1/messages` |
| Anthropic Token 计数 | `POST` | `/v1/messages/count_tokens` |
| Rerank | `POST` | `/v1/rerank` |

## 鉴权与模型选择

以下示例使用 Docker 配置模板中的网关端口 `18090`，本地开发网关默认端口为 `8090`。将网关地址和 API Key 替换为实际值，`model` 使用**已发布的模型别名**。

```bash
export LLMPOD_BASE_URL="http://127.0.0.1:18090"
export LLMPOD_API_KEY="<your-api-key>"

# 查看当前 API Key 可访问的已发布模型
curl --fail-with-body "$LLMPOD_BASE_URL/v1/models" \
  -H "Authorization: Bearer $LLMPOD_API_KEY"

# 将 model 替换为上一步返回的模型 id
curl --fail-with-body "$LLMPOD_BASE_URL/v1/chat/completions" \
  -H "Authorization: Bearer $LLMPOD_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "<model-alias>",
    "messages": [{"role": "user", "content": "你好，请介绍一下自己。"}],
    "stream": false
  }'
```

使用 OpenAI 协议的 SDK 时，将 `base_url` 设置为网关地址加 `/v1`，并传入 LLMPod API Key。

## 图片与语音

完整的请求字段、流式事件、错误码、管理端转发限制及定价见[多模态网关 API 对接文档](../development/multimodal-gateway.md)。

以下命令沿用上面的环境变量，可在任意工作目录执行。替换模型别名，并在当前目录准备好示例中用到的文件。网关按接口限制**整个请求体**，包括表单边界、文本字段和文件。JSON 内嵌图片按 base64 编码后的体积计算。超限返回 HTTP 413 和 `body_too_large`。

| 接口 | 默认上限 | 环境变量（字节） |
| --- | ---: | --- |
| 图片编辑 `/v1/images/edits`，包括 JSON 和 multipart | 64 MiB | `LLMPOD_PROXY_MAX_IMAGE_EDIT_BODY_BYTES` |
| 音频转写、翻译和音色注册 | 32 MiB | `LLMPOD_PROXY_MAX_AUDIO_BODY_BYTES` |
| 其他推理请求，包括文生图和语音合成 | 10 MiB | `LLMPOD_PROXY_MAX_BODY_BYTES` |

三个上限独立生效。升级已有部署时，原来的通用上限只适用于第三行。若入口还有反向代理，请同步检查其上传限制。

| 操作 | 请求 | 响应与限制 |
| --- | --- | --- |
| 生成图片 | JSON，传 `model`、`prompt`，可指定 `n`、`size` | `n` 为正整数，默认 1。常见响应为 `data[].b64_json` 或 `data[].url`。单次响应上限 32 MiB，超出返回 502，已开始的 SSE 流以 `error` 事件结束 |
| 编辑图片（图生图） | multipart，传 `model`、`prompt`、`image`，多图可重复传 `image[]`，可选 `mask` | 也接受 JSON 的 `images` 数组，可内嵌 base64 data URL。远程 URL 引用默认关闭，不支持 `file_id`。单次响应上限同上 |
| 合成语音 | JSON，传 `model`、`input`，可指定 `voice`、`response_format`、`speed` | 通常返回音频字节。支持流式输出的引擎可用 `stream_format` 选择 `audio` 或 `sse` |
| 转写或翻译 | multipart，传 `model` 和恰好一个 `file` 文件，转写可指定 `language` | 按 `response_format` 返回 JSON 或文本。翻译接口输出英文 |

```bash
# 生成一张图片
curl --fail-with-body "$LLMPOD_BASE_URL/v1/images/generations" \
  -H "Authorization: Bearer $LLMPOD_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"model":"<image-alias>","prompt":"雨后的山谷","n":1,"size":"1024x1024"}' > out.json

# 把返回的 base64 解成图片文件（需要 jq）
jq -r '.data[0].b64_json' out.json | base64 -d > out.png

# 编辑图片，多图时重复传 -F 'image[]=@文件名'
curl --fail-with-body "$LLMPOD_BASE_URL/v1/images/edits" \
  -H "Authorization: Bearer $LLMPOD_API_KEY" \
  --form-string 'model=<image-alias>' --form-string 'prompt=把背景改为雪山' \
  -F 'image=@source.png'

# 上传本地音频进行转写
curl --fail-with-body "$LLMPOD_BASE_URL/v1/audio/transcriptions" \
  -H "Authorization: Bearer $LLMPOD_API_KEY" \
  --form-string 'model=<stt-alias>' -F 'file=@sample.wav' -F 'response_format=json'

# 将音频翻译为英文，返回纯文本
curl --fail-with-body "$LLMPOD_BASE_URL/v1/audio/translations" \
  -H "Authorization: Bearer $LLMPOD_API_KEY" \
  --form-string 'model=<stt-alias>' -F 'file=@sample.wav' -F 'response_format=text'
```

### Whisper 转写与翻译

先用 `response_format=json` 且不传 `prompt` 建立对照。Whisper 会把 `prompt` 当作前文，适合提供上一段录音的文字或相关专名。随意填写数字可能导致漏句。需要翻译为英文时，选择支持翻译的多语言模型。

本地 vLLM 的流式调用建议用 `stream=true` 和 `response_format=json`。需要分段时间戳时关闭流式，选择 `verbose_json`。详细格式会改变 Whisper 的解码方式，文本可能与普通 JSON 有差异，长音频请核对首尾是否完整。

### 图片计费

生成和编辑均按最长边匹配路由的 `image_tiers`。指定具体尺寸时按请求尺寸预扣和结算。使用 `size=auto`、省略尺寸或尺寸无法解析时，先按最高单价乘以请求张数 `n` 冻结额度，再按每张终图的尺寸结算，最多计 `n` 张。差额解冻。没有覆盖对应尺寸的价格档时，该图不计费。

网关优先取单张图片的 `size`，其次取响应或完成事件的 `size`，再尝试读取 PNG、JPEG、WebP 或 GIF 文件头。网关不会下载结果 URL。仍无法确定的图片按最长边 1024 像素估算，并在请求日志标记 `usage_estimated=true`。

### 流式生图

上游支持 [OpenAI Image API 流式生成](https://developers.openai.com/zh-Hans/api/docs/guides/image-generation?generate-images-api=image&streaming-api=image) 时，可在同一生成接口设置 `stream: true` 和 `partial_images`。后者取 0 到 3，表示希望收到的预览张数，实际可能更少。设为 0 时只返回终图。

```bash
curl -N --fail-with-body "$LLMPOD_BASE_URL/v1/images/generations" \
  -H "Authorization: Bearer $LLMPOD_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"model":"<image-alias>","prompt":"雨后的山谷","stream":true,"partial_images":2}'
```

当响应为 `text/event-stream` 时，SSE 事件的 `data` 为 JSON。`image_generation.partial_image` 表示预览，`image_generation.completed` 表示终图。网关按交付的终图计张，预览不计张。如果上游忽略流式参数并返回整包 JSON 或文件，网关会按实际格式返回，以响应的 `Content-Type` 为准。

## 注册与使用音色

自定义音色按 API Key 隔离。使用支持音色注册的语音合成模型，上传有权使用的样本。同一 Key 下音色名须唯一，网关会去掉首尾空白并转换为小写。注册成功返回 `{"id":"voice_…","name":"demo"}`。试听需要用同一 Key 和模型另发一次合成请求，使用返回的 `id` 作为 `voice`。

```bash
curl --fail-with-body "$LLMPOD_BASE_URL/v1/audio/voices" \
  -H "Authorization: Bearer $LLMPOD_API_KEY" \
  --form-string 'model=<tts-alias>' -F 'name=demo' -F 'audio_sample=@sample.wav'

# 将 <voice-id> 替换为注册返回的 id，输出到当前目录
curl --fail-with-body "$LLMPOD_BASE_URL/v1/audio/speech" \
  -H "Authorization: Bearer $LLMPOD_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"model":"<tts-alias>","input":"你好，欢迎试听。","voice":"<voice-id>","response_format":"wav"}' \
  -o preview.wav
```

`GET /v1/audio/voices` 在 `uploaded_voices` 中返回当前 Key 注册的全部音色。合成前请带上 `?model=<tts-alias>` 查询，此时 `uploaded_voices` 仅返回该模型可用的自定义音色，`voices` 返回候选端点共同支持的预置音色。使用自定义音色时传 `id`，使用预置音色时传音色名。

```bash
curl --fail-with-body -G "$LLMPOD_BASE_URL/v1/audio/voices" \
  -H "Authorization: Bearer $LLMPOD_API_KEY" \
  --data-urlencode 'model=<tts-alias>'
```

删除已注册音色时，将 `<voice-id>` 替换为该音色的 `id`。成功返回 `{"success":true}`。

```bash
curl --fail-with-body -X DELETE "$LLMPOD_BASE_URL/v1/audio/voices/<voice-id>" \
  -H "Authorization: Bearer $LLMPOD_API_KEY"
```
