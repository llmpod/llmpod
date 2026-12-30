"""基准测试列表、详情与报告。"""

from __future__ import annotations

from pydantic import BaseModel, Field

from llmpod.apps.manager.benchmark.contract import (
    BenchmarkConfig,
    BenchmarkInterval,
    BenchmarkModelSnapshot,
    BenchmarkSummary,
    ExecutorInfo,
    MetricDefinition,
)
from llmpod.apps.manager.benchmark.models import BenchmarkRun
from llmpod.apps.webserver.schemas.orm import orm_schema

# timeline 不进这个基础 Out：它也是分页列表的行模型，带上时间窗口的话每行多出几十 KB
# （10 秒一窗，一小时的测试约 360 窗），一页上百行就是几 MB。窗口只经详情与报告的
# intervals 字段给一次。
BenchmarkRunOut: type[BaseModel] = orm_schema(
    BenchmarkRun,
    exclude=["idempotency_key", "timeline"],
    jsonb_types={
        "config": BenchmarkConfig,
        "model_snapshot": BenchmarkModelSnapshot,
        "summary": BenchmarkSummary,
        "executor_info": ExecutorInfo,
    },
)


class BenchmarkRunDetailOut(BenchmarkRunOut):
    """单条记录：在基础字段之外给出解析后的时间窗口（列表行不带窗口，避免每行几十 KB）。"""

    intervals: list[BenchmarkInterval] = Field(default_factory=list, description="时间窗口数组（尾窗带 revision）")


class BenchmarkReportOut(BaseModel):
    """终态完整报告（页面与 PDF 的同一份数据源）。

    手写模型：run 行 + 内嵌窗口 + 统计口径定义的组合投影，非单一 ORM 映射。
    """

    run: BenchmarkRunOut
    intervals: list[BenchmarkInterval] = Field(default_factory=list, description="全部时间窗口")
    definitions: list[MetricDefinition] = Field(default_factory=list, description="统计口径说明")
    incomplete: bool = Field(False, description="数据是否不完整（执行中断的 run 丢失了崩溃窗口内的增量）")
    incomplete_reason: str | None = Field(None, description="不完整的原因")
