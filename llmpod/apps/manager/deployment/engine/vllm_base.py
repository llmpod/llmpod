"""vLLM 系列共用的容器配置和 serve 参数。此基类不参与注册。"""

from llmpod.apps.manager.deployment.engine.base import EngineAdapter, hf_nccl_env, nvidia_device_config
from llmpod.apps.manager.deployment.schemas import DeviceConfig, EngineConfig, InstanceSpec, Topology
from llmpod.core.exceptions import LLMPodValidationError


class VLLMBaseAdapter(EngineAdapter):
    command_prefix = ["vllm", "serve"]
    command_placeholder_flags = {
        "--model": "{model_path}",
        "--served-model-name": "{served_model_name}",
        "--port": "{port}",
        "--tensor-parallel-size": "{tp}",
        "--pipeline-parallel-size": "{pp}",
        "--nnodes": "{nnodes}",
        "--node-rank": "{node_rank}",
        "--master-addr": "{master_addr}",
        "--master-port": "{master_port}",
    }
    multinode_command_placeholders = ["headless"]
    default_master_port = 29501  # rendezvous（非 29500）
    default_port = 8000
    default_network_mode = "host"
    default_ipc = "host"
    default_shm_size = "16g"
    default_restart_policy = "no"

    @classmethod
    def validate_cross_node(cls, tp: int, pp: int, nnodes: int) -> None:
        """vLLM torch-elastic：pp 参与跨机分摊——总并行度 tp×pp 整除 nnodes 即可
        （tp=1/pp=2/nnodes=2 每节点 1 卡合法）。"""
        if (tp * pp) % nnodes != 0:
            raise LLMPodValidationError(
                f"topology.tp×pp({tp}×{pp}) 必须能被 nnodes({nnodes}) 整除（每节点 tp×pp/nnodes 卡）"
            )

    @staticmethod
    def _is_headless(instance: InstanceSpec) -> bool:
        return instance.node_rank > 0

    def _pp_args(self, instance: InstanceSpec) -> list[str]:
        pp = max(1, int(instance.pp))
        if pp <= 1:
            return []
        return ["--pipeline-parallel-size", str(pp)]

    def _multinode_args(
        self, instance: InstanceSpec, engine_version: str | None, *, model_type: str | None = None
    ) -> list[str]:
        """多机 elastic 五件套（--nnodes/--node-rank/--master-addr/--master-port/--headless）。

        版本/类别判据同源 ``supports_multinode_at``（旧镜像不认这些 flag，版本依据见
        image_catalog 词表）。vLLM 与 vLLM-Omni 共用。
        """
        nnodes = instance.nnodes
        if nnodes <= 1:
            return []
        if not self.supports_multinode_at(engine_version, model_type=model_type):
            raise LLMPodValidationError(
                f"{self.engine_name or 'vLLM'} {engine_version} 不支持平台的多机部署"
                "（elastic 参数 0.12 起可用；旧版多机仅 Ray 路径，未实现）"
            )
        master_port = int(instance.master_port or self.default_master_port)
        args = [
            "--nnodes",
            str(nnodes),
            "--node-rank",
            str(instance.node_rank),
            "--master-addr",
            str(instance.master_addr),
            "--master-port",
            str(master_port),
        ]
        if self._is_headless(instance):
            args.append("--headless")  # worker 不起 API server
        return args

    def command_placeholder_values(self, inst: InstanceSpec) -> dict[str, str]:
        return {"headless": "--headless" if self._is_headless(inst) else ""}

    def _serve_base_args(self, instance: InstanceSpec) -> list[str]:
        """只拼接模型与监听地址，并行参数由具体引擎决定。"""
        return [
            "--model",
            str(instance.model_path),
            "--served-model-name",
            str(instance.served_model_name or instance.model_path),
            "--host",
            "0.0.0.0",
            "--port",
            str(int(instance.port or self.default_port)),
        ]

    @classmethod
    def build_device_config(cls, instance: InstanceSpec, gpu_arch: str) -> DeviceConfig:
        if gpu_arch != "nvidia":
            raise ValueError(f"{cls.__name__} 不支持该 GPU 架构: {gpu_arch}")
        return nvidia_device_config(instance)

    @staticmethod
    def _ready_timeout(health_timeout_s: int) -> str:
        # 避免引擎在平台健康检查结束前放弃等待，至少保留一小时。
        return str(max(int(health_timeout_s), 3600))

    @classmethod
    def build_env(
        cls,
        instance: InstanceSpec,
        topology: Topology,
        engine_config: EngineConfig,
        health_timeout_s: int = 600,
    ) -> dict:
        env = hf_nccl_env(engine_config, instance, cls.default_nccl_ifname)
        env["VLLM_ENGINE_READY_TIMEOUT_S"] = cls._ready_timeout(health_timeout_s)
        return env
