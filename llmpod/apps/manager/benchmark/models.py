"""基准测试记录 ORM 模型（benchmark_run：一次基准测试一行）。

窗口统计（timeline）内嵌在行上的 JSONB 数组里，不单独建表：窗口永远跟自己的 run
一起读、一起删，没有跨 run 的窗口查询。逐请求样本只在执行器内存里聚合，不落库。
"""

from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, DateTime, Index, Integer, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from llmpod.db.base import Base, IntIdMixin, TimestampMixin


class BenchmarkRun(Base, IntIdMixin, TimestampMixin):
    """一次基准测试：冻结的配置与模型快照 + 运行期刷新的汇总与时间窗口。

    状态流转：queued → running → completed；停止为 running → stopping → stopped
    （queued 直接 stopped）；执行器自身异常或失联为 failed。请求失败不等于 run 失败。
    """

    __tablename__ = "benchmark_run"

    created_by_user_id: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="创建人用户ID（逻辑外键 → user.id；系统创建为 NULL）"
    )
    created_by_username: Mapped[str] = mapped_column(
        String(64), nullable=False, comment="创建人用户名快照（用户改名后报告仍可读）"
    )
    mode: Mapped[str] = mapped_column(String(16), nullable=False, comment="测试模式：ramp | fixed | agent")
    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        server_default="queued",
        comment="状态：queued | running | stopping | stopped | completed | failed",
    )
    config: Mapped[dict] = mapped_column(
        JSONB, nullable=False, comment="冻结的已校验配置（含执行器超时与负载构造参数）"
    )
    model_snapshot: Mapped[dict] = mapped_column(
        JSONB, nullable=False, comment="模型信息卡 + 路由绑定 + 网关策略快照（不含密钥）"
    )
    statistics_version: Mapped[str] = mapped_column(
        String(16), nullable=False, comment="统计口径版本（口径演进时递增，旧报告按自带版本解释）"
    )
    summary: Mapped[dict | None] = mapped_column(
        JSONB, nullable=True, comment="全程汇总（运行期随落库周期刷新，终态定稿；未起跑为 NULL）"
    )
    timeline: Mapped[list] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
        comment="时间窗口数组（每元素一窗的元数据与聚合；尾窗随落库周期刷新，终态冻结）",
    )
    # 两个计划值都是从配置乘出来的（请求数 = 会话 × 轮 × 每轮调用数；时长 = 阶段数 × 每级秒数），
    # 配置项不设上限，所以用 64 位：32 位只能存到约 21 亿，会话数与轮数稍大就溢出，创建时被
    # 数据库以「integer out of range」拒绝
    planned_requests: Mapped[int | None] = mapped_column(
        BigInteger, nullable=True, comment="计划请求数（仅 agent；其余模式为 NULL）"
    )
    planned_duration_seconds: Mapped[int | None] = mapped_column(
        BigInteger, nullable=True, comment="计划时长秒数（仅 ramp / fixed；agent 为 NULL）"
    )
    error_kind: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="失败原因类别：executor_lost | executor_hung | executor_error"
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True, comment="失败原因说明")
    executor_info: Mapped[dict | None] = mapped_column(
        JSONB, nullable=True, comment="执行器标识：控制平面主机 / pid / 版本 / 连接池上限 / 事件循环延迟摘要"
    )
    heartbeat_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="执行器心跳（随落库周期刷新；看门狗据此判执行协程卡死）"
    )
    idempotency_key: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="创建幂等键（Idempotency-Key 请求头，防重复创建）"
    )
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="开始发压时间（UTC；未起跑为 NULL）"
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="到达终态的时间（UTC；未结束为 NULL）"
    )

    __table_args__ = (
        CheckConstraint("mode IN ('ramp', 'fixed', 'agent')", name="ck_benchmark_run_mode"),
        CheckConstraint(
            "status IN ('queued', 'running', 'stopping', 'stopped', 'completed', 'failed')",
            name="ck_benchmark_run_status",
        ),
        CheckConstraint(
            "error_kind IS NULL OR error_kind IN ('executor_lost', 'executor_hung', 'executor_error')",
            name="ck_benchmark_run_error_kind",
        ),
        Index("idx_benchmark_run_status", "status"),
        Index("uq_benchmark_run_idempotency_key", "idempotency_key", unique=True),
        # 同一时刻至多一个未结束的测试（数据库层面兜住并发创建，见迁移 0018 的说明）。
        # (TRUE) 外面这层括号不能省：裸的 TRUE 会被当成列名，建索引报语法错
        Index(
            "uq_benchmark_run_single_active",
            text("(TRUE)"),
            unique=True,
            postgresql_where=text("status IN ('queued', 'running', 'stopping')"),
        ),
    )

    # 便于 service 层引用的状态词表（与 CHECK 约束同值）
    STATUS_QUEUED = "queued"
    STATUS_RUNNING = "running"
    STATUS_STOPPING = "stopping"
    STATUS_STOPPED = "stopped"
    STATUS_COMPLETED = "completed"
    STATUS_FAILED = "failed"

    def __repr__(self) -> str:
        return f"<BenchmarkRun id={self.id} mode={self.mode!r} status={self.status!r}>"


# 状态集合：唯一定义处，执行器 / 看门狗 / service 一律引用这里，勿在模块内再各写一份。
# 两个「未结束」口径不同，分开命名：
# 执行器还可能推进的（落库、心跳、终态写入只认这两个）
RUNNING_STATUSES = (BenchmarkRun.STATUS_RUNNING, BenchmarkRun.STATUS_STOPPING)
# 尚未终态的（含排队：存在其中任何一个就不允许再创建新测试）
UNFINISHED_STATUSES = (BenchmarkRun.STATUS_QUEUED, *RUNNING_STATUSES)
# 终态（只有终态记录可删除）
TERMINAL_STATUSES = (BenchmarkRun.STATUS_STOPPED, BenchmarkRun.STATUS_COMPLETED, BenchmarkRun.STATUS_FAILED)
