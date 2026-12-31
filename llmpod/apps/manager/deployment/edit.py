"""部署参数增量编辑。逐项修改与完整命令共用预检和重启路径。"""

import re

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select

from llmpod.apps.manager.deployment.command import (
    command_argv,
    command_needs_shell,
    command_placeholder_names,
    join_command,
    render_command_template,
)
from llmpod.apps.manager.deployment.engine import get_adapter
from llmpod.apps.manager.deployment.engine.base import ParamSuggestion, StartArgs, parse_memory_utilization
from llmpod.apps.manager.deployment.image_catalog import resolve_instance_image
from llmpod.apps.manager.deployment.schemas import DeploymentConfig, InstanceSpec
from llmpod.apps.manager.deployment.task_ops import instance_start_key
from llmpod.apps.manager.tasks.task import Task
from llmpod.config.enums import ModelType
from llmpod.core.exceptions import LLMPodValidationError


class DeploymentEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    version: int = Field(ge=0, description="详情中的 deployment.version")
    image: str | None = Field(None, description="完整镜像名，空字符串恢复自动选择")
    command: str | None = Field(None, exclude=True, description="完整命令模板，空字符串恢复自动生成")
    max_model_len: int | None = Field(None, gt=0)
    kv_cache_dtype: str | None = Field(None, description="引擎精度档，空字符串恢复默认")
    gpu_memory_utilization: float | None = Field(None, gt=0, le=1)
    set_args: dict[str, str | None] = Field(
        default_factory=dict, exclude=True, description="按 flag 名增改，null 表示无值开关"
    )
    remove_args: list[str] = Field(default_factory=list)
    env: dict[str, str | None] = Field(default_factory=dict, exclude=True, description="增改环境变量，null 删除")
    force: bool = False
    restart_running: bool = Field(False, description="明确请求停止运行中的实例并按新配置重启")


_CONTEXT = {"vllm": "--max-model-len", "sglang": "--context-length", "llamacpp": "--ctx-size"}
# 适配器的 protected_flags 之外，保护短名、设备选择、并行和会绕过预算的参数。
_MANAGED = {
    "--gpu-memory-utilization",
    "--mem-fraction-static",
    "--tp-size",
    "--pp-size",
    "--ep-size",
    "--dist-init-addr",
    "--deploy-config",
    "--stage-overrides",
    "--tp",
    "-tp",
    "--pp",
    "-pp",
    "--ep",
    "-ep",
    "--dp",
    "-dp",
    "--dp-size",
    "--tensor-parallel-size",
    "--pipeline-parallel-size",
    "--data-parallel-size",
    "--nnodes",
    "--node-rank",
    "--master-addr",
    "--master-port",
    "--num-gpus",
    "--device",
    "-dev",
    "--gpu-layers",
    "--n-gpu-layers",
    "-ngl",
    "--tensor-split",
    "-ts",
    "--split-mode",
    "-sm",
    "--main-gpu",
    "-mg",
    "--model-path",
    "--served-model-name",
    "--model",
    "-m",
    "--port",
    "--host",
    "--config",
    "--config-file",
    "--kv-cache-memory-bytes",
    "--cpu-offload-gb",
    "--kv-offloading-size",
    "--no-kv-offload",
    "-nkvo",
    "--max-total-tokens",
}
_ENV = {
    "CUDA_VISIBLE_DEVICES",
    "NVIDIA_VISIBLE_DEVICES",
    "HIP_VISIBLE_DEVICES",
    "ROCR_VISIBLE_DEVICES",
    "ASCEND_VISIBLE_DEVICES",
    "ASCEND_RT_VISIBLE_DEVICES",
    "GPU_DEVICE_ORDINAL",
    "RANK",
    "LOCAL_RANK",
    "WORLD_SIZE",
    "MASTER_ADDR",
    "MASTER_PORT",
    "NCCL_SOCKET_IFNAME",
    "GLOO_SOCKET_IFNAME",
    "VLLM_HOST_IP",
    "VLLM_PORT",
    "VLLM_USE_V1",
}


def _flag(token: str) -> str:
    return token.partition("=")[0].replace("_", "-")


def _replace(tokens: list[str], names: set[str], additions: list[str]) -> list[str]:
    """移除命中的所有写法，保留其余 token 的顺序、重复项和独立的 {headless}。"""
    out = []
    i = 0
    while i < len(tokens):
        token = tokens[i]
        i += 1
        if _flag(token) not in names:
            out.append(token)
        elif "=" not in token and i < len(tokens) and not tokens[i].startswith("-") and tokens[i] != "{headless}":
            i += 1
    return out + additions


class EditForm(BaseModel):
    version: int
    status: str
    image: str
    image_editable: bool
    command: str
    command_override: bool
    nnodes: int
    protected_flags: list[str]
    param_suggestions: list[ParamSuggestion]
    kv_args: dict[str, list[str]]
    supports_context: bool
    max_model_len: int | None
    kv_cache_dtype: str
    kv_options: dict[str, str]
    gpu_memory_utilization: float | None
    memory_utilization_flag: str | None
    args: dict[str, str | None]
    managed_args: dict[str, str | None]
    inherited_args: list[str]
    env: dict[str, str]


def _supports_context(adapter, model):
    return adapter.engine_name in _CONTEXT and ModelType.is_generative(model.model_type)


def _protected(adapter, model):
    keys = set(adapter.protected_flags_for(model.model_type, model.architecture)) | _MANAGED
    keys.update(adapter.kv_cache_dtype_flags)
    keys.update(_CONTEXT.values())
    keys.update({"-c", "--cache-type-v", "-ctv", adapter.memory_utilization_flag})
    return keys


def _tokens(config, adapter, model):
    if not config.command:
        return list(config.engine_params.get("extra_args") or [])
    tokens = command_argv(config.command)
    prefix = adapter.command_prefix_at(model.model_type)
    if command_needs_shell(config.command) or not prefix or tokens[: len(prefix)] != prefix:
        raise LLMPodValidationError("自定义入口或 Shell 命令无法可靠编辑，请使用标准引擎命令")
    return tokens


def sync_command_context(spec, engine: str) -> None:
    """完整命令接管上下文时，按最终参数计算预检与调度需求。"""
    name = _CONTEXT.get(engine)
    if not name or not spec.command or not spec.topology or command_needs_shell(spec.command):
        return
    for key, value in StartArgs.parse(command_argv(spec.command)).flags.items():
        if _flag(key) == name or (engine == "llamacpp" and key == "-c"):
            if value and value.isascii() and value.isdigit() and len(value) <= 10 and int(value) > 0:
                spec.topology.max_model_len = int(value)


async def load_edit_form(db, dep, model, rows) -> EditForm:
    """优先取各实例最近下发的 argv。首次启动前或任务已清理时按实例规格组装。"""
    if not rows:
        return edit_form(dep, model)
    config = DeploymentConfig.model_validate(dep.spec or {})
    adapter = get_adapter(dep.engine)
    keys = [instance_start_key(row) for row in rows]
    tasks = (await db.execute(select(Task).where(Task.resource_key.in_(keys)))).scalars()
    latest = {}
    for task in tasks:
        previous = latest.get(task.resource_key)
        if previous is None or task.attempt > previous.attempt:
            latest[task.resource_key] = task
    snapshots = []
    images = set()
    templates = set()
    for key, row in zip(keys, rows):
        task = latest.get(key)
        payload = task.payload if task and isinstance(task.payload, dict) else {}
        spec = payload.get("spec")
        if (
            payload.get("deployment_id") != dep.deployment_id
            or payload.get("instance_id") != row.instance_id
            or not isinstance(spec, dict)
        ):
            spec = {}
        try:
            inst = InstanceSpec.model_validate(row.spec)
        except ValidationError:
            # 历史实例规格无法解析时不以其它分片的参数代表整个部署。
            return edit_form(dep, model)
        image = spec.get("image") or inst.resolved_image or config.image
        args = spec.get("args")
        if not isinstance(args, list) or not all(isinstance(arg, str) for arg in args):
            args = None
        try:
            if not image or (args is None and not config.command):
                resolved, entry = resolve_instance_image(dep.engine, adapter, config, inst, model_type=model.model_type)
                image = image or resolved
                if args is None and not config.command:
                    args = adapter.assemble_args(inst, config.topology, entry, config.engine_params)
        except LLMPodValidationError:
            # 失败部署可能尚未选到镜像，仍允许修正原始配置。
            pass
        if args is None and config.command and not command_needs_shell(config.command):
            args = command_argv(render_command_template(config.command, inst, adapter))
            prefix = adapter.command_prefix_at(model.model_type)
            if args[: len(prefix)] == prefix:
                args = args[len(prefix) :]
        images.add(image or "")
        if args is not None:
            snapshots.append(args)
        if not config.command:
            templates.add(launch_template(adapter, model, inst, args) if args else "")
    form = edit_form(dep, model, stamped_values=[row.spec.get("vram_percent") for row in rows], launch_args=snapshots)
    if len(images) == 1:
        form.image = images.pop()
    if len(templates) == 1:
        form.command = templates.pop()
    return form


def launch_template(adapter, model, inst, args):
    """与新建部署一致，实际端口、路径和多机角色只在下发时展开。"""
    prefix = adapter.command_prefix_at(model.model_type)
    if args[: len(prefix)] == prefix:
        prefix = []
    if inst.nnodes > 1 and "headless" in adapter.multinode_command_placeholders:
        args = [token for token in args if token != "--headless"]
    return adapter.command_template(prefix + args, inst)


def preview_image_command(adapter, model, config, instances, edited_utilization):
    """换镜像后按新目录参数重新组装，找不到可用镜像时在停机前报错。"""
    templates = set()
    for inst in instances:
        if inst.legacy_ascend:
            raise LLMPodValidationError("旧昇腾部署需保留原镜像")
        _, entry = resolve_instance_image(adapter.engine_name, adapter, config, inst, model_type=model.model_type)
        if not config.command:
            if edited_utilization is not None:
                inst = inst.model_copy(update={"vram_percent": edited_utilization})
            args = adapter.assemble_args(inst, config.topology, entry, config.engine_params)
            templates.add(launch_template(adapter, model, inst, args))
    return templates.pop() if len(templates) == 1 else ""


def edit_form(
    dep, model, *, stamped_values: list[float | None] | None = None, launch_args: list[list[str]] | None = None
) -> EditForm:
    config = DeploymentConfig.model_validate(dep.spec or {})
    adapter = get_adapter(dep.engine)
    tokens = command_argv(config.command) if config.command else list(config.engine_params.get("extra_args") or [])
    prefix = adapter.command_prefix_at(model.model_type)
    if config.command and tokens[: len(prefix)] == prefix:
        tokens = tokens[len(prefix) :]
    sync_command_context(config, dep.engine)
    flags = StartArgs.parse([t for t in tokens if t != "{headless}"]).flags
    protected = _protected(adapter, model)
    supports = _supports_context(adapter, model)
    kv = next((v for k, v in flags.items() if _flag(k) in adapter.kv_cache_dtype_flags), "")
    util = None
    if adapter.memory_utilization_flag and dep.engine != "vllm-omni":
        # 自定义命令按原文下发，不能用账本封顶后的预留占比覆盖显式参数。
        if config.command and not command_needs_shell(config.command):
            util = parse_memory_utilization(tokens, adapter.memory_utilization_flag)
        if util is None:
            util = adapter.effective_memory_utilization(config.engine_params, stamped_values or [], config.command)
    util_flag = adapter.memory_utilization_flag if util is not None else None
    dedicated = {util_flag}
    if supports:
        dedicated.update({_CONTEXT[dep.engine], *adapter.kv_cache_dtype_flags})
        if dep.engine == "llamacpp":
            dedicated.update({"-c", "--cache-type-v", "-ctv"})
    args = {k: v for k, v in flags.items() if _flag(k) not in protected}
    managed = {k: v for k, v in flags.items() if _flag(k) in protected - dedicated} if config.command else {}
    inherited = []
    # 下发时展开的端口、路径和各分片的差异不得写回共享模板。
    snapshots = [StartArgs.parse([t for t in argv if t != "{headless}"]).flags for argv in launch_args or []]
    original = {_flag(k) for k in flags}
    for k in dict.fromkeys(k for snapshot in snapshots for k in snapshot):
        if _flag(k) in dedicated:
            continue
        value = snapshots[0].get(k)
        if any(k not in snapshot or snapshot[k] != value for snapshot in snapshots):
            managed[k] = "各实例不同"
            args.pop(k, None)
        elif _flag(k) in protected:
            managed[k] = value
        elif _flag(k) not in original:
            if value is None or config.command:
                managed[k] = value
            else:
                args[k] = value
                inherited.append(k)
    options = adapter.kv_cache_options_for(model.model_type) if supports else []
    return EditForm(
        image=config.image or "",
        image_editable=not dep.legacy_ascend,
        command=config.command or "",
        command_override=bool(config.command),
        nnodes=max(config.topology.nnodes_values(), default=1),
        protected_flags=sorted(k for k in protected if k),
        param_suggestions=adapter.param_suggestions_for(model.model_type),
        kv_args={o.value: o.args for o in options},
        version=dep.version or 0,
        status=dep.status,
        supports_context=supports,
        max_model_len=config.topology.max_model_len,
        kv_cache_dtype=kv or "",
        kv_options={o.value: o.label for o in options},
        gpu_memory_utilization=util,
        memory_utilization_flag=util_flag,
        args=args,
        managed_args=managed,
        inherited_args=inherited,
        env={
            k: v
            for k, v in (config.engine_params.get("env") or {}).items()
            if k not in _ENV and not k.startswith("LLAMA_ARG_")
        },
    )


def edited_config(dep, model, edit: DeploymentEdit) -> DeploymentConfig:
    config = DeploymentConfig.model_validate(dep.spec or {}).model_copy(deep=True)
    adapter = get_adapter(dep.engine)
    params = config.engine_params
    context = _CONTEXT.get(dep.engine)
    util = adapter.memory_utilization_flag
    kv_flags = set(adapter.kv_cache_dtype_flags)
    if dep.engine == "llamacpp":
        kv_flags.update({"--cache-type-v", "-ctv"})
    protected = _protected(adapter, model)
    changed = set(edit.remove_args) | edit.set_args.keys()
    patch_args = bool(changed or edit.max_model_len or edit.kv_cache_dtype is not None or edit.gpu_memory_utilization)
    if not (patch_args or edit.env or edit.image is not None or edit.command is not None):
        raise LLMPodValidationError("请至少修改一项部署参数")
    if edit.image is not None:
        if dep.legacy_ascend:
            raise LLMPodValidationError("旧昇腾部署需保留原镜像")
        image = edit.image.strip()
        if image and not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._/:@-]{0,255}", image):
            raise LLMPodValidationError("镜像名格式无效")
        config.image = image or None
        config.image_tag = None
    if edit.command is not None:
        if patch_args:
            raise LLMPodValidationError("完整启动命令与逐项参数不能同时提交")
        if "\x00" in edit.command:
            raise LLMPodValidationError("启动命令不能包含空字符")
        config.command = edit.command.strip() or None
        params.pop("extra_args", None)
    for name in changed:
        if not re.fullmatch(r"--?[a-zA-Z0-9][a-zA-Z0-9_.-]*", name) or _flag(name) in protected:
            raise LLMPodValidationError(f"参数 {name} 由平台管理或名称无效，请使用对应配置项")
    additions = []
    for name, value in edit.set_args.items():
        additions.append(name)
        if value is not None:
            if command_placeholder_names(value) or "\x00" in value or value.startswith("-"):
                raise LLMPodValidationError(f"参数 {name} 的值不能包含平台占位符、空字符或其它 flag")
            additions.append(value)
    env = dict(params.get("env") or {})
    for key, value in edit.env.items():
        if not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", key) or key in _ENV or key.startswith("LLAMA_ARG_"):
            raise LLMPodValidationError(f"环境变量 {key} 由平台管理或名称无效")
        if value is None:
            env.pop(key, None)
        elif "\x00" in value:
            raise LLMPodValidationError(f"环境变量 {key} 的值无效")
        else:
            env[key] = value
    if edit.env:
        params["env"] = env

    tokens = command_argv(config.command) if config.command and not patch_args else _tokens(config, adapter, model)
    remove = {_flag(name) for name in changed}
    if edit.max_model_len is not None:
        if not context or not _supports_context(adapter, model):
            raise LLMPodValidationError("该引擎或模型不支持修改最大上下文")
        config.topology.max_model_len = edit.max_model_len
        remove.add(context)
        if dep.engine == "llamacpp":
            remove.add("-c")
        if config.command:
            additions += [context, str(edit.max_model_len)]
    if edit.kv_cache_dtype is not None:
        options = adapter.kv_cache_options_for(model.model_type)
        choice = next((o for o in options if o.value == edit.kv_cache_dtype), None)
        if not choice or not _supports_context(adapter, model):
            raise LLMPodValidationError("该引擎或模型不支持所选 KV Cache 精度")
        remove.update(kv_flags)
        for name, value in StartArgs.parse(choice.args).flags.items():
            remove.add(name)
            additions.append(name)
            if value is not None:
                additions.append(value)
    if edit.gpu_memory_utilization is not None:
        if (
            dep.engine == "vllm-omni"
            or not util
            or edit.gpu_memory_utilization > adapter.default_gpu_memory_utilization
        ):
            raise LLMPodValidationError("该引擎不支持此显存占比或超过平台上限")
        remove.add(util)
        additions += [util, str(edit.gpu_memory_utilization)]

    tokens = _replace(tokens, remove, additions)
    if any(_flag(t) in {"--kv-cache-memory-bytes", "--cpu-offload-gb", "--kv-offloading-size"} for t in tokens):
        raise LLMPodValidationError("已有自定义缓存预算或卸载参数，无法可靠核算资源")
    if util and any(_flag(t) == util for t in tokens):
        raw = adapter.raw_memory_utilization({"extra_args": tokens})
        if raw is None or raw > adapter.default_gpu_memory_utilization:
            raise LLMPodValidationError("请修正显存利用率后再部署")
    if config.command and patch_args:
        config.command = join_command(tokens)
        if command_needs_shell(config.command) or command_argv(config.command) != tokens:
            raise LLMPodValidationError("修改后无法保持命令参数，请检查参数值")
    elif not config.command and patch_args:
        params["extra_args"] = tokens
    sync_command_context(config, dep.engine)
    config.force = edit.force
    return config
