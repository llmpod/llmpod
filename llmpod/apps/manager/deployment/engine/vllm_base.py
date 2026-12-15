"""vLLM 系列共用的容器配置和 serve 参数。此基类不参与注册。"""

from llmpod.apps.manager.deployment.engine.base import EngineAdapter, hf_nccl_env, nvidia_device_config
from llmpod.apps.manager.deployment.schemas import DeviceConfig, EngineConfig, InstanceSpec, Topology


class VLLMBaseAdapter(EngineAdapter):
    command_prefix = ["vllm", "serve"]
    command_placeholder_flags = {
        "--model": "{model_path}",
        "--served-model-name": "{served_model_name}",
        "--port": "{port}",
        "--tensor-parallel-size": "{tp}",
    }
    default_port = 8000
    default_network_mode = "host"
    default_ipc = "host"
    default_shm_size = "16g"
    default_restart_policy = "no"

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
