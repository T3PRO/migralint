"""The rules. Each one has a dangerous and a safe example, and the tests run both for real."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Severity = Literal["error", "warning"]


@dataclass(frozen=True)
class Rule:
    code: str
    title: str
    severity: Severity
    why: str
    fix: str
    bad: str
    good: str


RULES = {
    rule.code: rule
    for rule in (
        Rule(
            "ML001",
            "index created without CONCURRENTLY",
            "error",
            "Blocks every write to the table until the index is built.",
            "Use CREATE INDEX CONCURRENTLY, outside a transaction.",
            "CREATE INDEX i ON item (price);",
            "CREATE INDEX CONCURRENTLY i ON item (price);",
        ),
        Rule(
            "ML002",
            "CONCURRENTLY inside a transaction",
            "error",
            "PostgreSQL refuses to run it, so the deployment stops halfway.",
            "Put it in a migration of its own that runs without a transaction.",
            "BEGIN; CREATE INDEX CONCURRENTLY i ON item (price); COMMIT;",
            "CREATE INDEX CONCURRENTLY i ON item (price);",
        ),
        Rule(
            "ML003",
            "NOT NULL column added without a default",
            "error",
            "Fails as soon as the table has one row.",
            "Add it with a constant default, or add it as nullable and fill it first.",
            "ALTER TABLE item ADD COLUMN a int NOT NULL;",
            "ALTER TABLE item ADD COLUMN a int NOT NULL DEFAULT 0;",
        ),
        Rule(
            "ML004",
            "column added with a default that must be computed for each row",
            "error",
            "Rewrites the whole table while all reads and writes wait.",
            "Add the column without a default, set the default, then fill old rows in batches.",
            "ALTER TABLE item ADD COLUMN a uuid DEFAULT gen_random_uuid();",
            "ALTER TABLE item ADD COLUMN a uuid;"
            " ALTER TABLE item ALTER COLUMN a SET DEFAULT gen_random_uuid();",
        ),
        Rule(
            "ML005",
            "column type changed",
            "error",
            "Usually rewrites the whole table while all reads and writes wait.",
            "Add a new column, copy the data in batches, then switch. Changing varchar(n) to text"
            " is safe: confirm it with `migralint prove`, then ignore this rule for the line.",
            "ALTER TABLE item ALTER COLUMN price TYPE bigint;",
            "ALTER TABLE item ADD COLUMN price_new bigint;",
        ),
        Rule(
            "ML006",
            "SET NOT NULL scans the table",
            "warning",
            "Checks every row while all reads and writes wait.",
            "First ADD CONSTRAINT ... CHECK (col IS NOT NULL) NOT VALID, then VALIDATE CONSTRAINT."
            " After that, SET NOT NULL needs no scan.",
            "ALTER TABLE item ALTER COLUMN name SET NOT NULL;",
            "ALTER TABLE item ADD CONSTRAINT c CHECK (name IS NOT NULL) NOT VALID;"
            " ALTER TABLE item VALIDATE CONSTRAINT c;"
            " ALTER TABLE item ALTER COLUMN name SET NOT NULL;",
        ),
        Rule(
            "ML007",
            "foreign key added without NOT VALID",
            "error",
            "Blocks writes to both tables while every row is checked.",
            "Add it as NOT VALID, then VALIDATE CONSTRAINT in a later transaction.",
            "ALTER TABLE item ADD CONSTRAINT f FOREIGN KEY (shop_id) REFERENCES shop (id);",
            "ALTER TABLE item ADD CONSTRAINT f FOREIGN KEY (shop_id) REFERENCES shop (id)"
            " NOT VALID; ALTER TABLE item VALIDATE CONSTRAINT f;",
        ),
        Rule(
            "ML008",
            "check constraint added without NOT VALID",
            "error",
            "All reads and writes wait while every row is checked.",
            "Add it as NOT VALID, then VALIDATE CONSTRAINT in a later transaction.",
            "ALTER TABLE item ADD CONSTRAINT c CHECK (price >= 0);",
            "ALTER TABLE item ADD CONSTRAINT c CHECK (price >= 0) NOT VALID;"
            " ALTER TABLE item VALIDATE CONSTRAINT c;",
        ),
        Rule(
            "ML009",
            "unique or primary key constraint builds its index under a lock",
            "error",
            "All reads and writes wait until the index is built.",
            "Build it with CREATE UNIQUE INDEX CONCURRENTLY, then ADD CONSTRAINT ... USING INDEX.",
            "ALTER TABLE item ADD CONSTRAINT u UNIQUE (code);",
            "CREATE UNIQUE INDEX CONCURRENTLY u ON item (code);"
            " ALTER TABLE item ADD CONSTRAINT u UNIQUE USING INDEX u;",
        ),
        Rule(
            "ML010",
            "table or column dropped",
            "warning",
            "The old version of your app still runs during the deployment and will fail.",
            "Release code that no longer uses it first, then drop it in a later deployment.",
            "ALTER TABLE item DROP COLUMN name;",
            "SELECT 1;",
        ),
        Rule(
            "ML011",
            "table or column renamed",
            "error",
            "The old version of your app still runs during the deployment and will fail.",
            "Add the new name, write to both, move the readers, then drop the old name.",
            "ALTER TABLE item RENAME COLUMN name TO title;",
            "ALTER TABLE item ADD COLUMN title text;",
        ),
        Rule(
            "ML012",
            "strong lock without a lock_timeout",
            "warning",
            "If a long query runs, this waits for it, and every new query waits behind it.",
            "Run SET lock_timeout = '3s' first, and retry the migration when it fails.",
            "ALTER TABLE item ADD COLUMN a int;",
            "SET lock_timeout = '3s'; ALTER TABLE item ADD COLUMN a int;",
        ),
        Rule(
            "ML013",
            "every row changed in one statement",
            "warning",
            "Holds a lock on each row until the end, and doubles the size of the table.",
            "Work in batches of a few thousand rows, each in its own transaction.",
            "UPDATE item SET price = 0;",
            "UPDATE item SET price = 0 WHERE id BETWEEN 1 AND 1000;",
        ),
        Rule(
            "ML014",
            "table rebuilt in place",
            "error",
            "VACUUM FULL, CLUSTER and REINDEX lock the table until they finish.",
            "Use REINDEX CONCURRENTLY, or a tool such as pg_repack.",
            "REINDEX TABLE item;",
            "REINDEX TABLE CONCURRENTLY item;",
        ),
    )
}
