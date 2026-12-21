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

## 4. 网关并发与连接池

网关直连引擎时，所有端点共享 `LLMPOD_UPSTREAM_MAX_CONNECTIONS` 指定的在途请求上限，默认 4096。网关按在途请求数选择 HTTP 子池。流式调用直到响应关闭才释放名额。已缓冲且不超过 1 MiB 的普通 HTTP POST 使用 aiohttp 解析响应，HTTPS、经环境代理的请求与流式上传由 HTTPX 处理。两套传输分别保活，多引擎场景的空闲连接总数可能高于在途上限。单节点可用并发还取决于引擎接收请求的能力。建议按实际输出频率压测，同时观察首段延迟和引擎并行处理的请求数。

OpenAI Chat 直连的普通 HTTP 请求在上述范围内直接读取 aiohttp 响应，压缩响应与指定字符集的事件流仍使用 HTTPX 解码。连接预算由两种路径共享。缓存命中时，推理准入按需创建数据库会话，计费和请求日志仍使用独立事务。

Redis 用量结算失败或取消时，如果无法确认写入结果，网关会保留预占并记录请求号，避免漏计或重复写入。TPM 预占随窗口过期，长期配额需按请求号核对调用日志和 Redis 计数。

通过 `python -m llmpod proxyserver` 启动时，`LLMPOD_PROXY_GC_THRESHOLD` 默认设为 40000，减少大量 SSE 同时建连时 Python 垃圾回收造成的停顿。自动回收仍开启。提高阈值会推迟循环引用的清理，在内存受限的环境下应同时监控网关常驻内存和首段延迟。设为 0 保留解释器原来的回收设置。

网关和管理端各自维护数据库连接池。推理请求按需借用连接。网关将约 1 毫秒内排队的鉴权读取按 Key 去重，一批最多 128 个不同的 Key。单个 Key 用 GET，多个 Key 用 MGET，查询发出后到达的请求重新读取。API Key 命中 Redis、路由和授权命中网关快照时，免费且无限额的普通请求在转发前无需查询 PG。响应后网关将 TPM 和三档配额计数合并为一次 Redis 流水线提交。没有预占时，网关按计量分钟收集约 1 毫秒内的用量，相同 Key 和模型的用量相加，每批最多 64 组不同的 Key 与模型组合。每个请求都等待 Redis 确认。有预占的请求单独结算，确认写入后再归还预占。调用日志仍逐请求保留，异步任务用约 10 毫秒收集最多 256 行合并提交。钱包与预算结算继续使用独立事务。配置限额、计费或发生缓存未命中时会产生额外访问。

计费写入按 PostgreSQL 常驻连接池大小分配名额。默认 10 个名额中，预扣占 5 个，结算和解冻共用另外 5 个。池大小为 1 时，两类操作各允许 1 个并发，实际连接数仍受数据库连接池限制。预扣等待名额超过 30 秒时拒绝请求。结算和解冻会等待名额，取数据库连接超时后继续排队，已执行的写入不自动重放。

每个进程的 Redis 池默认最多 50 个连接，池满时异步等待空位，最长 1 秒。PostgreSQL 默认池大小为 10，最多临时增加 20 个连接。排查拥塞时同时检查连接池等待、Redis 熔断、用量结算失败和数据库查询耗时。调整池大小前应按所有服务进程合计核算数据库连接预算。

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
