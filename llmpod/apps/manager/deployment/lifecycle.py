"""Manager 处理手动停止和删除部署。先提交终态，再等待编排退出并回收资源。"""

import logging

from sqlalchemy.ext.asyncio import AsyncSession

from llmpod.apps.manager.deployment import deploy_log_service, deployment_service, stop
from llmpod.apps.manager.deployment.constants import (
    DEPLOYMENT_STOPPABLE_STATUSES,
    DeploymentPhase,
    DeploymentStatus,
    DeployStep,
    LogLevel,
    LogStatus,
)
from llmpod.core.exceptions import Conflict

log = logging.getLogger(__name__)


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
