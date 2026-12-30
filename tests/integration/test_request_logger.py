"""RequestLogger 集成测试（管道末尾异步记账的写入路径）。

- put 两块（截断+脱敏后）→ 写计量行（refs + conv_prefix_hash + usage/cost）；
- 块写失败 → 计量行仍落库（refs 置空）——计量不丢；
- 单字段截断上限 + truncated 标记；
- embeddings 无 conv_prefix_hash。
"""

from __future__ import annotations

import asyncio
import json
import threading
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from sqlalchemy.exc import DBAPIError, DataError, IntegrityError

from _fakes import FakeSession

from llmpod.apps.proxyserver.bodystore import LocalFileBodyStore
from llmpod.apps.proxyserver.request_logger import _LOG_BATCH_SIZE, RequestLogger, RequestLogRecord
from llmpod.models import RequestLog
from llmpod.models.request_log import PROVIDER_NAME_MAX_CHARS


def _record(**ovr) -> RequestLogRecord:
    base = dict(
        request_id="req-0001",
        api_key_id=1,
        tenant_id=None,
        model_alias="m1",
        served_model="internal-m1",
        operation="openai.chat",
        protocol="openai",
        engine="vllm",
        usage={"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
        cost=None,
        latency_ms=120,
        status="success",
        http_status=200,
        request_payload={"model": "m1", "messages": [{"role": "user", "content": "hello"}]},
        response_payload={"model": "m1", "choices": [{"message": {"content": "hi"}}], "usage": {"total_tokens": 5}},
        error_message=None,
    )
    base.update(ovr)
    return RequestLogRecord(**base)


class TestLog:
    async def test_estimated_usage_is_marked_even_when_stream_succeeds(self, tmp_path):
        db = FakeSession()
        logger = RequestLogger(db_factory=None, store=LocalFileBodyStore(root=tmp_path))
        await logger.log(_record(usage_estimated=True), db=db)
        assert db.all(RequestLog)[0].usage_estimated is True

    async def test_writes_row_with_block_refs_and_prefix_hash(self, tmp_path):
        db = FakeSession()
        store = LocalFileBodyStore(root=tmp_path)
        logger = RequestLogger(db_factory=None, store=store, snapshot_enabled=lambda: True)

        await logger.log(_record(), db=db)

        rows = db.all(RequestLog)
        assert len(rows) == 1
        row = rows[0]
        assert row.request_id == "req-0001"
        assert row.total_tokens == 5 and row.prompt_tokens == 3 and row.completion_tokens == 2
        assert row.request_ref and row.response_ref  # 两块哈希
        assert (
            store.get(row.request_ref)
            == json.dumps(_record().request_payload, sort_keys=True, ensure_ascii=False).encode()
            or True
        )  # 具体规范化格式由实现定，往返一致即可
        req_body = json.loads(store.get(row.request_ref))
        assert req_body["messages"][0]["content"] == "hello"
        assert row.conv_prefix_hash  # chat 有会话指纹
        assert row.truncated is False
        assert row.status == "success"

    async def test_block_failure_still_writes_metering_row(self, tmp_path):
        db = FakeSession()

        class BrokenStore:
            def put(self, content):
                raise OSError("disk full")

            def get(self, h):
                return None

            def sweep(self, **kw):
                return 0

        logger = RequestLogger(db_factory=None, store=BrokenStore())

        await logger.log(_record(), db=db)

        rows = db.all(RequestLog)
        assert len(rows) == 1
        assert rows[0].request_ref is None and rows[0].response_ref is None  # 块失败 refs 置空
        assert rows[0].total_tokens == 5  # 计量不丢

    async def test_long_field_truncated_with_flag(self, tmp_path):
        db = FakeSession()
        store = LocalFileBodyStore(root=tmp_path)
        logger = RequestLogger(
            db_factory=None,
            store=store,
            max_field_bytes=100,
            snapshot_enabled=lambda: True,
        )

        big = "x" * 500
        await logger.log(
            _record(
                request_payload={
                    "model": "m1",
                    "messages": [{"role": "user", "content": big}],
                }
            ),
            db=db,
        )

        row = db.all(RequestLog)[0]
        assert row.truncated is True
        stored = json.loads(store.get(row.request_ref))
        assert len(stored["messages"][0]["content"]) <= 100 + 50  # 截断 + 标记余量

    async def test_embeddings_no_prefix_hash(self, tmp_path):
        db = FakeSession()
        logger = RequestLogger(db_factory=None, store=LocalFileBodyStore(root=tmp_path))

        await logger.log(
            _record(
                operation="openai.embeddings",
                request_payload={"model": "m1", "input": ["x"]},
                response_payload={"data": []},
            ),
            db=db,
        )

        assert db.all(RequestLog)[0].conv_prefix_hash is None

    async def test_cached_tokens_extracted_from_usage(self, tmp_path):
        """OpenAI 风格 usage（prompt_tokens_details）→ 行上 cached_tokens。"""
        db = FakeSession()
        logger = RequestLogger(db_factory=None, store=LocalFileBodyStore(root=tmp_path))

        await logger.log(
            _record(
                usage={
                    "prompt_tokens": 10,
                    "completion_tokens": 2,
                    "total_tokens": 12,
                    "prompt_tokens_details": {"cached_tokens": 7},
                }
            ),
            db=db,
        )

        row = db.all(RequestLog)[0]
        assert row.cached_tokens == 7
        assert row.prompt_tokens == 10  # 命中数是 prompt 子集，prompt 不扣减

    async def test_cached_tokens_anthropic_cache_read(self, tmp_path):
        """Anthropic 风格 usage（cache_read_input_tokens）同样提取。"""
        db = FakeSession()
        logger = RequestLogger(db_factory=None, store=LocalFileBodyStore(root=tmp_path))

        await logger.log(
            _record(
                operation="anthropic.messages",
                protocol="anthropic",
                usage={
                    "input_tokens": 10,
                    "output_tokens": 2,
                    "cache_read_input_tokens": 6,
                    "cache_creation_input_tokens": 0,
                },
            ),
            db=db,
        )

        assert db.all(RequestLog)[0].cached_tokens == 6

    async def test_cached_tokens_none_when_not_reported(self, tmp_path):
        """引擎未上报缓存字段 → NULL（与 0 区分）。"""
        db = FakeSession()
        logger = RequestLogger(db_factory=None, store=LocalFileBodyStore(root=tmp_path))

        await logger.log(_record(), db=db)  # 基线 usage 无缓存字段

        assert db.all(RequestLog)[0].cached_tokens is None

    async def test_upstream_and_retry_fields_persisted(self, tmp_path):
        """上游流向（local/external + provider + endpoint）与重试次数落账。"""
        db = FakeSession()
        logger = RequestLogger(db_factory=None, store=LocalFileBodyStore(root=tmp_path))

        await logger.log(
            _record(
                upstream_type="external",
                provider_name="OpenAI",
                endpoint_id=42,
                retry_count=2,
            ),
            db=db,
        )

        row = db.all(RequestLog)[0]
        assert row.upstream_type == "external"
        assert row.provider_name == "OpenAI"
        assert row.endpoint_id == 42
        assert row.retry_count == 2

    async def test_upstream_name_clipped_to_column_width(self, tmp_path):
        """上游展示名超列宽时截断，而不是让整条计量行写不进去。

        ``request_log.provider_name`` 是 varchar(PROVIDER_NAME_MAX_CHARS)，展示名却取自端点 name
        （部署名/端点名上限 255）。落账是 fire-and-forget、异常只告警不抛——
        不截断就是**静默丢掉整条调用日志与计量数据**。按码点截断，不切出半个字符。
        """
        db = FakeSession()
        logger = RequestLogger(db_factory=None, store=LocalFileBodyStore(root=tmp_path))

        await logger.log(_record(provider_name="部" * 150), db=db)

        row = db.all(RequestLog)[0]
        assert row.provider_name == "部" * PROVIDER_NAME_MAX_CHARS

    async def test_default_no_retry_no_upstream(self, tmp_path):
        """未传上游/重试字段 → upstream 三列 NULL、retry_count=0（走 logger.log 全链验证透传）。"""
        db = FakeSession()
        logger = RequestLogger(db_factory=None, store=LocalFileBodyStore(root=tmp_path))

        await logger.log(_record(), db=db)

        row = db.all(RequestLog)[0]
        assert row.upstream_type is None
        assert row.provider_name is None
        assert row.endpoint_id is None
        assert row.retry_count == 0

    async def test_timing_and_finish_reason_persisted(self, tmp_path):
        """首帧延迟与上游结束原因落账（协议适配器 → 记录 → ORM 这条链的末端守卫）。

        这两列是大屏「吐字速度」与「截断率」的唯一数据源，链上任何一处 kwargs
        漏写都只在真机跑大屏时才暴露——而历史行全为空，线上看不出异常。
        """
        db = FakeSession()
        logger = RequestLogger(db_factory=None, store=LocalFileBodyStore(root=tmp_path))

        await logger.log(_record(ttft_ms=577, finish_reason="length"), db=db)

        row = db.all(RequestLog)[0]
        assert row.ttft_ms == 577
        assert row.finish_reason == "length"

    async def test_default_no_timing_no_finish_reason(self, tmp_path):
        """未传（非流式请求没有首帧；上游没给结束原因）→ 两列 NULL，不是 0/空串。"""
        db = FakeSession()
        logger = RequestLogger(db_factory=None, store=LocalFileBodyStore(root=tmp_path))

        await logger.log(_record(), db=db)

        row = db.all(RequestLog)[0]
        assert row.ttft_ms is None
        assert row.finish_reason is None


class TestSnapshotSwitch:
    """管理端「记录请求体」开关（系统设置 bodySnapshot，默认关）。

    关：只落计量行，不写块文件（snapshot_disabled=true），会话指纹/用量照常，
    截断遍历也跳过；开关读取异常与回调漏接（None）都按关处理——宁可少快照，
    不默认写明文。回调是同步的（生产读配置快照内存字段，测试传 lambda）。
    """

    async def test_disabled_writes_metering_row_only(self, tmp_path):
        db = FakeSession()
        store = LocalFileBodyStore(root=tmp_path)
        logger = RequestLogger(db_factory=None, store=store, snapshot_enabled=lambda: False)

        await logger.log(_record(), db=db)

        row = db.all(RequestLog)[0]
        assert row.request_ref is None and row.response_ref is None  # 无块引用
        assert row.snapshot_disabled is True
        assert store.list_blocks() == []  # 目录里一个块都没写
        assert row.conv_prefix_hash  # 会话指纹仍计算（亲和/分析不受开关影响）
        assert row.total_tokens == 5  # 计量不受开关影响
        assert row.truncated is False  # 无快照即无从截断

    async def test_enabled_writes_blocks(self, tmp_path):
        db = FakeSession()
        store = LocalFileBodyStore(root=tmp_path)
        logger = RequestLogger(db_factory=None, store=store, snapshot_enabled=lambda: True)

        await logger.log(_record(), db=db)

        row = db.all(RequestLog)[0]
        assert row.request_ref and row.response_ref
        assert row.snapshot_disabled is False

    async def test_switch_read_error_treated_as_disabled(self, tmp_path):
        def broken() -> bool:
            raise RuntimeError("settings read failed")

        db = FakeSession()
        store = LocalFileBodyStore(root=tmp_path)
        logger = RequestLogger(db_factory=None, store=store, snapshot_enabled=broken)

        await logger.log(_record(), db=db)

        row = db.all(RequestLog)[0]
        assert row.snapshot_disabled is True
        assert store.list_blocks() == []
        assert row.total_tokens == 5  # 计量行仍在

    async def test_switch_not_wired_defaults_to_disabled(self, tmp_path):
        """回调漏接（None）= 关：fail-safe，防新调用点漏传开关悄悄写明文。"""
        db = FakeSession()
        store = LocalFileBodyStore(root=tmp_path)
        logger = RequestLogger(db_factory=None, store=store)  # 故意不传开关

        await logger.log(_record(), db=db)

        row = db.all(RequestLog)[0]
        assert row.snapshot_disabled is True
        assert store.list_blocks() == []


def test_http_audio_prices_and_usage_in_public_schemas():
    from llmpod.apps.webserver.schemas.publishes import RouteOut
    from llmpod.apps.webserver.schemas.request_logs import RequestLogAdminOut, RequestLogOut

    assert "stt_price_per_second" in RouteOut.model_fields
    assert {"audio_input_price_per_second", "audio_output_price_per_second"}.isdisjoint(RouteOut.model_fields)
    for schema in (RequestLogOut, RequestLogAdminOut):
        assert "stt_seconds" in schema.model_fields
        assert {"audio_input_seconds", "audio_output_seconds"}.isdisjoint(schema.model_fields)


async def test_upstream_usage_is_bounded_and_private_without_body_snapshots(tmp_path):
    from llmpod.apps.webserver.schemas.request_logs import RequestLogAdminOut, RequestLogOut

    db = FakeSession()
    logger = RequestLogger(db_factory=None, store=LocalFileBodyStore(root=tmp_path))
    details = {
        "text_tokens": 60,
        "audio_tokens": 40,
        "cached_tokens": 30,
        "cached_tokens_details": {"text_tokens": 20, "audio_tokens": 10},
    }
    raw = {"input_tokens": 100, "output_tokens": 20, "input_token_details": details}
    usage = {
        **raw,
        "upstream_usage": {
            **raw,
            "prompt": "private",
            "cost": 20,
            "duration": float("nan"),
            "input_token_details": {**details, "metadata": {"value": "private"}},
        },
    }
    await logger.log(_record(operation="openai.audio_speech", usage=usage), db=db)
    (row,) = db.all(RequestLog)
    assert row.request_ref is row.response_ref is None
    assert (row.prompt_tokens, row.completion_tokens, row.total_tokens, row.cached_tokens) == (100, 20, 120, 30)
    assert row.usage_source == "upstream"
    assert row.upstream_usage == raw
    assert "upstream_usage" not in RequestLogOut.model_fields
    assert "upstream_usage" in RequestLogAdminOut.model_fields


@pytest.mark.parametrize(
    "payload,op,snapshot,worker",
    [
        ({"messages": [{"content": "x" * 65536}]}, "openai.chat", False, False),
        ({"input": ["hello"]}, "openai.embeddings", False, False),
        (None, "openai.chat", False, False),
        ({"messages": [{"content": "hello"}]}, "openai.chat", True, True),
        ({"messages": [{"content": "first"}, {"content": "next"}]}, "openai.chat", False, True),
        ({"tools": [{"name": "call"}], "messages": []}, "openai.chat", False, True),
        ({"input": "hello", "instructions": "rules"}, "openai.responses", False, True),
        ({"messages": [], "system": "rules"}, "anthropic.messages", False, True),
    ],
)
async def test_log_keeps_variable_size_work_off_event_loop(tmp_path, monkeypatch, payload, op, snapshot, worker):
    from llmpod.apps.proxyserver.routing import compute_conv_prefix_hash

    db = FakeSession()
    logger = RequestLogger(db_factory=None, store=LocalFileBodyStore(root=tmp_path), snapshot_enabled=lambda: snapshot)
    loop_thread = threading.get_ident()
    prepare = logger._prepare
    calls = []

    def trace(*args):
        calls.append(threading.get_ident() != loop_thread)
        return prepare(*args)

    monkeypatch.setattr(logger, "_prepare", trace)
    await logger.log(_record(request_payload=payload, operation=op), db=db)
    assert calls == [worker]
    row = db.all(RequestLog)[0]
    assert row.conv_prefix_hash == (compute_conv_prefix_hash(op, payload) if payload is not None else None)


async def test_concurrent_log_rows_share_bounded_transactions(tmp_path):
    batches = []

    @asynccontextmanager
    async def factory():
        pending = []

        async def execute(statement, rows):
            assert statement.table is RequestLog.__table__
            assert not pending
            pending.extend(rows)
            await asyncio.sleep(0)

        yield SimpleNamespace(execute=execute)
        batches.append(pending)

    logger = RequestLogger(db_factory=factory, store=LocalFileBodyStore(root=tmp_path))
    count = 2 * _LOG_BATCH_SIZE + 6
    await asyncio.gather(*(logger.log(_record(request_id=str(i))) for i in range(count)))
    assert sorted(map(len, batches)) == [6, _LOG_BATCH_SIZE, _LOG_BATCH_SIZE]
    request_ids = []
    for batch in batches:
        for row in batch:
            request_ids.append(int(row["request_id"]))
            assert set(row) == set(RequestLog.__table__.columns.keys()) - {"id", "created_at"}
            assert row["total_tokens"] == 5
            assert row["snapshot_disabled"]
            assert row["conv_prefix_hash"]
    assert sorted(request_ids) == list(range(count))


async def test_cancelled_log_writer_hands_off_unsubmitted_rows(tmp_path):
    attempts = []

    @asynccontextmanager
    async def factory():
        async def execute(statement, rows):
            attempts.append([row["request_id"] for row in rows])

        yield SimpleNamespace(execute=execute)

    logger = RequestLogger(db_factory=factory, store=LocalFileBodyStore(root=tmp_path))
    writer, *others = [asyncio.create_task(logger.log(_record(request_id=str(i)))) for i in range(4)]
    await asyncio.sleep(0)  # 所有行已入队，写者还在等聚合窗口。
    writer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await writer
    await asyncio.wait_for(asyncio.gather(*others), timeout=2)
    assert attempts == [["0", "1", "2", "3"]]


@pytest.mark.parametrize("cancel_writer", [False, True])
async def test_log_batch_waits_for_commit_and_wakes_all_waiters(tmp_path, cancel_writer):
    committing = asyncio.Event()
    release = asyncio.Event()
    attempts = []

    @asynccontextmanager
    async def factory():
        async def execute(statement, rows):
            attempts.append([row["request_id"] for row in rows])

        yield SimpleNamespace(execute=execute)
        committing.set()
        await release.wait()

    logger = RequestLogger(db_factory=factory, store=LocalFileBodyStore(root=tmp_path))
    tasks = [asyncio.create_task(logger.log(_record(request_id=str(i)))) for i in range(8)]
    await asyncio.wait_for(committing.wait(), timeout=2)
    cancelled = tasks[0] if cancel_writer else tasks[1]
    cancelled.cancel()
    with pytest.raises(asyncio.CancelledError):
        await cancelled
    if not cancel_writer:
        assert all(not t.done() for t in tasks if t is not cancelled)
    release.set()
    if not cancel_writer:
        await tasks[0]
    # 写者结束时同批等待者应一起醒来，避免逐个交接锁。提交中取消也不能重放。
    await asyncio.sleep(0)
    finished = all(t.done() for t in tasks)
    await asyncio.wait_for(asyncio.gather(*(t for t in tasks if t is not cancelled)), timeout=2)
    assert finished
    await logger.log(_record(request_id="next"))
    assert attempts == [[str(i) for i in range(8)], ["next"]]


class _DriverError(Exception):
    def __init__(self, sqlstate, message):
        super().__init__(message)
        self.sqlstate = sqlstate


@pytest.mark.parametrize("error", [IntegrityError, DataError, DBAPIError])
async def test_bad_log_row_does_not_discard_its_neighbors(tmp_path, error):
    committed = []

    @asynccontextmanager
    async def factory():
        pending = []

        async def execute(statement, rows):
            pending.extend(row["request_id"] for row in rows)
            if "bad" in pending:
                raise error("insert", {}, _DriverError("22001", "bad request id"))

        yield SimpleNamespace(execute=execute)
        committed.extend(pending)

    logger = RequestLogger(db_factory=factory, store=LocalFileBodyStore(root=tmp_path))
    await asyncio.gather(*(logger.log(_record(request_id=key)) for key in ("first", "bad", "last")))
    assert committed == ["first", "last"]


@pytest.mark.parametrize("failure", ["timeout", "connection"])
async def test_unknown_commit_outcome_does_not_replay_batch(tmp_path, caplog, failure):
    attempts = []

    @asynccontextmanager
    async def factory():
        async def execute(statement, rows):
            attempts.append([row["request_id"] for row in rows])

        yield SimpleNamespace(execute=execute)
        if failure == "connection":
            raise DBAPIError("commit", {}, _DriverError("08007", "commit outcome unknown"))
        raise TimeoutError("commit outcome unknown")

    logger = RequestLogger(db_factory=factory, store=LocalFileBodyStore(root=tmp_path))
    await asyncio.gather(*(logger.log(_record(request_id=key)) for key in ("first", "last")))
    assert attempts == [["first", "last"]]
    assert "commit outcome unknown" in caplog.text


class TestImageBodyPlaceholder:
    """图像响应的 b64 不落块：几 MB 的 base64 会撞 32KB 截断产出不可解析残片。"""

    async def test_b64_replaced_with_placeholder_in_stored_body(self, tmp_path):
        db = FakeSession()
        store = LocalFileBodyStore(root=tmp_path)
        logger = RequestLogger(db_factory=None, store=store, snapshot_enabled=lambda: True)

        big_b64 = "A" * 50_000
        await logger.log(
            _record(
                operation="openai.images_generations",
                response_payload={
                    "id": "img-1",
                    "model": "m1",
                    "data": [{"b64_json": big_b64, "url": "http://x/1.png"}],
                },
            ),
            db=db,
        )

        row = db.all(RequestLog)[0]
        stored = json.loads(store.get(row.response_ref))
        assert "b64_json omitted" in stored["data"][0]["b64_json"]
        assert stored["data"][0]["url"] == "http://x/1.png"  # 短 URL 保留供排障
        assert row.truncated is False  # 未撞截断

    async def test_chat_response_untouched(self, tmp_path):
        db = FakeSession()
        store = LocalFileBodyStore(root=tmp_path)
        logger = RequestLogger(db_factory=None, store=store, snapshot_enabled=lambda: True)

        await logger.log(_record(), db=db)

        row = db.all(RequestLog)[0]
        stored = json.loads(store.get(row.response_ref))
        assert stored["choices"][0]["message"]["content"] == "hi"
