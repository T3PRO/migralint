# migralint

Finds PostgreSQL migrations that would stop a live application, and proves it on a real server.

This migration passes code review, works on a laptop, and takes the site down on a large table:

```sql
CREATE INDEX item_price ON item (price);
```

```
$ migralint check examples/risky.sql
examples/risky.sql:3: error ML001 index created without CONCURRENTLY
    CREATE INDEX item_price ON item (price)
    Why: Blocks every write to the table until the index is built.
    Fix: Use CREATE INDEX CONCURRENTLY, outside a transaction.
```

## Two modes

**`check`** reads the file with PostgreSQL's own parser. It needs no database and takes
milliseconds, so it fits in CI.

**`prove`** runs the file in a new, empty database, which it deletes afterwards. It reports the lock
that PostgreSQL really took, and the work it did while holding it:

```
$ migralint prove examples/risky.sql --dsn postgresql://postgres:dev@localhost/postgres
DANGER ALTER TABLE item ADD COLUMN sku uuid DEFAULT gen_random_uuid()
       AccessExclusiveLock, blocks reads and writes, rewrites the table, builds an index
DANGER CREATE INDEX item_price ON item (price)
       ShareLock, blocks writes, builds an index

$ migralint prove examples/safe.sql --dsn ...
ok     ALTER TABLE item ADD COLUMN sku uuid
       AccessExclusiveLock, blocks reads and writes, no scan, rewrite or index build
ok     CREATE INDEX CONCURRENTLY item_price ON item (price)
       ShareUpdateExclusiveLock, blocks nothing, builds an index
```

A strong lock alone is not a problem: it is gone in milliseconds. It becomes an outage when the work
under the lock grows with the table. That is why `prove` looks at both.

## Use it

```bash
uv sync --all-extras
uv run migralint check migrations/          # files or folders
uv run migralint rules                      # all 14 rules, with reasons and fixes

# Django and Alembic
python manage.py sqlmigrate shop 0042 | migralint check -
alembic upgrade head --sql | migralint check -
```

In GitHub Actions, `--format github` shows each finding next to the changed line:

```yaml
- run: uvx --from git+https://github.com/T3PRO/migralint migralint check migrations --format github
```

Add `--transaction` if your tool wraps each file in a transaction. For `prove` with your own tables,
pass `--setup schema.sql`, a file that creates them with a few rows.

To accept a risk, say why. An ignore comment without a reason is an error:

```sql
-- migralint: ignore ML001 this table has 40 rows
CREATE INDEX region_name ON region (name);
```

## Rules

| | |
|---|---|
| ML001 | Index created without `CONCURRENTLY` |
| ML002 | `CONCURRENTLY` inside a transaction |
| ML003 | `NOT NULL` column added without a default |
| ML004 | Column with a default that is computed for each row |
| ML005 | Column type changed |
| ML006 | `SET NOT NULL` that scans the table |
| ML007 | Foreign key without `NOT VALID` |
| ML008 | Check constraint without `NOT VALID` |
| ML009 | Unique or primary key that builds its index under a lock |
| ML010 | Table or column dropped |
| ML011 | Table or column renamed |
| ML012 | Strong lock without a `lock_timeout` |
| ML013 | Every row changed in one statement |
| ML014 | `VACUUM FULL`, `CLUSTER` or `REINDEX` |

It follows the file from top to bottom. An index on a table that was created in the same file is
fine. `SET NOT NULL` is fine after a matching check constraint was validated, because PostgreSQL
then skips the scan.

## How the rules are tested

Advice about locks is often copied from old articles, and PostgreSQL changes. So each rule has a bad
and a good example, and the tests run both on a real server. For the ten rules about locks and
failures, PostgreSQL itself must confirm that the bad one is dangerous and the good one is not. CI
is set up for PostgreSQL 14, 17 and 18.

The other four (ML010 to ML013) are about the running application or about waiting. The tests check
only that they are found.

## Limits

- `check` does not know your tables. It reports every type change, although `varchar(10)` to `text`
  is safe. `prove` with `--setup` gives the exact answer.
- `prove` finds the kind of work, not how long it takes on your data.
- Code inside functions and `DO` blocks is not read.
- `prove` creates and drops a database on the server that you give it. Statements about roles or
  tablespaces affect the whole server, so use a test server, never production.

## Development

```bash
docker run --rm -d -p 55432:5432 -e POSTGRES_PASSWORD=dev postgres:17-alpine
MIGRALINT_DSN=postgresql://postgres:dev@localhost:55432/postgres uv run pytest
```

59 tests, 97% line coverage, `mypy --strict`. MIT license.
