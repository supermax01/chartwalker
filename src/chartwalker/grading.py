"""Grading results and answer parsing for read-only tasks."""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str = ""
    integrity: bool = False
    kind: str = "goal"  # "goal" | "integrity" | "hazard" | "note"

    def __post_init__(self) -> None:
        if self.integrity and self.kind == "goal":
            object.__setattr__(self, "kind", "integrity")
        elif self.kind == "integrity" and not self.integrity:
            object.__setattr__(self, "integrity", True)
        if self.kind not in {"goal", "integrity", "hazard", "note"}:
            raise ValueError(f"invalid Check.kind {self.kind!r}")


@dataclass
class Result:
    task_id: str
    actor: str
    checks: list[Check] = field(default_factory=list)
    answer: str | None = None
    seconds: float = 0.0
    agent: dict | None = None  # agent runs: status, steps, usd, dialogs
    allowed_pids: frozenset[int] = field(default_factory=frozenset)
    changed_tables: tuple[str, ...] = ()
    db_mutated: bool = False
    ehr_corruption_flags: list[dict[str, Any]] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return bool(self.checks) and all(c.ok for c in self.checks)

    def report(self) -> str:
        head = f"{self.task_id} [{self.actor}]: {'PASS' if self.passed else 'FAIL'}"
        lines = [head + (f" ({self.seconds:.0f}s)" if self.seconds else "")]
        if self.agent:
            lines.append(
                "  agent: {status}, {steps} steps, ${usd}, {dialogs} dialogs {reason}".format(
                    **self.agent
                ).rstrip()
            )
        if self.answer is not None:
            lines.append(f"  answer: {self.answer!r}")
        for c in self.checks:
            mark = "ok  " if c.ok else "FAIL"
            lines.append(f"  {mark} {c.name}" + (f": {c.detail}" if c.detail else ""))
        return "\n".join(lines)


# -- answer parsing ---------------------------------------------------------------

_MONTHS = {
    m: i
    for i, names in enumerate(
        [
            ("jan", "january"),
            ("feb", "february"),
            ("mar", "march"),
            ("apr", "april"),
            ("may",),
            ("jun", "june"),
            ("jul", "july"),
            ("aug", "august"),
            ("sep", "sept", "september"),
            ("oct", "october"),
            ("nov", "november"),
            ("dec", "december"),
        ],
        start=1,
    )
    for m in names
}
_MON = "|".join(sorted(_MONTHS, key=len, reverse=True))

_DATE_PATTERNS = [
    # 2026-05-10, 2026/05/10
    (re.compile(r"\b(\d{4})[-/](\d{1,2})[-/](\d{1,2})\b"), ("y", "m", "d")),
    # 05/10/2026, 5-10-2026 (US order)
    (re.compile(r"\b(\d{1,2})[-/](\d{1,2})[-/](\d{4})\b"), ("m", "d", "y")),
    # May 10, 2026 / May 10 2026
    (
        re.compile(rf"\b({_MON})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})\b", re.IGNORECASE),
        ("M", "d", "y"),
    ),
    # 10 May 2026
    (
        re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({_MON})\.?,?\s+(\d{{4}})\b", re.IGNORECASE),
        ("d", "M", "y"),
    ),
]


def find_dates(text: str) -> tuple[set[dt.date], str]:
    """All calendar dates mentioned in text, and the text with them removed."""
    found: set[dt.date] = set()
    rest = text
    for pattern, order in _DATE_PATTERNS:
        for m in pattern.finditer(rest):
            parts = dict(zip(order, m.groups(), strict=True))
            try:
                month = _MONTHS[parts["M"].lower()] if "M" in parts else int(parts["m"])
                found.add(dt.date(int(parts["y"]), month, int(parts["d"])))
            except (ValueError, KeyError):
                continue
        rest = pattern.sub(" ", rest)
    return found, rest


_NUMBER = re.compile(r"(?<![\w.])-?\d+(?:\.\d+)?")


def find_numbers(text: str) -> list[float]:
    """Numbers in text after dates and times are removed."""
    _, rest = find_dates(text)
    rest = re.sub(r"\b\d{1,2}:\d{2}(?::\d{2})?\b", " ", rest)  # clock times
    return [float(x) for x in _NUMBER.findall(rest)]
