"""Repeated label bindings must never combine series or suppress increments."""

from prometheus_client import CollectorRegistry, Counter, Histogram

from llmpod.apps.proxyserver import metrics


def test_outcome_labels_keep_series_distinct_and_count_every_observation(monkeypatch):
    registry = CollectorRegistry()
    names = (
        "tenant_id",
        "api_key_id",
        "model_alias",
        "endpoint_id",
        "deployment_id",
        "engine",
        "operation",
        "upstream_type",
    )
    for name, extra in (
        ("requests_total", ("status",)),
        ("rejects_total", ("reject_reason",)),
        ("tokens_total", ("kind",)),
        ("retries_total", ()),
        ("stream_requests_total", ()),
    ):
        monkeypatch.setattr(metrics, name, Counter(name, name, (*names, *extra), registry=registry))
    for name in ("ttft_ms", "request_latency_ms"):
        monkeypatch.setattr(metrics, name, Histogram(name, name, names, registry=registry))

    labels = {"api_key_id": 7, "tenant_id": None, "model_alias": "x" * 300, "engine": "test", "operation": "chat"}
    expected = dict(zip(names, ("", "7", "x" * 255, "", "", "test", "chat", "")))
    for key in [7, 8, 7]:
        fields = {**labels, "api_key_id": key}
        metrics.record_ttft(fields, 5)
        metrics.record_outcome(
            fields,
            status="success",
            usage={"prompt_tokens": 2, "completion_tokens": 3},
            latency_ms=10,
            retry_count=1,
            stream=True,
        )
    metrics.record_reject("quota", labels)
    sample = registry.get_sample_value
    assert sample("requests_total", dict(expected, status="success")) == 2
    assert sample("requests_total", dict(expected, api_key_id="8", status="success")) == 1
    assert sample("requests_total", dict(expected, status="rejected")) == 1
    assert sample("rejects_total", dict(expected, reject_reason="quota")) == 1
    assert sample("stream_requests_total", expected) == 2
    assert sample("retries_total", expected) == 2
    assert sample("tokens_total", dict(expected, kind="prompt")) == 4
    assert sample("tokens_total", dict(expected, kind="completion")) == 6
    assert sample("tokens_total", dict(expected, kind="total")) == 10
    assert sample("request_latency_ms_sum", expected) == 20
    assert sample("ttft_ms_sum", expected) == 10
