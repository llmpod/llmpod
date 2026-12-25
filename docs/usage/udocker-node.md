# Ubuntu 容器中的 Python Node 与 udocker

udocker Node 支持 Linux x86_64 和 ARM64（aarch64），以普通用户连接现有 Manager。安装脚本会自动选择本机运行环境。推理镜像也需要提供对应架构，并满足设备和驱动要求。外层容器平台分配 GPU 和持久卷，模型可以通过只读卷挂载。以下命令使用 Ubuntu 24.04 amd64。

安装方式与接入模式可以独立选择。默认直连要求网关能访问节点的推理端口。若算力容器位于 NAT 后，可选择[隧道接入](deployment.md)，节点将主动连接管理端的 `/ws/node` 和网关的 `/ws/tunnel`。首次注册后沿用原接入模式。

## 在 Web 添加节点

1. 准备可写且可执行的持久目录（默认 `/opt/llmpod`），保证 `src` 与 `tmp` 在同一文件系统。平台应提供 Bash、curl、可信 CA、tar、gzip、sha256sum、flock、realpath、df 和 awk。纯 Ubuntu 镜像可能缺少 curl 和证书。无需预装 Python、udocker、Docker 或 systemd。首次安装也可用 `LLMPOD_HOME` 指定其他持久路径，后续请保持绝对路径不变。
2. 确认节点能通过 HTTPS 下载与 Manager 版本匹配的节点包。如果使用[自建节点包下载目录](../../scripts/udocker/README.md#自建节点包下载目录)，可在节点环境中通过 `LLMPOD_NODE_RELEASE_CA` 指定私有 CA 文件。正式环境的管理端引导链接也应使用 HTTPS。
3. 在节点列表选择集群与接入模式。将生成的命令整行复制到 root 或普通用户终端运行。在目标终端选择 udocker，用 ↑↓ 选中节点名称、接入模式、安装目录、镜像目录或模型目录，按 `u` 原位修改，回车保存。确认配置后选择互联 IP，再回车安装。隧道模式下多机 PP 仍需各节点通过该 IP 互通。命令内有短期凭据，请勿公开。首次引导脚本下载并校验源码与运行环境，写入权限为 0600 的 `.env`，在独立会话中启动 Node 并返回终端。首次下载失败时，用原账号和相同目录重新执行即可。令牌过期后请重新生成命令。已登记节点沿用原身份，仅补齐缺失的目录配置。
4. 在 Web 确认节点上线，关闭终端后再次确认心跳持续更新。启动命令打印的 PID 仅代表后台进程已创建。日志位于实际安装目录的 `logs/node.log`。平台若在退出登录时清理整个会话下的所有进程，后台 Node 也会停止。
5. 使用 API 时，向 `POST /api/v1/admin/nodes/bootstrap-token` 提交 `{"cluster_id":1,"deployer":"udocker","network_mode":"tunnel"}` 即可签发隧道节点的安装命令。省略 `network_mode` 时默认直连，Web 生成 `deployer=auto` 通用命令。API 省略 `deployer` 时默认使用 Docker。udocker 安装不接受 `container_name` / `data_volume` / `model_host_dir` / `extra_mounts` / `image`，这些参数会被拒绝。额外挂载、GPU 和模型目录由外层容器平台分配。模型默认保存到 `$LLMPOD_HOME/models`。外部模型卷可在引导命令的环境中设置 `LLMPOD_MODEL_STORE_DIR`，安装脚本会把它写入 `.env`，之后执行 `llmpod-node start` 无需重复设置。安装脚本把 Manager 的集群模型根目录写入 `LLMPOD_UDOCKER_MODEL_ROOT`，默认是 `/data/models`。下载、磁盘预检、探测和删除都使用节点上的实际目录，推理引擎通过挂载访问集群路径。

## 安装身份与目录

同一条 Web 命令会根据当前用户选择运行身份，终端打印最终路径和运行 UID。

- **root 终端**。请使用 root 拥有的专用空目录，可以预先挂载 `models/`。安装脚本创建或复用非 root 账号 `llmpod` 和同名主组。需要 `setpriv`，缺少账号时还需要 `useradd`。目录必须支持更换属组和权限，父级目录须允许该账号进入。根目录用 root 所有的 1770 权限保护 `bin/`，运行用户可替换源码和运行环境。安装脚本不会递归修改模型或已有数据的属主。下载、解包、在线升级、Node 和推理均使用该账号。切换失败时不会用 root 运行 udocker。
- **普通用户终端**。沿用当前 UID、GID 和附加组，无需 sudo。未显式指定安装目录、默认路径不存在、无法写入 `/opt` 且主目录可写时，自动使用 `$HOME/llmpod`。已有安装或指定目录不可用时，请检查原路径和权限。
- **只有数字 UID**。无需在系统中创建账号。确保该 UID 能写入安装目录，例如挂载可写的 `/opt/llmpod`。没有可写的用户主目录时，Node 使用安装目录下的 `data/home`。若需指定路径，可在引导前执行 `export LLMPOD_HOME=/workspace/llmpod`，替换为平台实际提供的目录。

root 入口运行时会为当前进程补充支持的 GPU 设备读写组，不修改设备权限或系统组成员。平台仍须允许设备访问。普通用户需要已有的设备权限。预先挂载的模型、私有 CA 证书和镜像下载工具也必须允许实际运行用户读取或执行。若平台重建实例时只保留卷，请同时恢复原 UID/GID，避免切换身份接管已有节点。

### 昇腾 NPU 采集与部署

udocker 节点用运行账号执行平台提供的 `npu-smi info`，无需为采集添加 Docker 特权。请确保该命令在节点的 PATH 中，且账号能读写已分配的 `/dev/davinciN`。采集器按表格的 `Phy-ID` 区分同一板卡上的芯片，优先读取 HBM 用量。设备标识由主机名和物理编号组成。请保持各节点主机名唯一且稳定。

如果汇总表只显示 `Ascend910`，节点会用 `npu-smi info -t board -i <板卡编号> -c <芯片编号>` 补全型号。例如 `NPU Name` 为 `9362` 时，上报 `Ascend910_9362`，按 Atlas A3 选择 MindIE 或 vLLM Ascend 镜像。无法确定具体型号时仍显示显存数据，不依据显存容量猜测镜像。

界面按平台的 `ASCEND_VISIBLE_DEVICES` 顺序编号。运行时逻辑编号来自 `npu-smi info -m`。例如平台声明 `9,8`，驱动逻辑编号 0、1 分别对应物理 8、9，选择界面设备 0 后，实例会收到 `ASCEND_RT_VISIBLE_DEVICES=1`。同时选择两颗芯片时，节点按 CANN 要求将选中的逻辑编号升序排列，传入 `ASCEND_RT_VISIBLE_DEVICES=0,1`。此时 TP 的 rank 0 对应物理 8。若外层已设置运行时可见设备，采集和选卡会进一步限定在这组逻辑编号内。设备映射缺失或重复时会拒绝启动。

推理使用 P1 或 P2，平台需要提供可读的 `/usr/local/Ascend/driver/lib64`。节点沿用平台直通的设备，按需映射驱动和工具。每个实例使用独立目录映射到 `/dev/shm`，空间来自镜像所在文件系统。选卡依赖 CANN 运行时环境变量，设备访问权限仍由外层平台控制。

#### 升级与选卡校验

建议先升级管理端，再升级节点。新版管理端将分配的 UUID 按顺序写入部署标签，新版节点会在启动前核对身份。若设备权限或可见顺序发生变化，先让节点重新上报，再重启部署。重启会按原 UUID 刷新索引。原设备已离线时，需重新选卡。旧管理端未下发 UUID 的任务仍沿用原有选卡方式。

标准 Docker 节点通过 DCMI 分别上报芯片显存和物理设备号。单芯片板卡保留原 UUID。多芯片板卡的 UUID 加入芯片号，例如 `序列号-chip0` 和 `序列号-chip1`。升级这类节点前，先停止旧版按整板分配的实例，升级后按芯片重新选卡部署，避免旧的整板预留与新的芯片分配重叠。

同一型号的驱动版本不同时，部署向导按各设备能用的镜像生成预览。需要不同构建的副本会在调度后分别生成命令。节点缺少具体型号时，平台不会自动选择芯片专用镜像。A3 驱动未知时，vLLM 默认沿用 0.23.0，选择更新版本需要节点上报兼容的驱动版本。

#### Atlas A3 实测

在 ARM64、驱动 25.5.5、Ascend910_9362、udocker 1.3.17 P1 环境下，以普通账号运行 Qwen3-0.6B。下列版本均通过单芯片模型列表查询和两次聊天生成。测试调用节点本地接口，未覆盖跨芯片并行。

| 引擎 | 平台版本 | 镜像变体 |
|---|---|---|
| MindIE | 3.1.0 | SWR，CANN 9.0.1，A3 |
| MindIE | 3.0.0 | Quay，800I-A3 |
| vLLM Ascend | 0.23.0 | Quay，v0.23.0rc1-a3，默认参数通过 ACL Graph 推理 |

在该环境下，MindIE 默认 1,000 个连接会创建约 3,000 个服务线程，生成请求可能超时。平台为 PRoot 下的 A3 启动脚本设置 32 个连接和 1 个分词进程。仅查询 `/v1/models` 无法确认模型能及时生成，请同时检查 `/v1/chat/completions`。

## 用 llmpod-node 管理节点

安装成功后，使用原安装账号在任意目录运行 `llmpod-node`。安装脚本会尝试为安装目录下的 `bin/llmpod-node` 创建软链接。

- root 安装使用 `/usr/local/bin/llmpod-node`，启动时仍会切换到专用运行账号。其他用户可以替换安装路径时，脚本会跳过全局链接。
- 普通用户安装使用 `~/.local/bin/llmpod-node`。如果 `~/bin` 已在 PATH 中而 `~/.local/bin` 不在，则使用 `~/bin`。若两者都不在 PATH 中，按安装提示执行 `export PATH="$HOME/.local/bin:$PATH"`，即可在当前终端使用。安装脚本不会修改 shell 配置。

已有同名命令、目录不可写或旧版启动程序不支持软链接时，使用安装日志中的绝对路径，例如 `/opt/llmpod/bin/llmpod-node status`。同一台机器有多个安装时，用各自的绝对路径管理。普通用户卸载或在线注销时会清理指向本次安装的个人命令链接。root 安装的全局链接随受保护的入口保留。

```bash
llmpod-node --help
llmpod-node status
llmpod-node doctor
llmpod-node logs -n 50 -f
```

| 命令 | 行为 |
| --- | --- |
| `llmpod-node` | 前台运行，日志写入终端。外部进程管理器应直接运行这个入口，并负责重启 |
| `llmpod-node start` | 后台启动，重复启动会被锁拦截。作为容器 PID 1 时保持前台 |
| `llmpod-node status` | 显示本机 PID、运行方式和目录。运行中返回 0，停止返回 3，无法确认返回 1。在线状态请看 Web 心跳 |
| `llmpod-node stop` | 请求 Node 退出，独立推理进程继续运行。已停止时也返回成功 |
| `llmpod-node restart` | 停止并重新后台启动。已停止时直接启动。前台模式交给原进程管理器重启 |
| `llmpod-node logs` | 查看后台日志末尾 100 行，用 `-n` 调整行数，用 `-f` 跟踪，Ctrl+C 退出查看 |
| `llmpod-node doctor` | 本地检查配置、目录权限、源码和运行环境匹配、udocker 引擎和 GPU 设备访问权限。无 GPU 时给出提示。不会连接管理端或执行推理 |
| `llmpod-node version` | 查看已安装的 Node 版本和运行环境 ID |
| `llmpod-node uninstall` | 确认后卸载程序。非交互执行需显式加 `--yes` |

**容器重启后**，若平台没有配置启动命令，用原账号执行 `/opt/llmpod/bin/llmpod-node start` 即可恢复，无需重新签发令牌。若能设置容器启动命令，使用 `exec /opt/llmpod/bin/llmpod-node`。后台模式由安装包内的 Python 守护一个 Node 进程。PID 1 的停止与重启由容器平台处理。

**停止和重启** 使用 `data/launcher.lock` 和仅运行账号可访问的本地 Unix 套接字 `data/node.sock`。安装目录所在文件系统需支持文件锁、Unix 套接字和目录重命名。切换版本期间请等待升级结束。停止等待超过 15 秒时命令会报错，请检查日志和状态。不会强杀进程，也不会向整个进程组发信号。

**卸载前**，在管理端停止托管推理，另行停止手动启动的推理，再运行 `llmpod-node stop`。本地卸载会检查托管实例记录，无法识别全部手动进程。卸载保留 `.env`、`data/`、`models/`、`udocker/` 和 `logs/`，root 安装还会保留专用账号与受保护的切换用户入口。使用原账号在原路径重新执行添加节点命令可复用数据。本地卸载不会注销管理端的节点记录。

**在线注销并卸载**。先删除或迁移关联部署，包括已停止的部署和显式指定该节点或设备的部署。管理端会列出阻止注销的部署名称。旧节点需先升级到支持自动卸载的版本。确认注销后，节点立即清理托管实例、任务、身份和注册凭据，删除 `src/`、`runtime/` 和普通用户的 `bin/`，随后发送卸载回执。管理端未收到成功回执会保留节点记录，需核对节点日志与机器上的目录。离线强制移除无法通知机器卸载。

模型、镜像缓存、手动创建的实例、日志及目录配置会保留。root 安装保留专用账号和 root 拥有的切换用户入口。重新添加时使用新命令，原目录可以复用，安装脚本会重新下载并校验当前发布的节点程序，即使版本号相同。仍有登记身份的节点按原配置恢复，日常升级使用管理端的升级功能。

## 目录和更新边界

| 路径 | 更新方式 |
| --- | --- |
| `src/` | 工程源码、包元数据、VERSION 和各架构的运行环境 ID。日常升级只替换这一项 |
| `bin/llmpod-node` | 固定入口。root 安装时由引导脚本维护，先切换身份再调用 `runtime/bin/` 中的管理程序。普通用户安装时管理程序均在 `bin/` |
| `runtime/` | Python、第三方依赖、udocker 工具和运行环境 ID |
| `.env` 和 `data/` | 配置、身份、任务库和升级记录，失败时恢复任务库快照 |
| `models/` 和 `udocker/` | 模型、镜像层、实例及运行状态。升级不会覆盖或删除 |
| `tmp/` 和 `logs/` | 升级临时目录和后台运行日志。升级过程中请勿清理临时文件 |

请保留整个挂载卷。旧实验版的版本目录布局不能直接覆盖安装，脚本遇到旧链接会退出。源码手工运行的进程缺少升级入口，仍需外部维护。

## 镜像运行和下载

首次安装会在实际运行用户下离线测试 P1，无法确认 seccomp 加速时实测 P2。运行 `bin/llmpod-node doctor` 查看结果。可在安装目录的 `.env` 修改以下项目，之后执行 `bin/llmpod-node restart`。配置值不加引号。

| 设置 | 用途 |
| --- | --- |
| `LLMPOD_UDOCKER_EXEC_MODE` | 手动覆盖探测结果，可选 P1、P2、F1 至 F4 |
| `LLMPOD_UDOCKER_DOWNLOAD_CONCURRENCY` | 每次镜像拉取共用的连接上限，默认 8，范围 1 至 64 |
| `LLMPOD_UDOCKER_DOWNLOAD_BPS` | 总字节数每秒，默认 0 表示不限速 |
| `LLMPOD_UDOCKER_REGISTRY_MIRRORS` | 以逗号分隔的可信 HTTPS 镜像站，仅用于匿名 Docker Hub 拉取，依次尝试后回退官方源 |

镜像目录由 `LLMPOD_UDOCKER_REPO_DIR` 指定，默认是安装目录下的 `udocker/`。大层按 32 MiB 分段，保留完成的分段，下次拉取按摘要继续。部署时间线显示拉取字节、校验、解压层数和启动状态。支持 Reflink 的文件系统可复用干净的展开目录，删除最后一个引用实例后回收。停止实例保留展开目录。镜像原始层和模型不会随实例删除。

后台守护仅在 Node 异常退出后重试。间隔依次为 3、5、10、30、60 秒，之后每次 60 秒。连续运行 10 分钟后重置退避。手动停止、注销和配置错误会结束守护。守护进程意外退出时，后台 Node 会一起退出并释放锁，独立推理进程继续运行。执行 `llmpod-node start` 可恢复管理连接。容器重建后请挂回持久卷，用相同 Manager 和集群的引导命令选择原目录，检查原 UID/GID 和数据路径。实例恢复沿用 Manager 的既有策略。

## 在线升级

在管理端点击升级，或调用 `POST /api/v1/admin/nodes/{node_id}/upgrade`。Manager 通过现有 WebSocket 通道发送目标版本，节点只从本地配置的 HTTPS 目录拉取对应源码包。管理端开启 `LLMPOD_NODE_AUTO_UPGRADE` 后，也会在注册和心跳时自动提议。自动重试在同一 Manager 进程内有 600 秒冷却期，手动升级可以立即重试。

`dispatched=true` 仅表示指令已经发出。请确认同一个节点重新上线，版本状态变为 `ok`，并查看系统审计中由节点回传的升级结果。网络异常可能导致审计通知未送达，单凭下发成功不能推断升级成功。

AMD64 节点读取安装包中的 `src/RUNTIME`，ARM64 节点读取 `src/RUNTIME.arm64`。若目标版本缺少本机架构的运行环境信息，升级会在切换前停止。ID 相同时只切换源码，ID 变化时一并校验并切换 Runtime 和普通用户启动器。存在手动或托管推理时延后环境切换。手动下发需要在停推理后重新点击，自动升级由 Manager 后续重新提议。发生回滚后，该节点相同目标版本只能手动重试。当前连接的结果显示在节点详情，历史记录见系统审计。

下载时旧 Node 继续工作。自动升级在暂停隧道前和切换前向 Manager 确认授权及目标版本。若授权撤销、目标改变或仍有任务执行，本轮自动升级会退出，不取消现有任务。SHA-256、版本及运行环境校验通过后，Node 暂停任务并关闭 SQLite，保存快照和切换记录，暂存旧源码，再用 exec 在原 PID 上启动新版本。新版本须在 60 秒内以原 ID 收到注册确认。成功后清理旧副本。Python 启动异常或注册超时会触发回滚。进程被强杀或容器重启后，手动启动 Node 时会恢复未完成的升级。

升级期间管理连接会短暂断开。独立推理进程可以继续工作。隧道模式下，节点会先等待已有推理请求结束，再切换版本。等待有超时限制，长请求可能中断。请在升级后确认数据隧道恢复在线。手动升级可能中断执行中的部署任务，请避开模型冷启动窗口。停止外层容器会一并停止推理进程。

## 运行环境维护

从只支持 `start` 的旧安装迁移到完整 CLI 需要更新一次运行环境。先用原来的方式停止节点和推理，再按下述流程维护。以后只改源码的发版可继续在 Web 升级。

如需手工离线刷新，请先停止全部推理（包括手动运行的实例）和节点，备份持久卷，再在相同挂载路径、相同用户下设置 `export LLMPOD_REFRESH_RUNTIME=1`，执行管理端新生成的 udocker 引导命令。仅在这次维护中设置该变量。脚本会检查原安装的源码和运行环境 ID 是否匹配。请勿将数据卷挂在程序目录或 `tmp/install` 下，也不要在程序目录中存放个人文件。校验通过后，脚本替换 `bin`、`runtime`、`src` 并保留配置和数据目录。若文件切换中断，重新执行引导脚本恢复。维护路径在文件替换完成时提交，未提供在线源码升级的注册失败自动回滚保证。旧安装源码中没有推理实例检查代码，脚本会用新运行环境中的版本检查。

## 从源码启动

源码方式需要 Python 3.12 或以上和 `curl`、`tar`、`find`、`file`。在包含 udocker 后端的固定源码版本目录中运行。以下命令使用 `uv` 和独立虚拟环境。

```bash
uv sync --frozen --no-dev --extra node
uv pip install --python .venv/bin/python 'udocker==1.3.17'

export LLMPOD_DEPLOYER_TYPE=udocker
export LLMPOD_UDOCKER_REPO_DIR=/opt/llmpod/udocker
export LLMPOD_UDOCKER_EXECUTABLE="$PWD/.venv/bin/udocker"
export LLMPOD_UDOCKER_EXEC_MODE=P2
export UDOCKER_DIR="$LLMPOD_UDOCKER_REPO_DIR"
export LLMPOD_NODE_ID_FILE=/opt/llmpod/data/node_id
export LLMPOD_NODE_TASK_DB=/opt/llmpod/data/node_tasks.db
export LLMPOD_NODE_TOKEN_FILE=/opt/llmpod/data/node_token
export LLMPOD_MODEL_STORE_DIR=/opt/llmpod/models
mkdir -p "$UDOCKER_DIR" /opt/llmpod/data
"$LLMPOD_UDOCKER_EXECUTABLE" install
```

为 Node 设置 `LLMPOD_NODE_MANAGER_URL`（含 `/ws/node`）、`LLMPOD_NODE_CLUSTER_ID`、`LLMPOD_NODE_ADVERTISE_IP` 和首次注册的 `LLMPOD_NODE_BOOTSTRAP_TOKEN`。把共享 Node token 写入上述 token 文件，限制为当前用户可读。宣告地址和推理端口须从网关可达。

```bash
./.venv/bin/python -m llmpod node
```

直接从源码运行时，关闭终端可能会停止 Node，升级需要手动更新源码并重启进程。持久卷保持原挂载路径，F3/F4 准备后的实例依赖其绝对路径。

本次的 vLLM 0.23.0/0.27.1、Qwen2.5-0.5B-Instruct 和 RTX 2080 Ti 组合实测使用 `LLMPOD_UDOCKER_EXEC_MODE=P2`。此模式需要外层容器允许 PRoot 跟踪本用户启动的子进程。后端会将已展开根目录映射到相同的绝对路径，并把已准备的 NVIDIA 驱动库目录加入 `LD_LIBRARY_PATH`。在本次环境中，F3 和 F2 下 vLLM 0.23.0 的模型类导入均失败。

## 验收

1. 在容器内确认没有 Docker CLI、Docker daemon、`docker.sock` 挂载或远程 `DOCKER_HOST`。保留实际 CPU、内存、共享内存和 GPU 分配记录。
2. 从 Manager 确认 Node 注册和心跳。重启 Node 后核对同一个 Node ID。
3. 用实际模型与镜像从 Manager 创建部署。核对镜像拉取任务、启动任务、就绪状态以及网关返回的真实生成。记录镜像引用、digest、任务 ID 和服务端口。
4. 从 Manager 停止部署，确认服务进程退出、端口释放，GPU 场景再确认显存释放。再次启动同版本，核对同一实例是否复用及有无下载和解包。
5. GPU 场景将 CUDA 烟测与真实生成分别记录。GPU 设备访问由外层平台授予，Node 记录运行时实际可见的设备。共享内存同样由外层平台配置。

udocker 1.3.17 的该后端以 `repo:tag` 识别镜像。部署应使用不可变发布标签。部分 Docker 字段由外层提供，例如 host IPC 和 GPU 设备权限。要求另建网络或 IPC 命名空间、重映射端口或依赖 Docker 特权的配方会返回明确错误。

本地验收使用隔离 registry。对于此类镜像源，可在 Node 启动前设置下列变量，随后用省略 registry 主机的镜像名，例如 `llmpod-lab/vllm:v0.23.0`。

```bash
export UDOCKER_REGISTRY='http://<测试 registry 地址>'
export UDOCKER_INDEX="$UDOCKER_REGISTRY"
```

## 大镜像首次启动和超时

`udocker pull` 只拉取镜像层。首次部署时，`udocker create` 会在节点上逐层展开镜像，再由 `udocker setup` 配置执行模式及驱动。此时启动任务已经是 `RUNNING`，实例仍为 `STARTING`。例如，本地 Ubuntu 24.04 amd64 验证环境中，vLLM 0.30.0 的镜像层约占 8.2 GiB，单个展开实例另占约 21 GiB，模型和临时文件还需额外空间。

Manager 从启动任务创建时开始计时。在线节点上报 `udocker` 能力且任务已经进入 `RUNNING` 时，等待容器启动的上限为 1,200 秒。尚未开始执行的任务、离线节点以及 Docker 节点仍使用 300 秒。引擎健康检查在容器启动后才开始，调整 `health_check.timeout_seconds` 不会改变解包时限。超过时限时检查节点心跳、可用空间和磁盘读写情况。

在 RTX 2080 Ti 上验证 `vllm/vllm-openai:v0.30.0` 和 Qwen2.5-0.5B-Instruct 时使用 P2、单卡、上下文长度 1024，附加参数为 `--dtype half --enforce-eager --gpu-memory-utilization 0.50 --max-num-seqs 4`。该显卡上 vLLM 使用 Triton 注意力后端。停止后用管理 API 重新启动同一部署时，核对节点本地的 udocker 实例 ID、服务端口与网关实际生成结果。
