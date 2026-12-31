"""原卡编辑：预检无写入、最终命令、落库和账本一致。"""

from copy import deepcopy
from unittest.mock import AsyncMock, patch

import pytest
from pydantic import ValidationError

from llmpod.apps.manager.deployment import feasibility, orchestrator
from llmpod.apps.manager.deployment.command import command_argv, resource_params
from llmpod.apps.manager.deployment.edit import DeploymentEdit, edit_form, edited_config, load_edit_form
from llmpod.apps.manager.deployment.engine import get_adapter
from llmpod.apps.manager.deployment.schemas import DeploymentConfig, InstanceSpec
from llmpod.apps.manager.deployment.task_ops import instance_start_key
from llmpod.apps.manager.tasks.task import Task
from llmpod.apps.webserver.routes.admin import deployment as api
from llmpod.core.exceptions import Conflict, ErrorCode, LLMPodValidationError
from llmpod.apps.manager.deployment.models import DeploymentGpuAssignment, Instance, ModelDeployment
from llmpod.apps.manager.nodes.models import Gpu
from llmpod.models.model import Model
from llmpod.models.node import Node
from llmpod.services import audit_service
from tests.integration._fakes import admin_session
from tests.unit import test_orchestrator_restart as restart

session = restart.session
patched_db = restart.patched_db
orch = restart.orch
legacy_ascend = restart.legacy_ascend


@pytest.fixture(autouse=True)
def resource_snapshot(monkeypatch):
    # 重启用的 FakeSession 仅支持单表，替换预检的集群联表查询，保留实际容量判断。
    async def gpu_resources(db, cluster_id, *, used_vram):
        return [
            feasibility.GPUResource(cluster_id, "test", g.arch, g.total_vram_gb, g.name, 0)
            for g in db.all(Gpu)
            if g.status == "online"
        ]

    cpu = feasibility.NodeResource(1, "test", "n1", "test", 0, 0, 0, 64, 64, False, False)
    monkeypatch.setattr(feasibility, "_collect_gpu_resources", gpu_resources)
    monkeypatch.setattr(feasibility, "collect_node_resources", AsyncMock(return_value=[cpu]))


async def _submit(db, dep, edit):
    with patch.object(audit_service, "_write_audit", new_callable=AsyncMock) as write:
        await api.edit_deployment(deployment_id=dep.deployment_id, request=edit, db=db, user=admin_session())
    write.assert_awaited_once()
    entry = write.await_args.args[0]
    assert entry.resource_id == dep.deployment_id and entry.result == "success"
    assert "env" not in entry.detail["params"]["request"]
    assert "set_args" not in entry.detail["params"]["request"]
    assert "command" not in entry.detail["params"]["request"]


@pytest.fixture
def data(patched_db, orch, monkeypatch):
    db = patched_db
    restart._seed(db)
    model = db.all(Model)[0]
    model.model_type = "llm"
    model.format = "safetensors"
    model.size_gb = 5.0
    db.preload(Node(id="n1", hostname="test", cluster_id=1, ip="10.0.0.1", status="online", memory_gb=64))
    dep = db.all(ModelDeployment)[0]
    dep.version = 3
    dep.spec["topology"]["max_model_len"] = 16384
    inst = db.all(Instance)[0]
    inst.spec = {**inst.spec, "vram_percent": 0.8}
    monkeypatch.setattr(orchestrator, "get_orchestrator", lambda: orch)
    return db, dep, model, inst, orch


@pytest.mark.parametrize("edit", [False, True])
async def test_existing_sglang_keeps_launch_options_on_restart_and_edit(data, edit):
    db, dep, model, inst, manager = data
    dep.engine = "sglang"
    dep.spec["image"] = "lmsysorg/sglang:v1.0.0"
    dep.spec["engine_params"] = {"env": {"MY_ENV": "1"}}
    original = deepcopy(dep.spec)
    if edit:
        change = DeploymentEdit(version=dep.version, max_model_len=8192)
        await api.inspect_edit(dep.deployment_id, change, db)
        assert dep.spec == original
        await _submit(db, dep, change)
        assert dep.spec["topology"]["max_model_len"] == 8192
    else:
        await manager.restart(dep.deployment_id)
        assert dep.spec == original

    run = orchestrator.build_run_spec(dep, model, InstanceSpec.model_validate(inst.spec))
    assert "--enable-cache-report" not in run.args
    assert "SGLANG_ENABLE_HEALTH_ENDPOINT_GENERATION" not in run.env
    assert run.env["MY_ENV"] == "1"


@pytest.mark.parametrize("command", [True, False])
async def test_edit_in_place(data, command):
    db, dep, model, inst, manager = data
    dep.spec["engine_params"] = {"env": {"A": "a", "B": "b"}, "extra_args": ["--bad-arg", "abc"]}
    if command:
        dep.spec["command"] = (
            "vllm serve {model_path} --port {port} --tensor-parallel-size {tp} --bad-arg abc --max-model-len=16384 --gpu-memory-utilization 0.8"
        )
    old = deepcopy(dep.spec)
    edit = DeploymentEdit(
        version=3,
        max_model_len=8192,
        gpu_memory_utilization=0.5,
        kv_cache_dtype="fp8_e4m3",
        remove_args=["--bad-arg"],
        set_args={"--max-num-seqs": "32", "--enable-prefix-caching": None},
        env={"A": None, "C": "new"},
    )
    preview = api.EditPreview.model_validate((await api.inspect_edit(dep.deployment_id, edit, db))["data"])
    assert not preview.warnings
    assert dep.spec == old and dep.status == "stopped"
    assert not manager.ledger.has_reservation(dep.deployment_id)
    assert preview.reserved_vram_gb == {"g1": 11.0}
    assert preview.kv_cache_gb == pytest.approx(0.25)
    await _submit(db, dep, edit)
    assert dep.status == "creating" and dep.version == 4
    assert inst.spec["vram_percent"] == 0.5
    assert inst.spec["assigned_gpu_uuids"] == ["g1"]
    assert db.all(DeploymentGpuAssignment)[0].allocated_vram_gb == 11.0
    assert manager.ledger.get_reserved_for_deployment(dep.deployment_id) == preview.reserved_vram_gb
    config = DeploymentConfig.model_validate(dep.spec)
    adapter = get_adapter(dep.engine)
    assert config.topology.max_model_len == 8192
    assert config.engine_params["env"] == {"B": "b", "C": "new"}
    args = resource_params(config)["extra_args"]
    assert "--bad-arg" not in args and "--max-num-seqs" in args
    assert adapter.kv_cache_dtype_bytes_from(resource_params(config)) == 1.0
    assert (
        adapter.vram_per_gpu(model, config.topology, engine_params=resource_params(config))
        == preview.required_vram_gb["g1"]
    )
    if command:
        assert args.count("--max-model-len") == 1 and "8192" in args and "{tp}" in args
        assert command_argv(config.command) == args
    form = edit_form(dep, model)
    assert form.kv_cache_dtype == "fp8_e4m3" and form.gpu_memory_utilization == 0.5
    assert form.args == {"--max-num-seqs": "32", "--enable-prefix-caching": None}


@pytest.mark.parametrize(
    "key",
    [
        "--nnodes",
        "--tensor_parallel_size",
        "-tp",
        "--pp",
        "--gpu-memory-utilization",
        "--max-model-len",
        "--kv-cache-memory-bytes",
        "--kv-cache-dtype",
        "--port",
        "--model",
    ],
)
def test_managed_flags_even_with_force(data, key):
    _, dep, model, *_ = data
    with pytest.raises(LLMPodValidationError):
        edited_config(dep, model, DeploymentEdit(version=3, set_args={key: "1"}, force=True))


def test_reject_unmanaged_input(data):
    _, dep, model, *_ = data
    with pytest.raises(ValidationError):
        DeploymentEdit(version=3, gpu_selector={"gpu_uuids": ["other"]})
    with pytest.raises(LLMPodValidationError):
        edited_config(dep, model, DeploymentEdit(version=3, env={"CUDA_VISIBLE_DEVICES": "0"}))
    dep.spec["command"] = "vllm serve {model_path} --port {port} | tee log"
    with pytest.raises(LLMPodValidationError):
        edited_config(dep, model, DeploymentEdit(version=3, max_model_len=2048))


async def test_force_is_explicit_and_rechecks_original_card(data):
    db, dep, _, _, manager = data
    edit = DeploymentEdit(version=3, gpu_memory_utilization=0.1)
    assert (await api.inspect_edit(dep.deployment_id, edit, db))["data"]["warnings"]
    with pytest.raises(LLMPodValidationError):
        await api._prepare_edit(db, dep.deployment_id, edit, preview=False)
    edit.force = True
    db.all(Gpu)[0].status = "offline"
    with pytest.raises(Conflict):
        await api._prepare_edit(db, dep.deployment_id, edit, preview=False)
    assert not manager.ledger.has_reservation(dep.deployment_id)
    db.all(Gpu)[0].status = "online"
    await _submit(db, dep, edit)
    assert manager.ledger.get_reserved_for_deployment(dep.deployment_id) == {"g1": 2.2}


async def test_state_and_version_guard(data):
    db, dep, _, _, manager = data
    with pytest.raises(Conflict):
        await api.inspect_edit(dep.deployment_id, DeploymentEdit(version=2, max_model_len=2048), db)
    with pytest.raises(Conflict):
        await manager.restart(dep.deployment_id, edited=DeploymentConfig(), expected_version=2)
    dep.status, dep.phase = "running", "SCALING"
    with pytest.raises(Conflict):
        await api.inspect_edit(dep.deployment_id, DeploymentEdit(version=3, max_model_len=2048), db)


async def test_edit_form_uses_last_launch_snapshot_without_persisting_generated_args(data):
    db, dep, model, inst, _ = data
    dep.status, dep.phase = "running", "RUNNING"
    for attempt, value in [(2, "32"), (1, "16")]:
        db.preload(
            Task(
                id=str(attempt),
                resource_key=instance_start_key(inst),
                attempt=attempt,
                payload={
                    "deployment_id": dep.deployment_id,
                    "instance_id": inst.instance_id,
                    "spec": {
                        "args": [
                            "--port",
                            "8800",
                            "--gpu-memory-utilization",
                            "0.8",
                            "--max-num-seqs",
                            value,
                            "--enable-auto-tool-choice",
                        ]
                    },
                },
            )
        )
    form = (await api.get_edit_form(dep.deployment_id, db))["data"]
    assert form["status"] == "running"
    assert form["args"] == {"--max-num-seqs": "32"}
    assert form["inherited_args"] == ["--max-num-seqs"]
    assert form["managed_args"] == {"--port": "8800", "--enable-auto-tool-choice": None}
    assert form["memory_utilization_flag"] == "--gpu-memory-utilization"
    assert form["gpu_memory_utilization"] == 0.8
    config = edited_config(dep, model, DeploymentEdit(version=3, env={"LOG_LEVEL": "info"}))
    assert not config.engine_params.get("extra_args")


@pytest.mark.parametrize(
    ("engine", "flag"), [("vllm", "--gpu-memory-utilization"), ("sglang", "--mem-fraction-static")]
)
async def test_edit_form_falls_back_to_engine_args_and_keeps_managed_flags(data, engine, flag):
    db, dep, model, inst, _ = data
    dep.engine = engine
    inst.spec.update(model_path="/models/demo", port=8123, target_gpu_model="NVIDIA A100", target_driver_version="595")
    form = (await api.get_edit_form(dep.deployment_id, db))["data"]
    assert form["managed_args"]["--port"] == "8123"
    assert form["args"]["--tool-call-parser"]
    assert form["memory_utilization_flag"] == flag
    assert flag not in form["args"] and flag not in form["managed_args"]
    flags = edit_form(dep, model, launch_args=[["--port", "8100"], ["--port", "8200"]])
    assert flags.managed_args["--port"] == "各实例不同"


async def test_running_edit_previews_own_capacity_and_restarts_on_original_gpu(data, monkeypatch):
    db, dep, _, inst, manager = data
    dep.status, dep.phase, inst.status = "running", "RUNNING", "READY"
    await manager.ledger.force_reserve(dep.deployment_id, "g1", 17.6)
    db.preload(DeploymentGpuAssignment(id=5, deployment_id=dep.deployment_id, gpu_uuid="g1", allocated_vram_gb=17.6))
    monkeypatch.setattr(feasibility, "load_used_vram_by_uuid", lambda: {"g1": 17.6})
    edit = DeploymentEdit(version=3, max_model_len=8192)
    preview = (await api.inspect_edit(dep.deployment_id, edit, db))["data"]
    assert not preview["warnings"]
    assert manager.ledger.get_reserved_for_deployment(dep.deployment_id) == {"g1": 17.6}
    assert dep.status == "running" and dep.version == 3
    with pytest.raises(Conflict, match="状态已变更"):
        await api._prepare_edit(db, dep.deployment_id, edit, preview=False)
    edit.restart_running = True

    async def stopped(deployment_id):
        assert dep.status == "stopped" and dep.spec["topology"]["max_model_len"] == 16384
        inst.status = "STOPPED"
        monkeypatch.setattr(feasibility, "load_used_vram_by_uuid", lambda: {"g1": 0})
        return True

    monkeypatch.setattr(api.lifecycle.stop.StopService, "stop_instances", AsyncMock(side_effect=stopped))
    monkeypatch.setattr(api.lifecycle, "_recompute_demand", AsyncMock())
    monkeypatch.setattr(api.deployment_service, "unpublish_deployment_routes", AsyncMock())
    await _submit(db, dep, edit)
    assert dep.status == "creating" and dep.version == 4
    assert dep.spec["topology"]["max_model_len"] == 8192
    assert inst.spec["assigned_gpu_uuids"] == ["g1"]
    assert manager.ledger.get_reserved_for_deployment(dep.deployment_id) == {"g1": 17.6}


async def test_running_edit_keeps_other_reservations_and_requires_confirmed_stop(data, monkeypatch):
    db, dep, _, inst, manager = data
    dep.status, dep.phase, inst.status = "running", "RUNNING", "READY"
    await manager.ledger.force_reserve(dep.deployment_id, "g1", 17.6)
    await manager.ledger.force_reserve("other", "g1", 8)
    original = deepcopy(dep.spec)
    change = DeploymentEdit(version=3, max_model_len=8192, restart_running=True)
    stop = AsyncMock(return_value=False)
    monkeypatch.setattr(api.lifecycle, "stop_deployment", stop)
    with pytest.raises(LLMPodValidationError):
        await api._prepare_edit(db, dep.deployment_id, change, preview=False)
    with pytest.raises(Conflict):
        await api.lifecycle.stop_for_edit(db, dep.deployment_id, 2, "user:1")
    stop.assert_not_awaited()
    change.force = True
    with pytest.raises(Conflict, match="修改未保存"):
        await api.edit_deployment(deployment_id=dep.deployment_id, request=change, db=db, user=admin_session())
    stop.assert_awaited_once()
    assert dep.spec == original and dep.version == 3
    assert manager.ledger.get_reserved_for_deployment("other") == {"g1": 8}


async def test_running_cpu_preview_reclaims_only_its_own_ram(data, monkeypatch):
    db, dep, model, inst, manager = data
    dep.status, dep.phase, inst.status = "running", "RUNNING", "READY"
    dep.engine, model.format, model.num_layers = "llamacpp", "gguf", 32
    dep.spec.update(allow_cpu=True, offload_preference="cpu_only")
    inst.spec.update(gpu_arch="cpu", assigned_gpus=[], assigned_gpu_uuids=[], ram_claim_gb=10)
    await manager.ledger.force_reserve_ram(dep.deployment_id, "n1", 10)
    cpu = feasibility.NodeResource(1, "test", "n1", "test", 0, 0, 0, 1, 64, False, True)
    monkeypatch.setattr(feasibility, "collect_node_resources", AsyncMock(return_value=[cpu]))
    edit = DeploymentEdit(version=3, max_model_len=8192)
    preview = (await api.inspect_edit(dep.deployment_id, edit, db))["data"]
    assert not preview["warnings"]
    assert cpu.avail_ram_gb == 1
    assert manager.ledger.get_ram_reserved_for_deployment(dep.deployment_id) == {"n1": 10}
    await manager.ledger.force_reserve_ram("other", "n1", 55)
    assert (await api.inspect_edit(dep.deployment_id, edit, db))["data"]["warnings"]


async def test_restart_waits_for_previous_gpu_sample_to_refresh(monkeypatch):
    with patch.object(feasibility, "load_used_vram_by_uuid", side_effect=[{"g1": 18}, {"g1": 1}]):
        sleep = AsyncMock()
        monkeypatch.setattr(api.lifecycle.asyncio, "sleep", sleep)
        await api.lifecycle.wait_for_gpu_release({"g1": 4})
        sleep.assert_awaited_once()


async def test_pending_stop_blocks_edit_and_force(data):
    db, dep, _, inst, manager = data
    inst.status = "STOPPING"
    edit = DeploymentEdit(version=3, max_model_len=4096, force=True)
    with pytest.raises(Conflict) as exc:
        await api.get_edit_form(dep.deployment_id, db)
    assert exc.value.error_code == ErrorCode.DEPLOYMENT_STOP_PENDING
    with pytest.raises(Conflict, match="正在停止"):
        await api.inspect_edit(dep.deployment_id, edit, db)
    with pytest.raises(Conflict, match="正在停止"):
        await manager.restart(dep.deployment_id, edited=DeploymentConfig(), expected_version=3, force=True)
    assert dep.status == "stopped" and dep.version == 3


async def test_env_edit_preserves_stamped_utilization(data):
    db, dep, _, inst, manager = data
    inst.spec["vram_percent"] = 0.4
    form = (await api.get_edit_form(dep.deployment_id, db))["data"]
    assert form["gpu_memory_utilization"] == 0.4
    edit = DeploymentEdit(version=form["version"], env={"TEST": "value"})
    preview = (await api.inspect_edit(dep.deployment_id, edit, db))["data"]
    assert preview["reserved_vram_gb"] == {"g1": pytest.approx(8.8)}
    await _submit(db, dep, edit)
    assert inst.spec["vram_percent"] == 0.4
    assert manager.ledger.get_reserved_for_deployment(dep.deployment_id) == preview["reserved_vram_gb"]


async def test_edit_legacy_ascend_keeps_board_and_accounts_for_chip(legacy_ascend, orch, monkeypatch):
    db = legacy_ascend
    monkeypatch.setattr(orchestrator, "get_orchestrator", lambda: orch)
    dep, model, inst = db.all(ModelDeployment)[0], db.all(Model)[0], db.all(Instance)[0]
    model.model_type, model.format, model.size_gb = "llm", "safetensors", 5.0
    node = db.all(Node)[0]
    node.cluster_id, node.memory_gb = dep.cluster_id, 64
    inst.spec["vram_percent"] = 0.4
    dep.spec["gpu_selector"] = {"gpu_uuids": ["SN"]}
    edit = DeploymentEdit(version=0, max_model_len=4096)
    before = deepcopy(inst.spec)
    preview = (await api.inspect_edit(dep.deployment_id, edit, db))["data"]
    assert preview["reserved_vram_gb"] == {"SN-chip1": pytest.approx(8.8)}
    assert inst.spec == before and not orch.ledger.has_reservation(dep.deployment_id)
    await _submit(db, dep, edit)
    assert dep.spec["gpu_selector"]["gpu_uuids"] == ["SN"]
    assert dep.spec["topology"]["max_model_len"] == 4096
    assert orch.ledger.get_reserved_for_deployment(dep.deployment_id) == preview["reserved_vram_gb"]
    assert inst.spec["ascend_chip_uuids"] == ["SN-chip1"]
    for key in ("assigned_gpus", "assigned_gpu_uuids", "resolved_image", "vram_percent"):
        assert inst.spec[key] == before[key]


async def test_cpu_recomputes_claim_and_paired_kv(data):
    db, dep, model, inst, manager = data
    dep.engine, model.format, model.num_layers = "llamacpp", "gguf", 32
    dep.spec.update(allow_cpu=True, offload_preference="cpu_only")
    inst.spec.update(gpu_arch="cpu", assigned_gpus=[], assigned_gpu_uuids=[], ram_claim_gb=10)
    edit = DeploymentEdit(version=3, max_model_len=8192, kv_cache_dtype="q8_0")
    preview = (await api.inspect_edit(dep.deployment_id, edit, db))["data"]
    assert preview["reserved_ram_gb"] == {"n1": 5.25}
    await _submit(db, dep, edit)
    assert inst.spec["ram_claim_gb"] == 5.25
    assert "--cache-type-v" in dep.spec["engine_params"]["extra_args"]
    assert manager.ledger.get_ram_reserved_for_deployment(dep.deployment_id) == {"n1": 5.25}


async def test_failed_reservation_preserves_error_and_releases_ledger(data, monkeypatch):
    db, dep, model, _, manager = data
    dep.status, dep.last_error = "failed", "previous engine failure"

    async def failed(*args, **kwargs):
        await manager.ledger.force_reserve(dep.deployment_id, "g1", 2.0)
        raise Conflict("资源已变化")

    monkeypatch.setattr(manager, "_restart_redeploy", failed)
    with pytest.raises(Conflict):
        await manager.restart(dep.deployment_id, edited=DeploymentConfig(), expected_version=3)
    assert (dep.status, dep.last_error, dep.version) == ("failed", "previous engine failure", 3)
    assert not manager.ledger.has_reservation(dep.deployment_id)


async def test_edit_before_first_placement_uses_original_selector(data):
    db, dep, model, inst, manager = data
    await db.delete(inst)
    dep.spec["gpu_selector"] = {"gpu_uuids": ["g1"]}
    dep.status = "failed"
    edit = DeploymentEdit(version=3, max_model_len=4096)
    await _submit(db, dep, edit)
    assert dep.spec["topology"]["max_model_len"] == 4096
    assert dep.spec["gpu_selector"]["gpu_uuids"] == ["g1"]
    assert dep.status == "creating" and dep.phase == "PENDING"


def test_legacy_command_drives_display_and_estimate(data):
    db, dep, model, *_ = data
    dep.spec["command"] = "vllm serve {model_path} --port {port} --max-model-len 4096 --kv-cache-dtype fp8_e4m3"
    assert edit_form(dep, model).max_model_len == 4096
    next_config = edited_config(dep, model, DeploymentEdit(version=3, kv_cache_dtype=""))
    assert next_config.topology.max_model_len == 4096
    assert "--kv-cache-dtype" not in next_config.command


@pytest.mark.parametrize(
    ("engine", "command", "expected"),
    [
        ("vllm", "vllm serve {model_path} --port {port} --gpu-memory-utilization 0.98", 0.98),
        ("sglang", "python -m sglang.launch_server --port {port} --mem-fraction-static=0.6", 0.6),
        ("vllm", "vllm serve {model_path} --port {port}", 0.9),
    ],
)
async def test_edit_form_displays_command_utilization_before_reservation(data, engine, command, expected):
    db, dep, _, inst, _ = data
    dep.engine = engine
    dep.spec["command"] = command
    inst.spec["vram_percent"] = 0.9
    form = (await api.get_edit_form(dep.deployment_id, db))["data"]
    assert form["command_override"] and form["command"] == command
    assert form["gpu_memory_utilization"] == expected
    assert inst.spec["vram_percent"] == 0.9


@pytest.mark.parametrize(
    ("engine", "gpu", "requested", "reserved", "mode"),
    [
        ("vllm", "A100", 0.98, 0.9, "command"),
        ("vllm", "A100", 0.98, 0.9, "env"),
        ("vllm", "A100", 1.0, 0.9, "field"),
        ("sglang", "NVIDIA GB10", 0.85, 0.8, "field"),
    ],
)
async def test_high_utilization_keeps_launch_value_and_caps_reservation(data, engine, gpu, requested, reserved, mode):
    db, dep, model, inst, manager = data
    dep.engine = engine
    db.all(Gpu)[0].name = gpu
    inst.spec.update(model_path="/models/demo", port=8000, target_gpu_model=gpu, target_driver_version="595")
    if mode == "field":
        edit = DeploymentEdit(version=3, gpu_memory_utilization=requested)
    else:
        inst.spec["vram_percent"] = reserved
        command = f"vllm serve {{model_path}} --port {{port}} --gpu-memory-utilization {requested} --max-num-seqs 32"
        dep.spec["command"] = command
        if mode == "command":
            edit = DeploymentEdit(version=3, command=command.replace("seqs 32", "seqs 64"))
        else:
            edit = DeploymentEdit(version=3, env={"LOG_LEVEL": "info"})

    preview = (await api.inspect_edit(dep.deployment_id, edit, db))["data"]
    assert not preview["warnings"]
    assert any(str(reserved) in note for note in preview["advisories"])
    assert preview["reserved_vram_gb"] == {"g1": pytest.approx(22 * reserved)}
    await _submit(db, dep, edit)
    assert inst.spec["vram_percent"] == reserved
    assert db.all(DeploymentGpuAssignment)[0].gpu_memory_utilization == reserved
    assert manager.ledger.get_reserved_for_deployment(dep.deployment_id) == preview["reserved_vram_gb"]
    run = orchestrator.build_run_spec(dep, model, InstanceSpec.model_validate(inst.spec))
    assert get_adapter(engine).raw_memory_utilization({"extra_args": run.args}) == requested
    assert edit_form(dep, model, stamped_values=[reserved]).gpu_memory_utilization == requested


async def test_omni_command_recalculates_reservation_without_changing_stage_limits(data):
    db, dep, model, inst, manager = data
    dep.engine, model.model_type = "vllm-omni", "image"
    inst.spec.update(task="render", vram_percent=0.6)
    command = "vllm serve {model_path} --omni --port {port} --gpu-memory-utilization 0.98"
    change = DeploymentEdit(version=3, command=command)
    preview = (await api.inspect_edit(dep.deployment_id, change, db))["data"]
    assert preview["reserved_vram_gb"] == {"g1": pytest.approx(19.8)}
    await _submit(db, dep, change)
    assert dep.spec["command"] == command
    assert manager.ledger.get_reserved_for_deployment(dep.deployment_id) == preview["reserved_vram_gb"]


async def test_full_command_and_image_drive_preview_and_restart(data):
    db, dep, model, inst, manager = data
    inst.spec.update(model_path="/models/demo", served_model_name="model-31", port=8000)
    dep.spec.update(image="registry/old:v1", image_tag="v1", engine_params={"extra_args": ["--old"]})
    old = deepcopy(dep.spec)
    command = (
        "vllm serve --model {model_path} --served-model-name {served_model_name} --host 127.0.0.1 "
        "--port {port} --tensor-parallel-size {tp} --runner pooling --convert embed "
        "--gpu-memory-utilization=0.5 --max-num-seqs 32 --max-model-len 8192 "
        """--compilation-config '{"cudagraph_mode": "FULL_DECODE_ONLY"}'"""
    )
    change = DeploymentEdit(version=3, image="registry.example:5000/team/vllm:v2", command=command, env={"X": "1"})
    preview = (await api.inspect_edit(dep.deployment_id, change, db))["data"]
    assert preview["reserved_vram_gb"] == {"g1": 11.0}
    assert preview["max_model_len"] == 8192
    assert dep.spec == old and not manager.ledger.has_reservation(dep.deployment_id)
    await _submit(db, dep, change)
    assert dep.spec["command"] == command and not dep.spec.get("image_tag")
    assert not dep.spec["engine_params"].get("extra_args")
    assert inst.spec["vram_percent"] == 0.5
    assert manager.ledger.get_reserved_for_deployment(dep.deployment_id) == preview["reserved_vram_gb"]
    run = orchestrator.build_run_spec(dep, model, InstanceSpec.model_validate(inst.spec))
    assert run.image == change.image and run.env["X"] == "1"
    assert run.args == [
        "--model",
        "/models/demo",
        "--served-model-name",
        "model-31",
        "--host",
        "127.0.0.1",
        "--port",
        "8000",
        "--tensor-parallel-size",
        "1",
        "--runner",
        "pooling",
        "--convert",
        "embed",
        "--gpu-memory-utilization=0.5",
        "--max-num-seqs",
        "32",
        "--max-model-len",
        "8192",
        "--compilation-config",
        '{"cudagraph_mode": "FULL_DECODE_ONLY"}',
    ]


async def test_edit_embedding_template_from_task_and_image_only_change(data):
    db, dep, model, inst, _ = data
    model.model_type = "embedding"
    inst.spec.update(model_path="/models/demo", served_model_name="model-31", port=8000, task="embed")
    args = [
        "--model",
        "/models/demo",
        "--served-model-name",
        "model-31",
        "--host",
        "0.0.0.0",
        "--port",
        "8000",
        "--tensor-parallel-size",
        "1",
        "--runner",
        "pooling",
        "--convert",
        "embed",
        "--gpu-memory-utilization",
        "0.8",
        "--max-num-seqs",
        "32",
        "--compilation-config",
        '{"cudagraph_mode": "FULL_DECODE_ONLY"}',
    ]
    db.preload(
        Task(
            id="1",
            resource_key=instance_start_key(inst),
            attempt=1,
            payload={
                "deployment_id": dep.deployment_id,
                "instance_id": inst.instance_id,
                "spec": {"image": "registry/vllm:v1", "args": args},
            },
        )
    )
    form = (await api.get_edit_form(dep.deployment_id, db))["data"]
    assert form["image"] == "registry/vllm:v1" and not form["command_override"]
    assert form["managed_args"]["--model"] == "/models/demo"
    assert form["managed_args"]["--port"] == "8000"
    assert form["args"]["--max-num-seqs"] == "32"
    assert command_argv(form["command"]) == [
        "vllm",
        "serve",
        "--model",
        "{model_path}",
        "--served-model-name",
        "{served_model_name}",
        "--host",
        "0.0.0.0",
        "--port",
        "{port}",
        "--tensor-parallel-size",
        "{tp}",
        *args[10:],
    ]
    change = DeploymentEdit(version=3, image="registry/vllm:v2")
    preview = (await api.inspect_edit(dep.deployment_id, change, db))["data"]
    assert "--port {port}" in preview["generated_command"]
    assert "--compilation-config" not in preview["generated_command"]
    await _submit(db, dep, change)
    assert not dep.spec.get("command") and dep.spec["image"] == change.image
    assert inst.spec["vram_percent"] == 0.8


@pytest.mark.parametrize(
    "fields",
    [
        {"image": "repo/invalid tag"},
        {"command": "vllm serve --port 8000"},
        {"command": "vllm serve --port {port} --gpu-memory-utilization 1.01"},
        {"command": "vllm serve --port {port}", "set_args": {"--max-num-seqs": "8"}},
    ],
)
async def test_invalid_launch_edit_fails_before_restart(data, fields):
    db, dep, *_ = data
    before = deepcopy(dep.spec)
    with pytest.raises(LLMPodValidationError):
        await api.inspect_edit(dep.deployment_id, DeploymentEdit(version=3, force=True, **fields), db)
    assert dep.spec == before


async def test_custom_command_remains_editable_and_keeps_quotes(data):
    db, dep, model, *_ = data
    dep.spec["command"] = "custom --port {port} | tee 'my log'"
    form = (await api.get_edit_form(dep.deployment_id, db))["data"]
    assert form["command"] == dep.spec["command"] and form["command_override"]
    config = edited_config(dep, model, DeploymentEdit(version=3, env={"X": "1"}))
    assert config.command == dep.spec["command"]
    config = edited_config(dep, model, DeploymentEdit(version=3, command=""))
    assert config.command is None


async def test_multinode_form_keeps_port_and_worker_role_dynamic(data):
    db, dep, model, head, _ = data
    dep.spec["topology"].update(nnodes=2, tp=2)
    head.spec.update(nnodes=2, tp=2, port=8000, node_rank=0)
    worker = Instance(
        instance_id="i-1", deployment_id=dep.deployment_id, spec={**head.spec, "node_rank": 1, "port": 8001}
    )
    for rank, inst in enumerate([head, worker]):
        args = ["--port", str(inst.spec["port"]), "--node-rank", str(rank)]
        if rank:
            args.append("--headless")
        db.preload(
            Task(
                id=str(rank),
                resource_key=instance_start_key(inst),
                attempt=1,
                payload={
                    "deployment_id": dep.deployment_id,
                    "instance_id": inst.instance_id,
                    "spec": {"image": "registry/vllm:v1", "args": args},
                },
            )
        )
    form = await load_edit_form(db, dep, model, [head, worker])
    assert form.nnodes == 2
    assert form.managed_args["--port"] == "各实例不同"
    assert form.command == "vllm serve --port {port} --node-rank {node_rank} {headless}"
