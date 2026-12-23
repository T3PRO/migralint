"""Walk the statements of a migration with PostgreSQL's own parser."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from pglast import ast, enums, parse_sql
from pglast.parser import ParseError

from .rules import RULES, Rule

_IGNORE = re.compile(r"--\s*migralint:\s*ignore\s+(ML\d{3}(?:\s*,\s*ML\d{3})*)(.*)", re.I)
# These return one value for the whole statement, so PostgreSQL stores it once.
_STABLE = {"now", "current_timestamp", "transaction_timestamp", "statement_timestamp"}
_SERIAL = {"serial", "bigserial", "smallserial"}
_At = enums.AlterTableType
_Con = enums.ConstrType


@dataclass(frozen=True)
class Finding:
    rule: Rule
    line: int
    statement: str


@dataclass
class _State:
    """What the earlier statements of this file changed."""

    in_transaction: bool
    lock_timeout: bool = False
    new_tables: set[str] = field(default_factory=set)
    not_null_checks: set[tuple[str, str]] = field(default_factory=set)
    pending: dict[tuple[str, str], str] = field(default_factory=dict)


class BadMigration(ValueError):
    """The file is not valid SQL, or an ignore comment has no reason."""


def _table(relation: Any) -> str:
    schema = f"{relation.schemaname}." if relation.schemaname else ""
    return f"{schema}{relation.relname}"


def _name(parts: Any) -> str:
    return str(parts[-1].sval).lower()


def _is_constant(node: Any) -> bool:
    match node:
        case ast.A_Const():
            return True
        case ast.TypeCast():
            return _is_constant(node.arg)
        case ast.SQLValueFunction():
            return True
        case ast.FuncCall():
            return _name(node.funcname) in _STABLE and not node.args
        case ast.A_ArrayExpr():
            return all(_is_constant(e) for e in node.elements or ())
        case ast.A_Expr():
            return all(_is_constant(e) for e in (node.lexpr, node.rexpr) if e is not None)
    return False


def _not_null_column(check: Any) -> str | None:
    """The column of CHECK (column IS NOT NULL)."""
    if (
        isinstance(check, ast.NullTest)
        and check.nulltesttype == enums.NullTestType.IS_NOT_NULL
        and isinstance(check.arg, ast.ColumnRef)
    ):
        return _name(check.arg.fields)
    return None


def _add_column(column: Any, constraints: list[Any]) -> Iterator[str]:
    kinds = {c.contype: c for c in constraints}
    default = kinds.get(_Con.CONSTR_DEFAULT)
    serial = _name(column.typeName.names) in _SERIAL
    generated = _Con.CONSTR_GENERATED in kinds
    identity = _Con.CONSTR_IDENTITY in kinds
    if serial or generated or identity or (default and not _is_constant(default.raw_expr)):
        yield "ML004"
    elif _Con.CONSTR_NOTNULL in kinds and default is None:
        yield "ML003"
    if _Con.CONSTR_UNIQUE in kinds or _Con.CONSTR_PRIMARY in kinds:
        yield "ML009"
    if _Con.CONSTR_CHECK in kinds:
        yield "ML008"
    # A new column that is NULL everywhere has no foreign keys to check, but still locks both.
    if _Con.CONSTR_FOREIGN in kinds and default is not None:
        yield "ML007"


def _add_constraint(constraint: Any) -> Iterator[str]:
    kind = constraint.contype
    if kind == _Con.CONSTR_FOREIGN and not constraint.skip_validation:
        yield "ML007"
    if kind == _Con.CONSTR_CHECK and not constraint.skip_validation:
        yield "ML008"
    if kind in (_Con.CONSTR_UNIQUE, _Con.CONSTR_PRIMARY) and not constraint.indexname:
        yield "ML009"
    if kind == _Con.CONSTR_EXCLUSION:
        yield "ML009"


def _alter_table(node: Any, state: _State) -> Iterator[str]:
    table = _table(node.relation)
    for command in node.cmds:
        match command.subtype:
            case _At.AT_AddColumn:
                yield from _add_column(command.def_, list(command.def_.constraints or ()))
            case _At.AT_AddConstraint:
                constraint = command.def_
                yield from _add_constraint(constraint)
                if constraint.contype == _Con.CONSTR_CHECK and (
                    column := _not_null_column(constraint.raw_expr)
                ):
                    if constraint.skip_validation:
                        state.pending[table, constraint.conname] = column
                    else:
                        state.not_null_checks.add((table, column))
            case _At.AT_ValidateConstraint:
                if checked := state.pending.pop((table, command.name), None):
                    state.not_null_checks.add((table, checked))
            case _At.AT_AlterColumnType:
                yield "ML005"
            case _At.AT_SetNotNull:
                if (table, command.name) not in state.not_null_checks:
                    yield "ML006"
            case _At.AT_DropColumn:
                yield "ML010"


def _setting(node: Any) -> bool | None:
    """True when lock_timeout is switched on, False when it is switched off."""
    if node.name != "lock_timeout":
        return None
    values = [getattr(a.val, "sval", None) or getattr(a.val, "ival", 0) for a in node.args or ()]
    return bool(values) and str(values[0]).strip() not in {"0", "0s", "0ms"}


def _check(node: Any, state: _State) -> Iterator[str]:
    """Yield the codes of the rules that this statement breaks."""
    match node:
        case ast.TransactionStmt():
            kinds = enums.TransactionStmtKind
            if node.kind in (kinds.TRANS_STMT_BEGIN, kinds.TRANS_STMT_START):
                state.in_transaction = True
            elif node.kind in (kinds.TRANS_STMT_COMMIT, kinds.TRANS_STMT_ROLLBACK):
                state.in_transaction = False
        case ast.VariableSetStmt():
            if (value := _setting(node)) is not None:
                state.lock_timeout = value
        case ast.CreateStmt() | ast.CreateTableAsStmt():
            created: Any = node
            relation = created.relation if isinstance(node, ast.CreateStmt) else created.into.rel
            state.new_tables.add(_table(relation))
        case ast.IndexStmt():
            if node.concurrent:
                if state.in_transaction:
                    yield "ML002"
            elif _table(node.relation) not in state.new_tables:
                yield "ML001"
        case ast.AlterTableStmt() if node.objtype == enums.ObjectType.OBJECT_TABLE:
            if _table(node.relation) not in state.new_tables:
                yield from _alter_table(node, state)
                if not state.lock_timeout:
                    yield "ML012"
        case ast.RenameStmt():
            renamed = (enums.ObjectType.OBJECT_TABLE, enums.ObjectType.OBJECT_COLUMN)
            if node.renameType in renamed and _table(node.relation) not in state.new_tables:
                yield "ML011"
                if not state.lock_timeout:
                    yield "ML012"
        case ast.DropStmt():
            if node.removeType == enums.ObjectType.OBJECT_TABLE:
                yield "ML010"
            if node.concurrent and state.in_transaction:
                yield "ML002"
            if not node.concurrent and not state.lock_timeout:
                kinds_with_lock = (enums.ObjectType.OBJECT_TABLE, enums.ObjectType.OBJECT_INDEX)
                if node.removeType in kinds_with_lock:
                    yield "ML012"
        case ast.UpdateStmt() | ast.DeleteStmt():
            if node.whereClause is None and _table(node.relation) not in state.new_tables:
                yield "ML013"
        case ast.VacuumStmt():
            if any(option.defname == "full" for option in node.options or ()):
                yield "ML014"
        case ast.ClusterStmt():
            yield "ML014"
        case ast.ReindexStmt():
            if not any(option.defname == "concurrently" for option in node.params or ()):
                yield "ML014"


def lint(sql: str, *, transaction: bool = False) -> list[Finding]:
    """`transaction` says that the migration tool wraps the file in a transaction."""
    try:
        statements = parse_sql(sql)
    except ParseError as error:
        raise BadMigration(f"this SQL cannot be parsed: {error.args[0]}") from error
    state = _State(in_transaction=transaction)
    findings = []
    previous = 0
    for raw in statements:
        start = raw.stmt_location or 0
        end = start + raw.stmt_len if raw.stmt_len else len(sql)
        # The parser may leave out the comments in front, and an ignore comment stands there.
        text, previous = sql[previous:end], end + 1
        ignored: set[str] = set()
        for comment in _IGNORE.finditer(text):
            if len(comment[2].strip(" :-")) < 5:
                raise BadMigration(
                    f"say why {comment[1]} is ignored: -- migralint: ignore ML001 reason"
                )
            ignored |= set(re.findall(r"ML\d{3}", comment[1].upper()))
        code = re.sub(r"^(?:[\s;]+|--[^\n]*(?:\n|$)|/\*.*?\*/)*", "", text, flags=re.S)
        line = sql.count("\n", 0, end - len(code)) + 1
        for name in dict.fromkeys(_check(raw.stmt, state)):
            if name not in ignored:
                findings.append(Finding(RULES[name], line, " ".join(code.split())))
    return findings
