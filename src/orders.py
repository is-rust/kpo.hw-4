from uuid import UUID, uuid4

from fastapi import FastAPI, HTTPException

from src.contracts import (
    CreateOrder,
    Error,
    Order,
    OrderStatus,
    PaymentCompleted,
    PaymentRequested,
    Status,
    UserHeader,
)
from src.messaging import PAYMENT_REQUESTS, PAYMENT_RESULTS, service_lifespan
from src.storage import Database

SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    amount INTEGER NOT NULL CHECK (amount > 0),
    description TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('NEW', 'FINISHED', 'CANCELLED'))
);
CREATE INDEX IF NOT EXISTS orders_by_user ON orders (user_id);
"""

db = Database("orders")


def apply_payment(body: bytes) -> None:
    result = PaymentCompleted.model_validate_json(body)
    status = Status.FINISHED if result.success else Status.CANCELLED
    with db.transaction() as connection:
        connection.execute(
            "UPDATE orders SET status = ? WHERE id = ? AND status = 'NEW'",
            (status, str(result.order_id)),
        )


app = FastAPI(
    title="Orders Service",
    redirect_slashes=False,
    lifespan=service_lifespan(db, SCHEMA, PAYMENT_RESULTS, PAYMENT_REQUESTS, apply_payment),
)


@app.post("/orders", status_code=201, tags=["Заказы"])
def create_order(user_id: UserHeader, request: CreateOrder) -> Order:
    """Создать заказ и поставить оплату в очередь."""
    order_id = uuid4()
    with db.transaction() as connection:
        connection.execute(
            "INSERT INTO orders (id, user_id, amount, description, status) VALUES (?, ?, ?, ?, ?)",
            (str(order_id), user_id, request.amount, request.description, Status.NEW),
        )
        db.enqueue(connection, PaymentRequested(order_id=order_id, user_id=user_id, amount=request.amount))
    return Order(id=order_id, user_id=user_id, status=Status.NEW, **request.model_dump())


@app.get("/orders", tags=["Заказы"])
def list_orders(user_id: UserHeader) -> list[Order]:
    """Показать заказы пользователя, начиная с последних."""
    rows = db.read(
        "SELECT id, user_id, amount, description, status FROM orders WHERE user_id = ? ORDER BY rowid DESC",
        (user_id,),
    )
    return [Order.model_validate(dict(row)) for row in rows]


@app.get("/orders/{order_id}/status", tags=["Заказы"], responses={404: {"model": Error}})
def get_order_status(user_id: UserHeader, order_id: UUID) -> OrderStatus:
    """Показать статус заказа пользователя."""
    rows = db.read(
        "SELECT id, status FROM orders WHERE id = ? AND user_id = ?", (str(order_id), user_id)
    )
    if not rows:
        raise HTTPException(404, "Заказ не найден")
    return OrderStatus.model_validate(dict(rows[0]))
