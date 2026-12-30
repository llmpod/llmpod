"""真实 PG 计费事务。仅在 LLMPOD_TEST_PG_URL 指向本机 llmpod_tunnel_test 时运行。"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import delete, select, text, update
from sqlalchemy.exc import IntegrityError, NoResultFound
from sqlalchemy.ext.asyncio import async_sessionmaker

from llmpod.apps.proxyserver.authn import ApiKeyContext
from llmpod.apps.proxyserver.billing import BillingService, HeldReservation, InsufficientBalance, KeyBudgetExceeded
from llmpod.apps.proxyserver.snapshot import RouteEntry
from llmpod.apps.proxyserver.models.balance_hold import BalanceHold
from llmpod.models import ApiKey, BalanceTransaction, Base, Wallet

pytestmark = pytest.mark.postgres

CTX = ApiKeyContext(
    key_id=1,
    tenant_id=5,
    key_name="测试 Key",
    allowed_models=frozenset(),
    rpm_limit=None,
    tpm_limit=None,
    total_token_quota=None,
    model_token_quotas={},
)
ROUTE = RouteEntry(7, "模型", "published", Decimal("2"), Decimal("4"))
EST, ACTUAL = Decimal("1"), Decimal("0.123456")
META = {"operation": "chat", "prompt_tokens": 7, "served_model": "模型"}


@pytest.fixture
async def sessions(pg_engine):
    tables = [model.__table__ for model in (ApiKey, Wallet, BalanceHold, BalanceTransaction)]
    async with pg_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all, tables=tables, checkfirst=False)
    factory = async_sessionmaker(pg_engine, expire_on_commit=False)
    async with factory.begin() as db:
        db.add(ApiKey(id=CTX.key_id, key_hash="0" * 64, tenant_id=CTX.tenant_id, name=CTX.key_name))
        db.add(Wallet(tenant_id=CTX.tenant_id, balance=Decimal("4")))
    return factory


@pytest.fixture
def billing(sessions):
    return BillingService(sessions, lease_ttl_seconds=90)


async def _check_accounts(sessions, *, frozen, spent=0, missing=None):
    async with sessions() as db:
        if missing is not ApiKey:
            key = await db.get(ApiKey, CTX.key_id)
            assert (key.budget_frozen, key.budget_spent) == (frozen, spent)
        if missing is not Wallet:
            wallet = await db.scalar(select(Wallet))
            assert (wallet.frozen_balance, wallet.balance) == (frozen, 4 - spent)


@pytest.mark.parametrize(("limit", "capacity", "error"), [(3, 3, KeyBudgetExceeded), (None, 4, InsufficientBalance)])
async def test_concurrent_holds_stop_at_available_funds(sessions, billing, limit, capacity, error):
    async with sessions.begin() as db:
        await db.execute(update(ApiKey).values(budget_limit=limit))
    results = await asyncio.gather(
        *(billing.hold(CTX, ROUTE, EST, request_id=f"req-{i}") for i in range(12)),
        return_exceptions=True,
    )
    accepted = set()
    for i, result in enumerate(results):
        if isinstance(result, HeldReservation):
            accepted.add(f"req-{i}")
    assert len(accepted) == capacity
    assert sum(isinstance(result, error) for result in results) == len(results) - capacity
    await _check_accounts(sessions, frozen=capacity)
    async with sessions() as db:
        assert set(await db.scalars(select(BalanceHold.request_id))) == accepted
        assert await db.scalar(select(BalanceTransaction.id)) is None


@pytest.mark.parametrize("settle", [True, False], ids=["settle", "release"])
async def test_close_once_across_independent_transactions(sessions, billing, settle):
    # 保留另一笔冻结，验证重复解冻不会被 greatest(..., 0) 掩盖。
    await billing.hold(CTX, ROUTE, EST, request_id="other")
    start = datetime.now(timezone.utc)
    await billing.hold(CTX, ROUTE, EST, request_id="req")
    end = datetime.now(timezone.utc)

    async def close(charge):
        if charge:
            await billing.settle(CTX, ROUTE, ACTUAL, EST, request_id="req", meta=META)
        else:
            await billing.release(CTX, ROUTE, EST, request_id="req")

    await asyncio.gather(*(close(settle) for _ in range(8)))
    await close(not settle)
    await _check_accounts(sessions, frozen=EST, spent=ACTUAL if settle else 0)
    async with sessions() as db:
        hold = await db.scalar(select(BalanceHold).where(BalanceHold.request_id == "req"))
        assert (hold.tenant_id, hold.api_key_id, hold.route_id, hold.est_amount) == (5, 1, 7, EST)
        assert start <= hold.expires_at - timedelta(seconds=90) <= end
        assert hold.closed_at is not None
        assert hold.status == ("settled" if settle else "released")
        assert hold.close_reason == (None if settle else "upstream_error")
        rows = (await db.scalars(select(BalanceTransaction))).all()
        if settle:
            (txn,) = rows
            assert (txn.request_id, txn.type, txn.amount, txn.balance_after) == ("req", "consume", -ACTUAL, 4 - ACTUAL)
            assert (txn.tenant_id, txn.api_key_id, txn.route_id) == (5, 1, 7)
            assert (txn.api_key_name, txn.route_name, txn.meta) == (CTX.key_name, ROUTE.name, META)
        else:
            assert not rows


@pytest.mark.parametrize(("missing", "error"), [(ApiKey, KeyBudgetExceeded), (Wallet, InsufficientBalance)])
async def test_missing_account_rolls_back_both_stages(sessions, billing, missing, error):
    held = await billing.hold(CTX, ROUTE, EST, request_id="first")
    async with sessions.begin() as db:
        await db.execute(delete(missing))
    with pytest.raises(error):
        await billing.hold(CTX, ROUTE, EST, request_id="second")
    with pytest.raises((RuntimeError, NoResultFound)):
        await held.settle(ACTUAL, request_id="first")
    await _check_accounts(sessions, frozen=EST, missing=missing)
    async with sessions() as db:
        assert (await db.execute(select(BalanceHold.request_id, BalanceHold.status))).one() == ("first", "frozen")
        assert await db.scalar(select(BalanceTransaction.id)) is None


async def test_ledger_failure_preserves_reservation(sessions, billing):
    held = await billing.hold(CTX, ROUTE, EST, request_id="req")
    async with sessions.begin() as db:
        await db.execute(
            text("ALTER TABLE balance_transaction ADD CONSTRAINT reject_consume CHECK (type <> 'consume')")
        )
    with pytest.raises(IntegrityError, match="reject_consume"):
        await held.settle(ACTUAL, request_id="req")
    await held.close(request_id="req")
    await _check_accounts(sessions, frozen=EST)
    async with sessions() as db:
        assert (await db.execute(select(BalanceHold.status, BalanceHold.closed_at))).one() == ("frozen", None)
        assert await db.scalar(select(BalanceTransaction.id)) is None


async def test_platform_budget_still_uses_only_key(sessions, billing):
    platform = replace(CTX, tenant_id=None, budget_limit=EST)
    async with sessions.begin() as db:
        await db.execute(update(ApiKey).values(tenant_id=None, budget_limit=EST))
    first = await billing.hold(platform, ROUTE, EST, request_id="first")
    with pytest.raises(KeyBudgetExceeded):
        await billing.hold(platform, ROUTE, EST, request_id="second")
    await first.settle(ACTUAL, request_id="first")
    async with sessions() as db:
        key = await db.get(ApiKey, platform.key_id)
        assert (key.budget_spent, key.budget_frozen) == (ACTUAL, 0)
        assert await db.scalar(select(Wallet.balance)) == 4
        assert await db.scalar(select(BalanceHold.id)) is None
        assert await db.scalar(select(BalanceTransaction.id)) is None


async def test_zero_charge_and_duplicate_request_id(sessions, billing):
    held = await billing.hold(CTX, ROUTE, EST, request_id="same")
    with pytest.raises(IntegrityError):
        await billing.hold(CTX, ROUTE, EST, request_id="same")
    await _check_accounts(sessions, frozen=EST)
    await held.settle(None, request_id="same")
    await _check_accounts(sessions, frozen=0)
    async with sessions() as db:
        (txn,) = (await db.scalars(select(BalanceTransaction))).all()
        assert (txn.type, txn.amount, txn.balance_after, txn.meta) == ("consume", 0, 4, {})
    with pytest.raises(RuntimeError, match="reservation missing"):
        await billing.settle(CTX, ROUTE, ACTUAL, EST, request_id="unknown")


@pytest.mark.parametrize("settle", [True, False], ids=["settle", "release"])
async def test_half_micro_unit_matches_stored_hold_and_ledger(sessions, billing, settle):
    # 1 token × 0.5 元/百万 token，正好在 PG 六位小数的舍入中点。
    amount = Decimal("0.0000005")
    held = await billing.hold(CTX, ROUTE, amount, request_id="half")
    await _check_accounts(sessions, frozen=Decimal("0.000001"))
    if settle:
        await held.settle(amount, request_id="half")
    else:
        await held.release(request_id="half")
    await _check_accounts(sessions, frozen=0, spent=Decimal("0.000001") if settle else 0)
    async with sessions() as db:
        if settle:
            txn = await db.scalar(select(BalanceTransaction))
            assert txn.amount == Decimal("-0.000001")
            assert txn.balance_after == Decimal("3.999999")
        else:
            assert await db.scalar(select(BalanceTransaction.id)) is None


@pytest.mark.parametrize("concurrency", [1, 2])
async def test_blocked_reservation_does_not_stall_other_tenant_settlement(sessions, concurrency):
    from sqlalchemy import event

    async with sessions.begin() as db:
        db.add(ApiKey(id=2, key_hash="1" * 64, tenant_id=6, name="B"))
        db.add(Wallet(tenant_id=6, balance=Decimal("4")))
    service = BillingService(sessions, write_concurrency=concurrency)
    other = replace(CTX, key_id=2, tenant_id=6)
    held = await service.hold(other, ROUTE, EST, request_id="B")
    started = asyncio.Event()

    def on_execute(conn, cursor, statement, parameters, context, executemany):
        if "reserved_key" in statement:
            started.set()

    async with sessions.begin() as lock:
        await lock.execute(select(ApiKey).where(ApiKey.id == CTX.key_id).with_for_update())
        engine = lock.get_bind()
        event.listen(engine, "before_cursor_execute", on_execute)
        blocked = asyncio.create_task(service.hold(CTX, ROUTE, EST, request_id="A"))
        try:
            async with asyncio.timeout(5):
                await started.wait()
                await held.settle(ACTUAL, request_id="B")
            assert not blocked.done()
            assert await lock.scalar(select(BalanceTransaction.amount)) == -ACTUAL
            wallet = await lock.scalar(select(Wallet).where(Wallet.tenant_id == 6))
            assert (wallet.balance, wallet.frozen_balance) == (4 - ACTUAL, 0)
        finally:
            event.remove(engine, "before_cursor_execute", on_execute)
            blocked.cancel()
            await asyncio.gather(blocked, return_exceptions=True)


async def test_concurrent_release_and_settle_have_one_winner(sessions, billing):
    await billing.hold(CTX, ROUTE, EST, request_id="race")
    await asyncio.gather(
        billing.settle(CTX, ROUTE, ACTUAL, EST, request_id="race"),
        billing.release(CTX, ROUTE, EST, request_id="race"),
    )
    async with sessions() as db:
        status = await db.scalar(select(BalanceHold.status))
        assert status in {"settled", "released"}
        amounts = list(await db.scalars(select(BalanceTransaction.amount)))
        assert amounts == ([-ACTUAL] if status == "settled" else [])
    await _check_accounts(sessions, frozen=0, spent=ACTUAL if status == "settled" else 0)
