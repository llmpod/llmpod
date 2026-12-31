"""Manager 处理手动停止和删除部署。先提交终态，再等待编排退出并回收资源。"""

import asyncio
import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from llmpod.apps.manager.deployment import deploy_log_service, deployment_service, stop
from llmpod.apps.manager.deployment.constants import (
    DEPLOYMENT_RESTARTABLE_STATUSES,
    DEPLOYMENT_STOPPABLE_STATUSES,
    DeploymentPhase,
    DeploymentStatus,
    DeployStep,
    LogLevel,
    LogStatus,
)
from llmpod.apps.manager.deployment.models import ModelDeployment
from llmpod.core.exceptions import Conflict, ErrorCode

log = logging.getLogger(__name__)


def require_editable(dep: ModelDeployment) -> None:
    if dep.status in DEPLOYMENT_RESTARTABLE_STATUSES:
        return
    if (
        dep.status != DeploymentStatus.RUNNING
        or dep.phase in (DeploymentPhase.SCALING, DeploymentPhase.STOPPING)
        or dep.scale_target is not None
    ):
        raise Conflict("部署当前不可编辑，请等待启动、停止或扩缩容完成")


async def stop_for_edit(db: AsyncSession, deployment_id: str, version: int, trigger: str) -> None:
    """预检完成后重新锁定并校验，防止旧表单停掉已被他人修改的部署。"""
    stmt = select(ModelDeployment).where(ModelDeployment.deployment_id == deployment_id)
    dep = (await db.execute(stmt.with_for_update().execution_options(populate_existing=True))).scalar_one_or_none()
    if dep is None or dep.status != DeploymentStatus.RUNNING or (dep.version or 0) != version:
        raise Conflict("部署已变更，请刷新后再编辑")
    require_editable(dep)
    if not await stop_deployment(db, deployment_id, trigger=trigger):
        raise Conflict(
            "部署仍在停止，修改未保存。请等待所有实例停止后重新提交",
            error_code=ErrorCode.DEPLOYMENT_STOP_PENDING,
        )


async def wait_for_gpu_release(max_used: dict[str, float]) -> None:
    """等待停止前的显存采样刷新。超时仍由 restart 按实况复核，不跳过容量检查。"""
    from llmpod.apps.manager.deployment.feasibility import load_used_vram_by_uuid

    if not max_used:
        return
    # 节点的 GPU 采样默认缓存 30 秒，再留一次心跳周期。
    for _ in range(40):
        used = load_used_vram_by_uuid()
        if all((used.get(uuid) or 0) <= limit + 1e-6 for uuid, limit in max_used.items()):
            return
        await asyncio.sleep(1)


async def _cancel_deploy(db: AsyncSession, deployment_id: str, trigger: str):
    from llmpod.apps.manager.deployment.orchestrator import get_orchestrator

    # 先提交 stopped/deleting，让进行中的 deploy/finalize 能看到终态，避免覆盖。
    await deployment_service.set_phase(db, deployment_id, DeploymentPhase.STOPPING, trigger=trigger)
    await db.commit()
    orch = get_orchestrator()
    await orch.request_cancel(deployment_id)
    await orch.await_deploy(deployment_id, timeout=30.0)
    return orch


async def _recompute_demand(action: str) -> None:
    """取消无人需要的下载，保留其他部署仍需要的副本。"""
    from llmpod.apps.manager.deployment.placement import PlacementService

    try:
        await PlacementService().recompute_demand()
    except Exception:
        log.exception("recompute_demand after %s failed (best-effort)", action)


async def stop_deployment(db: AsyncSession, deployment_id: str, *, trigger: str) -> bool:
    """停止但保留容器，返回是否已确认全部实例停止。"""
    dep, _model = await deployment_service.load_deployment(db, deployment_id)
    if dep.status not in DEPLOYMENT_STOPPABLE_STATUSES:
        raise Conflict(f"部署当前状态 {dep.status}，无法停止")
    # 先标 stopped + phase STOPPING + commit：进行中的 deploy/finalize 见到终态即不覆盖
    dep.status = DeploymentStatus.STOPPED
    dep.health_status = None  # 运行时健康仅在 running 期有意义，离开即清
    await deploy_log_service.append_log(
        db,
        deployment_id=deployment_id,
        step=DeployStep.STOP,
        level=LogLevel.WARN,
        status=LogStatus.RUNNING,
        message="手动停止部署",
        extra={"trigger": trigger, "action": "stop"},
    )
    orch = await _cancel_deploy(db, deployment_id, trigger)
    # 任务化停止：cancel START task → STOP_INSTANCE task（纯停）→ 轮询 STOPPED。stop 不删容器。
    # 停止未确认（节点离线/超时）时**不得**释放 VRAM/删 assignment——容器可能还在运行，
    # 释放会把同卡调度给别人（双容器抢卡）。留 stopped 终态交 controller converge 下轮
    # 继续收敛（converge 对未确认部署不释放，见 converge_stop_deployment）。
    all_stopped = await stop.StopService().stop_instances(deployment_id)
    if all_stopped:
        # 释放 VRAM 预留（stop 也释放——无运行容器占卡，回收调度额度）
        await deployment_service.delete_assignments(db, deployment_id)
    else:
        await deploy_log_service.append_log(
            db,
            deployment_id=deployment_id,
            step=DeployStep.STOP,
            level=LogLevel.WARN,
            status=LogStatus.RUNNING,
            message="部分实例停止未确认（节点离线/超时），VRAM 暂不释放，待收敛后再回收",
        )
    # stop 联动下架：本部署唯一来源的自动发布路由 → unpublished（调用 404 而非 503）
    await deployment_service.unpublish_deployment_routes(db, deployment_id)
    await db.commit()
    if all_stopped:
        await orch.release_vram(deployment_id)
    await _recompute_demand("stop")
    return all_stopped


async def delete_deployment(db: AsyncSession, deployment_id: str, *, trigger: str) -> None:
    """停止并清理容器，级联删除部署记录。"""
    dep, _model = await deployment_service.load_deployment(db, deployment_id)
    insts = await deployment_service.list_instances(db, deployment_id)
    if dep.status == DeploymentStatus.DELETING:
        raise Conflict("部署正在删除中")

    # 1. 标 deleting + phase STOPPING + 取消进行中的编排
    dep.status = DeploymentStatus.DELETING
    dep.health_status = None  # 运行时健康仅在 running 期有意义，离开即清
    orch = await _cancel_deploy(db, deployment_id, trigger)
    # 2. 任务化停止容器（cancel START → STOP_INSTANCE 纯停 → 轮询 STOPPED），
    #    再显式删容器（delete 独有：label 扫除 cleanup；stop 部署只停不删）
    await stop.StopService().stop_instances(deployment_id)
    node_ids = {i.assigned_node for i in insts if i.assigned_node}
    await orch.cleanup_deployment_containers(deployment_id, node_ids)

    # 3. 删关联行（无 DB FK，显式删）+ 4. 释放 VRAM 预留（同步进程内 ledger）
    await deployment_service.delete_deployment_cascade(db, deployment_id)
    await db.commit()
    await orch.release_vram(deployment_id)
    await _recompute_demand("delete")
