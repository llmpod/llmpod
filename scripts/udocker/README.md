# 构建和发布 udocker Node

在 Ubuntu 24.04 amd64 构建机上安装 Bash、uv、系统 curl、file 和 ca-certificates。构建过程使用 Python 3.12.13、uv.lock 的 Node 依赖、udocker 1.3.17 和引擎工具 1.2.11。可用 `ENG_LIB` 指定已下载的引擎工具压缩包，构建脚本会检查其 SHA-256。

```bash
bash scripts/udocker/build.sh /tmp/node-dist
```

构建输出包含两类文件和各自的 `.sha256`。源码包包含项目源码和元数据。运行环境包包含启动入口、解释器、依赖和工具，文件名中的 SHA-256 与源码包的 `src/RUNTIME` 对应。

- `llmpod-node-<版本>-src.tar.gz`
- `llmpod-runtime-<SHA256>-linux-amd64.tar.gz`

**常规发版须复用已发布的运行环境包。** 完整重建时，即使依赖版本不变，构建元数据差异也可能改变归档摘要。发布机应保存运行环境包及其校验文件。以下示例要求指定目录里只有一个运行环境包。

```bash
export LLMPOD_RUNTIME_ARCHIVE="$(realpath /tmp/node-dist/llmpod-runtime-*.tar.gz)"
bash scripts/udocker/build.sh /tmp/node-dist-next
```

脚本会核对依赖导出内容、工具脚本和启动器的构建指纹。依赖、启动器或底层工具发生变化时，取消设置该变量后重建，安排一次运行环境维护。需要测试跨版本升级时可在输出目录后附加三段或四段日历版本号，支持 `-beta` 后缀，仅修改构建临时副本。每个正式版本的文件内容应固定。

## 发布步骤

1. 核对构建结果和校验文件。先发布运行环境及其校验文件，再发布源码包和校验文件，最后发布对应版本的 Manager。保留旧版 Manager 仍使用的文件。
2. 将上述文件放在同一个可信 HTTPS 目录中，支持直接 GET，禁止跳转。默认规划目录为 `https://llmpod.ai/src/download/node`。也可在 Manager 设置 `LLMPOD_NODE_RELEASE_URL` 使用自建分发站。构建命令不上传文件。SHA-256 用于验证完整性，发布目录的写权限与 HTTPS 证书需要单独管理。
3. 使用更新后的管理端和 Web，选择“添加节点 → 安装方式 → udocker”。Manager 通过现有签名引导接口渲染 `scripts/udocker/addnode.sh`。不要直接运行含占位符的源码模板。
4. 查看 [节点安装和升级说明](../../docs/usage/udocker-node.md) 完成接入、重启和升级检查。

## 容器用户验证

构建完成后，在有 Docker 和本地 Ubuntu 24.04 amd64 镜像的测试机上运行下列命令。分发目录和包需要能被容器普通用户读取。

```bash
bash tests/e2e/udocker_users.sh /tmp/node-dist
```

该脚本使用三个无外网容器，分别以 root、ubuntu 和未登记的数字 UID 安装。下载步骤从本地分发目录复制实际构建产物，校验进程身份、配置权限、前后台启停、诊断、日志、卸载保护和重装数据保留。测试用 udocker 部署器的独立进程组运行本地 HTTP 服务，验证 Node 重启后服务可用。脚本还会验证刷新保护，并以普通用户用真实的 udocker 解包本地小镜像、读取映射的模型目录，通过模拟 Manager 的 WebSocket 通知验证注销和重新登记。与真实管理端联调、在线升级和 GPU 推理另按节点使用说明验证。部署管理端时请同时发布 `scripts/udocker/addnode.sh` 和 `scripts/udocker/root-launcher`。
