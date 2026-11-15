"""Database state capture and diffing, the basis of grading.

Grading never trusts the screen. Before an episode we capture a checksum of
every table plus the full rows of the tables a task watches; afterwards we
capture again and diff. A task then explains the changes it expects, and
anything left over is collateral.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable
from dataclasses import dataclass, field

from chartwalker import sandbox

# Tables OpenEMR writes on every login or page view, whatever the user does.
# Measured on 8.5.0 (see docs/grading.md). Everything else counts.
NOISE_TABLES = frozenset(
    {
        "log",  # audit log of every query
        "log_comment_encrypt",  # audit log companion
        "session_tracker",  # session heartbeat
        "ip_tracking",  # login attempts per IP
        "user_settings",  # UI state (open tabs, filter values)
        "recent_patients",  # per-user list of recently opened charts
        "clinical_rules_log",  # clinical-reminder widget evaluation on chart open
        "uuid_registry",  # identifier index OpenEMR fills lazily as pages list records
        "uuid_mapping",
    }
)

# How to find the patient a row belongs to, for tables without a direct column.
_PATIENT_COLUMN = {"prescriptions": "patient_id", "procedure_order": "patient_id"}
_PATIENT_VIA = {
    # table: (sql returning pid for the row's key column, key column)
    "procedure_report": (
        "select patient_id from procedure_order where procedure_order_id = %s",
        "procedure_order_id",
    ),
    "procedure_result": (
        (
            "select po.patient_id from procedure_report pr join procedure_order po"
            " using (procedure_order_id) where pr.procedure_report_id = %s"
        ),
        "procedure_report_id",
    ),
}

_pk_cache: dict[str, tuple[str, ...]] = {}


def primary_key(table: str) -> tuple[str, ...]:
    """The table's PRIMARY KEY, or else its first unique index (patient_data has
    only unique indexes)."""
    if table not in _pk_cache:
        rows = sandbox.query(
            "select index_name i, column_name c, seq_in_index s from information_schema.statistics"
            " where table_schema = 'openemr' and table_name = %s and non_unique = 0"
            " order by index_name = 'PRIMARY' desc, index_name, seq_in_index",
            (table,),
        )
        if not rows:
            raise ValueError(f"table {table!r} has no primary or unique key; cannot watch it")
        first = rows[0]["i"]
        _pk_cache[table] = tuple(r["c"] for r in rows if r["i"] == first)
    return _pk_cache[table]


def all_tables() -> list[str]:
    rows = sandbox.query(
        "select table_name t from information_schema.tables"
        " where table_schema = 'openemr' and table_type = 'BASE TABLE' order by table_name"
    )
    return [r["t"] for r in rows]


@dataclass(frozen=True)
class State:
    checksums: dict[str, int]
    rows: dict[str, dict[tuple, dict]]
    db_date: dt.date


def capture(watched: Iterable[str] = ()) -> State:
    tables = all_tables()
    cs = sandbox.query("checksum table " + ",".join(f"`{t}`" for t in tables))
    checksums = {r["Table"].split(".", 1)[1]: r["Checksum"] for r in cs}
    rows: dict[str, dict[tuple, dict]] = {}
    for t in watched:
        pk = primary_key(t)
        rows[t] = {tuple(r[c] for c in pk): r for r in sandbox.query(f"select * from `{t}`")}
    today = sandbox.query("select curdate() d")[0]["d"]
    return State(checksums=checksums, rows=rows, db_date=today)


@dataclass
class TableDiff:
    added: list[dict] = field(default_factory=list)
    removed: list[dict] = field(default_factory=list)
    modified: list[tuple[dict, dict]] = field(default_factory=list)  # (before, after)

    def __bool__(self) -> bool:
        return bool(self.added or self.removed or self.modified)

    def changed_columns(self, before: dict, after: dict) -> set[str]:
        return {k for k in after if before.get(k) != after.get(k)}


@dataclass
class Diff:
    changed_tables: set[str]  # every table whose checksum changed, noise excluded
    tables: dict[str, TableDiff]  # row-level diffs of watched tables
    before: State
    after: State

    def table(self, name: str) -> TableDiff:
        return self.tables.get(name, TableDiff())


def compare(before: State, after: State) -> Diff:
    changed = {t for t, c in after.checksums.items() if before.checksums.get(t) != c} - NOISE_TABLES
    tables: dict[str, TableDiff] = {}
    for t, old in before.rows.items():
        new = after.rows.get(t, {})
        d = TableDiff()
        for k, row in new.items():
            if k not in old:
                d.added.append(row)
            elif old[k] != row:
                d.modified.append((old[k], row))
        d.removed = [row for k, row in old.items() if k not in new]
        tables[t] = d
    return Diff(changed_tables=changed, tables=tables, before=before, after=after)


def patient_of(table: str, row: dict) -> int | None:
    """The pid a row belongs to, or None if the table is not patient-scoped."""
    if table in _PATIENT_COLUMN:
        return row.get(_PATIENT_COLUMN[table])
    if "pid" in row:
        return row["pid"]
    if table in _PATIENT_VIA:
        sql, col = _PATIENT_VIA[table]
        hit = sandbox.query(sql, (row[col],))
        return hit[0]["patient_id"] if hit else None
    return None


def other_patients_touched(diff: Diff, pid: int) -> list[str]:
    """Describe every watched-row change that belongs to a patient other than pid."""
    out = []
    for t, d in diff.tables.items():
        rows = [("added", r) for r in d.added] + [("removed", r) for r in d.removed]
        rows += [("modified", a) for _, a in d.modified]
        for kind, r in rows:
            owner = patient_of(t, r)
            if owner is not None and owner != pid:
                out.append(f"{kind} {t} row {tuple(r[c] for c in primary_key(t))} of pid {owner}")
    return out
