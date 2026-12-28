"""按提交状态、调用方、操作和恢复阶段验证网关故障隔离。"""

from dataclasses import replace
from email.utils import formatdate

import httpx
import pytest

from llmpod.apps.proxyserver.routing import EndpointSelector
from llmpod.apps.proxyserver.routing.health import (
    Caller,
    Failure,
    UpstreamDeadlineExceeded,
    classify,
    retry_after,
)
from llmpod.tunnel.h2_session import TunnelBusy, TunnelDisconnected
from tests.unit._fakes import FixedClock, route_target

USER = Caller(1, 9, 1, "chat")
NEIGHBOR = Caller(2, 10, 1, "chat")
TARGET = route_target(11)


def _failed(selector, kind, caller=USER, *, delay=1):
    assert selector.select((TARGET,), caller=caller)
    attempt = selector.health.begin(TARGET, caller)
    selector.health.failure(attempt, kind, delay=delay)
    attempt.release()


@pytest.mark.parametrize("kind", [Failure.CONFIG, Failure.UNCERTAIN])
def test_only_independent_sources_can_suspend_same_operation(kind):
    selector = EndpointSelector(failure_threshold=2)
    another_key = replace(USER, key_id=3)
    for caller in [USER, another_key]:
        _failed(selector, kind, caller)
        _failed(selector, kind, caller)
        assert selector.select((TARGET,), caller=caller) is None
    _failed(selector, kind, NEIGHBOR)
    witness = Caller(4, 11, 1, "chat")
    assert selector.select((TARGET,), caller=witness)
    _failed(selector, kind, NEIGHBOR)
    assert selector.select((TARGET,), caller=witness) is None
    assert selector.select((TARGET,), caller=replace(witness, operation="images"))
    assert selector.select((replace(TARGET, api_key="rotated"),), caller=witness)
    assert selector.select((replace(TARGET, served_model="other"),), caller=witness)


def test_stale_or_isolated_errors_do_not_accumulate_forever():
    clock = FixedClock()
    selector = EndpointSelector(clock=clock, failure_threshold=2)
    _failed(selector, Failure.CONNECT)
    clock.advance(61)
    _failed(selector, Failure.CONNECT)
    for error in (
        TunnelBusy("busy"),
        TunnelDisconnected("lost"),
        httpx.PoolTimeout("pool"),
        UpstreamDeadlineExceeded("budget"),
    ):
        _failed(selector, classify(error))
    _failed(selector, Failure.REJECTED)
    _failed(selector, Failure.CONNECT)
    assert not selector.select((TARGET,), caller=NEIGHBOR)


def test_one_recovery_request_backoff_and_cancelled_trial():
    clock = FixedClock()
    selector = EndpointSelector(clock=clock, failure_threshold=1, cooldown_seconds=5)
    health = selector.health
    stale = health.begin(TARGET, USER)
    _failed(selector, Failure.CONNECT)
    clock.advance(5)
    cancelled = health.begin(TARGET, USER)
    assert not selector.select((TARGET,), caller=NEIGHBOR)
    cancelled.release()
    cancelled.release()
    assert selector.select((TARGET,), caller=NEIGHBOR)
    probe = health.begin(TARGET, NEIGHBOR)
    assert not health.success(stale)
    assert not selector.select((TARGET,), caller=USER)
    stale.release()
    health.failure(probe, Failure.CONNECT)
    probe.release()
    clock.advance(6)
    assert not selector.select((TARGET,), caller=USER)
    clock.advance(4)
    assert selector.select((TARGET,), caller=USER)
    recovered = health.begin(TARGET, USER)
    assert health.success(recovered)
    recovered.release()
    assert not health.active
    assert selector.select((TARGET,), caller=NEIGHBOR)


def test_rate_limit_skips_only_affected_key_and_operation_without_extending_on_late_failure():
    clock = FixedClock()
    selector = EndpointSelector(clock=clock)
    late = selector.health.begin(TARGET, USER)
    _failed(selector, Failure.RATE_LIMIT, delay=7)
    assert selector.select((TARGET,), caller=USER) is None
    assert selector.select((TARGET,), caller=NEIGHBOR)
    assert selector.select((TARGET,), caller=replace(USER, operation="audio"))
    clock.advance(4)
    selector.health.failure(late, Failure.RATE_LIMIT, delay=60)
    late.release()
    assert selector.health.retry_delay((TARGET,), USER) == 3
    assert selector.health.retry_delay((TARGET,), NEIGHBOR) == 0
    clock.advance(3)
    assert selector.select((TARGET,), caller=USER)


@pytest.mark.parametrize(
    "value, expected", [("12", 12), ("0", 1), ("999999", 60), ("bogus", 1), (formatdate(105, usegmt=True), 5)]
)
def test_bounded_retry_after(monkeypatch, value, expected):
    monkeypatch.setattr("llmpod.apps.proxyserver.routing.health.time.time", lambda: 100)
    request = httpx.Request("POST", "https://example.test")
    response = httpx.Response(429, headers={"retry-after": value}, request=request)
    with pytest.raises(httpx.HTTPStatusError) as exc:
        response.raise_for_status()
    assert retry_after(exc.value) == expected


def test_repeated_rejections_and_memory_bounded_per_key(monkeypatch):
    monkeypatch.setattr("llmpod.apps.proxyserver.routing.health._MAX_SCOPES", 12)
    clock = FixedClock()
    selector = EndpointSelector(clock=clock)
    for _ in range(20):
        _failed(selector, Failure.REJECTED)
    assert selector.health.rejection_delay(USER) == 2
    assert not selector.health.rejection_delay(NEIGHBOR)
    assert not selector.health.rejection_delay(replace(USER, route_id=2))
    clock.advance(2)
    assert not selector.health.rejection_delay(USER)
    for n in range(100):
        caller = replace(USER, key_id=n)
        _failed(selector, Failure.REJECTED, caller)
        _failed(selector, Failure.RATE_LIMIT, caller)
    assert len(selector.health.rejections) <= 12
    assert len(selector.health.circuits) <= 12


def test_inflight_budget_does_not_block_other_endpoints():
    selector = EndpointSelector(capacity=1)
    request = selector.health.begin(TARGET, USER)
    assert not selector.select((TARGET,), caller=NEIGHBOR)
    assert selector.select((route_target(12),), caller=NEIGHBOR)
    request.release()
    assert selector.select((TARGET,), caller=NEIGHBOR)


def test_late_connection_failure_after_endpoint_address_change_is_isolated():
    selector = EndpointSelector(failure_threshold=1, capacity=1)
    in_flight = selector.health.begin(TARGET, USER)
    replacement = replace(TARGET, api_base="http://new.test/v1")
    assert selector.select((replacement,), caller=NEIGHBOR)
    selector.health.failure(in_flight, Failure.CONNECT)
    in_flight.release()
    assert selector.select((TARGET,), caller=NEIGHBOR) is None
    assert selector.select((replacement,), caller=NEIGHBOR)


def test_slow_first_response_yields_to_backup_for_one_key_without_blackholing_single_candidate():
    clock = FixedClock()
    selector = EndpointSelector(clock=clock)
    backup = route_target(12, priority=-1)
    _failed(selector, Failure.SLOW)
    assert selector.select((TARGET, backup), caller=USER).target == backup
    assert selector.select((TARGET, backup), caller=NEIGHBOR).target == TARGET
    assert selector.select((TARGET, backup), caller=USER, strict=True).target == TARGET
    assert selector.select((TARGET,), caller=USER).target == TARGET
    clock.advance(11)
    assert selector.select((TARGET, backup), caller=USER).target == TARGET
