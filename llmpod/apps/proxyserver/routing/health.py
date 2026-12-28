"""推理请求的故障隔离。与选路在同一个事件循环中同步执行，不在请求路径访问外部存储。"""

from __future__ import annotations

import logging
import math
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from enum import Enum, auto

import httpx

from llmpod.apps.proxyserver.protocol.base import UpstreamResponseError
from llmpod.apps.proxyserver.snapshot import EngineTarget, RouteTarget
from llmpod.tunnel.h2_session import TunnelDisconnected, Unavailable

log = logging.getLogger(__name__)
_FAILURE_WINDOW = 60
_MAX_SCOPES = 16384
_MAX_RETRY_AFTER = 60


class Failure(Enum):
    NEUTRAL = auto()  # 平台预算、连接池、隧道本身
    REJECTED = auto()  # 参数或内容拒绝
    RATE_LIMIT = auto()
    SLOW = auto()  # 首帧或整包超预算，仅在有替代目标时临时让路
    CONFIG = auto()
    CONNECT = auto()  # 建连阶段可确认目标不可达
    UNCERTAIN = auto()  # 5xx、读写超时、坏响应、断流等


def response_status(error: Exception) -> int | None:
    if isinstance(error, httpx.HTTPStatusError):
        return error.response.status_code
    if isinstance(error, UpstreamResponseError):
        return error.upstream_status
    return None


class UpstreamDeadlineExceeded(httpx.ReadTimeout):
    """网关自己的墙钟预算耗尽，长 prefill 也可能触发。"""


def classify(error: Exception) -> Failure:
    if isinstance(error, (UpstreamDeadlineExceeded, httpx.PoolTimeout, Unavailable, TunnelDisconnected)):
        return Failure.NEUTRAL
    if isinstance(error, (httpx.ConnectError, httpx.ConnectTimeout)):
        return Failure.CONNECT
    status = response_status(error)
    if status == 429:
        return Failure.RATE_LIMIT
    if status in (401, 403, 404, 405):
        return Failure.CONFIG
    if status is not None and 400 <= status < 500:
        return Failure.REJECTED
    return Failure.UNCERTAIN


def retry_after(error: Exception) -> int:
    """只接受秒数和带时区的 HTTP 日期，不把上游原始头传回客户端。"""
    if isinstance(error, httpx.HTTPStatusError):
        value = error.response.headers.get("retry-after", "").strip()
        if value and len(value) <= 64:
            if value.isascii() and value.isdecimal():
                return max(1, min(int(value), _MAX_RETRY_AFTER))
            try:
                date = parsedate_to_datetime(value)
                if date.tzinfo is not None:
                    seconds = math.ceil(date.timestamp() - time.time())
                    return max(1, min(seconds, _MAX_RETRY_AFTER))
            except (ValueError, TypeError, OverflowError, OSError):
                pass
    return 1


@dataclass(frozen=True, slots=True)
class Caller:
    key_id: int
    tenant_id: int | None
    route_id: int
    operation: str

    @property
    def actor(self) -> tuple[str, int]:
        # 同一租户轮换多个 Key 不能伪造多个独立故障来源。
        if self.tenant_id is not None:
            return ("tenant", self.tenant_id)
        return ("key", self.key_id)


@dataclass(slots=True)
class _Circuit:
    started: float = 0
    failures: int = 0
    cooldown_until: float = 0
    trial: bool = False
    backoff: int = 1
    witnesses: dict[tuple[str, int], int] = field(default_factory=dict)
    rate_limited: bool = False
    slow_until: float = 0

    def count(self, now: float, caller: Caller | None = None) -> None:
        if not self.failures or now - self.started >= _FAILURE_WINDOW:
            self.started = now
            self.failures = 0
            self.witnesses.clear()
        self.failures += 1
        if caller is not None:
            # 只需两个不同来源各两次失败。限制来源表，避免随调用量增长。
            if len(self.witnesses) < 16 or caller.actor in self.witnesses:
                self.witnesses[caller.actor] = self.witnesses.get(caller.actor, 0) + 1

    def open(self, now: float, seconds: int, *, limited: bool = False) -> None:
        self.cooldown_until = now + seconds * (1 if limited else self.backoff)
        self.rate_limited = limited
        self.backoff = min(4, self.backoff * 2)
        self.failures = 0
        self.witnesses.clear()


@dataclass(slots=True)
class Attempt:
    """只有真正发出请求才占用试探名额，流式请求持有到关闭。"""

    health: EndpointHealth
    target: RouteTarget
    caller: Caller
    started: float
    trials: list[_Circuit]
    validation: int | None
    probe: object | None
    released: bool = False

    def release(self) -> None:
        if self.released:
            return
        self.released = True
        for circuit in self.trials:
            circuit.trial = False
        if self.validation is not None:
            self.health.validating.discard(self.validation)
        key = _destination(self.target)
        self.health.active[key] -= 1
        if not self.health.active[key]:
            del self.health.active[key]


@dataclass(slots=True)
class _Rejections:
    started: float
    count: int = 0
    until: float = 0


def _destination(target: RouteTarget) -> tuple[int, int]:
    # 修正地址或替换实例后，新目标不继承旧连接的故障和在途数。
    return target.endpoint_id, hash((target.api_base, target.engine))


def _operation(target: RouteTarget, caller: Caller) -> tuple[int, int, str]:
    # 配置更新后旧凭证的限流不应挡住新凭证。仅保留进程内哈希。
    config = hash((target.api_base, target.path, target.served_model, target.api_key, target.engine))
    return target.endpoint_id, config, caller.operation


class EndpointHealth:
    def __init__(self, *, clock, cooldown: int, threshold: int, capacity: int, validation):
        self.clock = clock
        self.cooldown = cooldown
        self.threshold = threshold
        self.capacity = capacity
        self.validation = validation
        self.validating: set[int] = set()
        self.active: dict[tuple[int, int], int] = {}
        self.circuits: OrderedDict[tuple, _Circuit] = OrderedDict()
        self.rejections: OrderedDict[Caller, _Rejections] = OrderedDict()

    def _keys(self, target: RouteTarget, caller: Caller | None):
        yield (target.endpoint_id,)  # 选择器按 ID 显式报告的全端点故障
        yield _destination(target)
        if caller is not None:
            operation = _operation(target, caller)
            yield operation
            yield (*operation, caller.key_id)

    def slow(self, target: RouteTarget, caller: Caller) -> bool:
        state = self.circuits.get((*_operation(target, caller), caller.key_id))
        return state is not None and state.slow_until > self.clock()

    def _validation(self, engine: EngineTarget | None):
        return self.validation(engine) if self.validation and engine else None

    def available(self, target: RouteTarget, caller: Caller | None) -> bool:
        if self.active.get(_destination(target), 0) >= self.capacity:
            return False
        if self._validation(target.engine) in self.validating:
            return False
        if not self.circuits:
            return True
        now = self.clock()
        for key in self._keys(target, caller):
            state = self.circuits.get(key)
            if state and (state.trial or now < state.cooldown_until):
                return False
        return True

    def begin(self, target: RouteTarget, caller: Caller, *, probe=None) -> Attempt:
        """调用方在 select 后立即调用，中间不能 await。"""
        validation = self._validation(target.engine)
        if validation is not None:
            self.validating.add(validation)
        trials = []
        if self.circuits:
            for key in self._keys(target, caller):
                state = self.circuits.get(key)
                if state and state.cooldown_until:
                    state.trial = True
                    trials.append(state)
        key = _destination(target)
        self.active[key] = self.active.get(key, 0) + 1
        return Attempt(self, target, caller, self.clock(), trials, validation, probe)

    def retry_delay(self, targets: tuple[RouteTarget, ...], caller: Caller) -> int:
        now = self.clock()
        delay = 0
        for target in targets:
            for key in self._keys(target, caller):
                state = self.circuits.get(key)
                if state and state.rate_limited and now < state.cooldown_until:
                    seconds = math.ceil(state.cooldown_until - now)
                    delay = min(delay, seconds) if delay else seconds
        return delay

    def rejection_delay(self, caller: Caller) -> int:
        burst = self.rejections.get(caller)
        if not burst:
            return 0
        return max(0, math.ceil(burst.until - self.clock()))

    def _reject(self, caller: Caller, now: float) -> None:
        # 连续无效请求只短暂限制该 Key 在该路由上的同类调用。已在途的拒绝不续期。
        burst = self.rejections.get(caller)
        if burst and now < burst.until:
            return
        if not burst or burst.until or now - burst.started >= 10:
            burst = self.rejections[caller] = _Rejections(now)
            if len(self.rejections) > _MAX_SCOPES:
                self.rejections.popitem(last=False)
        burst.count += 1
        if burst.count >= 20:
            burst.until = now + 2

    def success(self, attempt: Attempt) -> bool:
        """已开始冷却后才到达的老响应不能清除新冷却或改写亲和。"""
        burst = self.rejections.get(attempt.caller)
        if burst and attempt.started >= burst.until:
            self.rejections.pop(attempt.caller, None)
        if not self.circuits:
            return True
        keys = tuple(self._keys(attempt.target, attempt.caller))
        for key in keys:
            state = self.circuits.get(key)
            if state and attempt.started < state.cooldown_until:
                return False
        for key in keys:
            self.circuits.pop(key, None)
        return True

    def _state(self, key: tuple) -> _Circuit:
        if key in self.circuits:
            self.circuits.move_to_end(key)
            return self.circuits[key]
        state = self.circuits[key] = _Circuit()
        if len(self.circuits) > _MAX_SCOPES:
            self.circuits.popitem(last=False)
        return state

    def connected(self, endpoint_id: int) -> None:
        self.circuits.pop((endpoint_id,), None)

    def unreachable(self, destination: tuple, started: float) -> None:
        state = self._state(destination)
        if started < state.cooldown_until:
            return
        now = self.clock()
        state.count(now)
        if state.trial or state.failures >= self.threshold:
            state.open(now, self.cooldown)
            log.warning("端点 %s 连接失败，暂停转发 %ds", destination[0], state.cooldown_until - now)

    def failure(self, attempt: Attempt, kind: Failure, *, delay: int = 1) -> None:
        now = self.clock()
        if kind == Failure.NEUTRAL:
            return
        if kind == Failure.REJECTED:
            self._reject(attempt.caller, now)
            return
        if kind == Failure.CONNECT:
            self.unreachable(_destination(attempt.target), attempt.started)
            return

        operation = _operation(attempt.target, attempt.caller)
        state = self._state((*operation, attempt.caller.key_id))
        if attempt.started < state.cooldown_until:
            return
        if kind == Failure.SLOW:
            state.slow_until = now + min(10, self.cooldown)
            return
        if kind == Failure.RATE_LIMIT:
            state.open(now, delay, limited=True)
            return
        state.count(now)
        if state.trial or state.failures >= self.threshold:
            state.open(now, min(10, self.cooldown))

        # 输入也可能触发 403、5xx 和读超时。单一来源只能暂停自己的调用，
        # 共享冷却还需要其他独立调用方的重复失败，作用范围限于这个上游操作。
        shared = self._state(operation)
        if attempt.started < shared.cooldown_until:
            return
        shared.count(now, attempt.caller)
        corroborated = sum(count >= 2 for count in shared.witnesses.values()) >= 2
        if corroborated and shared.failures >= self.threshold:
            shared.open(now, self.cooldown)
            log.warning("端点 %s 的 %s 持续失败，暂停该操作", attempt.target.endpoint_id, attempt.caller.operation)
