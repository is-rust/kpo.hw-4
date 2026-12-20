import asyncio
import logging
import os
from collections.abc import Callable, Coroutine
from contextlib import asynccontextmanager
from typing import Any

import aio_pika
from aio_pika.abc import AbstractChannel, AbstractQueue
from fastapi import FastAPI
from pydantic import ValidationError

from src.storage import Database

PAYMENT_REQUESTS = "payment.requests"
PAYMENT_RESULTS = "payment.results"
POLL_INTERVAL = 0.1
RETRY_INTERVAL = 1
logger = logging.getLogger(__name__)


async def publish_outbox(db: Database, channel: AbstractChannel, queue_name: str) -> None:
    while True:
        rows = await asyncio.to_thread(db.read, "SELECT id, body FROM outbox ORDER BY id LIMIT 100")
        if not rows:
            await asyncio.sleep(POLL_INTERVAL)
        for row in rows:
            await channel.default_exchange.publish(
                aio_pika.Message(
                    row["body"].encode(),
                    content_type="application/json",
                    delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
                ),
                routing_key=queue_name,
                mandatory=True,
                timeout=5,
            )
            await asyncio.to_thread(db.remove_outbox, row["id"])


async def consume(queue: AbstractQueue, handle: Callable[[bytes], None]) -> None:
    async with queue.iterator() as messages:
        async for message in messages:
            try:
                await asyncio.to_thread(handle, message.body)
            except ValidationError:
                logger.warning("Rejected invalid message from %s", queue.name)
                await message.reject(requeue=False)
            else:
                await message.ack()
    raise ConnectionError(f"Consumer stopped for {queue.name}")


async def run_transport(
    db: Database,
    incoming: str,
    outgoing: str,
    handle: Callable[[bytes], None],
) -> None:
    url = os.getenv("AMQP_URL", "amqp://guest:guest@127.0.0.1:5672/")
    while True:
        try:
            async with await aio_pika.connect(url, timeout=5) as connection:
                publisher = await connection.channel(publisher_confirms=True, on_return_raises=True)
                consumer = await connection.channel()
                await consumer.set_qos(prefetch_count=1)
                await publisher.declare_queue(outgoing, durable=True)
                queue = await consumer.declare_queue(incoming, durable=True)
                async with asyncio.TaskGroup() as tasks:
                    tasks.create_task(publish_outbox(db, publisher, outgoing))
                    tasks.create_task(consume(queue, handle))
        except Exception:
            logger.exception("RabbitMQ transport failed. Retrying in %s s", RETRY_INTERVAL)
            await asyncio.sleep(RETRY_INTERVAL)


def service_lifespan(
    db: Database,
    schema: str,
    incoming: str,
    outgoing: str,
    handle: Callable[[bytes], None],
    worker: Callable[[], Coroutine[Any, Any, None]] | None = None,
):
    @asynccontextmanager
    async def lifespan(_: FastAPI):
        await asyncio.to_thread(db.initialize, schema)
        tasks = [asyncio.create_task(run_transport(db, incoming, outgoing, handle))]
        if worker is not None:
            tasks.append(asyncio.create_task(worker()))
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    return lifespan
