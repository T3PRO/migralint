"""Run a migration in a throwaway database and record what PostgreSQL really does.

The lock comes from pg_locks. PostgreSQL also says in its debug messages when it scans or rewrites
a table, or builds an index: those are the steps that take longer as the table grows.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

import psycopg
from pglast import ast, enums, parse_sql
from psycopg import sql as pgsql
from psycopg.conninfo import make_conninfo

Conn = psycopg.Connection[Any]
LOCKS = (
    "AccessShareLock",
    "RowShareLock",
    "RowExclusiveLock",
    "ShareUpdateExclusiveLock",
    "ShareLock",
    "ShareRowExclusiveLock",
    "ExclusiveLock",
    "AccessExclusiveLock",
)
_WORK = {
    "rewriting table": "rewrites the table",
    "verifying table": "scans the table",
    "validating foreign key": "checks a foreign key",
    "building index": "builds an index",
}
DEMO = """
CREATE TABLE shop (id int PRIMARY KEY);
INSERT INTO shop SELECT generate_series(1, 10);
CREATE TABLE item (id int PRIMARY KEY, name text, price int, code int, shop_id int);
INSERT INTO item SELECT n, 'item ' || n, n, n, n % 10 + 1 FROM generate_series(1, 5000) n;
"""


@dataclass(frozen=True)
class Proof:
    statement: str
    lock: str | None
    work: tuple[str, ...]
    error: str = ""
    rows: int = 0

    @property
    def blocks(self) -> str:
        if self.lock is None:
            return "nothing"
        if self.lock == "AccessExclusiveLock":
            return "reads and writes"
        return "writes" if LOCKS.index(self.lock) >= LOCKS.index("ShareLock") else "nothing"

    @property
    def dangerous(self) -> bool:
        """A strong lock is fine for a moment. It hurts when the work grows with the table."""
        return bool(self.error) or (self.blocks != "nothing" and bool(self.work))


@contextmanager
def throwaway(server: str) -> Iterator[str]:
    database = f"migralint_{uuid4().hex[:12]}"
    name = pgsql.Identifier(database)
    with psycopg.connect(server, autocommit=True) as admin:
        admin.execute(pgsql.SQL("CREATE DATABASE {}").format(name))
        try:
            yield make_conninfo(server, dbname=database)
        finally:
            admin.execute(pgsql.SQL("DROP DATABASE {} WITH (FORCE)").format(name))


_HELD = """
SELECT l.mode FROM pg_locks l JOIN pg_class c ON c.oid = l.relation
WHERE l.pid = %s AND c.oid = ANY(%s) AND l.database = (
    SELECT oid FROM pg_database WHERE datname = current_database())
"""


_NAMES = "SELECT relname FROM pg_class WHERE oid = ANY(%s)"


def _strongest(modes: list[str]) -> str | None:
    return max(modes, key=LOCKS.index, default=None)


def _alone(node: Any) -> bool:
    """True for statements that PostgreSQL does not allow inside a transaction."""
    if isinstance(node, ast.IndexStmt | ast.DropStmt) and node.concurrent:
        return True
    if isinstance(node, ast.ReindexStmt):
        return any(option.defname == "concurrently" for option in node.params or ())
    return isinstance(node, ast.VacuumStmt)


def _watch(dsn: str, pid: int, tables: list[int], seen: list[str], stop: threading.Event) -> None:
    with psycopg.connect(dsn, autocommit=True) as conn:
        while not stop.is_set():
            seen += [row[0] for row in conn.execute(_HELD, (pid, tables))]
            time.sleep(0.002)


def prove(server: str, migration: str, setup: str = DEMO) -> list[Proof]:
    proofs = []
    with throwaway(server) as dsn, psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(setup.encode())
        found: list[str] = []

        def listen(note: psycopg.errors.Diagnostic) -> None:
            # The internal table for long values starts empty, so its index costs nothing.
            if (message := note.message_primary) and '"pg_toast' not in message:
                found.append(message)

        conn.add_notice_handler(listen)
        conn.execute("SET client_min_messages = debug1")
        begun = False
        for raw in parse_sql(migration):
            start = raw.stmt_location or 0
            end = start + raw.stmt_len if raw.stmt_len else None
            text = migration[start:end].strip()
            node = raw.stmt
            if isinstance(node, ast.TransactionStmt):
                begun = node.kind == enums.TransactionStmtKind.TRANS_STMT_BEGIN
                conn.execute(text.encode())
                continue
            tables = [
                row[0]
                for row in conn.execute(
                    "SELECT oid FROM pg_class WHERE relkind = 'r'"
                    " AND relnamespace = 'public'::regnamespace"
                )
            ]
            found.clear()
            modes: list[str] = []
            error = ""
            rows = 0
            pid = conn.info.backend_pid
            try:
                if _alone(node) and not begun:
                    # It ends its own transactions, so another connection has to look while it runs.
                    # An open write makes it wait, which gives enough time to see its locks.
                    stop = threading.Event()
                    watcher = threading.Thread(target=_watch, args=(dsn, pid, tables, modes, stop))
                    with psycopg.connect(dsn) as writer:
                        for (table,) in conn.execute(_NAMES, (tables,)).fetchall():
                            lock = pgsql.SQL("LOCK TABLE {} IN ROW EXCLUSIVE MODE")
                            writer.execute(lock.format(pgsql.Identifier(table)))
                        release = threading.Timer(0.25, writer.commit)
                        watcher.start()
                        release.start()
                        try:
                            conn.execute(text.encode())
                        finally:
                            release.join()
                            stop.set()
                            watcher.join()
                else:
                    with conn.transaction():
                        done = conn.execute(text.encode())
                        if isinstance(node, ast.UpdateStmt | ast.DeleteStmt):
                            rows = done.rowcount
                        modes = [row[0] for row in conn.execute(_HELD, (pid, tables))]
            except psycopg.Error as failure:
                error = str(failure).splitlines()[0]
            work = tuple(
                label for start_text, label in _WORK.items() if any(start_text in m for m in found)
            )
            shown = " ".join(text.split())
            proofs.append(Proof(shown, _strongest(modes), work, error, rows))
            if error:
                break
    return proofs
