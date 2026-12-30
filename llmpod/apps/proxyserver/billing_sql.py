"""PostgreSQL 计费写入。用 RETURNING 串起有依赖的写操作，减少持锁期间的客户端往返。

租户与平台共用 Key 预算谓词。租户路径始终先更新 Key 再更新钱包，结算前还需
先认领冻结单。每条 SQL 只处理一个请求，调用方检查返回值后才提交事务。
"""

from typing import cast

from sqlalchemy import Integer, Interval, String, Table, bindparam, exists, func, literal, or_, select
from sqlalchemy.dialects.postgresql import JSONB

from llmpod.apps.proxyserver.models.balance_hold import BalanceHold
from llmpod.models import ApiKey, BalanceTransaction, Wallet

_key = cast(Table, ApiKey.__table__)
_wallet = cast(Table, Wallet.__table__)
_hold = cast(Table, BalanceHold.__table__)
_ledger = cast(Table, BalanceTransaction.__table__)
_key_id = bindparam("key_id", type_=Integer)
_tenant = bindparam("tenant", type_=Integer)
_route = bindparam("route", type_=Integer)
_request = bindparam("request", type_=String)
# PG 先按账本精度舍入，再加减。无标度 NUMERIC 在半个最小单位处会留下冻结尾差。
_est = bindparam("est", type_=_key.c.budget_frozen.type)
_actual = bindparam("actual", type_=_key.c.budget_spent.type)

FREEZE_KEY = (
    _key.update()
    .where(_key.c.id == _key_id)
    .where(or_(_key.c.budget_limit.is_(None), _key.c.budget_spent + _key.c.budget_frozen + _est <= _key.c.budget_limit))
    .values(budget_frozen=_key.c.budget_frozen + _est)
)
SETTLE_KEY = (
    _key.update()
    .where(_key.c.id == _key_id)
    .values(budget_spent=_key.c.budget_spent + _actual, budget_frozen=func.greatest(_key.c.budget_frozen - _est, 0))
)


def _reserve():
    key = FREEZE_KEY.returning(_key.c.id).cte("reserved_key")
    wallet = (
        _wallet.update()
        .where(_wallet.c.tenant_id == _tenant, exists(key.select()))
        .where(_wallet.c.balance - _wallet.c.frozen_balance >= _est)
        .values(frozen_balance=_wallet.c.frozen_balance + _est)
        .returning(_wallet.c.tenant_id)
        .cte("reserved_wallet")
    )
    # 使用取得两把锁之后的时钟，排队不占用冻结租期。
    expiry = func.clock_timestamp() + bindparam("lease", type_=Interval)
    hold = (
        _hold.insert()
        .from_select(
            ["tenant_id", "api_key_id", "route_id", "request_id", "est_amount", "expires_at"],
            select(wallet.c.tenant_id, _key_id, _route, _request, _est, expiry),
        )
        .returning(_hold.c.id)
        .cte("reservation")
    )
    return select(exists(key.select()), exists(hold.select()))


def _settle():
    claim = (
        _hold.update()
        .where(_hold.c.request_id == _request, _hold.c.status == "frozen")
        .values(status="settled", close_reason=None, closed_at=func.now())
        .returning(_hold.c.id)
        .cte("claimed")
    )
    key = SETTLE_KEY.where(exists(claim.select())).returning(_key.c.id).cte("settled_key")
    wallet = (
        _wallet.update()
        .where(_wallet.c.tenant_id == _tenant, exists(key.select()))
        .values(
            balance=_wallet.c.balance - _actual,
            frozen_balance=func.greatest(_wallet.c.frozen_balance - _est, 0),
        )
        .returning(_wallet.c.balance)
        .cte("settled_wallet")
    )
    ledger = (
        _ledger.insert()
        .from_select(
            [
                "tenant_id",
                "api_key_id",
                "api_key_name",
                "route_id",
                "route_name",
                "request_id",
                "type",
                "amount",
                "balance_after",
                "meta",
            ],
            select(
                _tenant,
                _key_id,
                bindparam("key_name", type_=String),
                _route,
                bindparam("model", type_=String),
                _request,
                literal("consume"),
                -_actual,
                wallet.c.balance,
                bindparam("details", type_=JSONB),
            ),
        )
        .returning(_ledger.c.balance_after)
        .cte("debit")
    )
    return select(exists(claim.select()), exists(key.select()), select(ledger.c.balance_after).scalar_subquery())


RESERVE = _reserve()
SETTLE = _settle()
