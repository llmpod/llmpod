"""为已经按板卡部署的 Docker 昇腾实例保留原绑定与实际镜像。"""

import re

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0039_legacy_ascend"
down_revision = "0038_node_upgrade"
branch_labels = None
depends_on = None


# 旧节点可以先于管理端升级，当前 GPU 表里的编号不能用来反推历史启动方式。
# 任务可能已被清理。只取同一分片在原节点上最后一次成功的启动记录作补充核对。
_CANDIDATES = sa.text(
    """
    SELECT DISTINCT ON (i.instance_id)
           i.instance_id, i.deployment_id, i.assigned_node,
           i.spec ->> 'instance_id' AS spec_instance, i.spec ->> 'assigned_node' AS spec_node,
           i.spec -> 'assigned_gpu_uuids' AS uuids, i.spec -> 'assigned_gpus' AS devices,
           i.spec ->> 'resolved_image' AS image, t.id AS task_id,
           t.payload #> '{spec,image}' AS task_image,
           t.payload #> '{spec,extra_devices}' AS mounts,
           t.payload #> '{spec,env,ASCEND_VISIBLE_DEVICES}' AS visible
    FROM instance i
    JOIN node n ON n.id = i.assigned_node
    LEFT JOIN task t ON t.type = 'START_INSTANCE' AND t.status = 'SUCCESS'
        AND t.node_id = i.assigned_node
        AND t.payload ->> 'deployment_id' = i.deployment_id
        AND t.payload ->> 'instance_id' = i.instance_id
    WHERE i.spec ->> 'gpu_arch' = 'cann'
      AND i.spec ->> 'ascend_phy_ids' IS NULL
      AND (n.capabilities ? 'docker' OR n.capabilities = '[]'::jsonb)
      AND NOT (n.capabilities ? 'udocker')
    ORDER BY i.instance_id, t.finished_at DESC NULLS LAST, t.created_at DESC, t.attempt DESC, t.id DESC
    """
)


def _binding_conflicts(devices, mounts, visible) -> bool:
    if not isinstance(devices, list) or not devices or any(type(i) is not int or i < 0 for i in devices):
        return True
    if len(set(devices)) != len(devices):
        return True
    if visible is not None and visible != ",".join(map(str, devices)):
        return True
    if mounts is None:
        return False
    if not isinstance(mounts, list):
        return True
    mounted = []
    for binding in mounts:
        if not isinstance(binding, str):
            return True
        source, _, destination = binding.partition(":")
        if re.fullmatch(r"/dev/davinci[0-9]+", source):
            if destination and destination.partition(":")[0] != source:
                return True
            mounted.append(source)
    return mounted != [f"/dev/davinci{i}" for i in devices]


def upgrade() -> None:
    op.add_column(
        "model_deployment",
        sa.Column(
            "legacy_ascend",
            sa.Boolean(),
            nullable=False,
            server_default="false",
            comment="保留旧版 Docker 昇腾部署的设备绑定和镜像",
        ),
    )
    conn = op.get_bind()
    patches = []
    deployments = set()
    for row in conn.execute(_CANDIDATES).mappings():
        uuids = row["uuids"]
        if isinstance(uuids, list) and any(re.search(r"-chip[0-9]+$", str(u)) for u in uuids):
            continue
        patch = {"legacy_ascend": True}
        if not row["spec_instance"]:
            patch["instance_id"] = row["instance_id"]
        elif row["spec_instance"] != row["instance_id"]:
            patch["legacy_ascend_conflict"] = True
        if not row["spec_node"]:
            patch["assigned_node"] = row["assigned_node"]
        elif row["spec_node"] != row["assigned_node"]:
            patch["legacy_ascend_conflict"] = True
        if row["task_id"] is not None and _binding_conflicts(row["devices"], row["mounts"], row["visible"]):
            patch["legacy_ascend_conflict"] = True
        if not row["image"] and isinstance(row["task_image"], str) and row["task_image"].strip():
            patch["resolved_image"] = row["task_image"]
        patches.append({"instance_id": row["instance_id"], "patch": patch})
        deployments.add(row["deployment_id"])
    if patches:
        conn.execute(
            sa.text("UPDATE instance SET spec = spec || :patch WHERE instance_id = :instance_id").bindparams(
                sa.bindparam("patch", type_=JSONB)
            ),
            patches,
        )
        conn.execute(
            sa.text("UPDATE model_deployment SET legacy_ascend = true WHERE deployment_id = :deployment_id"),
            [{"deployment_id": dep_id} for dep_id in deployments],
        )
        # 更早的预留记录允许缺失分片 ID。只有同一部署中唯一持有该板卡的分片才可认领。
        op.execute(
            """
            UPDATE deployment_gpu_assignment a SET instance_id = owned.instance_id
            FROM (
                SELECT d.id, min(i.instance_id) AS instance_id
                FROM deployment_gpu_assignment d
                JOIN instance i ON i.deployment_id = d.deployment_id
                    AND (i.spec -> 'assigned_gpu_uuids') ? d.gpu_uuid
                WHERE d.instance_id IS NULL AND i.spec ->> 'legacy_ascend' = 'true'
                GROUP BY d.id HAVING count(*) = 1
            ) owned WHERE a.id = owned.id
            """
        )


def downgrade() -> None:
    op.execute(
        """
        UPDATE instance SET spec = spec - 'legacy_ascend' - 'legacy_ascend_conflict' - 'ascend_chip_uuids'
        WHERE spec ?| ARRAY['legacy_ascend', 'legacy_ascend_conflict', 'ascend_chip_uuids']
        """
    )
    op.drop_column("model_deployment", "legacy_ascend")
