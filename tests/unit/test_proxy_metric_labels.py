"""Prometheus 跟踪固定业务类型，不能随使用过的 Key、租户、模型和实例数量增长。"""

from prometheus_client import REGISTRY, generate_latest

from llmpod.apps.proxyserver import metrics


def test_prometheus_series_are_independent_of_tenants_keys_and_routes():
    # 独立 operation 避免同进程中其他推理测试留下的计数。
    operation = "test.cardinality"
    labels = {"operation": operation, "upstream_type": "local"}
    for key in range(1000):
        fields = {
            **labels,
            "api_key_id": key,
            "tenant_id": key,
            "endpoint_id": key,
            "model_alias": f"model-{key}",
            "deployment_id": f"deployment-{key}",
            "engine": f"engine-{key}",
        }
        metrics.record_ttft(fields, 5)
        metrics.record_outcome(
            fields,
            status="success",
            usage={"prompt_tokens": 2, "completion_tokens": 3},
            latency_ms=10,
            retry_count=1,
            stream=True,
        )
        metrics.record_reject("model_not_found", fields)
    sample = REGISTRY.get_sample_value
    assert sample("llmpod_proxy_requests_total", dict(labels, status="success")) == 1000
    assert sample("llmpod_proxy_requests_total", dict(labels, status="rejected")) == 1000
    assert sample("llmpod_proxy_rejects_total", dict(labels, reject_reason="model_not_found")) == 1000
    assert sample("llmpod_proxy_stream_requests_total", labels) == 1000
    assert sample("llmpod_proxy_retries_total", labels) == 1000
    assert sample("llmpod_proxy_tokens_total", dict(labels, kind="prompt")) == 2000
    assert sample("llmpod_proxy_tokens_total", dict(labels, kind="completion")) == 3000
    assert sample("llmpod_proxy_tokens_total", dict(labels, kind="total")) == 5000
    assert sample("llmpod_proxy_request_latency_ms_sum", labels) == 10000
    assert sample("llmpod_proxy_ttft_ms_sum", labels) == 5000
    lines = [line for line in generate_latest().decode().splitlines() if operation in line]
    assert lines
    for field in ("tenant_id", "api_key_id", "model_alias", "endpoint_id", "deployment_id", "engine"):
        assert all(f"{field}=" not in line for line in lines)


def test_business_stats_replay_one_pending_batch_and_bound_active_rows(monkeypatch):
    from llmpod.config.settings import settings
    from llmpod.core.proxy_stats import StatsBatch

    monkeypatch.setattr(settings, "metrics_token", "tok")
    stats = metrics.StatsBuffer(max_rows=2)
    monkeypatch.setattr(metrics, "stats", stats)
    for key in (7, 8, 9, 7):
        metrics.record_reject("model_not_found", {"api_key_id": key, "tenant_id": 42, "model_alias": f"user-{key}"})

    first = StatsBatch.model_validate_json(stats.export(None))
    assert [(row.labels["api_key_id"], row.requests) for row in first.rows] == [("7", 2), ("8", 1)]
    assert all(not row.labels.get("model_alias") for row in first.rows)
    assert first.dropped == 1
    metrics.record_reject("quota", {"api_key_id": 9, "tenant_id": 42, "model_alias": "known"})
    assert StatsBatch.model_validate_json(stats.export(None)) == first
    assert StatsBatch.model_validate_json(stats.export("stale")) == first
    second = StatsBatch.model_validate_json(stats.export(first.batch_id))
    assert second.batch_id != first.batch_id
    assert second.dropped == 0
    assert len(second.rows) == 1
    assert second.rows[0].labels["api_key_id"] == "9"
    assert second.rows[0].labels["model_alias"] == "known"
    assert StatsBatch.model_validate_json(stats.export(second.batch_id)).rows == []


def test_lost_reply_preserves_window_and_resamples_in_flight(monkeypatch):
    from llmpod.config.settings import settings
    from llmpod.core.proxy_stats import StatsBatch

    monkeypatch.setattr(settings, "metrics_token", "tok")
    now = 100.0
    monkeypatch.setattr(metrics, "monotonic", lambda: now)
    stats = metrics.StatsBuffer()
    stats.row({}, "success").requests = 600
    now += 600
    metrics.enter_request()
    try:
        first = StatsBatch.model_validate_json(stats.export(None))
    finally:
        metrics.exit_request()
    now += 10
    stats.row({}, "success").requests = 10
    replay = StatsBatch.model_validate_json(stats.export(None))
    assert replay.batch_id == first.batch_id
    assert replay.in_flight == first.in_flight - 1
    assert replay.rows == first.rows
    assert replay.interval_seconds == first.interval_seconds == 600
    next_batch = StatsBatch.model_validate_json(stats.export(first.batch_id))
    assert next_batch.interval_seconds == 10
    assert next_batch.rows[0].requests == 10


def test_bad_upstream_usage_does_not_block_delivery_of_subsequent_batches(monkeypatch):
    from llmpod.config.settings import settings
    from llmpod.core.proxy_stats import StatsBatch

    monkeypatch.setattr(settings, "metrics_token", "tok")
    stats = metrics.StatsBuffer()
    monkeypatch.setattr(metrics, "stats", stats)
    labels = {"operation": "test.bad_usage", "api_key_id": 1}
    for invalid in (12.5, float("nan"), -4, "unavailable"):
        metrics.record_outcome(labels, status="success", latency_ms=5, usage={"prompt_tokens": invalid})
    batch = StatsBatch.model_validate_json(stats.export(None))
    assert batch.rows[0].requests == 4
    assert batch.rows[0].total_tokens == 0
    metrics.record_outcome(labels, status="success", latency_ms=7, usage={"prompt_tokens": 8})
    next_batch = StatsBatch.model_validate_json(stats.export(batch.batch_id))
    assert next_batch.rows[0].requests == 1
    assert next_batch.rows[0].total_tokens == 8


def test_business_stats_preserve_named_dimensions_and_platform_tenant(monkeypatch):
    from llmpod.config.settings import settings

    monkeypatch.setattr(settings, "metrics_token", "tok")
    stats = metrics.StatsBuffer()
    labels = {
        "tenant_id": 0,
        "api_key_id": 11,
        "model_alias": "m",
        "endpoint_id": 29,
        "deployment_id": "deployment-7",
        "engine": "vllm",
        "operation": "openai.chat",
        "upstream_type": "local",
    }
    row = stats.row(labels, "success")
    assert row.labels == {**labels, "tenant_id": "0", "api_key_id": "11", "endpoint_id": "29", "status": "success"}
    assert stats.row(labels, "success") is row
    assert stats.row({"tenant_id": None}, "rejected", "quota").labels == {
        "status": "rejected",
        "reject_reason": "quota",
    }
