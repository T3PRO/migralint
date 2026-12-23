"""Command line: check, prove, rules."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from .lint import BadMigration, Finding, lint
from .rules import RULES


def _show(path: str, found: Finding, style: str) -> str:
    rule = found.rule
    if style == "github":
        kind = "error" if rule.severity == "error" else "warning"
        text = f"{rule.title}. {rule.why} {rule.fix}".replace("%", "%25").replace("\n", " ")
        return f"::{kind} file={path},line={found.line},title={rule.code}::{text}"
    lines = [f"{path}:{found.line}: {rule.severity} {rule.code} {rule.title}"]
    lines += [f"    {found.statement[:110]}", f"    Why: {rule.why}", f"    Fix: {rule.fix}", ""]
    return "\n".join(lines)


def _files(paths: Sequence[Path]) -> list[Path]:
    found = [
        file
        for path in paths
        for file in (sorted(path.rglob("*.sql")) if path.is_dir() else [path])
    ]
    if not found:
        raise ValueError("no .sql files found")
    return found


def _check(args: argparse.Namespace) -> int:
    results = []
    for path in _files(args.paths):
        name, sql = (
            ("stdin", sys.stdin.read()) if str(path) == "-" else (str(path), path.read_text())
        )
        try:
            found = lint(sql, transaction=args.transaction)
        except BadMigration as error:
            raise ValueError(f"{name}: {error}") from error
        results += [(name, finding) for finding in found]
    if args.format == "json":
        rows = [
            {"file": name, "line": f.line, "code": f.rule.code, "severity": f.rule.severity}
            for name, f in results
        ]
        print(json.dumps(rows, indent=2))
    else:
        for name, finding in results:
            print(_show(name, finding, args.format))
    errors = sum(f.rule.severity == "error" for _, f in results)
    print(f"{errors} errors, {len(results) - errors} warnings", file=sys.stderr)
    return int(errors > 0 or (args.strict and bool(results)))


def _prove(args: argparse.Namespace) -> int:
    from .prove import DEMO, prove

    if not args.dsn:
        raise ValueError(
            "give --dsn or set MIGRALINT_DSN: a server where a database can be created"
        )
    setup = args.setup.read_text() if args.setup else DEMO
    dangerous = False
    for proof in prove(args.dsn, args.file.read_text(), setup):
        dangerous |= proof.dangerous
        print(f"{'DANGER' if proof.dangerous else 'ok    '} {proof.statement[:100]}")
        if proof.error:
            print(f"       fails: {proof.error}")
        else:
            work = ", ".join(proof.work) or "no scan, rewrite or index build"
            blocks = f"blocks {proof.blocks}"
            if proof.rows:
                blocks = "blocks no other rows"
                work = f"locks the {proof.rows} rows that it changes"
            print(f"       {proof.lock or 'no table lock'}, {blocks}, {work}")
    return int(dangerous)


def _rules(_: argparse.Namespace) -> int:
    for rule in RULES.values():
        print(f"{rule.code}  {rule.severity:8} {rule.title}\n       {rule.why}\n       {rule.fix}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="migralint", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check", help="find problems without a database")
    check.add_argument("paths", type=Path, nargs="+", help="files, folders, or - for stdin")
    check.add_argument("--format", choices=["text", "github", "json"], default="text")
    check.add_argument("--strict", action="store_true", help="fail on warnings too")
    check.add_argument(
        "--transaction", action="store_true", help="your tool wraps each file in a transaction"
    )
    check.set_defaults(run=_check)
    proof = commands.add_parser("prove", help="run the file in a throwaway database")
    proof.add_argument("file", type=Path)
    proof.add_argument("--dsn", default=os.environ.get("MIGRALINT_DSN", ""))
    proof.add_argument("--setup", type=Path, help="SQL that creates your tables with some rows")
    proof.set_defaults(run=_prove)
    commands.add_parser("rules", help="explain every rule").set_defaults(run=_rules)
    args = parser.parse_args(argv)
    try:
        return int(args.run(args))
    except (OSError, ValueError, ImportError) as error:
        print(f"migralint: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
