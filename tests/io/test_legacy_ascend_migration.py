"""在临时 PostgreSQL schema 验证昇腾存量部署升级、降级及再次升级。"""

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from llmpod.apps.manager.deployment.models import DeploymentGpuAssignment, Instance, ModelDeployment
from llmpod.apps.manager.tasks.task import Task
from llmpod.models import Base, Node
from scripts.init_db import _alembic_config

pytestmark = pytest.mark.postgres


def _migrate(connection, *, downgrade=False):
    script = ScriptDirectory.from_config(_alembic_config())
    migration = script.get_revision("0039_legacy_ascend").module
    with Operations.context(MigrationContext.configure(connection)):
        if downgrade:
            migration.downgrade()
        else:
            migration.upgrade()


def _start(task_id, instance, *, node="docker", dep="mixed", status="SUCCESS", attempt=1, **spec):
    return Task(
        id=task_id,
        type="START_INSTANCE",
        status=status,
        resource_type="INSTANCE",
        resource_key=f"instance:{task_id}:0",
        node_id=node,
        attempt=attempt,
        payload={"instance_id": instance, "deployment_id": dep, "spec": spec},
    )


async def test_existing_docker_bindings_survive_upgrade_without_rewriting_other_instances(pg_engine):
    tables = [m.__table__ for m in (Node, Instance, Task, ModelDeployment, DeploymentGpuAssignment)]
    async with pg_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all, tables=tables)
    factory = async_sessionmaker(pg_engine, expire_on_commit=False)
    old = {
        "gpu_arch": "cann",
        "assigned_gpus": [8, 5],
        "assigned_gpu_uuids": ["SN-A", "SN-B"],
        "resolved_image": None,
        "tp": 2,
    }
    bindings = {
        "image": "private/old:v1",
        "env": {"ASCEND_VISIBLE_DEVICES": "8,5"},
        "extra_devices": [
            "/dev/davinci8:/dev/davinci8:rwm",
            "/dev/davinci5:/dev/davinci5:rwm",
            "/dev/davinci_manager:/dev/davinci_manager:rwm",
        ],
    }
    original = {
        "running": ("mixed", "docker", dict(old, assigned_gpu_uuids=["SN-X", "SN-B"])),
        "stopped": ("paused", "docker", dict(old, ascend_phy_ids=None)),
        "wrong_env": ("mixed", "docker", dict(old, resolved_image="private/pinned:v0")),
        "wrong_mount": ("mixed", "docker", old.copy()),
        "no_history": ("mixed", "docker", old.copy()),
        "other_arch": ("mixed", "docker", dict(old, gpu_arch="nvidia")),
        "native": ("native", "native", dict(old, ascend_phy_ids=None)),
        "physical": ("new", "docker", dict(old, ascend_phy_ids=[10, 9])),
        "chips": ("new", "docker", dict(old, assigned_gpu_uuids=["SN-chip0", "SN-chip1"])),
    }
    async with factory.begin() as db:
        # 即使节点已升级或离线，早期的按板部署仍须被识别。
        for name, mode in (("docker", "docker"), ("native", "udocker")):
            db.add(Node(id=name, cluster_id=1, hostname=name, ip="10.0.0.1", capabilities=[mode], version="26.12.23"))
        for dep in ("mixed", "paused", "native", "new"):
            status = "stopped" if dep == "paused" else "running"
            db.add(ModelDeployment(deployment_id=dep, name=dep, cluster_id=1, model_id=2, engine="vllm", status=status))
        for name, (dep, node, spec) in original.items():
            if name != "stopped":
                spec.update(instance_id=name, assigned_node=node)
            status = "STOPPED" if dep == "paused" else "RUNNING"
            db.add(Instance(instance_id=name, deployment_id=dep, assigned_node=node, status=status, spec=spec))
        db.add_all(
            [
                DeploymentGpuAssignment(deployment_id="mixed", gpu_uuid="SN-X"),
                DeploymentGpuAssignment(deployment_id="mixed", gpu_uuid="SN-B"),
                _start("s1", "running", **bindings),
                _start("s2", "running", status="FAILED", attempt=2, image="ignored"),
                _start("s3", "wrong_env", **dict(bindings, env={"ASCEND_VISIBLE_DEVICES": "5,8"})),
                _start("s4", "wrong_mount", **dict(bindings, extra_devices=["/dev/davinci0:/dev/davinci0:rwm"])),
                _start("s5", "no_history", dep="other", **bindings),
                _start("s6", "no_history", node="native", **bindings),
                _start("s7", "missing", **bindings),
            ]
        )

    async with pg_engine.begin() as conn:
        await conn.execute(text("ALTER TABLE model_deployment DROP COLUMN legacy_ascend"))
        await conn.run_sync(_migrate)
        flags = await conn.execute(select(ModelDeployment.deployment_id, ModelDeployment.legacy_ascend))
        assert dict(flags.all()) == {"mixed": True, "paused": True, "native": False, "new": False}
        specs = dict((await conn.execute(select(Instance.instance_id, Instance.spec))).all())
        assert specs["running"] == dict(original["running"][2], legacy_ascend=True, resolved_image="private/old:v1")
        assert specs["stopped"] == dict(
            original["stopped"][2], legacy_ascend=True, instance_id="stopped", assigned_node="docker"
        )
        assert specs["no_history"] == dict(original["no_history"][2], legacy_ascend=True)
        ownership = await conn.execute(select(DeploymentGpuAssignment.gpu_uuid, DeploymentGpuAssignment.instance_id))
        assert dict(ownership.all()) == {"SN-X": "running", "SN-B": None}
        assert specs["wrong_env"]["resolved_image"] == "private/pinned:v0"
        assert specs["wrong_env"]["legacy_ascend_conflict"] is True
        assert specs["wrong_mount"]["legacy_ascend_conflict"] is True
        for name in ("other_arch", "native", "physical", "chips"):
            assert specs[name] == original[name][2]

        new_flag = await conn.scalar(
            text(
                "INSERT INTO model_deployment (deployment_id, cluster_id, name, model_id, engine) "
                "VALUES ('fresh', 1, 'mixed', 2, 'vllm') RETURNING legacy_ascend"
            )
        )
        assert new_flag is False
        await conn.run_sync(_migrate, downgrade=True)
        assert (await conn.scalar(text("SELECT spec FROM instance WHERE instance_id='wrong_env'"))) == original[
            "wrong_env"
        ][2]
        await conn.run_sync(_migrate)
        assert (await conn.scalar(text("SELECT spec FROM instance WHERE instance_id='running'"))) == specs["running"]
