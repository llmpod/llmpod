# 多模态网关 API 对接文档

[文档目录](../README.md) · [curl 调用示例](../usage/api.md#图片与语音) · [推理接口](#推理请求与响应) · [音色管理](#音色管理) · [端点与发布](#端点与发布) · [计量与日志](#计量与日志) · [网关错误](#网关错误)

2026-12-15 更新。本期提供 5 个推理操作和 3 个音色管理接口，使用 HTTP，流式响应支持 SSE 或音频字节流。无 Realtime WebSocket、视频生成或 Files API。

## 接口一览

| 方法与网关路径 | 模型类别 `model_type` | 网关操作标识 `operation` | 请求 | 成功响应 |
| --- | --- | --- | --- | --- |
| `POST /v1/images/generations` | `image` | `openai.images_generations` | JSON | 图片 JSON、文件或 SSE |
| `POST /v1/images/edits` | `image` | `openai.images_edits` | multipart 或 JSON | 同图片生成 |
| `POST /v1/audio/speech` | `tts` | `openai.audio_speech` | JSON | 音频文件、音频流或 SSE |
| `POST /v1/audio/transcriptions` | `stt` | `openai.audio_transcriptions` | multipart | JSON、文本、字幕或 SSE |
| `POST /v1/audio/translations` | `stt` | `openai.audio_translations` | multipart | 同转写，目标语言为英语 |
| `POST /v1/audio/voices` | `tts` | 复用 `openai.audio_speech` | multipart 或 JSON | `{id, name}` |
| `GET /v1/audio/voices` | `tts` | 带 `model` 时复用 `openai.audio_speech` | 可选查询参数 `model` | `{voices, uploaded_voices}` |
| `DELETE /v1/audio/voices/{id}` | — | 按注册记录定位 | 路径参数 `id` | `{"success":true}` |

## 地址、鉴权与模型

| 入口 | 请求约定 | 响应约定 |
| --- | --- | --- |
| 控制面 `/api/v1/…` | `Authorization: Bearer <登录令牌>`，按平台或租户权限访问 | 成功为 `{"code":200,"message":"success","data":…}`，错误含 `code`、`message`、`data`、`error_code` |
| 直连网关 | `GET /api/v1/proxy-endpoint` 返回 `data.base_url`，拼接上表路径，保留一个 `/v1`。网关鉴权为 `Authorization: Bearer <API Key>` | 直接返回上表结果。网关为这 8 个接口设置 `x-request-id` 响应头，默认 CORS 未向跨源脚本暴露此头 |
| 管理端调试转发 | 登录令牌，需 `platform:inference_debug:exec`。以 `/api/v1/admin/inference/` 替换 `/v1/`，如 `POST /api/v1/admin/inference/audio/speech` | 通过控制面鉴权后透传网关状态码和响应体，支持 multipart 和流式响应。登录或权限错误仍为控制面格式 |

管理端转发支持 GET、POST 并保留查询参数。DELETE 仅开放给 `/audio/voices/{id}`。转发使用共享平台 Key，音色归该 Key，调用不扣租户钱包余额。

上表中所有网关 POST 的 `model` 均为**已发布的模型别名**（路由 `name`）。以下接口的可见范围不同。

| 查询 | 结果 |
| --- | --- |
| `GET /api/v1/admin/models-market` | `data[]` 为全部路由，含下架项，提供 `name`、`model_type`、`status` 和定价 |
| `GET /api/v1/tenant/models` | `data[]` 为已发布且未被本租户封禁的路由，含类别和定价，未按某个 Key 过滤 |
| `GET /v1/models` | `data[].id` 为当前 API Key 可见的别名，含 Key 授权过滤，不返回类别、定价或 `operations` |

`model_type` 表示类别。请求路径决定网关操作和计费方式。发布别名决定可用的绑定，绑定和端点均须启用，端点须健康且与请求协议族相同。模型可见但没有可用端点时返回 `503 no_available_endpoint`。

**所有端点按协议族和发布的分流策略选择。** 网关不按 `model_type` 或端点的 `operations` 筛选端点，本地部署和外部供应商都一样。即使历史记录或引擎能力声明只有 `openai.chat` 或 `openai.images_generations`，同一发布下的 OpenAI 端点也可以收到生图、语音等 OpenAI 请求；上游是否支持该操作由上游响应决定。

例如，`image1` 发布为 `image2` 后，调用 `POST /v1/images/generations` 传 `model:"image2"`，网关向该上游发送 `model:"image1"`。若同一别名绑定了多个同协议供应商，网关按优先级、会话亲和与权重选路。

**混合绑定对话、生图、语音模型时，无法保证按 URL 选中支持该功能的供应商。** 例如，`default` 下的语音合成请求可能先发给对话模型，收到上游错误后再按发布的失败切换策略尝试其他模型。同一请求的内容可能发送给多个供应商。

## 推理请求与响应

JSON 使用 `application/json`，multipart 使用带 `boundary` 的 `multipart/form-data`。下列请求字段按常用上游协议列出，模型支持的格式、尺寸、音色和扩展参数由上游决定。

**默认请求体上限**为图片编辑 64 MiB，转写、翻译和音色注册 32 MiB，图片生成和语音合成 10 MiB。按整个请求体计算，含表单边界、文本和编码后的 base64。部署可[分别调整上限](../usage/api.md#图片与语音)。表单中以 `[]` 结尾的文本字段可重复，其他同名文本字段取最后一个值。

### 图片生成与编辑

`POST /v1/images/generations` 使用 JSON，传 `model` 和生成提示词 `prompt`。

```json
{"model":"image2","prompt":"雨后的山谷","size":"1024x1024","n":1}
```

编辑请求（`POST /v1/images/edits`）同样传 `model`、`prompt`，另提供原图和可选遮罩。

| 编码 | 原图 | 遮罩 `mask` |
| --- | --- | --- |
| multipart | 单图文件字段 `image`，多图重复文件字段 `image[]` | 单个文件 |
| JSON | `images` 数组，元素为 `{"image_url":"data:image/png;base64,…"}` 或引用字符串，也兼容 `image` 单值 | 单个 base64 data URL，可用 `image_url` 对象包裹 |

远程 HTTP(S) 引用默认关闭。开启后，JSON 使用 `images` 中的引用，multipart 使用文本字段 `url` 或 `url[]`，由引擎取图，受部署域名白名单限制。JSON 顶层 `url`、`url[]`、远程遮罩和 `file_id` 均不支持。

两接口均可传 `n`（正整数，默认 1）、`size`（如 `1024x768` 或 `auto`）、`stream`。上游支持预览时可传 `stream:true` 和 `partial_images`。即使请求了流式输出，上游也可能返回整包，以响应 `Content-Type` 为准。

| 响应 | 内容 |
| --- | --- |
| JSON | `data[]` 中的每张图片含 `b64_json` 或 `url`，可带 `size`。网关会剔除上游回传的 `data[].file_path`（容器内路径） |
| 文件 | 单图或 ZIP 字节，上游提供的 `Content-Disposition` 随文件返回 |
| `text/event-stream` | 生成用 `image_generation.partial_image`、`image_generation.completed`，编辑用 `image_edit.partial_image`、`image_edit.completed`。预览和终图可分别出现多次。事件 JSON 可直接含 `b64_json`，也可在 `data[]` 内返回终图。兼容 `object="image.edit.chunk"` 且 `type="image"` 的终图。单独的 `[DONE]` 不代表已交付图片 |

图片响应体按解压后的字节累计，上限 32 MiB。超限时停止读取上游，返回 HTTP 502（`bad_gateway`）。若 SSE 已开始发送，则发送 `error` 事件并结束流。

### 语音合成

`POST /v1/audio/speech` 传 `model` 和待合成文本 `input`，可选 `voice`、`response_format`、`speed`。音频编码与传输方式分别指定。

```json
{"model":"tts-demo","input":"你好，欢迎试听。","voice":"voice_0123456789ab","response_format":"wav","speed":1}
```

| 流式参数 | 响应和完成标志 |
| --- | --- |
| 省略 | 整包音频字节，常见类型为 `audio/*` 或 `application/octet-stream` |
| `stream_format:"audio"` | 直接返回音频字节流，正常读完即结束，优先于 `stream` |
| `stream_format:"sse"` 或仅 `stream:true` | `speech.audio.delta` 的 `audio`（兼容 `delta`）为 base64 音频块。`speech.audio.done` 表示完成，可带 `usage`，无 `[DONE]` 尾帧 |

`voice` 可传预置名、自定义音色 ID 或 `{"id":"voice_0123456789ab"}`，也兼容字段名 `speaker`。解析优先级为当前 Key 的自定义名称、平台 ID、上游预置名。同名自定义音色优先。省略时由上游决定默认音色。

### 转写与翻译

`POST /v1/audio/transcriptions`、`POST /v1/audio/translations` 均使用 multipart，传 `model` 和恰好一个名为 `file` 的音频文件。可选 `response_format`、`prompt`、`stream`。转写可另传 `language` 和重复的 `timestamp_granularities[]`（如 `segment`、`word`）。翻译输出英文。

| 参数 | 成功响应 |
| --- | --- |
| `response_format=json` 或 `verbose_json` | 如 `{"text":"你好","usage":{"seconds":2.5}}`。详细格式可带顶层 `duration`、`segments` 等。静音时 `text:""` 是有效结果，缺失 `text` 或值为 `null` 属无效结果 |
| `response_format=text`、`srt`、`vtt` | 纯文本或字幕内容 |
| `stream=true` | SSE。上游可返回 `choices[].delta.content`，也可返回 `transcript.text.delta`（`delta`）、`transcript.text.segment` 或 `transcript.text.done`（`text`）。网关正常完成时发送 `data: [DONE]` |

转写可配置追加 `transcript.text.*` 镜像事件，默认关闭。开启时同一段文字可能同时出现在两种事件中。翻译不追加镜像。

表中列出网关支持的形态，实际能力取决于引擎版本和模型。以本地 vLLM 0.34.0 部署的 `whisper-small` 为例。

- 在线调试同时选详细 JSON 和流式时，网关仅对本次转发使用 `json` 并移除 `timestamp_granularities[]`。返回文本增量，不含分段时间戳。直接使用普通 API Key 调用时请自行选择兼容的参数组合。
- 非流式 `text` 若收到 vLLM 的 JSON 响应，网关提取 `text` 返回纯文本，保留计量信息。该版本的 Whisper 不提供 SRT、VTT 或说话人区分，传 `word` 也不保证返回逐词时间戳。
- `prompt` 原样转发。对照测试时先不传，再传与音频相关的前文。若详细结果只含长录音的部分分段，可用普通 JSON 核对首尾内容。上游已记录[没有时间戳时丢失转写文本的问题](https://github.com/vllm-project/vllm/issues/59345)。

## 音色管理

自定义音色按 **API Key** 隔离。注册、查询、删除不产生推理费用或推理日志，注册和删除成功会记录审计。音色管理复用合成端点，实际支持的注册方式由引擎决定。

### 注册

`POST /v1/audio/voices` 要求 `model` 和 `name`。名称去除首尾空白并转小写后须为 1～255 个字符，同一 Key 下唯一，保留的引擎内部名称不可用。

- 样本注册使用 multipart，文件字段为 `audio_sample`。支持声纹向量的引擎也可使用 `speaker_embedding`。
- 文字建声使用 JSON，示例见下。网关将标量转为表单字段，不接受嵌套对象或数组。`POST /v1/audio/voices/design` 和 `POST /v1/audio/voices/clone` 均返回 405。

```json
{"model":"tts-demo","name":"Demo","type":"prompt","prompt":"语速舒缓、音调低沉"}
```

成功仅返回 `{"id":"voice_0123456789ab","name":"demo"}`。试听是独立的 [语音合成](#语音合成) 请求，使用同一 Key，将返回的 `id` 作为 `voice`。合成、重试和删除仅发往原注册端点。没有匹配端点时返回 503，预置音色仍按发布策略分流。

本地 vLLM-Omni 合成实例使用 Docker 命名卷 `llmpod-speakers-<部署ID>-<实例ID>` 保存注册音色。同节点同实例重建复用该卷，不跨节点复制。缩容或删除部署前请先删除相应音色。移除容器不会自动清理命名卷。

### 查询与删除

以下为 `GET /v1/audio/voices?model=tts-demo` 的响应示例。

```json
{
  "voices": ["alloy"],
  "uploaded_voices": [
    {"id":"voice_0123456789ab","name":"demo","created_at":"2026-12-15T08:00:00+00:00"}
  ]
}
```

- 不带 `model` 时，`uploaded_voices` 列出当前 Key 的全部注册记录，便于管理。`created_at` 为 ISO 8601 字符串或 `null`。
- 带 `model` 时，仅列出当前 Key 在该模型可用合成端点上的自定义音色。如果上游提供上传清单，还会核对音色是否仍在注册端点上。
- `voices` 是该模型各候选端点共同支持的预置音色。排除上传音色、内部名称、同名自定义音色遮蔽的预置名和本地 vLLM-Omni 的 `default` 占位符。未传 `model`、没有合成端点或部分端点查询失败时，预置音色为空。全部候选端点查询失败时返回 502（`voice_list_unavailable`）。
- `DELETE /v1/audio/voices/{id}` 使用注册返回的 ID，无请求体。成功返回 `{"success":true}`。记录不存在或不属于当前 Key 均返回 404。
- 找不到原端点时返回 503。外部端点返回 404 时，只有错误码为 `voice_not_found` 才视为已删除。删除失败或上游仍在处理时，网关会保留映射，方便重试。

## 端点与发布

以下路径相对控制面 `/api/v1/admin`。端点和发布的读写权限分别为 `platform:endpoint:read`、`platform:endpoint:update` 和 `platform:publish:read`、`platform:publish:update`。探测需要端点更新权限。

### 外部端点

| 方法与路径 | 入参和返回值 |
| --- | --- |
| `POST /endpoints` | `protocol:"openai"`、`api_base`、`models`（1～100 项），可选上游 `api_key`。每项必填 `served_model`，可选 `name`、`operations`。返回 `data[]` 端点数组 |
| `GET /endpoints` | `data[]` 含 `id`、`served_model`、`protocol`、`operations`、`enabled`、`health_status` 等，不返回上游密钥 |
| `POST /endpoints/{endpoint_id}/update` | 顶层 `operations` 为完整替换数组，省略或传 `null` 表示不改，`[]` 表示清除探测操作，改用模型清单。返回 `data` 端点对象 |
| `POST /endpoints/{endpoint_id}/delete` | 删除端点及其路由绑定 |
| `POST /endpoints/test` | 传 `endpoint_id` 复用已存配置，或直接传 `protocol`、`api_base`、`served_model` 及可选 `api_key`。顶层 `operations` 可覆盖本次探测操作，取首项 |

以下示例登记一个同时支持生成和编辑的外部模型。内置部署支持图像生成、语音转写和语音合成。图生图取决于引擎和模型架构。音频翻译可使用支持该操作的外部端点，或本地 vLLM 0.9.2 及以上版本部署的多语言 Whisper。平台对 `.en`、`turbo`、`distil-whisper` 变体只开放转写。

```json
{
  "protocol": "openai",
  "api_base": "https://engine.example.com/v1",
  "models": [
    {"served_model":"image1"}
  ]
}
```

- 外部端点省略 `operations` 时保存为 `[]`。此字段仅用于指定探测操作，不参与网关运行时候选过滤；未知操作或协议族不匹配返回 422。多模态请求与探测均按 `api_base` 拼接标准操作路径，忽略主路径字段 `path`。
- 外部端点仍有自定义音色时，更换 `api_base` 或删除端点会返回 409。请先删除相关音色。停用端点和轮换密钥仍可进行。
- 登记默认通过一次上游 `GET /models` 核对全部模型，无需发起推理。清单缺项、鉴权失败或连接失败返回 422。清单接口返回 404 或 405 时允许手动登记、更新，诊断接口仍报告该状态，但不会据此将端点标为不可用。
- 第一个模型指定了非空 `operations` 时，改为真实调用其首项，可能产生上游费用。其余模型仍共用一次清单查询。编辑连接配置或手动诊断时沿用已存探测操作。仅修改 `operations` 不触发自动探测。登记和更新可用 `skip_probe:true` 跳过自动探测。
- `/endpoints/test` 的探测结论以 HTTP 200 返回，`data` 含 `endpoint_id`、`healthy`、`url`、`status_code`、`detail`、`elapsed_ms`。上游不可达时 `status_code` 为 `null`。按已存配置和探测方式检查时，收到上游 HTTP 响应可更新端点健康状态。参数错误或本地部署端点返回 422，端点不存在返回 404。

### 发布与定价

| 方法与路径 | 入参和返回值 |
| --- | --- |
| `POST /publishes` | `name` 为唯一别名，`model_type` 见接口一览。可传 `bindings[].endpoint_id` 和定价。创建即发布，返回 `data.route` 和 `data.bindings[]` |
| `GET /publishes` | 返回 `data[].route` 和 `data[].bindings[]`，可用 `status=published` 筛选 |
| `POST /publishes/{route_id}/update` | 顶层传变更字段，返回的 `data` 直接是路由对象。定价字段省略表示不变，`null` 表示清空 |

示例中 `17` 为登记接口返回的端点 `id`。发布后，网关请求使用 `model:"image2"`。

```json
{
  "name": "image2",
  "model_type": "image",
  "bindings": [{"endpoint_id":17}],
  "image_tiers": [{"until_edge":1024,"price":"0.10"},{"price":"0.25"}]
}
```

每个绑定可设置 `priority`（默认 0，数值大的优先）、`weight`（默认 1，同优先级内分流）。推理请求由发布级 `failover_enabled`（默认 `true`）和 `failover_max_retries`（默认 2）控制失败切换。上游在响应开始前拒绝请求时，策略允许则改用其他候选的地址、密钥和模型名重试。没有可重试的候选或次数耗尽时，按最后一次失败返回[网关错误](#网关错误)。开始流式输出后不再换端，音色注册也不换端。

| 定价字段 | 适用范围和单位 |
| --- | --- |
| `image_tiers` | 生成和编辑共用，按张计价。每档只接受必填 `price`（元/张）和可选 `until_edge`（最长边像素上界，含边界，正整数 ≤ 2147483647）。省略上界或传 `null` 为无上界档。`[]` 和 `null` 均不计费 |
| `stt_price_per_second` | 转写、翻译共用，元/秒。如更新请求 `{"stt_price_per_second":"0.002500"}` |
| `input_price_per_mtok`、`output_price_per_mtok` | 语音合成沿用输入、输出单价，元/百万 token |

单价范围为 0～999999.999999，可传数字或十进制字符串。路由的按秒和按 token 单价返回十进制字符串或 `null`，`image_tiers[].price` 保留提交时的数字或字符串类型。未设置单价的项目不计费。

## 计量与日志

| 操作 | 结算规则 |
| --- | --- |
| 图片生成、编辑 | 按能容纳最长边的最小上界匹配，超出时用无上界档，无匹配则该图不计费。显式尺寸按请求尺寸计价。省略、`auto` 或无法解析时按最高单价 × `n` 预扣，按实际终图逐张结算。尺寸仍未知时按最长边 1024 估算。最多计 `n` 张，预览不计费，同编号终图只计一次 |
| 转写、翻译 | 正常完成优先用上游 `usage.seconds` 或 `duration`，缺失时按主文件解析时长，无法确定则免扣。未定价也记录时长。若本地 vLLM 的 `usage.type=duration` 且 `seconds` 恰好是主文件时长向上取整的结果，则以文件的小数秒计量，原始整数保留在 `upstream_usage`。断流或出错时，只有已输出非空文本且上游报告了时长才按该时长结算，不按完整文件补算 |
| 语音合成 | 有音频时按输入和输出 token 计价。缺少用量时可估算输入，未报告的输出按 0 计。无有效音频不扣费 |

自动尺寸的租户消费流水可在 `GET /api/v1/tenant/wallet/transactions` 的 `data.items[].meta.image_sizes` 中查看各尺寸张数，如 `{"1024x768":1,"":1}`。空字符串键表示未知尺寸。

平台和租户分别使用 `GET /api/v1/admin/request-logs`、`GET /api/v1/tenant/request-logs`，列表为 `data.items[]`。详情在相同路径后追加 `/{request_id}`，返回 `data` 对象。平台列表默认只含平台记录，指定 `tenant_id` 可查对应租户。

| 字段 | JSON 类型与含义 |
| --- | --- |
| `operation`、`status` | 操作常量见接口一览。状态为 `success`、`interrupted` 或 `error` |
| `usage_source` | 图片为 `delivered`，合成为 `upstream` 或 `estimated`，转写和翻译为 `upstream`、`media` 或 `missing`。无适用来源时可为 `null` |
| `usage_estimated` | 布尔值。含估算用量时为真，包括从媒体解析时长、图片尺寸回退或合成 token 估算 |
| `image_count`、`image_size`、`image_size_tier` | 分别为终图计量张数（整数）、请求原始尺寸（字符串，最多 32 字符）、命中档的最长边上界（整数），均可空。跨档、无上界或未命中时档位为 `null` |
| `stt_seconds`、`cost` | 十进制字符串或 `null`，分别表示计量秒数和费用（元） |
| `upstream_usage` | 仅管理端返回，上游报告的用量明细对象或 `null`。租户列表和详情均省略该字段 |

详情中的 `request_body`、`response_body` 受快照开关和保留期限限制。上传文件只记录 `__files` 元信息，图片响应中的 `data[].b64_json` 在快照里替换为 `[b64_json omitted: N chars]` 占位符（保留 `url`），原始字节响应只记录 `binary_response` 的 `content_type` 和 `size`。准入拒绝和音色管理请求即使带有请求号，也没有对应的推理计量行。

## 网关错误

网关在开始返回结果前使用 HTTP 状态码和 OpenAI 格式错误体。以下示例为转写请求缺少音频文件时的 HTTP 400 响应。

```json
{"error":{"message":"expected exactly one audio file","type":"invalid_request_error","code":"invalid_file"}}
```

| HTTP | 常见 `error.code` | 含义 |
| --- | --- | --- |
| 400 | `invalid_json`、`invalid_body`、`invalid_form`、`missing_model` | 请求体格式错误或缺少模型 |
| 400 | `invalid_n`、`missing_images`、`unsupported_image_ref`、`invalid_base64`、`invalid_field` | 张数、图片引用、编码或编辑字段不合法 |
| 400 | `invalid_file`、`missing_voice_name`、`invalid_voice_name`、`invalid_audio_ref` | 主音频文件不合法、音色名称不合法或引用了本地音频路径 |
| 401 / 403 | `invalid_api_key` / `model_not_allowed`、`model_not_published`、`permission_denied` | Key 无效或无调用权限 |
| 402 / 429 | `insufficient_quota` | 钱包余额或 Key 预算不足 / token 配额不足 |
| 404 | `model_not_found`、`voice_not_found` | 模型不存在，或合成、删除时音色不存在或无权使用 |
| 409 | `voice_error` | 同一 Key 下音色名重复 |
| 413 | `body_too_large` | 超过网关请求体上限 |
| 400 / 413 / 422 | `upstream_rejected` | 上游拒绝请求 |
| 429 | `rate_limit_exceeded`、`engine_rate_limited` | 网关或上游限流 |
| 502 / 504 | `bad_gateway` / `upstream_timeout` | 上游异常、无有效结果或上游超时 |
| 503 | `voice_error` | 注册时端点已变更，或删除时找不到原端点 |
| 503 | `no_available_endpoint`、`maintenance`、`billing_unavailable` | 无匹配的可用端点、维护中或计费服务不可用 |

**流式响应的 HTTP 200 只表示响应已经开始。** SSE 可能继续返回 `event: error`、带 `error` 的数据或操作对应的失败事件，也可能在完成标志前断开。此时不会再返回新的 HTTP 状态码，已交付部分按[计量规则](#计量与日志)结算。
