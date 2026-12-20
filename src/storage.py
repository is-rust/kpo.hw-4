import os
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

from pydantic import BaseModel


class Database:
    def __init__(self, service: str):
        self.path = Path(os.getenv(f"{service.upper()}_DB", f"data/{service}.sqlite3"))

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=5)
        connection.row_factory = sqlite3.Row
        return connection

    def initialize(self, schema: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS outbox (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    body TEXT NOT NULL
                );
            """ + schema)

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            yield connection

    def read(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        with closing(self._connect()) as connection:
            return connection.execute(sql, params).fetchall()

    @staticmethod
    def enqueue(connection: sqlite3.Connection, event: BaseModel) -> None:
        connection.execute("INSERT INTO outbox (body) VALUES (?)", (event.model_dump_json(),))

    def remove_outbox(self, event_id: int) -> None:
        with self.transaction() as connection:
            connection.execute("DELETE FROM outbox WHERE id = ?", (event_id,))
