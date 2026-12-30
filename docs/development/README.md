# LLMPod 后端开发指南

[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)](../../pyproject.toml)

本文包含后端技术架构、本地开发环境和项目结构。除获取源码的步骤外，开发命令均在项目根目录执行。

[文档目录](../README.md) · [源码开发](#源码开发) · [API 接入](../usage/api.md) · [Docker 部署](../usage/deployment.md)

## 架构概览

管理端、API 网关与节点代理各自承担独立职责。WebServer 与 Manager 运行在同一个管理端应用中，推理请求由 ProxyServer 转发到实际模型服务。

```mermaid
flowchart LR
    Console["管理端 / 租户工作台"] --> Control["WebServer + Manager"]
    Client["业务应用 / SDK"] --> Gateway["ProxyServer"]
    Control <-->|任务 / 心跳| Agent["Node Agent"]
    Agent -->|管理容器| Engine["推理服务"]
    Gateway -->|直连| Engine
    Gateway <-->|可选数据隧道| Agent
    Agent -->|隧道请求转发| Engine
    Gateway --> External["外部模型端点"]
    Control --> Store[("PostgreSQL / Redis")]
    Gateway --> Store
```

| 组件 | 职责 |
| --- | --- |
| **WebServer + Manager** | 提供管理界面和 REST API，管理集群、模型、租户与部署编排 |
| **ProxyServer** | 接收推理请求，执行鉴权、访问控制、路由转发和用量记录 |
| **Node Agent** | 通过 WebSocket 连接管理端，管理推理容器并上报节点与设备状态 |
| **PostgreSQL + Redis** | 存储业务数据，提供缓存与运行状态共享 |

节点主动建立到管理端的控制连接。选择隧道模式后，节点另建到网关的数据连接。管理端重连和网关转发分别验证，详见[节点接入模式](../usage/deployment.md#4-选择节点接入模式)。

## 源码开发

后端基于 Python / FastAPI。

### 环境要求

| 工具 | 要求 |
| --- | --- |
| Python | `3.12+`，使用 `uv` 管理依赖 |
| Docker | Docker Engine 与支持 `docker compose` 命令的 Compose 插件 |
| Git / Make | 获取源码与执行仓库提供的开发命令 |

运行模型还需准备与推理镜像匹配的计算设备、驱动和容器运行环境。

### 启动后端

```bash
git clone https://github.com/llmpod/llmpod.git
cd llmpod
make setup
```

`make setup` 会在配置文件不存在时从模板生成 `.env` 和 `docker/.env.deps`，安装 Python 依赖、启动 PostgreSQL / Redis，并初始化数据库。若修改数据库或 Redis 配置，请保持两份文件中的连接信息一致。只安装 Python 依赖可用 `uv sync --all-extras`。

在不同终端中，从项目根目录分别启动管理端和 API 网关：

```bash
# 终端 1：管理端，默认 http://127.0.0.1:8080
make dev
```

```bash
# 终端 2：API 网关，默认 http://127.0.0.1:8090
make dev-proxy
```

本地开发模板的初始管理员为 `admin` / `admin`，仅用于开发。使用已有数据库时，账号以首次初始化时的配置为准。服务器部署请参阅 [README 快速开始](../../README.md#快速开始)或 [Docker 部署指南](../usage/deployment.md)。

### 常用命令

以下命令均在项目根目录执行：

| 命令 | 用途 |
| --- | --- |
| `make dev-node` | 管理端生成 `data/node_token` 后在宿主机运行节点，避免与共享节点身份的 `make node-up` 同时运行 |
| `make frontend-build` | 构建三个前端应用并覆盖后端托管的 `llmpod/static/` |
| `make bump-version V=版本号` | 更新发布版本。`-test` 通道只改运行时版本，详见 [Makefile](../../Makefile) |
| `make test` | 运行后端测试，默认跳过端到端用例 |
| `make test-e2e` | 创建独立 Docker 测试栈并运行端到端测试 |
| `make test-tunnel-processes` | 验证控制连接重连时数据隧道仍可用 |
| `make test-udocker-e2e NODE_DIST=/tmp/node-dist` | 验证 [udocker 发行包](../../scripts/udocker/README.md)的安装、升级和回滚 |
| `make lint` | 运行后端 Ruff 检查 |
| `make deps-down` | 停止本地 PostgreSQL / Redis，保留数据卷 |

### 管理端接口开发

新增或修改 WebServer 的 `/api/v1` 接口时，先确认[路由所属的访问域](../../llmpod/apps/webserver/app.py)。请求体和响应结构按业务放在 WebServer 的 [schemas/](../../llmpod/apps/webserver/schemas/) 下，持久化模型归各业务的 `models/`。平台和租户接口只共享字段、校验和可见范围都一致的结构。

1. [平台路由](../../llmpod/apps/webserver/routes/admin/__init__.py)和[租户路由](../../llmpod/apps/webserver/routes/tenant/__init__.py)分别继承 `require_platform_role` 和 `require_tenant_access`。公共和共享路由需单独核对鉴权依赖。涉及租户数据时，核对[会话租户与查询范围](behavior-contracts.md#平台账号与租户隔离)。
2. 校验**操作权限**时，从 [`llmpod.permission.permissions`](../../llmpod/permission/permissions.py) 导入权限常量，使用 `Depends(require_permission(CONST))`。新增权限时同步核对内置角色和菜单。隐藏菜单后仍可直接请求接口，后端必须独立鉴权。
3. **响应与错误**。常规 JSON 响应使用 [`Result[T]` 或 `PaginatedResponse[T]`](../../llmpod/apps/webserver/schemas/response.py)。业务错误抛出领域异常，由 WebServer 统一映射。调用方按稳定的 `error_code` 判断，避免依赖错误文案。
4. **字段暴露**。[`orm_schema`](../../llmpod/apps/webserver/schemas/orm.py) 默认遍历 ORM 列。新增凭据或内部字段时，逐一检查该模型派生的响应及其 `exclude`，并检查日志脱敏。例如 `UserOut` 排除了 `password_hash` 和 `auth_version`。
5. **接口测试**。复用 [`client`](../../tests/conftest.py) 提供的数据库桩，在路由模块中替换它直接导入的服务函数。用缺少相应权限的普通账号验证拒绝访问，`admin_client` 的超管身份会跳过操作权限检查。验证成功响应时也要断言敏感字段未返回。

### 数据库迁移

写请求通过 `Depends(get_db)` 获取会话，成功返回前显式执行 `await db.commit()`。请求外使用 `get_db_context()` 时，正常退出会自动提交。两种会话在异常时都会回滚，见 [pg.py](../../llmpod/db/pg.py)。

ORM 列填写 `comment=`，供数据库和接口文档使用。模型随业务维护，例如 [用户账号](../../llmpod/apps/webserver/models/user.py) 归 WebServer，[角色与授权关系](../../llmpod/permission/models/) 归权限模块。跨组件共享的数据模型在 [models/__init__.py](../../llmpod/models/__init__.py) 导出。

新增 PostgreSQL 模型时，确保 [register_models](../../llmpod/db/model_registry.py) 直接或通过已注册的模型包导入它，让初始化脚本和 Alembic 使用同一份元数据。新增表同步更新[注册测试](../../tests/unit/test_models.py)的表名清单。Node 本地 SQLite 表使用独立的 `NodeBase`。

[初始化脚本](../../scripts/init_db.py)对空库按当前 ORM 建表并标记为 Alembic 的最新版本，存量库则逐步执行迁移。空库安装不会回放历史迁移，因此需要单独验证升级路径。

以下命令均在仓库根目录执行。先确认 `.env` 中的 `LLMPOD_PG_*` 指向开发库，且该库已应用本次变更前的全部迁移。

1. 修改 ORM 模型后，运行 `make db-revision MSG="简述变更"` 生成迁移。
2. 检查 `alembic/versions/` 中的新文件，核对是否误删表或列、默认值是否正确、存量数据是否需要回填。已有列的注释变化也要在迁移中显式更新。
3. 运行 `uv run pytest -q tests/unit/test_migrations.py`，检查迁移链是否只有一个 head。该测试不连接数据库。
4. 将数据库连接指向可丢弃的旧库副本，运行 `make db-migrate`。核对存量数据和回填结果，并与全新安装的表结构比较。

**`make db-reset` 会删除整个目标数据库并重建，无法验证存量升级。**

### 网关与部署验证

按[行为契约与设计依据](behavior-contracts.md)定位相关用例，在仓库根目录运行 `uv run pytest -q <测试文件路径>`。修改协议转发时，用相同上游、模型和请求对比直连与经网关的响应。修改部署逻辑时，分别验证新建、编辑、重启和升级。

修改节点通信协议时，对照 [RPC 契约](../../llmpod/tunnel/contract.py) 核对调用方、节点实现和旧节点兼容性。

### 网关 I/O 测试

`tests/io/` 单独存放真实网络和数据库用例。运行 `uv run pytest tests/io -m loopback` 可用本机临时 HTTP 服务验证引擎转发，无需运行推理引擎。

运行 `uv run pytest tests/io -m postgres` 前，设置 `LLMPOD_TEST_PG_URL`，例如 `postgresql+asyncpg://user:password@127.0.0.1:5432/llmpod_tunnel_test`。[测试配置](../../tests/io/conftest.py)只接受本机的 `llmpod_tunnel_test` 库、`postgresql+asyncpg` 驱动和不含查询参数的 URL。测试账号需能创建 schema。每个用例创建独立 schema，退出时清理。未配置该变量时，PostgreSQL 用例自动跳过。

## 项目结构

```text
llmpod/
├── llmpod/                 # Python 后端
│   ├── apps/               # WebServer、Manager、Node、ProxyServer 的业务实现
│   ├── core/               # 项目基础设施及认证、容器标签等共享契约
│   ├── models/             # 跨组件共享的 ORM 模型
│   ├── permission/         # 权限声明、授权模型与权限查询
│   ├── services/           # 跨组件共享的业务规则与服务
│   ├── tunnel/             # 控制 RPC 契约与数据隧道协议
│   └── utils/              # 独立于项目的通用工具
│       └── model_files/    # 模型仓库文件清单与权重元数据读取
├── docs/                   # 部署、API 与后端开发文档
├── docker/                 # 镜像与 Compose 配置
├── alembic/                # 数据库迁移
├── scripts/                # 初始化与运维脚本
├── tests/                  # 单元、集成与端到端测试
└── Makefile                # 开发、构建与检查命令
```

### 共享代码的归属

按职责选择目录。组件可以直接使用公共模块。共享业务服务可以使用 `core/` 和 `utils/`，`core/` 可以使用 `utils/`，工具层保持独立。

- 容器名称和标签由 Manager 写入、Node 识别，双方遵守 [Docker 命名契约](../../llmpod/core/docker_naming.py)。[崩溃日志摘要](../../llmpod/apps/manager/deployment/crashlog.py)服务于 Manager 的部署恢复流程，随该流程维护。
- [Manager 的模型来源探测器](../../llmpod/apps/manager/model_source/)负责识别来源和推断模型信息，[Node 执行器](../../llmpod/apps/node/executors/)负责下载与落盘。双方共用 [ModelScope 仓库解析与清单查询](../../llmpod/utils/model_files/modelscope.py)和 [Safetensors 文件头读取](../../llmpod/utils/model_files/safetensors_meta.py)工具。
- [部署模型](../../llmpod/apps/manager/deployment/models/)与 [GPU 资产模型](../../llmpod/apps/manager/nodes/models/)由 Manager 维护。管理端通过 [部署查询](../../llmpod/apps/manager/deployment/queries.py)和 [GPU 查询](../../llmpod/apps/manager/nodes/gpu_inventory.py)获取统计，推理网关通过[主分片查询](../../llmpod/apps/manager/deployment/serving.py)定位本地端点。
