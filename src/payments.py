import asyncio
import logging
import sqlite3

from fastapi import FastAPI, HTTPException

from src.contracts import (
    MAX_MONEY,
    Account,
    Error,
    PaymentCompleted,
    PaymentRequested,
    TopUp,
    UserHeader,
)
from src.messaging import (
    PAYMENT_REQUESTS,
    PAYMENT_RESULTS,
    POLL_INTERVAL,
    RETRY_INTERVAL,
    service_lifespan,
)
from src.storage import Database

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS accounts (
    user_id TEXT PRIMARY KEY,
    balance INTEGER NOT NULL DEFAULT 0 CHECK (balance BETWEEN 0 AND {MAX_MONEY})
);
CREATE TABLE IF NOT EXISTS inbox (
    order_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    amount INTEGER NOT NULL CHECK (amount > 0),
    processed INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS pending_payments ON inbox (processed) WHERE processed = 0;
"""

db = Database("payments")
logger = logging.getLogger(__name__)


def save_request(body: bytes) -> None:
    event = PaymentRequested.model_validate_json(body)
    with db.transaction() as connection:
        connection.execute(
            """
            INSERT INTO inbox (order_id, user_id, amount) VALUES (?, ?, ?)
            ON CONFLICT (order_id) DO NOTHING
            """,
            (str(event.order_id), event.user_id, event.amount),
        )


def process_payment() -> bool:
    with db.transaction() as connection:
        task = connection.execute(
            "SELECT order_id, user_id, amount FROM inbox WHERE processed = 0 ORDER BY rowid LIMIT 1"
        ).fetchone()
        if task is None:
            return False

        updated = connection.execute(
            "UPDATE accounts SET balance = balance - :amount "
            "WHERE user_id = :user_id AND balance >= :amount",
            dict(task),
        )
        db.enqueue(
            connection, PaymentCompleted(order_id=task["order_id"], success=updated.rowcount == 1)
        )
        connection.execute("UPDATE inbox SET processed = 1 WHERE order_id = ?", (task["order_id"],))
        return True


async def run_inbox() -> None:
    while True:
        try:
            if not await asyncio.to_thread(process_payment):
                await asyncio.sleep(POLL_INTERVAL)
        except sqlite3.Error:
            logger.exception("Inbox processing failed. Retrying in %s s", RETRY_INTERVAL)
            await asyncio.sleep(RETRY_INTERVAL)


app = FastAPI(
    title="Payments Service",
    redirect_slashes=False,
    lifespan=service_lifespan(
        db, SCHEMA, PAYMENT_REQUESTS, PAYMENT_RESULTS, save_request, run_inbox
    ),
)


@app.post("/accounts", status_code=201, tags=["Счета"], responses={409: {"model": Error}})
def create_account(user_id: UserHeader) -> Account:
    """Открыть один счет с нулевым балансом."""
    with db.transaction() as connection:
        created = connection.execute(
            "INSERT INTO accounts (user_id) VALUES (?) ON CONFLICT (user_id) DO NOTHING", (user_id,)
        )
        if created.rowcount == 0:
            raise HTTPException(409, "Счет уже существует")
    return Account(user_id=user_id, balance=0)


@app.post(
    "/accounts/top-up", tags=["Счета"], responses={404: {"model": Error}, 409: {"model": Error}}
)
def top_up(user_id: UserHeader, request: TopUp) -> Account:
    """Синхронно пополнить счет и вернуть новый баланс."""
    with db.transaction() as connection:
        row = connection.execute(
            """
            UPDATE accounts SET balance = balance + ?
            WHERE user_id = ? AND balance <= ?
            RETURNING balance
            """,
            (request.amount, user_id, MAX_MONEY - request.amount),
        ).fetchone()
        if row is None:
            exists = connection.execute("SELECT 1 FROM accounts WHERE user_id = ?", (user_id,)).fetchone()
            if exists:
                raise HTTPException(409, "Превышен максимальный баланс")
            raise HTTPException(404, "Счет не найден")
    return Account(user_id=user_id, balance=row["balance"])


@app.get("/accounts/balance", tags=["Счета"], responses={404: {"model": Error}})
def get_balance(user_id: UserHeader) -> Account:
    """Показать текущий баланс счета."""
    rows = db.read("SELECT balance FROM accounts WHERE user_id = ?", (user_id,))
    if not rows:
        raise HTTPException(404, "Счет не найден")
    return Account(user_id=user_id, balance=rows[0]["balance"])
