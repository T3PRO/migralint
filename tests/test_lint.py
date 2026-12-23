import io
import json
from pathlib import Path

import pytest

from migralint.cli import main
from migralint.lint import BadMigration, lint
from migralint.rules import RULES

EXAMPLES = Path(__file__).parent.parent / "examples"
QUIET = "SET lock_timeout = '3s';\n"


def codes(sql: str, transaction: bool = False) -> list[str]:
    return [found.rule.code for found in lint(sql, transaction=transaction)]


@pytest.mark.parametrize("rule", RULES.values(), ids=list(RULES))
def test_every_rule_finds_its_bad_example_and_accepts_the_good_one(rule) -> None:
    assert rule.code in codes(rule.bad)
    assert codes(rule.good if rule.code == "ML012" else QUIET + rule.good) == []


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("ALTER TABLE t ADD COLUMN a timestamptz DEFAULT now()", []),
        ("ALTER TABLE t ADD COLUMN a timestamptz DEFAULT clock_timestamp()", ["ML004"]),
        ("ALTER TABLE t ADD COLUMN a timestamptz DEFAULT CURRENT_TIMESTAMP", []),
        ("ALTER TABLE t ADD COLUMN a text DEFAULT 'x'::text NOT NULL", []),
        ("ALTER TABLE t ADD COLUMN a int[] DEFAULT ARRAY[1, 2]", []),
        ("ALTER TABLE t ADD COLUMN a int DEFAULT -1", []),
        ("ALTER TABLE t ADD COLUMN a bigserial", ["ML004"]),
        ("ALTER TABLE t ADD COLUMN a int GENERATED ALWAYS AS (b * 2) STORED", ["ML004"]),
        ("ALTER TABLE t ADD COLUMN a int UNIQUE", ["ML009"]),
        ("ALTER TABLE t ADD COLUMN a int REFERENCES s (id)", []),
        ("ALTER TABLE t ADD COLUMN a int DEFAULT 1 REFERENCES s (id)", ["ML007"]),
        ("ALTER TABLE t ADD PRIMARY KEY (id)", ["ML009"]),
        ("ALTER TABLE t DROP CONSTRAINT c", []),
        ("DROP TABLE t", ["ML010"]),
        ("ALTER TABLE t RENAME TO u", ["ML011"]),
        ("ALTER INDEX i RENAME TO j", []),
        ("VACUUM FULL t", ["ML014"]),
        ("VACUUM ANALYZE t", []),
        ("CLUSTER t USING i", ["ML014"]),
        ("DELETE FROM t", ["ML013"]),
        ("DELETE FROM t WHERE id < 100", []),
        ("SELECT 'CREATE INDEX i ON t (a)'", []),
        ("CREATE VIEW v AS SELECT 1", []),
    ],
)
def test_details(sql: str, expected: list[str]) -> None:
    assert codes(QUIET + sql) == expected


def test_new_tables_are_free_to_change() -> None:
    sql = "CREATE TABLE n (id int); CREATE INDEX i ON n (id); ALTER TABLE n ADD UNIQUE (id);"
    assert codes(sql) == []
    assert codes(sql.replace("INDEX i ON n", "INDEX i ON other")) == ["ML001"]


def test_a_check_counts_only_for_its_own_column_and_after_validation() -> None:
    check = "ALTER TABLE t ADD CONSTRAINT c CHECK (a IS NOT NULL) NOT VALID;"
    validate = "ALTER TABLE t VALIDATE CONSTRAINT c;"
    not_null = "ALTER TABLE t ALTER COLUMN {} SET NOT NULL;"
    assert codes(QUIET + check + validate + not_null.format("a")) == []
    assert codes(QUIET + check + not_null.format("a")) == ["ML006"]
    assert codes(QUIET + check + validate + not_null.format("b")) == ["ML006"]


def test_transactions() -> None:
    sql = "CREATE INDEX CONCURRENTLY i ON t (a);"
    assert codes(sql) == []
    assert codes(sql, transaction=True) == ["ML002"]
    assert codes(f"BEGIN; SELECT 1; COMMIT; {sql}") == []


def test_timeout_can_be_switched_off_again() -> None:
    change = "ALTER TABLE t ADD COLUMN a int;"
    assert codes(f"SET lock_timeout = 2000; {change} SET lock_timeout = 0; {change}") == ["ML012"]


def test_ignore_needs_a_reason_and_covers_one_statement() -> None:
    index = "CREATE INDEX i ON t (a);"
    assert codes(f"-- migralint: ignore ML001 the table has 40 rows\n{index}") == []
    assert codes(f"-- migralint: ignore ML001 the table has 40 rows\n{index}\n{index}") == ["ML001"]
    assert codes(f"-- migralint: ignore ML005 other rule\n{index}") == ["ML001"]
    with pytest.raises(BadMigration, match="say why"):
        codes(f"-- migralint: ignore ML001\n{index}")


def test_line_numbers_with_comments_and_other_alphabets() -> None:
    sql = "-- größe 日本\nSELECT 'ü';\n\n-- note\n/* more\nlines */\nCREATE INDEX i ON t (a);"
    assert [(f.line, f.statement) for f in lint(sql)] == [(7, "CREATE INDEX i ON t (a)")]


def test_cli(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    risky, safe = str(EXAMPLES / "risky.sql"), str(EXAMPLES / "safe.sql")
    assert main(["check", safe, "--strict"]) == 0
    capsys.readouterr()
    assert main(["check", risky, "--format", "json"]) == 1
    rows = json.loads(capsys.readouterr().out)
    assert [(row["line"], row["code"]) for row in rows][:2] == [(2, "ML004"), (2, "ML012")]
    assert main(["check", risky, "--format", "github"]) == 1
    assert f"::error file={risky},line=3,title=ML001::" in capsys.readouterr().out
    assert main(["check", str(EXAMPLES)]) == 1
    monkeypatch.setattr("sys.stdin", io.StringIO("UPDATE t SET a = 1"))
    assert main(["check", "-"]) == 0
    monkeypatch.setattr("sys.stdin", io.StringIO("ALTER TABEL t"))
    assert main(["check", "-"]) == 2
    assert "cannot be parsed" in capsys.readouterr().err
    assert main(["rules"]) == 0
    assert capsys.readouterr().out.count("ML0") >= 14


def test_empty_folder_is_an_error(tmp_path: Path) -> None:
    assert main(["check", str(tmp_path)]) == 2
