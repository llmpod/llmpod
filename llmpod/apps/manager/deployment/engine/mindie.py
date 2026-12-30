"""MindIE 引擎适配器（昇腾官方推理引擎，cann）。

MindIE 是**文件驱动引擎**：不收 CLI 参数，靠 config.json + ``mindieservice_daemon``
启动——与 vllm/sglang 的 CLI 参数型完全不同。``generate_start_args`` 产出两个
positional token ``[引导脚本, "bash"]``，经 entrypoint ``/bin/bash -c`` 拼成容器 argv
``/bin/bash -c <脚本> bash <用户flags...>``：

- ``args[1]="bash"`` 是 ``bash -c`` 的 **$0 占位**——没有它第一个用户 flag 会被 bash
  当脚本名吃掉；用户 extra_args 经三层合并落到尾部，由脚本里的 ``"$@"`` 透传 daemon。
- 引导脚本：heredoc（引号定界符，零展开）落盘 config.json → ``chmod 640``（出厂模板
  同为 640）→ 复用镜像官方入口 ``docker-entrypoint.sh`` 做环境初始化（其 source 的
  ``cann-*/share/info/ascendnpu-ir/bin/set_env.sh`` 是 aie_ops / torch 库路径的唯一
  来源，覆盖入口会缺它导致 daemon 启动即崩）→ 后台拉起 daemon + ``wait``——daemon
  若为容器 PID 1，其 setpgid(0,0) 必 EPERM 崩溃（容器 255）。
- config 结构对齐 3.1.0 出厂模板（310P3 真机核验）：``ModelConfig`` 嵌套于
  ``BackendConfig.ModelDeployConfig`` 下、worldSize 只在模型条目上（BackendConfig
  无此键）、daemon 只认 ``--config-file``（无 ``--config``/``-c``）。系统层写死
  ``httpsEnabled/interCommTLSEnabled/interNodeTLSEnabled:false``（平台是 http 反代、
  不挂证书）与 ``ipAddress:0.0.0.0 + allowAllZeroIpListening:true``（出厂 127.0.0.1
  容器外不可达）；management/metrics 端口由业务端口 +1/+2 派生（避开出厂固定口，整组
  三口经 ``service_port_band`` 在端口分配器按带登记）。

健康检查用业务口 ``/v1/models``（310P 真机实测）：MindIE 的权威就绪探针 ``/v2/health/ready``
只在管理口（``managementPort=port+1``，绑 127.0.0.2），而平台探活 URL 由 reconciler 固定按
业务口拼装、适配器只能声明 path——业务口上唯一可探的就是 ``/v1/models``。其语义弱于权威
探针：实测「HTTP 起服务」早于「模型加载完」约 10~20s，该窗口内标 READY 放进的请求会失败，
由代理侧故障切换/端点冷却兜底。设备直通照抄 vLLM cann 分支（ascend runtime + 逐卡 davinci）。
"""

from __future__ import annotations

import json
import re
import shlex
from functools import cache
from typing import Any, Callable

from llmpod.tunnel.schemas.engine import MINDIE_METRICS_OFFSET, engine_health_path
from llmpod.apps.manager.deployment.engine.base import EngineAdapter
from llmpod.apps.manager.deployment.schemas import DeviceConfig, EngineConfig, InstanceSpec, Topology
from llmpod.core.ascend import ASCEND_DRIVER_MOUNTS, ascend_devices
from llmpod.utils.hardware import ASCEND_A3_PATTERN
from llmpod.config.enums import ModelType
from llmpod.config.operations import OPENAI_CHAT
from llmpod.core.exceptions import LLMPodValidationError

# 容器内路径/入口常量（MindIE Service 3.1.0 镜像实测：310P3 x86_64 / 驱动 25.2.3 / CANN 9.0.1）
_DAEMON_PATH = "/usr/local/Ascend/mindie/latest/mindie-service/bin/mindieservice_daemon"
_CONF_PATH = "/tmp/llmpod-mindie/config.json"
_HEREDOC_TAG = "LLMPOD_CONF_EOF"
_SERVICE_HOME = "/usr/local/Ascend/mindie/latest/mindie-service"
# best-effort source 清单：CANN toolkit + ascendnpu-ir + ATB + MindIE 各层 set_env.sh，
# 镜像内路径差异由 `|| true` 吸收（缺哪层跳哪层）
_TOOLKIT_ENV = "source /usr/local/Ascend/ascend-toolkit/set_env.sh 2>/dev/null || true"
# ascendnpu-ir 层是 aie_ops / torch 库路径的来源，3.1.0 镜像由自带的 docker-entrypoint.sh
# 提供；无该入口的镜像（3.0.0/2.3.1）只能由引导脚本自己补。对已 source 过的镜像幂等
_ASCENDNPU_IR_ENV = (
    "shopt -s nullglob; "
    "for f in /usr/local/Ascend/cann-*/share/info/ascendnpu-ir/bin/set_env.sh; do "
    'source "$f" 2>/dev/null || true; break; done'
)
_MINDIE_ENV = "source /usr/local/Ascend/mindie/set_env.sh 2>/dev/null || true"
# 镜像的 ATB 只装 cxx_abi_0（2.3.1）。不传 --cxx_abi 时 set_env.sh 沿用镜像自带的
# ATB_HOME_PATH=cxx_abi_0；强传 1 会指向不存在的目录
_ATB_ENV_ABI0_VERSIONS = frozenset({"2.3.1"})


# 2.x 的 config 结构自 2.3.1 镜像出厂模板核验：``truncation`` 是 bool（3.x 是 int）、
# 无 ``layerwiseDisaggregated*`` 与 ``HealthCheckConfig``，但多出 ``*PkPwd`` 与
# ``interNodeKmcKsf*`` 键。两版键集差异过大，条件裁剪单一模板极易漏键（ConfigManager
# 逐键取值，缺键合并成 null 后读到布尔键直接崩），故各以自己的出厂模板为基线。
_CONF_2XX_VERSIONS = frozenset({"2.3.1"})


def _conf_2xx_base() -> dict:
    """2.3.1 镜像出厂 config.json 的静态骨架（实例相关值在生成处覆写）。"""
    return {
        "Version": "1.0.0",
        "ServerConfig": {
            "ipAddress": "127.0.0.1",
            "managementIpAddress": "127.0.0.2",
            "port": 1025,
            "managementPort": 1026,
            "metricsPort": 1027,
            "allowAllZeroIpListening": False,
            "maxLinkNum": 1000,
            "httpsEnabled": True,
            "fullTextEnabled": False,
            "tlsCaPath": "security/ca/",
            "tlsCaFile": ["ca.pem"],
            "tlsCert": "security/certs/server.pem",
            "tlsPk": "security/keys/server.key.pem",
            "tlsPkPwd": "security/pass/key_pwd.txt",
            "tlsCrlPath": "security/certs/",
            "tlsCrlFiles": ["server_crl.pem"],
            "managementTlsCaFile": ["management_ca.pem"],
            "managementTlsCert": "security/certs/management/server.pem",
            "managementTlsPk": "security/keys/management/server.key.pem",
            "managementTlsPkPwd": "security/pass/management/key_pwd.txt",
            "managementTlsCrlPath": "security/management/certs/",
            "managementTlsCrlFiles": ["server_crl.pem"],
            "metricsTlsCaFile": ["metrics_ca.pem"],
            "metricsTlsCert": "security/certs/metrics/server.pem",
            "metricsTlsPk": "security/keys/metrics/server.key.pem",
            "metricsTlsPkPwd": "security/pass/metrics/key_pwd.txt",
            "metricsTlsCrlPath": "security/metrics/certs/",
            "metricsTlsCrlFiles": ["server_crl.pem"],
            "kmcKsfMaster": "tools/pmt/master/ksfa",
            "kmcKsfStandby": "tools/pmt/standby/ksfb",
            "inferMode": "standard",
            "interCommTLSEnabled": True,
            "interCommPort": 1121,
            "interCommTlsCaPath": "security/grpc/ca/",
            "interCommTlsCaFiles": ["ca.pem"],
            "interCommTlsCert": "security/grpc/certs/server.pem",
            "interCommPk": "security/grpc/keys/server.key.pem",
            "interCommPkPwd": "security/grpc/pass/key_pwd.txt",
            "interCommTlsCrlPath": "security/grpc/certs/",
            "interCommTlsCrlFiles": ["server_crl.pem"],
            "openAiSupport": "vllm",
            "tokenTimeout": 600,
            "e2eTimeout": 600,
            "distDPServerEnabled": False,
        },
        "BackendConfig": {
            "backendName": "mindieservice_llm_engine",
            "modelInstanceNumber": 1,
            "npuDeviceIds": [[0]],
            "tokenizerProcessNumber": 8,
            "multiNodesInferEnabled": False,
            "multiNodesInferPort": 1120,
            "interNodeTLSEnabled": True,
            "interNodeTlsCaPath": "security/grpc/ca/",
            "interNodeTlsCaFiles": ["ca.pem"],
            "interNodeTlsCert": "security/grpc/certs/server.pem",
            "interNodeTlsPk": "security/grpc/keys/server.key.pem",
            "interNodeTlsPkPwd": "security/grpc/pass/mindie_server_key_pwd.txt",
            "interNodeTlsCrlPath": "security/grpc/certs/",
            "interNodeTlsCrlFiles": ["server_crl.pem"],
            "interNodeKmcKsfMaster": "tools/pmt/master/ksfa",
            "interNodeKmcKsfStandby": "tools/pmt/standby/ksfb",
            "kvPoolConfig": {"backend": "", "configPath": ""},
            "ModelDeployConfig": {
                "maxSeqLen": 2560,
                "maxInputTokenLen": 2048,
                "truncation": False,
                "ModelConfig": [
                    {
                        "modelInstanceType": "Standard",
                        "modelName": "",
                        "modelWeightPath": "",
                        "worldSize": 1,
                        "cpuMemSize": 0,
                        "npuMemSize": -1,
                        "backendType": "atb",
                        "trustRemoteCode": False,
                        "async_scheduler_wait_time": 120,
                        "kv_trans_timeout": 10,
                        "kv_link_timeout": 1080,
                    }
                ],
            },
            "ScheduleConfig": {
                "templateType": "Standard",
                "templateName": "Standard_LLM",
                "cacheBlockSize": 128,
                "maxPrefillBatchSize": 50,
                "maxPrefillTokens": 8192,
                "prefillTimeMsPerReq": 150,
                "prefillPolicyType": 0,
                "decodeTimeMsPerReq": 50,
                "decodePolicyType": 0,
                "maxBatchSize": 200,
                "maxIterTimes": 512,
                "maxPreemptCount": 0,
                "supportSelectBatch": False,
                "maxQueueDelayMicroseconds": 5000,
                "maxFirstTokenWaitTime": 2500,
            },
        },
        "LogConfig": {
            "dynamicLogLevel": "",
            "dynamicLogLevelValidHours": 2,
            "dynamicLogLevelValidTime": "",
        },
        "EnableDynamicAdjustTimeoutConfig": False,
    }


def _conf_2xx(instance, port: int, world: int, served: str) -> dict:
    """以 2.x 出厂模板为基线，套用与 3.x 相同的平台管控覆写。"""
    conf = _conf_2xx_base()
    server = conf["ServerConfig"]
    server.update(
        {
            "ipAddress": "0.0.0.0",
            "port": port,
            "managementPort": port + 1,
            "metricsPort": port + MINDIE_METRICS_OFFSET,
            "allowAllZeroIpListening": True,
            "httpsEnabled": False,
            "interCommTLSEnabled": False,
        }
    )
    backend = conf["BackendConfig"]
    backend["npuDeviceIds"] = [list(range(world))]
    backend["interNodeTLSEnabled"] = False
    deploy = backend["ModelDeployConfig"]
    deploy["maxSeqLen"] = 8192
    deploy["maxInputTokenLen"] = 7680
    model = deploy["ModelConfig"][0]
    model.update(
        {
            "modelName": str(served),
            "modelWeightPath": str(instance.model_path),
            "worldSize": world,
            "trustRemoteCode": True,
        }
    )
    return conf


def _env_sources(engine_version: str | None) -> tuple[str, ...]:
    """按版本渲染 source 清单（ATB 的 ABI 档随镜像内实际安装的 ABI 变化）。"""
    # ATB 层显式钉 cxx_abi=1：set_env.sh 的 get_cxx_abi_option() 用
    # `$(python3 -c 'import torch; print(...)') == "True"` 判 ABI，任何 stdout 污染都会
    # 击穿它——ASCEND_SLOG_PRINT_TO_STDOUT=1 时 libascend_hal.so 往 stdout 追加驱动
    # 错误日志，捕获值变多行脏串 → 误判 ABI=0 → 加载 cxx_abi_0 版 libatb.so，与镜像内
    # 全部 ABI1 编译的消费者混用，daemon 在 warmup 建图（GraphOperation 构造）内按 ABI0
    # 字符串布局解析 ABI1 的 SSO 字符串 SIGSEGV（容器 134，NPU 节点 A/B 实验实锤）。
    # --cxx_abi=1 让脚本跳过 torch 探测
    atb = "source /usr/local/Ascend/nnal/atb/set_env.sh"
    if engine_version not in _ATB_ENV_ABI0_VERSIONS:
        atb += " --cxx_abi=1"
    return (_TOOLKIT_ENV, _ASCENDNPU_IR_ENV, atb + " 2>/dev/null || true", _MINDIE_ENV)


# torch 安装路径（镜像实测）：mindie-llm set_env.sh 用 python3 -c 'import torch' 探测
# 此路径，设备被节点代理占用（DCMI -8020）时探测仍会打印正确路径，但 CANN/driver 把
# 错误日志写进 **stdout**（2>/dev/null 挡不住），$(...) 连日志一起捕获成多行脏值 →
# torch/lib 拼出非法目录进 LD_LIBRARY_PATH，daemon 报 libtorch_cpu.so 缺失退出 127。
# 脏值非空，空值兜底（${VAR:-…}）拦不住，只能不信任探测结果、强制覆写为已核验路径
_TORCH_INSTALL_PATH = "/usr/local/lib64/python3.11/site-packages/torch"


def _needs_fp16_patch(instance: InstanceSpec) -> bool:
    if instance.legacy_ascend:
        # 26.12.18 生成的引导脚本始终执行此步骤。保留原模板，避免重启时改变模型精度。
        return True
    model = (instance.target_gpu_model or "").upper()
    return not model or "310P" in model or "300I" in model


def _bootstrap_script(conf: dict, instance: InstanceSpec, engine_version: str | None = None) -> str:
    """渲染落盘 config.json 并拉起 daemon 的 bash 脚本（``bash -c`` 的脚本体）。"""
    payload = json.dumps(conf, indent=2, ensure_ascii=False)
    # 310P / 300I 需要改写 bf16。无型号的旧部署保持原模板，A3 保留模型原始配置。
    if _needs_fp16_patch(instance):
        platform_setup = (
            f'sed -i \'s/"torch_dtype": *"bfloat16"/"torch_dtype": "float16"/\' '
            f"{shlex.quote(str(instance.model_path) + '/config.json')} 2>/dev/null || true\n"
        )
    elif ASCEND_A3_PATTERN.search(instance.target_gpu_model or ""):
        # A3 在 PRoot 下初始化八个分词进程耗时过长。默认 1000 连接还会创建约 3000 个
        # RunEP 线程，频繁系统调用挤占 PRoot 跟踪进程，导致生成请求超时。
        platform_setup = (
            'if [[ "$container_execmode" == P[12] ]]; then\n'
            """  sed -i -e 's/"tokenizerProcessNumber": 8,/"tokenizerProcessNumber": 1,/' """
            f"""-e 's/"maxLinkNum": 1000,/"maxLinkNum": 32,/' {_CONF_PATH}\n"""
            "fi\n"
        )
    else:
        platform_setup = ""
    script = (
        "set -e\n"
        "mkdir -p /tmp/llmpod-mindie\n"
        f"cat > {_CONF_PATH} <<'{_HEREDOC_TAG}'\n{payload}\n{_HEREDOC_TAG}\n"
        f"chmod 640 {_CONF_PATH}\n"
        + platform_setup
        + "".join(f"{s}\n" for s in _env_sources(engine_version))
        # source 链会把 PYTORCH_INSTALL_PATH 覆盖成多行脏值（见 _TORCH_INSTALL_PATH
        # 注释），空值兜底拦不住非空的脏值——不信任探测结果，直接覆写并把 torch/lib
        # 注入链接路径（ld.so 会跳过脏目录）。设备真被占时 daemon 会在设备初始化处
        # 以真实错误暴露（不再是误导性的 127）
        + f"PYTORCH_INSTALL_PATH={_TORCH_INSTALL_PATH}\n"
        + "export PYTORCH_INSTALL_PATH\n"
        + 'export LD_LIBRARY_PATH="$PYTORCH_INSTALL_PATH/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"\n'
        + f"cd {_SERVICE_HOME} 2>/dev/null || true\n"
        # daemon 不能做容器 PID 1：PID 1 是 session leader，daemon 启动期的 setpgid(0,0)
        # 必返 EPERM（MIE04E01011C），视为致命错退出 → 容器 ExitCode 255（NPU 节点
        # 实测）。改为后台子进程拉起 + wait 收尸；TERM 转发给它优雅退出，容器退出码
        # 透传 daemon 退出码（readiness/事件面板靠它识别引擎崩溃）
        + f'{_DAEMON_PATH} --config-file {_CONF_PATH} "$@" &\n'
        + "child=$!\n"
        + "trap 'kill -TERM \"$child\" 2>/dev/null' TERM INT\n"
        + "status=0\n"
        + 'wait "$child" || status=$?\n'
        + 'wait "$child" 2>/dev/null\n'
        + "trap - TERM INT\n"
        + 'exit "$status"\n'
    )
    return script


def _json_escape(value: str | None) -> str:
    """JSON 字符串值的内容层转义（去掉 ``json.dumps`` 的外层引号）。"""
    return json.dumps(str(value or ""), ensure_ascii=False)[1:-1]


class MindIEAdapter(EngineAdapter):
    """MindIE 适配器（昇腾 NPU，310P / Atlas A3）。"""

    supported_formats = ["safetensors"]
    supported_gpu_archs = ["cann"]
    # 首期只声明已验证的 LLM chat（embedding/rerank 未验证，fail-closed 不声明）
    supported_categories = [ModelType.LLM]
    supported_operations = [OPENAI_CHAT]
    supported_parallel = []  # 单机单组为主；tp 由 worldSize=npu 数表达，不设并行 flag
    supports_multinode = False  # 多机需 ranktable 编排且量化不支持多机
    trust_remote_code_flag = None  # 无 CLI flag——由 config 的 trustRemoteCode 表达
    supported_features = []
    # 系统必控 flag：config 路径由引导脚本持有，用户 extra_args 同名会被忽略
    # （daemon 只认 --config-file，无 --config/-c——310P 真机 strings 实证）
    protected_flags = ["--config-file"]
    param_suggestions = []  # MindIE 调参项是 config 字段非 CLI flag，不诱导用户塞 flag

    # 复用镜像官方入口（3.1.0 镜像自带）：其 source 的 ascendnpu-ir set_env.sh 是
    # aie_ops / torch 库路径的来源，覆盖掉会让 daemon 启动即崩（ExitCode 127）。
    # 入口最后 `exec "$@"`，对 bash -c 透明。3.0.0/2.3.1 镜像没有该文件，走
    # ``entrypoint_at`` 的 bash -c 分支，环境初始化由引导脚本自己补（见 _env_sources）。
    entrypoint = ["/usr/local/bin/docker-entrypoint.sh", "/bin/bash", "-c"]
    # 镜像自带上面这个入口的版本；其余版本（含未知）直接 bash -c 跑引导脚本
    _IMAGE_ENTRYPOINT_VERSIONS = frozenset({"3.1.0"})

    def entrypoint_at(self, engine_version: str | None, *, model_type: str | None = None) -> list[str] | None:
        """按镜像实际提供的入口选容器入口（3.0.0/2.3.1 无 docker-entrypoint.sh）。"""
        if engine_version in self._IMAGE_ENTRYPOINT_VERSIONS:
            return self.entrypoint
        return ["/bin/bash", "-c"]

    def is_platform_generated_command(self, command: str | None) -> bool:
        """只重新生成完整匹配的平台模板，保留所有用户编辑。"""
        return bool(command and command.strip() in _platform_templates())

    # 用户 flag 靠引导脚本的 "$@" 透传给 daemon；命令模式整条命令替换掉脚本，flag 无处
    # 落地（拼在 exit 之后永远不执行），静默丢弃比拒绝更糟。
    command_extra_args_error = (
        "MindIE 的完整启动命令模式下不支持额外启动参数（extra_args）："
        "命令会整条替换引导脚本，参数无处落地。请把参数直接写进命令，或清空命令改用平台自动生成"
    )

    # 容器/服务默认值（host 网络同 vLLM cann 先例）
    default_port = 1025  # MindIE Service 业务端口出厂值
    # 一个实例占三个相邻口：业务口 + 管理口（port+1）+ 指标口（port+2）。端口分配
    # 按整组登记（见 EngineAdapter.service_port_band），防同节点下一实例主口撞进派生口
    service_port_band = 3
    default_network_mode = "host"
    default_ipc = "host"
    default_shm_size = "16g"
    default_restart_policy = "no"

    supported_protocols = ["openai"]

    def topology_conflict(self, arch: str, topology) -> str | None:
        """cann（MindIE）拓扑硬冲突：多机与 pp>1 都不支持——与 generate_start_args
        的组装事实同口径（config 只会渲染单机组，放行只会拉起互不相识的容器各自挂死）。

        自动回落序据此剔除 cann；手选卡路径在创建期就拒（同 vLLM cann 判据）。
        """
        if arch != "cann" or topology is None:
            return None
        units = topology.per_copy_units()
        if any(int(u.nnodes or 1) > 1 for u in units):
            return "MindIE 暂不支持多机部署（多机需 ranktable 等额外编排，量化亦不支持多机）"
        if all(max(1, int(u.pp or 1)) <= 1 for u in units):
            return None
        return "MindIE 暂不支持流水线并行（pp>1）"

    @classmethod
    def build_device_config(cls, instance: InstanceSpec, gpu_arch: str) -> DeviceConfig:
        if gpu_arch == "cann":
            # 与 VLLMAdapter 的 cann 分支同构：ascend runtime + /dev/davinci* 直通 +
            # 宿主 driver/dcmi 只读挂载（gpus=None，不走 nvidia device_requests）
            return DeviceConfig(
                runtime="ascend",
                gpus=None,
                driver_mounts=ASCEND_DRIVER_MOUNTS,
                extra_devices=ascend_devices(instance.ascend_device_ids),
                privileged=False,
                cap_add=[],
            )
        raise NotImplementedError(f"MindIE 不支持的软件栈：{gpu_arch}")

    @classmethod
    def build_env(
        cls,
        instance: InstanceSpec,
        topology: Topology,
        engine_config: EngineConfig,
        health_timeout_s: int = 600,
    ) -> dict:
        # Docker 已通过物理号限定挂载。容器内的 CANN 逻辑编号由驱动分配，无需再次过滤。
        ids = ",".join(str(i) for i in instance.ascend_device_ids)
        env = {"ASCEND_VISIBLE_DEVICES": ids}
        if instance.legacy_ascend or not instance.ascend_phy_ids:
            # 旧节点沿用原配置。udocker 会在启动前根据本机映射覆盖两个变量。
            env["ASCEND_RT_VISIBLE_DEVICES"] = ids
        # 只曝设备可见性。绝不能注入 ASCEND_SLOG_PRINT_TO_STDOUT=1：它让 libascend_hal.so
        # 往 stdout 写驱动日志，污染 ATB set_env.sh 的 ABI 探测命令替换（见 _env_sources
        # 注释），误加载 cxx_abi_0 版 libatb.so 导致 warmup 建图 SIGSEGV（容器 134，
        # NPU 节点 A/B 实验实锤）——当初为「容器日志可见性」加的这行正是容器退出码
        # 134 的根因。
        # CANN/mindie 日志走默认文件路径（容器可写层 /root/ascend/log），daemon 的 Python
        # 级错误仍走 stderr 进容器日志，排障能力不降
        return env

    @classmethod
    def health_check(cls) -> tuple[str, Callable[[Any], bool]]:
        # 业务口上的事实唯一探针（真机实测：/health、/healthz、/readyz 在业务口恒 404，
        # 权威探针 /v2/health/ready 只在管理口 127.0.0.2:port+1，平台探活 URL 够不着）。
        # 弱语义：/v1/models 比「模型加载完」早约 10~20s 返回 200，早放流量由代理侧
        # 故障切换/冷却兜底——接受该窗口是「不动 reconciler 共用逻辑」的取舍
        return engine_health_path("mindie"), lambda r: getattr(r, "status_code", 0) == 200

    def generate_start_args(
        self,
        instance: InstanceSpec,
        topology: Topology,
        engine_params: dict,
        *,
        engine_version: str | None = None,
    ) -> list[str]:
        # 判**本实例**自己的形状而非整拓扑（同 vLLM _ascend_args）：异构副本里兄弟份
        # 用 pp>1 不该把 pp=1 的 cann 份连带拒掉
        own = Topology(
            tp=max(1, int(instance.tp or 1)),
            pp=max(1, int(instance.pp or 1)),
            nnodes=max(1, int(instance.nnodes or 1)),
        )
        conflict = self.topology_conflict("cann", own)
        if conflict is not None:
            raise LLMPodValidationError(f"{conflict}；请单机部署或换 vllm 引擎")

        port = int(instance.port or self.default_port)
        world = len(instance.assigned_gpus or [0])
        served = instance.served_model_name or instance.model_path
        # 2.x 与 3.x 出厂模板键集差异过大，各以自己的模板为基线（见 _CONF_2XX_VERSIONS）
        if engine_version in _CONF_2XX_VERSIONS:
            conf = _conf_2xx(instance, port, world, served)
            return [_bootstrap_script(conf, instance, engine_version), "bash"]
        # 出厂模板**全量键集**，只覆写平台管控项（真机核验教训：ConfigManager 按
        # 模板逐键取值，省略的键内部合并成 null，读到布尔键直接 type_error.302 崩溃，
        # 故 TLS 证书路径等惰性键也原样保留——TLS 三开关关闭时它们不被使用）。
        # 平台覆写：0.0.0.0 监听 + https/interComm/interNode TLS 关（http 反代）、
        # 派生端口、npuDeviceIds 逻辑重编号、模型四维、maxSeqLen=8192（出厂 2560
        # 过小）且约束 maxSeqLen = maxInputTokenLen + maxIterTimes（出厂同式）。
        conf = {
            "Version": "1.0.0",
            "ServerConfig": {
                "ipAddress": "0.0.0.0",
                "managementIpAddress": "127.0.0.2",
                "port": port,
                # 派生口避开出厂固定 1026/1027（多实例同用出厂值必撞）；整组三口
                # 经 service_port_band=3 在端口分配器登记，下一实例主口不会落进 8001/8002
                "managementPort": port + 1,
                "metricsPort": port + MINDIE_METRICS_OFFSET,
                "allowAllZeroIpListening": True,
                "maxLinkNum": 1000,
                "httpsEnabled": False,
                "fullTextEnabled": False,
                "tlsCaPath": "security/ca/",
                "tlsCaFile": ["ca.pem"],
                "tlsCert": "security/certs/server.pem",
                "tlsPk": "security/keys/server.key.pem",
                "tlsCrlPath": "security/certs/",
                "tlsCrlFiles": ["server_crl.pem"],
                "managementTlsCaFile": ["management_ca.pem"],
                "managementTlsCert": "security/certs/management/server.pem",
                "managementTlsPk": "security/keys/management/server.key.pem",
                "managementTlsCrlPath": "security/management/certs/",
                "managementTlsCrlFiles": ["server_crl.pem"],
                "metricsTlsCaFile": ["metrics_ca.pem"],
                "metricsTlsCert": "security/certs/metrics/server.pem",
                "metricsTlsPk": "security/keys/metrics/server.key.pem",
                "metricsTlsCrlPath": "security/metrics/certs/",
                "metricsTlsCrlFiles": ["server_crl.pem"],
                "inferMode": "standard",
                "interCommTLSEnabled": False,
                # 出厂原值 1121：interComm 只在 distDPServerEnabled（平台恒关）时使用，
                # 不参与派生端口序列（+1/+2 只护 management/metrics）
                "interCommPort": 1121,
                "interCommTlsCaPath": "security/grpc/ca/",
                "interCommTlsCaFiles": ["ca.pem"],
                "interCommTlsCert": "security/grpc/certs/server.pem",
                "interCommPk": "security/grpc/keys/server.key.pem",
                "interCommTlsCrlPath": "security/grpc/certs/",
                "interCommTlsCrlFiles": ["server_crl.pem"],
                "openAiSupport": "vllm",
                "tokenTimeout": 600,
                "e2eTimeout": 600,
                "distDPServerEnabled": False,
                "layerwiseDisaggregated": False,
                "layerwiseDisaggregatedRoleType": "",
                "layerwiseDisaggregatedMasterIpAddress": "127.0.0.3",
                "layerwiseDisaggregatedSlaveIpAddress": ["127.0.0.4"],
                "layerwiseDisaggregatedDataPort": 10024,
                "layerwiseDisaggregatedCrtlPort": [10001, 10002],
                "HealthCheckConfig": {"npuUsageThreshold": 0},
            },
            "BackendConfig": {
                "backendName": "mindieservice_llm_engine",
                "modelInstanceNumber": 1,
                # 进程可见设备对应的索引为 0..world-1。
                "npuDeviceIds": [list(range(world))],
                "tokenizerProcessNumber": 8,
                "multiNodesInferEnabled": False,
                "multiNodesInferPort": 1120,
                "interNodeTLSEnabled": False,
                "interNodeTlsCaPath": "security/grpc/ca/",
                "interNodeTlsCaFiles": ["ca.pem"],
                "interNodeTlsCert": "security/grpc/certs/server.pem",
                "interNodeTlsPk": "security/grpc/keys/server.key.pem",
                "interNodeTlsCrlPath": "security/grpc/certs/",
                "interNodeTlsCrlFiles": ["server_crl.pem"],
                "kvPoolConfig": {"backend": "", "configPath": ""},
                "ModelDeployConfig": {
                    "maxSeqLen": 8192,
                    "maxInputTokenLen": 7680,
                    "truncation": 0,
                    "ModelConfig": [
                        {
                            "modelInstanceType": "Standard",
                            "modelName": str(served),
                            "modelWeightPath": str(instance.model_path),
                            "worldSize": world,
                            "cpuMemSize": 0,
                            "npuMemSize": -1,
                            "backendType": "atb",
                            "trustRemoteCode": True,
                            "async_scheduler_wait_time": 120,
                            "kv_trans_timeout": 10,
                            "kv_link_timeout": 1080,
                            "models": {
                                "layerwiseDisaggregatedMasterDeviceNum": 2,
                                "layerwiseDisaggregatedSlaveDeviceNum": 8,
                            },
                        }
                    ],
                },
                "ScheduleConfig": {
                    "templateType": "Standard",
                    "templateName": "Standard_LLM",
                    "cacheBlockSize": 128,
                    "maxPrefillBatchSize": 50,
                    "maxPrefillTokens": 8192,
                    "prefillTimeMsPerReq": 150,
                    "prefillPolicyType": 0,
                    "decodeTimeMsPerReq": 50,
                    "decodePolicyType": 0,
                    "maxBatchSize": 200,
                    "maxIterTimes": 512,
                    "maxPreemptCount": 0,
                    "supportSelectBatch": False,
                    "maxQueueDelayMicroseconds": 5000,
                    "maxFirstTokenWaitTime": 2500,
                },
            },
            "LogConfig": {
                "dynamicLogLevel": "",
                "dynamicLogLevelValidHours": 2,
                "dynamicLogLevelValidTime": "",
            },
            "EnableDynamicAdjustTimeoutConfig": False,
        }
        return [_bootstrap_script(conf, instance, engine_version), "bash"]

    def command_run_argv(
        self,
        rendered: str,
        arch: str,
        *,
        engine_version: str | None = None,
        model_type: str | None = None,
    ) -> tuple[list[str] | None, list[str]]:
        """用户命令经镜像入口执行（覆盖它会让 CANN 环境初始化丢失）；``"bash"`` 是 $0 占位。"""
        return self.entrypoint_at(engine_version), [rendered, "bash"]

    def command_template(self, tokens: list[str], inst: InstanceSpec) -> str:
        """把 ``[引导脚本, "bash"]`` 反推成模板：脚本里的实例值换成占位符。

        脚本就是整条命令，``tokens[1:]`` 不输出（$0 占位与 extra_args 落在 ``exit``
        之后永不执行）。JSON 字段用 ``*_json`` 占位符（JSON 与 shell 引号规则不同），
        其余按字面量精确替换；任一处失配即抛错，不把预检的占位值静默固化进模板。
        """
        script, port = tokens[0], int(inst.port or self.default_port)
        served = json.dumps(str(inst.served_model_name or inst.model_path or ""), ensure_ascii=False)
        path = str(inst.model_path or "")
        subs = [
            (f'"port": {port},', '"port": {port},'),
            (f'"managementPort": {port + 1},', '"managementPort": {management_port},'),
            (f'"metricsPort": {port + MINDIE_METRICS_OFFSET},', '"metricsPort": {metrics_port},'),
            (f'"worldSize": {len(inst.assigned_gpus or [0])},', '"worldSize": {tp},'),
            (f'"modelName": {served},', '"modelName": "{served_model_name_json}",'),
            (f'"modelWeightPath": {json.dumps(path, ensure_ascii=False)},', '"modelWeightPath": "{model_path_json}",'),
        ]
        if _needs_fp16_patch(inst):
            subs.append((shlex.quote(path + "/config.json"), "{model_path}/config.json"))
        for old, new in subs:
            if script.count(old) != 1:
                raise LLMPodValidationError(f"MindIE 引导脚本形态变化，无法反推完整启动命令：{old!r}")
            script = script.replace(old, new)
        tpl, hits = re.subn(r'"npuDeviceIds": \[\s*\[[^\]]*\]\s*\],', '"npuDeviceIds": [[{device_ids}]],', script)
        if hits != 1:
            raise LLMPodValidationError("MindIE 引导脚本形态变化，无法反推 npuDeviceIds 占位符")
        return tpl

    def command_placeholder_values(self, inst: InstanceSpec) -> dict[str, str]:
        """MindIE 的派生占位符（管理口/指标口/设备列表）与 JSON 转义值。

        ``tp`` 按本实例 NPU 数回填而非实例 tp：自动生成的 worldSize 与 npuDeviceIds
        都取 ``len(assigned_gpus)``，模板要还原成同一份值（调度保证卡数 == tp，两者
        正常相等；直接取卡数才不会在异常态下与预览分叉）。
        """
        port = int(inst.port or self.default_port)
        world = len(inst.assigned_gpus or [0])
        return {
            "tp": str(world),
            "management_port": str(port + 1),
            "metrics_port": str(port + MINDIE_METRICS_OFFSET),
            "device_ids": ",".join(str(i) for i in range(world)),
            # 去掉外层引号：模板里已自带 `"…"`，值只需内容层的转义
            "served_model_name_json": _json_escape(inst.served_model_name or inst.model_path),
            "model_path_json": _json_escape(inst.model_path),
        }


@cache
def _platform_templates() -> frozenset[str]:
    """占位符模板与实例无关。兼容旧版没有 ascendnpu-ir 初始化的 3.x 模板。"""
    adapter = MindIEAdapter()
    inst = InstanceSpec(model_path="<model>", gpu_arch="cann", port=adapter.default_port)
    templates = set()
    for version in ("3.1.0", "2.3.1"):
        args = adapter.generate_start_args(inst, Topology(), {}, engine_version=version)
        template = adapter.command_template(args, inst).strip()
        templates.add(template)
        # 兼容此前 source 失败时会直接退出的完整模板。
        templates.add(template.replace('source "$f" 2>/dev/null || true', 'source "$f"'))
        if version == "3.1.0":
            templates.add(template.replace(_ASCENDNPU_IR_ENV + "\n", ""))
        # 识别新旧配置的三种脚本形态，跨型号/版本重调度时按实际硬件重新生成。
        for model in ("Ascend910_9362", "910B4"):
            target = inst.model_copy(update={"target_gpu_model": model})
            args = adapter.generate_start_args(target, Topology(), {}, engine_version=version)
            templates.add(adapter.command_template(args, target).strip())
    return frozenset(templates)
