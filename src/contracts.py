from enum import StrEnum
from typing import Annotated
from uuid import UUID

from fastapi import Header
from pydantic import BaseModel, Field

MAX_MONEY = 1_000_000_000_000_000
Amount = Annotated[int, Field(strict=True, gt=0, le=MAX_MONEY)]
UserId = Annotated[str, Field(min_length=1, max_length=128)]
UserHeader = Annotated[
    str, Header(alias="X-User-Id", min_length=1, max_length=128, examples=["alice"])
]


class Error(BaseModel):
    detail: str


class TopUp(BaseModel):
    amount: Amount


class Account(BaseModel):
    user_id: UserId
    balance: Annotated[int, Field(ge=0, le=MAX_MONEY)]


class CreateOrder(BaseModel):
    amount: Amount
    description: Annotated[str, Field(min_length=1, max_length=1000)]


class Status(StrEnum):
    NEW = "NEW"
    FINISHED = "FINISHED"
    CANCELLED = "CANCELLED"


class OrderStatus(BaseModel):
    id: UUID
    status: Status


class Order(CreateOrder, OrderStatus):
    user_id: UserId


class PaymentRequested(BaseModel):
    order_id: UUID
    user_id: UserId
    amount: Amount


class PaymentCompleted(BaseModel):
    order_id: UUID
    success: bool
