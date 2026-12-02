# Ubuntu 容器中的 Python Node 与 udocker

Node 以普通用户运行，连接现有 Manager。由外层容器平台分配 GPU、可写持久卷和推理服务端口。容器内需要 Python 3.12 或以上，以及 udocker 执行工具所需的 `curl`、`tar`、`find` 和 `file`。模型权重可以由外层以只读卷提供。

## 安装和启动

在包含 udocker 后端的固定源码版本目录中运行。以下命令使用 `uv` 和独立虚拟环境。

```bash
uv sync --frozen --no-dev --extra node
uv pip install --python .venv/bin/python 'udocker==1.3.17'

export LLMPOD_DEPLOYER_TYPE=udocker
export LLMPOD_UDOCKER_REPO_DIR=/persistent/llmpod/udocker
export LLMPOD_UDOCKER_EXECUTABLE="$PWD/.venv/bin/udocker"
export LLMPOD_UDOCKER_EXEC_MODE=F3
export UDOCKER_DIR="$LLMPOD_UDOCKER_REPO_DIR"
export LLMPOD_NODE_ID_FILE=/persistent/llmpod/node_id
export LLMPOD_NODE_TASK_DB=/persistent/llmpod/node_tasks.db
export LLMPOD_NODE_TOKEN_FILE=/persistent/llmpod/node_token
export LLMPOD_MODEL_STORE_DIR=/data/models
mkdir -p "$UDOCKER_DIR"
"$LLMPOD_UDOCKER_EXECUTABLE" install
```

为 Node 设置 `LLMPOD_NODE_MANAGER_URL`（含 `/ws/node`）、`LLMPOD_NODE_CLUSTER_ID`、`LLMPOD_NODE_ADVERTISE_IP` 和首次注册的 `LLMPOD_NODE_BOOTSTRAP_TOKEN`。把共享 Node token 写入上述 token 文件，限制为当前用户可读。宣告地址和推理端口须从网关可达。

```bash
./.venv/bin/python -m llmpod node
```

正式运行由外层平台守护 Node 进程。Node 升级由外层更新安装版本后重启进程。持久卷保持原挂载路径，F3/F4 准备后的实例依赖其绝对路径。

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
