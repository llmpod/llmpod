# LLMPod Docker 部署

[文档目录](../README.md) · [API 接入](api.md)

推荐使用安装命令：

```bash
curl -fsSL https://llmpod.ai/src/download/install.sh -o install.sh && sudo bash install.sh
```

需要自行部署时，按下面的步骤操作。在 Linux 服务器上准备好 Docker Engine 和支持 `docker compose` 命令的 Compose 插件。使用发布包中的 Compose 文件部署 PostgreSQL、Redis、管理端和 API 网关，无需克隆源码或构建镜像。

```bash
docker info >/dev/null
docker compose version
```

## CPU 架构

部署目标为 Linux x86_64（`amd64`）和 ARM64（`aarch64`）。两种架构使用相同的镜像名与版本标签，由 Docker 根据本机架构选择镜像；ARM64 部署需要所选版本已发布 `linux/arm64` 镜像，历史版本不会自动获得 ARM64 支持。不需要给 Compose 添加 `platform` 或修改标签。

节点引导脚本识别并展示 CPU 架构，镜像名和 tag 原样交给 Docker 拉取、启动，不添加架构后缀或额外检查镜像架构。离线安装使用 `docker load` 导入目标机器对应的镜像；自动升级复用本地镜像或按需拉取，并沿用新节点就绪确认及失败回滚。

推理引擎仍需支持目标 CPU 架构和实际加速卡。QEMU 的 ARM64 环境可验证安装、管理端、API 网关和 CPU 节点的启动流程；GPU/NPU 驱动与推理性能需要在真实 ARM64 设备上验证。

## 1. 下载配置

```bash
mkdir -p ~/llmpod && cd ~/llmpod
curl -fsSL https://llmpod.ai/src/download/latest/docker-compose.yml -o docker-compose.yml
curl -fsSL https://llmpod.ai/src/download/latest/.env.example -o .env.example
cp .env.example .env
```

`latest` 是稳定版。需要固定版本时，将两条下载地址中的 `latest` 改为 `version/<版本号>`，并在 `.env` 中把 `LLMPOD_IMAGE_TAG` 设为该版本号。

## 2. 配置 `.env`

编辑刚创建的 `.env`。至少替换模板中的 PostgreSQL、Redis 密码，并填写节点能够访问的管理端地址。

| 变量 | 用途 |
| --- | --- |
| `POSTGRES_PASSWORD`、`REDIS_PASSWORD` | 分别设置不同的强密码；不要沿用模板示例值 |
| `LLMPOD_NODE_MANAGER_IP` | 节点访问管理端的 IP 或域名；使用 HTTPS 反向代理时可填完整的 `wss://` 地址 |
| `WEBSERVER_PORT`、`PROXY_PORT` | 管理端和 API 网关端口，宿主机与容器使用相同端口；模板默认 `18080`、`18090` |
| `HOST_IP` | 对外绑定地址，默认 `0.0.0.0` |
| `MODEL_HOST_DIR` | 宿主机模型目录，默认 `/data/models`；容器内固定为 `/data/models` |
| `LLMPOD_NODE_MANAGER_IP_LAN` | 可选，节点可直连的内网地址，多个地址用逗号分隔 |
| `LLMPOD_PROXY_ADVERTISE_URL` | 可选，通过固定域名或反向代理访问 API 网关时填写完整对外地址 |
| `LLMPOD_PROXY_TUNNEL_URL` | 可选，节点可访问的网关数据 WS 完整地址，如 `wss://api.example.com/ws/tunnel` |
| `LLMPOD_ADMIN_USER`、`LLMPOD_ADMIN_PASSWORD` | 可选，仅首次建库时生效；留空则自动生成账号 |
| `LLMPOD_IMAGE_TAG` | 可选，管理端与 API 网关使用的镜像标签，默认 `latest`；固定版本时设为对应版本号 |
| `LLMPOD_OFFICIAL_IMAGE` | 可选，覆盖默认镜像仓库地址（含节点引导与升级默认拉取的镜像）；拉取默认仓库缓慢或使用自建镜像仓库时填写 |

先创建 `MODEL_HOST_DIR` 指向的宿主机目录，并确认容器对它有读写权限。PostgreSQL 和 Redis 默认只在 Compose 网络内使用，不需要开放宿主机端口。

## 3. 启动

在 `~/llmpod` 目录执行：

```bash
docker compose --env-file .env config --quiet
docker compose --env-file .env pull
docker compose --env-file .env up -d --no-build
docker compose --env-file .env ps
```

确认管理端、API 网关状态为 `healthy`。如果未设置管理员账号，首次启动后查看自动生成的凭据：

```bash
docker compose --env-file .env exec -T webserver cat /app/data/admin_credentials
```

启动失败时查看日志：

```bash
docker compose --env-file .env logs -f webserver proxyserver
```

## 4. 选择节点接入模式

**对首段延迟或吞吐量有较高要求时，建议组网直连。** 通过内网或 VPN 让网关能访问节点的推理引擎端口，然后选择默认的「直连」模式。

如果节点位于 NAT 后，网关无法直接访问引擎端口，可选择「隧道」。同一节点的推理请求共用一条数据连接，高并发流式输出或大文件传输时可能出现排队，增加首段延迟、降低吞吐量。

在管理端「添加节点」选择默认接入模式，生成命令后到目标机终端执行。首次安装按以下步骤操作。

1. 查看环境和加速设备，按 ↑↓ 选择 Docker 或 udocker，回车确认。Docker 依赖、NVIDIA 驱动及 Container Toolkit 仍按检测结果提示安装。未发现可用设备时，需明确选择「以 CPU 模式继续」，默认退出。
2. 确认配置。按 ↑↓ 选择节点名称、接入模式或路径，按 `u` 在当前行修改。接入模式用 ←→ 切换直连和隧道。回车保存，Esc 取消。核对后回车进入下一步。
3. 选择网卡 IP 或手动输入。多机 PP 部署需要其他节点能直连这个 IP，隧道只负责网关到节点的推理流量。
4. 确认 IP 后开始安装。查看镜像拉取或源码、运行环境下载与校验进度，启动后在管理端确认节点上线。

通过 API 签发命令时，`POST /api/v1/admin/nodes/bootstrap-token` 的 `network_mode` 默认是 `direct`，也可指定 `tunnel`。只有显式传入 `"allow_mode_switch": true` 且管理端能生成有效的隧道地址时，交互安装才允许切换。Web 生成的命令默认申请此权限。无人值守安装沿用签发时的模式。

| 模式 | 网络要求 | 推理路径 |
| --- | --- | --- |
| 直连（默认） | 网关可访问节点的引擎服务端口 | 网关直接访问引擎 |
| 隧道 | 节点能主动连接管理端和网关，适用于 NAT 等非对称网络 | 网关在节点建立的 WS 中通过 HTTP/2 多路复用推理请求 |

所有节点都需要从节点侧访问管理端的 `/ws/node`。隧道模式额外连接网关的 `/ws/tunnel`，复用现有网关端口。部署反向代理时为对应路径启用 WebSocket 转发，公网连接使用 WSS。网关使用单进程、单 worker。节点互联 IP 仍然需要填写或在安装脚本中选择，多机推理的节点间通信仍需互通。

管理端优先下发 `LLMPOD_PROXY_TUNNEL_URL`。留空时从 `LLMPOD_PROXY_ADVERTISE_URL` 推导 WS 地址并追加 `/ws/tunnel`，两者都为空则使用管理端宣告主机和网关端口。使用独立域名、HTTPS 入口或端口映射时建议显式填写完整的数据 WS 地址。初次启用前先完成数据库迁移并更新管理端和网关，再使用新版节点镜像。已有节点保留直连，重连沿用首次登记的模式，暂不支持在线切换。

控制 WS 和数据 WS 都在握手时通过请求头校验共享节点令牌和集群 ID。首次注册还需要引导令牌，注册后两条连接都携带节点 ID。默认 Compose 部署中，管理端和网关共享 `/app/data/node_token`。分开部署时，两端需配置相同的 `LLMPOD_NODE_TOKEN` 或通过 `LLMPOD_NODE_TOKEN_FILE` 读取同一份令牌。数据 WS 独立重连，无需控制心跳续期。

每个接入模式使用对应的引导令牌。切换模式不会改变集群或延长令牌有效期。若旧镜像忽略隧道设置或不支持数据隧道 v1，管理端会拒绝首次注册。更新节点镜像后重新生成安装命令。已登记的隧道节点重连时，协议不兼容仍可使用控制连接升级节点。

节点列表分列显示接入模式、控制连接、数据隧道和节点状态。直连节点的数据隧道显示“不适用”。控制在线但隧道断开时，检查网关地址、WS 转发及共享节点令牌配置。Redis 记录隧道在线状态，写入失败时管理台可能显示“未知”。Manager 通过控制 WS 独立读取引擎指标。网关在隧道重连后逐个探测实例，通过检查才恢复流量。隧道失败不会自动改为直连，节点升级期间可能短暂中断推理。

网关约每 10 秒检查一次节点和集群的运维状态。节点注销或集群停用后，网关关闭数据连接。检测到节点进入维护或已排空状态后，网关停止接收新流，最多等待 15 秒让在途请求完成，随后关闭连接。维护期间控制连接重建不会恢复推理。退出维护后，节点自动重连，通过探测后恢复接单。

#### 并发与连接池

每个节点共用一条数据 WS。一个正在推理的请求占用一条 HTTP/2 流，SSE 持续占用至响应结束或取消。同一用户同时发起多个请求会占用多条流。网关同时检查单节点和进程的并发上限，先达到的上限生效。响应接收窗口单独控制节点可以连续发送多少数据，收到网关的窗口更新后可继续发送。

| 网关环境变量 | 默认值 | 范围与含义 |
| --- | ---: | --- |
| `LLMPOD_TUNNEL_NODE_MAX_STREAMS` | 1024 | 单节点业务流上限，允许 1 至 2048，另留 2 个位置给探测。网关同时遵守节点通告的并发上限，旧版节点若通告 64 或 1026 条流，业务流分别最多为 62 或 1024 条 |
| `LLMPOD_TUNNEL_MAX_STREAMS` | 2048 | 整个网关进程的隧道总流数，含探测。预留总数的八分之一向下取整，最多预留 16 条 |
| `LLMPOD_TUNNEL_RESPONSE_WINDOW_MIB` | 1 | 每条数据隧道从节点到网关的 HTTP/2 连接接收窗口，单位 MiB。较小的窗口能减少高频 SSE 积压。跨地域传输大响应时可增大窗口并复测吞吐，设为 16 可恢复原值。上传方向仍为 16 MiB |

要为单个节点开放 2000 路业务请求，可设 `LLMPOD_TUNNEL_NODE_MAX_STREAMS=2000` 和 `LLMPOD_TUNNEL_MAX_STREAMS=4096`，重建网关容器，并升级节点以支持该并发量。每流接收窗口为 256 KiB，2000 个业务流的单向窗口合计 500 MiB。缓冲区按流量使用，另需考虑请求体、协议缓冲区、文件描述符和引擎承载能力。容量已满且没有其他可用端点时，网关返回 HTTP 503，OpenAI 兼容接口的错误码为 `tunnel_busy`。

网关直连引擎时，所有端点共享 `LLMPOD_UPSTREAM_MAX_CONNECTIONS` 指定的在途请求上限，默认 4096。网关和节点都按在途请求数选择 HTTP 子池。流式调用直到响应关闭才释放名额。已缓冲且不超过 1 MiB 的普通 HTTP POST 使用 aiohttp 解析响应，HTTPS、经环境代理的请求与流式上传由 HTTPX 处理。两套传输分别保活，多引擎场景的空闲连接总数可能高于在途上限。单节点可用并发还取决于引擎接收请求的能力。建议按实际输出频率压测，同时观察首段延迟和引擎并行处理的请求数。

OpenAI Chat 直连的普通 HTTP 请求在上述范围内直接读取 aiohttp 响应，压缩响应与指定字符集的事件流仍使用 HTTPX 解码。连接预算由两种路径共享。缓存命中时，推理准入按需创建数据库会话，计费和请求日志仍使用独立事务。

Redis 用量结算失败或取消时，如果无法确认写入结果，网关会保留预占并记录请求号，避免漏计或重复写入。TPM 预占随窗口过期，长期配额需按请求号核对调用日志和 Redis 计数。

通过 `python -m llmpod proxyserver` 启动时，`LLMPOD_PROXY_GC_THRESHOLD` 默认设为 40000，减少大量 SSE 同时建连时 Python 垃圾回收造成的停顿。自动回收仍开启。提高阈值会推迟循环引用的清理，在内存受限的环境下应同时监控网关常驻内存和首段延迟。设为 0 保留解释器原来的回收设置。

网关和管理端各自维护数据库连接池。推理请求按需借用连接，数据 WS 不独占连接。网关将约 1 毫秒内排队的鉴权读取按 Key 去重，一批最多 128 个不同的 Key。单个 Key 用 GET，多个 Key 用 MGET，查询发出后到达的请求重新读取。API Key 命中 Redis、路由和授权命中网关快照时，免费且无限额的普通请求在转发前无需查询 PG。响应后网关将 TPM 和三档配额计数合并为一次 Redis 流水线提交。没有预占时，网关按计量分钟收集约 1 毫秒内的用量，相同 Key 和模型的用量相加，每批最多 64 组不同的 Key 与模型组合。每个请求都等待 Redis 确认。有预占的请求单独结算，确认写入后再归还预占。调用日志仍逐请求保留，异步任务用约 10 毫秒收集最多 256 行合并提交。钱包与预算结算继续使用独立事务。配置限额、计费或发生缓存未命中时会产生额外访问。

计费写入按 PostgreSQL 常驻连接池大小分配名额。默认 10 个名额中，预扣占 5 个，结算和解冻共用另外 5 个。池大小为 1 时，两类操作各允许 1 个并发，实际连接数仍受数据库连接池限制。预扣等待名额超过 30 秒时拒绝请求。结算和解冻会等待名额，取数据库连接超时后继续排队，已执行的写入不自动重放。

每个进程的 Redis 池默认最多 50 个连接，池满时异步等待空位，最长 1 秒。PostgreSQL 默认池大小为 10，最多临时增加 20 个连接。排查拥塞时同时检查连接池等待、Redis 熔断、用量结算失败和数据库查询耗时。调整池大小前应按所有服务进程合计核算数据库连接预算。

对缺少近期成功请求的受管引擎，网关约每 15 秒主动探测，默认单次超时 3 秒，连续失败 3 次后暂停转发。可调整 `LLMPOD_ENGINE_PROBE_INTERVAL`、`LLMPOD_ENGINE_PROBE_TIMEOUT` 和 `LLMPOD_ENGINE_PROBE_FAILURES`。这些参数是初始值，实际容量取决于请求大小、并发和机器资源。

## 升级

升级到 WebSocket 请求头鉴权版本时，先在现有管理端运行期间更新所有节点容器，
确认它们使用新镜像重新上线，再升级管理端。更新节点时保留原数据卷中的
`data/node_id` 和共享节点令牌；旧节点缺少请求头，遇到新管理端会在
WebSocket 握手阶段被拒绝，无法再接收自动升级提议。新节点首次登记需要安装命令中
的短期引导令牌；安装时可逐项确认或修改领取时给出的默认参数。

先备份数据库和 `.env`，再下载新版 Compose 文件与配置模板。沿用现有 `.env`，对照新模板补充新增变量；不要用模板覆盖已有密码。

```bash
cd ~/llmpod
docker compose --env-file .env exec -T postgres \
  sh -c 'pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB"' \
  > llmpod-$(date +%Y%m%d).sql
cp .env .env.backup-$(date +%Y%m%d)
cp docker-compose.yml docker-compose.yml.backup-$(date +%Y%m%d)

curl -fsSL https://llmpod.ai/src/download/latest/docker-compose.yml -o docker-compose.yml
curl -fsSL https://llmpod.ai/src/download/latest/.env.example -o .env.example
# 对照 .env.example，将新增配置项补入 .env
docker compose --env-file .env config --quiet
docker compose --env-file .env pull webserver proxyserver
docker compose --env-file .env up -d --no-build
docker compose --env-file .env ps
```

数据库迁移会随管理端启动自动执行。数据库结构升级后，不要直接换回旧版镜像。需要固定版本时，升级时同样下载该版本的两份配置文件，并把 `LLMPOD_IMAGE_TAG` 设为相同版本号。

`docker compose --env-file .env down` 会停止并删除容器，但保留 PostgreSQL、Redis、管理端的数据卷。不要在需要保留数据时使用 `down -v`；重新部署也应保留原 `.env`，使数据库密码与现有数据卷一致。

## 运维须知：多机部署的互联地址在规划时写定

多机部署的 rendezvous 地址（worker 连 head 的 `master_addr`）在调度规划时写进
各实例的配置快照，续跑与重启不重新解析。因此**变更节点 IP 后，存量多机部署需
restart 触发重规划**（或先停再启动），否则 worker 仍按旧地址连 head，表现为
worker 起不来或互相等待超时。单机部署不受影响。
