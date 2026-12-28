# 构建和验证 udocker Node

在 Ubuntu 24.04 amd64 或 arm64 构建机上安装 Bash、uv、Docker、patch、openssl、系统 curl 和 ca-certificates。构建过程使用 Python 3.12.13、uv.lock 的 Node 依赖、udocker 1.3.17 和引擎工具 1.2.11。

两种架构共用 `${XDG_CACHE_HOME:-$HOME/.cache}/llmpod/englib/` 中的引擎工具压缩包。下载中断会自动重试，每次复用前都会核对 SHA-256。也可用 `ENG_LIB` 显式指定本地文件。组装工具的 Alpine 容器会继承构建环境的 HTTP、HTTPS 和 NO_PROXY 代理设置。

```bash
bash scripts/udocker/build.sh /tmp/node-dist                 # 仅构建本机架构
bash scripts/udocker/build.sh --arch arm64 /tmp/node-arm64   # 仅构建 ARM64
bash scripts/udocker/build.sh --arch all /tmp/node-both      # 同时构建 AMD64 和 ARM64
```

同时服务两种架构时，使用 `--arch all` 一次构建。每个版本只有一份同名源码包，分两次单独构建到同一目录会覆盖前一个架构的运行环境信息。每个归档都有对应的 `.sha256` 文件。

- `llmpod-node-<版本>-src.tar.gz` 包含源码和包元数据。
- `llmpod-runtime-<SHA256>-linux-amd64.tar.gz` 对应 `src/RUNTIME`。
- `llmpod-runtime-<SHA256>-linux-arm64.tar.gz` 对应 `src/RUNTIME.arm64`。

运行环境包包含启动入口、解释器、依赖和工具。首次构建时 uv 会自动下载并缓存 Python。交叉构建会检查目标 ELF 架构，只有本机架构会在构建时执行导入测试。发布前还应在目标架构上验证安装和升级。

## 复用运行环境

以下示例假设每种架构各有一个运行环境包。只设置其中一个变量时，脚本会重新构建另一种架构的运行环境。

```bash
export LLMPOD_RUNTIME_ARCHIVE="$(realpath /tmp/node-both/llmpod-runtime-*-linux-amd64.tar.gz)"
export LLMPOD_ARM64_RUNTIME_ARCHIVE="$(realpath /tmp/node-both/llmpod-runtime-*-linux-arm64.tar.gz)"
bash scripts/udocker/build.sh --arch all /tmp/node-dist-next
```

使用 `bash scripts/udocker/build.sh --arch arm64 --fingerprint` 查看对应架构的构建指纹。脚本会核对架构、依赖、启动器、工具脚本、CA 证书和 udocker 补丁。指纹不一致时，取消对应的环境变量后重新构建。

测试跨版本升级时，可在输出目录后附加三段或四段日历版本号，支持 `-beta` 和 `-test` 后缀。版本号只修改构建临时副本。

## 自建节点包下载目录

将与 Manager 版本匹配的源码包、运行环境包及各自的 `.sha256` 文件放在同一 HTTPS 目录，支持直接下载且不重定向。将 Manager 的 `LLMPOD_NODE_RELEASE_URL` 设为该目录地址。使用 Compose 时，直接在 `webserver` 的 `environment` 中设置。

若使用私有 CA，在节点安装前执行 `export LLMPOD_NODE_RELEASE_CA=/path/to/ca.pem`。在线升级会复用该文件，请保存在运行账号可读的持久目录。

## 容器用户验证

在安装了 Docker 的 amd64 或 arm64 测试机上运行以下命令。构建目录和包需要能被容器普通用户读取。测试使用 Ubuntu 20.04、22.04 和 24.04 镜像，Docker 会自动拉取本地缺少的镜像。

```bash
bash tests/e2e/udocker_matrix.sh /tmp/node-dist
bash tests/e2e/udocker_users.sh /tmp/node-dist
```

第一条验证跨系统 HTTPS、注册和小镜像运行，并在 Ubuntu 24.04 模拟在线升级与回滚。第二条使用三个无外网容器，分别以 root、ubuntu 和未登记的数字 UID 安装。下载步骤从本地分发目录复制实际构建产物，校验进程身份、配置权限、前后台启停、诊断、日志、卸载保护和重装数据保留。测试用 udocker 部署器的独立进程组运行本地 HTTP 服务，验证 Node 重启后服务可用。脚本还会验证刷新保护，并在 root 专用账号和普通用户两种安装方式下用 udocker 解包本地小镜像、读取映射的模型目录，通过模拟 Manager 的 WebSocket 通知验证卸载回执、凭据清除、程序删除、数据保留和重新登记。与真实管理端联调、在线升级和 GPU 推理请按[节点使用说明](../../docs/usage/udocker-node.md)验证。
