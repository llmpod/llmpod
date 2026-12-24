# 构建和验证 udocker Node

在 Ubuntu 24.04 amd64 构建机上安装 Bash、uv、Docker、patch、openssl、系统 curl 和 ca-certificates。构建过程使用 Python 3.12.13、uv.lock 的 Node 依赖、udocker 1.3.17 和引擎工具 1.2.11。可用 `ENG_LIB` 指定已下载的引擎工具压缩包，构建脚本会检查其 SHA-256。

```bash
bash scripts/udocker/build.sh /tmp/node-dist
```

构建输出包含两类文件和各自的 `.sha256`。源码包包含项目源码和元数据。运行环境包包含启动入口、解释器、依赖和工具，文件名中的 SHA-256 与源码包的 `src/RUNTIME` 对应。

- `llmpod-node-<版本>-src.tar.gz`
- `llmpod-runtime-<SHA256>-linux-amd64.tar.gz`

## 复用运行环境

构建指纹相同时，可复用已有的运行环境包及其校验文件，避免构建元数据差异改变归档摘要。以下示例假设指定目录里只有一个运行环境包。

```bash
export LLMPOD_RUNTIME_ARCHIVE="$(realpath /tmp/node-dist/llmpod-runtime-*.tar.gz)"
bash scripts/udocker/build.sh /tmp/node-dist-next
```

脚本会核对依赖、启动器、工具脚本、CA 证书和 udocker 补丁的构建指纹。指纹不一致时，取消设置 `LLMPOD_RUNTIME_ARCHIVE` 后重新构建。首次构建时，uv 自动下载并缓存 Python。内置工具使用独立的 musl 加载器。

测试跨版本升级时，可在输出目录后附加三段或四段日历版本号，支持 `-beta` 和 `-test` 后缀。版本号只修改构建临时副本。

## 自建节点包下载目录

如需让 Manager 使用本地构建的节点包，请将源码包、运行环境包及各自的 `.sha256` 文件放在同一个可信的 HTTPS 目录中。文件应支持直接 GET，不经过重定向。在 Manager 中将 `LLMPOD_NODE_RELEASE_URL` 设置为该目录的 URL。源码包版本应与 Manager 匹配。

## 容器用户验证

在安装了 Docker 的 amd64 测试机上运行以下命令。构建目录和包需要能被容器普通用户读取。测试使用 Ubuntu 20.04、22.04 和 24.04 镜像，Docker 会自动拉取本地缺少的镜像。

```bash
bash tests/e2e/udocker_matrix.sh /tmp/node-dist
bash tests/e2e/udocker_users.sh /tmp/node-dist
```

第一条验证跨系统 HTTPS、注册和小镜像运行，并在 Ubuntu 24.04 模拟在线升级与回滚。第二条使用三个无外网容器，分别以 root、ubuntu 和未登记的数字 UID 安装。下载步骤从本地分发目录复制实际构建产物，校验进程身份、配置权限、前后台启停、诊断、日志、卸载保护和重装数据保留。测试用 udocker 部署器的独立进程组运行本地 HTTP 服务，验证 Node 重启后服务可用。脚本还会验证刷新保护，并以普通用户用真实的 udocker 解包本地小镜像、读取映射的模型目录，通过模拟 Manager 的 WebSocket 通知验证注销和重新登记。与真实管理端联调、在线升级和 GPU 推理请按[节点使用说明](../../docs/usage/udocker-node.md)验证。
