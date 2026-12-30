"""钱包与余额流水。"""

from __future__ import annotations

from decimal import Decimal

from pydantic import BaseModel, Field

from llmpod.apps.webserver.schemas.orm import orm_schema
from llmpod.apps.webserver.schemas.request import NUMERIC_20_6_MAX
from llmpod.models.balance_transaction import BalanceTransaction
from llmpod.models.wallet import Wallet

WalletOut: type[BaseModel] = orm_schema(Wallet)
BalanceTransactionOut: type[BaseModel] = orm_schema(BalanceTransaction)


class WalletBalanceData(BaseModel):
    """余额三段快照（无钱包行按 0 计）。金额为 Decimal，JSON 序列化为字符串。"""

    tenant_id: int
    balance: Decimal
    frozen_balance: Decimal
    available: Decimal


class AdjustRequest(BaseModel):
    amount: Decimal = Field(
        ...,
        le=NUMERIC_20_6_MAX,
        description="金额（add/subtract 为正数；override 为目标值）；上界 = wallet.balance / "
        "balance_transaction.amount 两列 Numeric(20,6) 的可容纳范围",
    )
    mode: str = Field(..., pattern="^(add|subtract|override)$", description="add | subtract | override")
    reason: str | None = Field(None, description="调额原因（写入流水 meta）")
