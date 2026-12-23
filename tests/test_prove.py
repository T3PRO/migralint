"""The advice is only worth something if PostgreSQL agrees. These tests ask it."""

import os
from pathlib import Path

import psycopg
import pytest

from migralint.cli import main
from migralint.prove import prove
from migralint.rules import RULES

DSN = os.environ.get("MIGRALINT_DSN", "")
EXAMPLES = Path(__file__).parent.parent / "examples"
pytestmark = pytest.mark.skipif(not DSN, reason="set MIGRALINT_DSN to a PostgreSQL server")
# These are about the running application or about waiting, not about work under a lock.
NOT_MEASURED = {"ML010", "ML011", "ML012", "ML013"}


@pytest.mark.parametrize("code", [code for code in RULES if code not in NOT_MEASURED])
def test_postgres_confirms_the_rule(code: str) -> None:
    assert any(proof.dangerous for proof in prove(DSN, RULES[code].bad))
    assert not any(proof.dangerous for proof in prove(DSN, RULES[code].good))


def test_locks_are_the_documented_ones() -> None:
    def lock(sql: str) -> tuple[str | None, str]:
        proof = prove(DSN, sql)[-1]
        return proof.lock, proof.blocks

    assert lock("CREATE INDEX i ON item (price)") == ("ShareLock", "writes")
    assert lock("CREATE INDEX CONCURRENTLY i ON item (price)") == (
        "ShareUpdateExclusiveLock",
        "nothing",
    )
    assert lock("ALTER TABLE item ADD COLUMN a int") == ("AccessExclusiveLock", "reads and writes")
    assert lock("VACUUM FULL item") == ("AccessExclusiveLock", "reads and writes")
    assert lock("SELECT 1") == (None, "nothing")


def test_longer_varchar_is_safe_and_shorter_is_not() -> None:
    setup = "CREATE TABLE t (a varchar(10)); INSERT INTO t SELECT 'x' FROM generate_series(1, 99);"
    change = "ALTER TABLE t ALTER COLUMN a TYPE "
    assert not prove(DSN, f"{change} varchar(20)", setup)[0].dangerous
    assert not prove(DSN, f"{change} text", setup)[0].dangerous
    assert prove(DSN, f"{change} varchar(5)", setup)[0].dangerous


def test_stops_at_the_first_failure_and_cleans_up() -> None:
    proofs = prove(DSN, "SELECT 1; SELECT nope; SELECT 2;")
    assert [bool(proof.error) for proof in proofs] == [False, True]
    with psycopg.connect(DSN) as conn:
        left = conn.execute("SELECT count(*) FROM pg_database WHERE datname LIKE 'migralint_%'")
        assert left.fetchone() == (0,)


def test_cli(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["prove", str(EXAMPLES / "risky.sql"), "--dsn", DSN]) == 1
    out = capsys.readouterr().out
    assert "blocks reads and writes, rewrites the table" in out
    assert "locks the 5000 rows that it changes" in out
    assert main(["prove", str(EXAMPLES / "safe.sql"), "--dsn", DSN]) == 0
    assert main(["prove", str(EXAMPLES / "safe.sql"), "--dsn", ""]) == 2
