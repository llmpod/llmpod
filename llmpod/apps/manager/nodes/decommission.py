"""节点注销、重连拦截与离线节点的强制移除。"""

from __future__ import annotations

import asyncio
import logging
from typing import NamedTuple

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from llmpod.apps.manager.deployment.constants import DeploymentStatus, NodeModelState
from llmpod.config.constants import InstanceStatus
from llmpod.config.enums import ModelSource
from llmpod.core.exceptions import Conflict, NotFound
from llmpod.models.gpu import Gpu
from llmpod.models.instance import Instance
from llmpod.models.model import Model
from llmpod.models.model_deployment import ModelDeployment
from llmpod.models.node import Node
from llmpod.models.node_model import NodeModel
from llmpod.apps.manager.nodes.models import NodeUpgrade
from llmpod.apps.manager.tasks.task import Task
from llmpod.tunnel.schemas.cleanup import NodeCleanup, NodeCleanupReport

log = logging.getLogger("llmpod.services.node")

# bootstrap 在注册前检查注销标记，防止残活容器重连。Redis 不可用时仍允许注册。
# Redis key 前缀 + TTL：7 天内该 node_id 的 $hello 一律拒绝
_TOMBSTONE_PREFIX = "llmpod:node-tombstone:"
_TOMBSTONE_TTL_SECONDS = 7 * 86400

# 删除守卫：除 STOPPED 外全部拦截——RUNNING/READY 持有容器、GPU 与端口，CRASHED/
# FAILED 是 reconciler 的运行期自愈集（重启/重派），PENDING..STOPPING 是瞬态持有。
# 漏拦 CRASHED/FAILED 会让实例行残留指向已删节点：旁路清理已把容器删掉，自愈
# 循环却永远对不存在的节点发 STOP/START，部署卡死在非终态。已停实例不拦：其
# 容器随注销自清理一并删除，配置在 manager 库可重建。
_ACTIVE_INSTANCE_STATUSES = (
    InstanceStatus.PENDING,
    InstanceStatus.STARTING,
    InstanceStatus.RUNNING,
    InstanceStatus.READY,
    InstanceStatus.CRASHED,
    InstanceStatus.FAILED,
    InstanceStatus.STOPPING,
)

# Docker 等待控制连接断开，udocker 必须收到卸载完成回执。
_DECOMMISSION_WAIT_SECONDS = 10.0
_UDOCKER_UNINSTALL_WAIT_SECONDS = 45.0
_UDOCKER_CLEANUP_WAIT_SECONDS = 150.0

# 强制移除时等在途部署协程退出的上限（秒）：取消事件已置位，deploy 在 staging 循环
# 里下一个检查点就会退出；节点离线时 RPC 也不会真发包，等不到就继续删。
_FORCE_CANCEL_WAIT_SECONDS = 10.0


class DecommissionResult(NamedTuple):
    """decommission_node 的结果：是否通知过自清理 / 是否确认 WS 已断 / 连带删掉的部署 ID。"""

    notified: bool
    cleaned: bool
    deleted_deployments: list[str]
    cleanup: NodeCleanupReport | None = None


async def node_tombstone_hit(node_id: str) -> bool:
    """注销标记是否命中（Redis 不可用 fail-open 放行）。"""
    try:
        from llmpod.db.redis import get_redis

        return bool(await get_redis().exists(f"{_TOMBSTONE_PREFIX}{node_id}"))
    except Exception:
        return False


async def set_node_tombstone(node_id: str) -> None:
    """写注销标记（TTL 7 天，期间该 node_id 的 $hello 一律拒绝）。"""
    try:
        from llmpod.db.redis import get_redis

        await get_redis().set(f"{_TOMBSTONE_PREFIX}{node_id}", "1", ex=_TOMBSTONE_TTL_SECONDS)
    except Exception:
        log.warning("注销标记写入失败（Redis 不可用）：node %s 重连可能复活", node_id)


async def udocker_deployments(db: AsyncSession, node: Node) -> list[str]:
    """停止的实例、多机分片和未调度的显式选卡均保留节点引用。"""
    if "udocker" not in (node.capabilities or []):
        return []
    assigned = select(Instance.deployment_id).where(Instance.assigned_node == node.id)
    ids = set((await db.execute(assigned)).scalars())
    gpus = set((await db.execute(select(Gpu.uuid).where(Gpu.node_id == node.id))).scalars())
    deployments = select(ModelDeployment.deployment_id, ModelDeployment.name, ModelDeployment.spec).where(
        ModelDeployment.cluster_id == node.cluster_id
    )
    names = []
    for deployment_id, name, spec in (await db.execute(deployments)).all():
        selector = (spec or {}).get("gpu_selector") or {}
        if (
            deployment_id in ids
            or selector.get("node_id") == node.id
            or node.id in (selector.get("node_ids") or ())
            or gpus.intersection(selector.get("gpu_uuids") or ())
        ):
            names.append(name)
    return sorted(names)


async def _downloaded_model_dirs(db: AsyncSession, node_id: str) -> tuple[dict[int, str], list[str]]:
    """仅授权本节点已就位的下载副本。导入路径可能用宿主机地址，由节点映射后检查重叠。"""
    rows = list((await db.execute(select(NodeModel).where(NodeModel.node_id == node_id))).scalars())
    if not rows:
        return {}, []
    query = select(Model.id, Model.source).where(Model.id.in_([row.model_id for row in rows]))
    sources = dict((await db.execute(query)).all())
    downloads = {}
    protected = []
    for row in rows:
        if not row.local_dir:
            continue
        source = sources.get(row.model_id)
        if row.status == NodeModelState.PRESENT and source and not ModelSource.is_node_source(source):
            downloads[row.model_id] = row.local_dir
        else:
            protected.append(row.local_dir)
    return downloads, protected


async def decommission_node(
    node_id: str,
    db: AsyncSession,
    *,
    force: bool = False,
    delete_models: bool = False,
    delete_images: bool = False,
    delete_all: bool = False,
) -> DecommissionResult:
    """注销节点：守卫 → 通知在线节点自清理（等 WS 断）→ 注销标记 → 级联删节点/GPU。

    注销语义声明：
    - 守卫：节点上存在未停止的实例（PENDING/STARTING/RUNNING/READY/STOPPING/
      CRASHED/FAILED，即除 STOPPED 外全部）时抛 Conflict——节点带着负载或还在
      自愈循环里时不允许注销，先停止或迁移部署；已停实例不拦，其推理容器随节点
      自清理一并删除（配置在 manager 库，可重建）。
    - udocker 还需解除已停止部署及选卡引用。仅在在线节点返回本次卸载成功回执后删除。
    - 在线 Docker 节点由旁路容器回收本节点的推理容器和空闲具名数据卷。
      默认等 WS 断开，超时仍移除记录。勾选清理时，节点先核对并清理授权的下载，
      管理端等到清理回执和原连接断开后再移除记录。
    - 离线 Docker 节点：无法触达，容器/卷留在机器上需手动清理（docker rm +
      docker volume rm）。
    - 注销标记（7 天）：拦住残活旧身份的 $hello，防「删了又自动注册回来」；被
      拦的节点同样执行自清理并作废身份，同机重装以全新 node_id 注册不受误伤。
    等待期间连接已释放（守卫读后先 commit），不占连接池。

    ``force=True`` 走强制移除路径（见 :func:`_force_remove_node`）：跳过上述实例
    守卫、连带删除该节点上的部署。只对已离线节点开放。
    """
    from llmpod.apps.manager import dispatch

    node = (await db.execute(select(Node).where(Node.id == node_id))).scalar_one_or_none()
    if node is None:
        raise NotFound("Node", node_id)

    is_native = "udocker" in (node.capabilities or [])
    cleanup = None
    if delete_models or delete_images or delete_all:
        if force:
            raise Conflict("离线强制移除无法清理机器上的数据")
        cleanup = NodeCleanup(node_id=node_id, images=delete_images or delete_all, purge=delete_all)
        if cleanup.required_capability(docker=not is_native) not in (node.capabilities or []):
            raise Conflict("当前节点不支持所选清理方式，请升级节点或取消勾选")
        if delete_models or delete_all:
            cleanup.model_dirs, cleanup.protected_dirs = await _downloaded_model_dirs(db, node_id)
    if force:
        return await _force_remove_node(node, db)

    deployments = await udocker_deployments(db, node)
    if deployments:
        raise Conflict(f"节点仍关联部署「{'、'.join(deployments)}」，请先删除或迁移部署后再注销")

    active_count = (
        await db.execute(
            select(func.count())
            .select_from(Instance)
            .where(
                Instance.assigned_node == node_id,
                Instance.status.in_(_ACTIVE_INSTANCE_STATUSES),
            )
        )
    ).scalar() or 0
    if active_count > 0:
        raise Conflict(f"节点存在 {active_count} 个未停止的推理实例（含运行中/崩溃/失败），请先停止或迁移部署后再注销")

    supports_uninstall = "udocker_uninstall" in (node.capabilities or [])
    # 等待远端回执前释放连接。
    await db.commit()

    # 在线 → 通知自清理，等 WS 断开（on_close 会把节点标 offline 并移出 hub）
    notified = cleaned = False
    report = None
    if is_native or cleanup is not None:
        if not dispatch.node_online(node_id):
            raise Conflict("节点已离线，无法下发卸载指令，请恢复连接后再注销")
        if is_native and not supports_uninstall:
            raise Conflict("当前 udocker 节点不支持自动卸载，请先升级节点")
        try:
            timeout = _UDOCKER_CLEANUP_WAIT_SECONDS if cleanup else _UDOCKER_UNINSTALL_WAIT_SECONDS
            ack = await dispatch.uninstall_node(node_id, timeout, cleanup=cleanup, docker=not is_native)
        except Conflict:
            raise
        except Exception as exc:
            log.warning("未收到节点 %s 的卸载回执", node_id, exc_info=True)
            raise Conflict("未收到卸载完成回执，已保留节点记录，请核实机器上的程序目录") from exc
        if not ack.cleaned:
            raise Conflict("节点卸载失败，已保留节点记录，请检查节点日志和程序目录")
        if cleanup and ack.cleanup is None:
            raise Conflict("未收到数据清理结果，已保留节点记录，请核实机器上的数据")
        report = ack.cleanup
        notified = cleaned = True
    elif dispatch.node_online(node_id):
        try:
            await dispatch.send_node_decommission(node_id)
            notified = True
        except Exception:
            log.warning("decommission 通知发送失败，按离线路径继续删除 node=%s", node_id)
        if notified:
            loop = asyncio.get_running_loop()
            deadline = loop.time() + _DECOMMISSION_WAIT_SECONDS
            while loop.time() < deadline:
                if not dispatch.node_online(node_id):
                    cleaned = True
                    break
                await asyncio.sleep(0.5)

    # 注销标记：自清理失败/老容器残活时拦住 $hello（防「删了又自动注册回来」）
    await set_node_tombstone(node_id)

    # 与断连标离线串行，防止一边更新节点、一边先删 GPU 形成死锁。
    if is_native or cleanup is not None:
        await db.execute(select(Node.id).where(Node.id == node_id).with_for_update())
        await db.execute(delete(NodeModel).where(NodeModel.node_id == node_id))
        await db.execute(delete(Task).where(Task.node_id == node_id))
    # 级联清理该节点的 GPU 记录（逻辑外键，无 DB 级联）
    await db.execute(delete(Gpu).where(Gpu.node_id == node_id))
    await db.execute(delete(NodeUpgrade).where(NodeUpgrade.node_id == node_id))
    await db.delete(node)
    await db.flush()
    await db.commit()
    return DecommissionResult(notified=notified, cleaned=cleaned, deleted_deployments=[], cleanup=report)


async def _force_remove_node(node: Node, db: AsyncSession) -> DecommissionResult:
    """强制移除节点：连同该节点上仍存在的部署一起删除（机器报废/过期时的唯一出口）。

    由 ``decommission_node(force=True)`` 在节点行已加载后调用。与正常注销的差别只在
    守卫与连带范围：

    - **不做实例状态守卫**。正常注销要求节点上只剩 STOPPED 实例，而报废机器上的实例
      永远停在 RUNNING/READY/CRASHED——节点再也回不来，那些部署也永远起不来，
      恢复正常路径等于永久锁死这条记录。这里是管理员确认后才允许的例外：跳过守卫
      强制删除。
    - **只允许离线节点**：节点 WS 还连着说明机器活着，走正常注销（会通知节点自清理
      容器与具名数据卷）。在线强行删记录会把容器和卷留在活机器上成为孤儿。
    - **连带删除部署**：该节点上有实例的部署整条级联删（实例 / 副本 / 引擎 / 端点 /
      路由绑定 / 部署日志 / 卡预留），而不只是把实例标失败——单机部署失去宿主后没有
      任何恢复可能，留着只会让自愈循环每轮对不存在的节点重发 START；多机部署的其余
      分片也随之一并删除，用户按需重新部署到别的机器。

    顺序：先取消在途编排并等协程退出（避免删行的同时 deploy/staging 还在写实例行），
    再落库级联，最后同步进程内资源账本。

    机器上残留的容器与数据卷无法触达（节点已离线），需人工在机器上清理——节点身份
    被注销标记拦住不会再自动注册回来。

    不连带删模型记录：从该节点目录导入的模型（``Model.source=node`` 绑定此节点）会变成
    再也部署不了的记录（权重在那台机器上），但模型行本身可能还有别的用途，留给管理员
    在模型页自行删除。
    """
    from llmpod.apps.manager import dispatch
    from llmpod.apps.manager.deployment.orchestrator import get_orchestrator
    from llmpod.apps.manager.deployment.placement import PlacementService
    from llmpod.apps.manager.deployment import deployment_service

    node_id = node.id
    if dispatch.node_online(node_id):
        raise Conflict("节点仍在线，无法强制移除；请先注销（会通知节点清理容器与数据卷）")

    # 该节点上仍有实例的部署（含多机部署：其余节点的分片一并删除）
    deployment_ids = sorted(
        set((await db.execute(select(Instance.deployment_id).where(Instance.assigned_node == node_id))).scalars())
    )

    # 先置 deleting 再提交：控制器不再为这些部署新起 staging / 运行期自愈协程，
    # 后续级联删除不会与编排写同一批行打架（做法与「删除部署」路由相同：先占状态再删行）。
    for deployment_id in deployment_ids:
        dep = await db.get(ModelDeployment, deployment_id)
        if dep is not None:
            dep.status = DeploymentStatus.DELETING
            dep.health_status = None

    # 守卫读到此为止：先提交释放连接。取消在途编排期间不占连接池。
    await db.commit()

    orch = get_orchestrator()
    if deployment_ids:
        # 并发取消：每个部署最多等 _FORCE_CANCEL_WAIT_SECONDS，串行等会让一次请求
        # 拖成「部署数 × 上限」
        await asyncio.gather(*(orch.request_cancel(did) for did in deployment_ids))
        await asyncio.gather(*(orch.await_deploy(did, timeout=_FORCE_CANCEL_WAIT_SECONDS) for did in deployment_ids))

    # 级联删部署（与「删除部署」路由同一套清理：四层规划产物 / 端点 / 路由绑定 / 日志）
    for deployment_id in deployment_ids:
        await deployment_service.delete_deployment_cascade(db, deployment_id)

    # 该节点上的模型分发记录与任务行（逻辑外键，无 DB 级联）——留着的 PENDING
    # ENSURE_MODEL 会被周期 redrive 每 30s 重发给一台不存在的节点，纯噪声
    await db.execute(delete(NodeModel).where(NodeModel.node_id == node_id))
    await db.execute(delete(Task).where(Task.node_id == node_id))
    await db.execute(delete(Gpu).where(Gpu.node_id == node_id))
    await db.execute(delete(NodeUpgrade).where(NodeUpgrade.node_id == node_id))
    await db.delete(node)
    await db.flush()
    await db.commit()

    # 进程内账本同步（DB 权威行已随级联删除，这里只清内存态）
    for deployment_id in deployment_ids:
        try:
            await orch.release_vram(deployment_id)
        except Exception as e:
            log.warning("强制移除节点：释放部署 %s 的预留失败: %s", deployment_id[:8], e)

    # 模型分发需求重算：绑定到这台节点的目录导入模型没了宿主，在其它节点上的
    # 下载需求可能随之消失
    try:
        await PlacementService().recompute_demand()
    except Exception:
        log.exception("强制移除节点：recompute_demand 失败（不影响已完成的删除）")

    await set_node_tombstone(node_id)
    log.warning(
        "节点 %s 已强制移除（连带删除 %d 个部署：%s）",
        node_id,
        len(deployment_ids),
        deployment_ids,
    )
    return DecommissionResult(notified=False, cleaned=False, deleted_deployments=deployment_ids)
