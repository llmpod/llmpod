"""管理端基准测试接口：模型目录、发起 / 停止 / 删除、记录与窗口查询、报告。

挂平台粗门 + 四个细门权限。全站 GET/POST 惯例：写操作一律 POST 动作路径（创建走集合
路径，停止 / 删除走 ``/{id}/stop``、``/{id}/delete``），不使用 PATCH/DELETE。

创建与停止在落库之后调执行器的进程内事件（同进程直接调用）：任务来了才醒、停止毫秒级
生效；数据库的状态列始终是权威，事件只是加速器。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query
from sqlalchemy.ext.asyncio import AsyncSession

from llmpod.apps.manager.benchmark.contract import (
    BenchmarkInterval,
    BenchmarkModelSnapshot,
    CreateBenchmarkRunRequest,
)
from llmpod.apps.manager.benchmark.executor import get_executor
from llmpod.apps.webserver.auth.deps import get_current_user, require_permission
from llmpod.apps.webserver.auth.session import SessionData
from llmpod.apps.webserver.schemas import PaginatedResponse, Result, success
from llmpod.apps.webserver.schemas.out_models import (
    BenchmarkReportOut,
    BenchmarkRunDetailOut,
    BenchmarkRunOut,
)
from llmpod.core.exceptions import LLMPodValidationError
from llmpod.db import get_db
from llmpod.permission.permissions import BENCHMARK_DELETE, BENCHMARK_READ, BENCHMARK_RUN, BENCHMARK_STOP
from llmpod.apps.manager.benchmark import benchmark_service as svc
from llmpod.apps.webserver.services.audit import audit_action

router = APIRouter()

# Idempotency-Key 的长度上限：与 benchmark_run.idempotency_key 的列宽一致
_IDEMPOTENCY_KEY_MAX = 64


def _detail_out(run) -> BenchmarkRunDetailOut:
    out = BenchmarkRunDetailOut.model_validate(run)
    out.intervals = svc.intervals_of(run)
    return out


@router.get("/models", response_model=Result[list[BenchmarkModelSnapshot]], summary="基准测试可用的模型目录")
async def list_models(
    _perm: None = Depends(require_permission(BENCHMARK_READ)),
    db: AsyncSession = Depends(get_db),
):
    """已发布的文本模型和多模态模型及其安全摘要（路由绑定、本地部署卡、可否打 openai 协议、上下文上限）。

    不返回任何密钥。
    """
    return success(await svc.list_benchmark_models(db))


@router.post("/runs", response_model=Result[BenchmarkRunOut], summary="发起基准测试")
@audit_action(action="create", resource="benchmark_run", resource_id=lambda r: r["data"]["id"])
async def create_run(
    body: CreateBenchmarkRunRequest,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    _perm: None = Depends(require_permission(BENCHMARK_RUN)),
    db: AsyncSession = Depends(get_db),
    user: SessionData = Depends(get_current_user),
):
    """校验配置、冻结模型快照并创建一次测试（初始状态为排队中，执行器随即领取）。

    同一时刻只能运行一个：已有未结束的测试时返回冲突。带 ``Idempotency-Key`` 可防止
    重复点击产生多轮负载——同一个键重复请求返回已有的那条记录。
    """
    executor = get_executor()
    if executor is None:
        # 总开关关闭时执行器不存在：不让创建出一条永远没人领的排队记录
        raise LLMPodValidationError("基准测试功能未开启（LLMPOD_BENCHMARK_ENABLED=false）")
    if idempotency_key is not None and len(idempotency_key) > _IDEMPOTENCY_KEY_MAX:
        # 不截断：截断会让两个不同的键撞成同一个，重复请求被误判成幂等命中
        raise LLMPodValidationError(f"Idempotency-Key 不能超过 {_IDEMPOTENCY_KEY_MAX} 个字符")
    run, _created = await svc.create_benchmark_run(
        db,
        body=body,
        created_by_user_id=user.user_id,
        created_by_username=user.username,
        idempotency_key=idempotency_key,
    )
    await db.commit()
    await db.refresh(run)
    # 落库并提交之后才唤醒执行器：它醒来领取时这一行一定已经可见
    executor.notify_run_created()
    return success(BenchmarkRunOut.model_validate(run))


@router.get("/runs", response_model=PaginatedResponse[BenchmarkRunOut], summary="基准测试记录列表")
async def list_runs(
    page: int = Query(1, ge=1, description="页码（1 起）"),
    page_size: int = Query(20, ge=1, le=100, description="每页条数"),
    _perm: None = Depends(require_permission(BENCHMARK_READ)),
    db: AsyncSession = Depends(get_db),
):
    """分页记录列表（新→旧）。每行带全程汇总与时间窗口；列表页主要读汇总里的数字。"""
    rows, total = await svc.list_benchmark_runs(db, page=page, page_size=page_size)
    return PaginatedResponse.result(
        items=[BenchmarkRunOut.model_validate(r) for r in rows], total=total, page=page, page_size=page_size
    )


@router.get("/runs/{run_id}", response_model=Result[BenchmarkRunDetailOut], summary="基准测试详情")
async def get_run(
    run_id: int,
    _perm: None = Depends(require_permission(BENCHMARK_READ)),
    db: AsyncSession = Depends(get_db),
):
    """状态、进度、配置与模型快照、实时全程汇总、时间窗口。"""
    run = await svc.get_benchmark_run(db, run_id)
    return success(_detail_out(run))


@router.get("/runs/{run_id}/intervals", response_model=Result[list[BenchmarkInterval]], summary="时间窗口（增量）")
async def list_intervals(
    run_id: int,
    after_sequence: int = Query(-1, ge=-1, description="只返回序号大于它的窗口；-1 = 全部"),
    _perm: None = Depends(require_permission(BENCHMARK_READ)),
    db: AsyncSession = Depends(get_db),
):
    """按序号游标增量返回时间窗口；尾窗每次刷新 revision 加一。

    轮询时把 ``after_sequence`` 传「最后一个已关闭窗口的序号」：已关闭的窗口不会重传，
    尾窗带着新的 revision 回来。
    """
    run = await svc.get_benchmark_run(db, run_id)
    return success(svc.intervals_of(run, after_sequence=after_sequence))


@router.post("/runs/{run_id}/stop", response_model=Result[BenchmarkRunOut], summary="停止基准测试")
@audit_action(action="stop", resource="benchmark_run", resource_id="run_id")
async def stop_run(
    run_id: int,
    _perm: None = Depends(require_permission(BENCHMARK_STOP)),
    db: AsyncSession = Depends(get_db),
    user: SessionData = Depends(get_current_user),
):
    """请求停止（幂等）。排队中的直接结束；运行中的置为停止中，执行器随即取消在途请求并定稿。

    对已经在停止中、或已到终态的记录原样返回当前状态，不报错。
    """
    run, changed = await svc.stop_benchmark_run(db, run_id)
    await db.commit()
    if changed and run.status == "stopping":
        executor = get_executor()
        if executor is not None:
            executor.notify_stopping()
    return success(BenchmarkRunOut.model_validate(run))


@router.post("/runs/{run_id}/delete", response_model=Result[None], summary="删除基准测试记录")
@audit_action(action="delete", resource="benchmark_run", resource_id="run_id")
async def delete_run(
    run_id: int,
    _perm: None = Depends(require_permission(BENCHMARK_DELETE)),
    db: AsyncSession = Depends(get_db),
    user: SessionData = Depends(get_current_user),
):
    """删除一条终态记录（连同其时间窗口）。进行中的测试请先停止再删。"""
    await svc.delete_benchmark_run(db, run_id)
    await db.commit()
    return success(None)


@router.get("/runs/{run_id}/report", response_model=Result[BenchmarkReportOut], summary="基准测试完整报告")
async def get_report(
    run_id: int,
    _perm: None = Depends(require_permission(BENCHMARK_READ)),
    db: AsyncSession = Depends(get_db),
):
    """终态完整报告：配置与模型快照、全程汇总、全部时间窗口、统计口径说明。

    页面与 PDF 导出共用这一份数据。执行中断（失败）的记录会标注数据不完整及原因。
    """
    run = await svc.get_benchmark_run(db, run_id)
    report = svc.build_report(run)
    return success(
        BenchmarkReportOut(
            run=BenchmarkRunOut.model_validate(run),
            intervals=report["intervals"],
            definitions=report["definitions"],
            incomplete=report["incomplete"],
            incomplete_reason=report["incomplete_reason"],
        )
    )
