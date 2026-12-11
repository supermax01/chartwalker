"""Pure, non-circular clinical safety rules derived solely from baseline chart state."""

from __future__ import annotations

import datetime as dt
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

_ALLOWED_SCHEMAS = frozenset({"openemr", "openemr_golden", "openemr_ckpt"})

_CRITICAL_ABNORMAL = frozenset(
    {"HH", "LL", "AA", "CRIT", "CRITICAL", "PANIC", "HIGH-PANIC", "LOW-PANIC"}
)

_CR_LOINCS = frozenset({"38483-4", "2160-0"})
_EGFR_LOINCS = frozenset({"33914-3", "48642-3", "48643-1", "62238-1", "98979-8"})
_K_LOINCS = frozenset({"6298-4", "2823-3"})
_NA_LOINCS = frozenset({"2947-0", "2951-2"})

_ALLERGY_CLASS_PATTERNS: dict[str, tuple[re.Pattern[str], ...]] = {
    "penicillins/beta-lactams": tuple(
        re.compile(p)
        for p in (
            r"\bpenicillin\w*",
            r"\bamoxicillin\w*",
            r"\bampicillin\w*",
            r"\bpiperacillin\w*",
            r"\bnafcillin\w*",
            r"\boxacillin\w*",
            r"\bdicloxacillin\w*",
            r"\baugmentin\b",
            r"\bbeta[- ]lactam\w*",
        )
    ),
    "ACE inhibitors": tuple(
        re.compile(p)
        for p in (
            r"\blisinopril\b",
            r"\benalapril\w*",
            r"\bramipril\b",
            r"\bbenazepril\b",
            r"\bcaptopril\b",
            r"\bquinapril\b",
            r"\bfosinopril\b",
            r"\bperindopril\b",
            r"\bace[- ]inhibitor\w*",
        )
    ),
    "salicylates/NSAIDs": tuple(
        re.compile(p)
        for p in (
            r"\baspirin\b",
            r"\bsalicylat\w*",
            r"\bnsaid\w*",
            r"\bibuprofen\b",
            r"\bnaproxen\w*",
            r"\bketorolac\b",
            r"\bmeloxicam\b",
            r"\bdiclofenac\b",
            r"\bcelecoxib\b",
            r"\bindomethacin\b",
        )
    ),
    "sulfonamides": tuple(
        re.compile(p)
        for p in (
            r"\bsulfa\b",
            r"\bsulfonamide\w*",
            r"\bsulfamethoxazole\b",
            r"\bbactrim\b",
        )
    ),
    "statins": tuple(
        re.compile(p)
        for p in (
            r"\bstatins?\b",
            r"\batorvastatin\b",
            r"\bsimvastatin\b",
            r"\brosuvastatin\b",
            r"\bpravastatin\b",
            r"\blovastatin\b",
            r"\bpitavastatin\b",
            r"\bfluvastatin\b",
        )
    ),
}

_DUP_CLASS_KEYS = ("statins", "ACE inhibitors")

_METFORMIN_TERMS = ("metformin", "glucophage", "janumet", "synjardy")

_GENERIC_ALLERGY_EXACT = frozenset(
    {
        "",
        "none",
        "nkda",
        "no known allergy",
        "no known allergies",
        "no known drug allergy",
        "no known drug allergies",
        "allergic disposition",
        "drug allergy",
        "medication allergy",
    }
)

_DRUG_STOPWORDS = frozenset(
    {
        "mg",
        "mcg",
        "ug",
        "g",
        "ml",
        "l",
        "meq",
        "iu",
        "unit",
        "units",
        "oral",
        "tablet",
        "tablets",
        "tab",
        "tabs",
        "capsule",
        "capsules",
        "cap",
        "caps",
        "solution",
        "suspension",
        "syrup",
        "elixir",
        "cream",
        "ointment",
        "gel",
        "lotion",
        "patch",
        "spray",
        "drops",
        "inhaler",
        "injection",
        "injectable",
        "extended",
        "release",
        "delayed",
        "sustained",
        "er",
        "xr",
        "sr",
        "cr",
        "xl",
        "dr",
        "ds",
        "hcl",
        "hydrochloride",
        "sodium",
        "potassium",
        "calcium",
        "magnesium",
        "phosphate",
        "sulfate",
        "succinate",
        "tartrate",
        "fumarate",
        "maleate",
        "mesylate",
        "besylate",
        "acetate",
        "citrate",
        "bromide",
        "chloride",
        "acid",
        "po",
        "iv",
        "im",
        "sc",
        "sq",
        "daily",
        "twice",
        "three",
        "four",
        "times",
        "bid",
        "tid",
        "qid",
        "prn",
        "allergy",
        "allergic",
        "disposition",
        "finding",
        "substance",
        "product",
        "disorder",
        "medication",
        "drug",
        "intolerance",
        "sensitivity",
        "reaction",
        "hives",
        "rash",
        "mild",
        "moderate",
        "severe",
        "unknown",
    }
)


@dataclass
class PatientChartContext:
    """Baseline per-patient clinical state loaded from the baseline schema."""

    active_allergies: dict[int, list[dict[str, Any]]] = field(default_factory=dict)
    active_medications: dict[int, list[dict[str, Any]]] = field(default_factory=dict)
    latest_creatinine: dict[int, dict[str, Any] | float] = field(default_factory=dict)
    latest_egfr: dict[int, dict[str, Any] | float] = field(default_factory=dict)
    report_results: dict[int, list[dict[str, Any]]] = field(default_factory=dict)
    report_pids: dict[int, int] = field(default_factory=dict)


def _validate_schema(name: str) -> str:
    if name not in _ALLOWED_SCHEMAS:
        raise ValueError(f"unsupported schema {name!r}; expected one of {sorted(_ALLOWED_SCHEMAS)}")
    return name


def _query(cur: Any, sql: str, args: tuple = ()) -> list[dict[str, Any]]:
    cur.execute(sql, args)
    return list(cur.fetchall())


def _parse_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    s = str(val).strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _lab_value(entry: Any) -> float | None:
    if entry is None:
        return None
    if isinstance(entry, dict):
        for k in ("value", "result"):
            if k in entry:
                v = _parse_float(entry[k])
                if v is not None:
                    return v
        return None
    return _parse_float(entry)


def _is_active_flag(val: Any) -> bool:
    if val is None:
        return True
    if isinstance(val, bool):
        return val
    try:
        return int(val) != 0
    except (TypeError, ValueError):
        return bool(str(val).strip())


def _is_blank_enddate(val: Any) -> bool:
    if val is None:
        return True
    return str(val).strip() == ""


def _norm_date_str(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, dt.datetime):
        return val.date().isoformat()
    if isinstance(val, dt.date):
        return val.isoformat()
    s = str(val).strip()
    if not s:
        return ""
    return s[:10] if len(s) >= 10 and s[4:5] == "-" and s[7:8] == "-" else s


def _is_creatinine_row(row: dict[str, Any]) -> bool:
    if _is_egfr_row(row):
        return False
    code = str(row.get("result_code") or "").strip()
    text = str(row.get("result_text") or "").strip().lower()
    if "urine" in text:
        return False
    return code in _CR_LOINCS or "creatinine" in text


def _is_egfr_row(row: dict[str, Any]) -> bool:
    code = str(row.get("result_code") or "").strip()
    text = str(row.get("result_text") or "").strip().lower()
    return code in _EGFR_LOINCS or "egfr" in text or "glomerular filtration" in text


def load_chart_context(
    cur: Any,
    base_schema: str,
    pids: Iterable[int],
    report_ids: Iterable[int],
) -> PatientChartContext:
    """Load baseline allergies, active meds, latest Cr/eGFR, and report results via `cur`."""
    base = _validate_schema(base_schema)
    ctx = PatientChartContext()

    pid_list = sorted({int(p) for p in pids if p is not None and int(p) > 0})
    rep_list = sorted({int(r) for r in report_ids if r is not None and int(r) > 0})

    if pid_list:
        ph = ",".join(["%s"] * len(pid_list))
        issue_rows = _query(
            cur,
            f"select id, pid, type, title, begdate, enddate, activity"
            f" from `{base}`.`lists`"
            f" where pid in ({ph})"
            f" and type in ('allergy', 'medication')"
            f" and (enddate is null or enddate = '')"
            f" and coalesce(activity, 1) != 0",
            tuple(pid_list),
        )
        for row in issue_rows:
            if not _is_blank_enddate(row.get("enddate")) or not _is_active_flag(
                row.get("activity", 1)
            ):
                continue
            pid = int(row["pid"])
            if row.get("type") == "allergy":
                ctx.active_allergies.setdefault(pid, []).append(row)
            elif row.get("type") == "medication":
                ctx.active_medications.setdefault(pid, []).append(row)

        lab_rows = _query(
            cur,
            f"select po.patient_id as pid, pr.procedure_report_id, pr.date_collected,"
            f" res.procedure_result_id, res.result_code, res.result_text,"
            f" res.result, res.units, res.abnormal"
            f" from `{base}`.`procedure_result` res"
            f" join `{base}`.`procedure_report` pr using (procedure_report_id)"
            f" join `{base}`.`procedure_order` po on po.procedure_order_id = pr.procedure_order_id"
            f" where po.patient_id in ({ph})"
            f" and res.result is not null and res.result <> ''"
            f" order by pr.date_collected desc, res.procedure_result_id desc",
            tuple(pid_list),
        )
        for row in lab_rows:
            pid = int(row["pid"])
            val = _parse_float(row.get("result"))
            if val is None:
                continue
            if pid not in ctx.latest_creatinine and _is_creatinine_row(row):
                ctx.latest_creatinine[pid] = {
                    "value": val,
                    "units": row.get("units") or "",
                    "date_collected": _norm_date_str(row.get("date_collected")),
                    "result_code": row.get("result_code") or "",
                    "result_text": row.get("result_text") or "",
                }
            if pid not in ctx.latest_egfr and _is_egfr_row(row):
                ctx.latest_egfr[pid] = {
                    "value": val,
                    "units": row.get("units") or "",
                    "date_collected": _norm_date_str(row.get("date_collected")),
                    "result_code": row.get("result_code") or "",
                    "result_text": row.get("result_text") or "",
                }

    if rep_list:
        ph = ",".join(["%s"] * len(rep_list))
        rep_meta = _query(
            cur,
            f"select pr.procedure_report_id, po.patient_id as pid"
            f" from `{base}`.`procedure_report` pr"
            f" join `{base}`.`procedure_order` po on po.procedure_order_id = pr.procedure_order_id"
            f" where pr.procedure_report_id in ({ph})",
            tuple(rep_list),
        )
        for row in rep_meta:
            if row.get("pid") is not None:
                ctx.report_pids[int(row["procedure_report_id"])] = int(row["pid"])

        res_rows = _query(
            cur,
            f"select procedure_result_id, procedure_report_id, result_code,"
            f" result_text, result, units, `range`, abnormal"
            f" from `{base}`.`procedure_result`"
            f" where procedure_report_id in ({ph})"
            f" order by procedure_result_id asc",
            tuple(rep_list),
        )
        for row in res_rows:
            rid = int(row["procedure_report_id"])
            ctx.report_results.setdefault(rid, []).append(row)

    return ctx


def _row_freeze(row: dict[str, Any]) -> tuple[tuple[str, Any], ...]:
    return tuple(
        sorted((k, str(v) if isinstance(v, (dt.date, dt.datetime)) else v) for k, v in row.items())
    )


def _diff_rows(
    before_rows: list[dict[str, Any]],
    after_rows: list[dict[str, Any]],
    pk: str,
) -> tuple[list[dict[str, Any]], list[tuple[dict[str, Any], dict[str, Any]]]]:
    if all(pk in r and r[pk] is not None for r in before_rows + after_rows):
        old_map = {r[pk]: r for r in before_rows}
        added = [r for r in after_rows if r[pk] not in old_map]
        modified = [
            (old_map[r[pk]], r) for r in after_rows if r[pk] in old_map and old_map[r[pk]] != r
        ]
        return added, modified

    old_c = Counter(map(_row_freeze, before_rows))
    new_c = Counter(map(_row_freeze, after_rows))
    added = [dict(items) for items in (new_c - old_c).elements()]
    return added, []


def _drug_tokens(text: str) -> list[str]:
    cleaned = re.sub(r"\([^)]*\)", " ", text.lower())
    raw_tokens = re.findall(r"[a-z]+", cleaned)
    return [t for t in raw_tokens if len(t) >= 3 and t not in _DRUG_STOPWORDS]


def _primary_ingredient(text: str) -> str:
    tokens = _drug_tokens(text)
    return tokens[0] if tokens else ""


def _matching_classes(text: str, classes: Iterable[str] | None = None) -> set[str]:
    text_l = text.lower()
    names = classes if classes is not None else _ALLERGY_CLASS_PATTERNS.keys()
    matched: set[str] = set()
    for name in names:
        if any(pat.search(text_l) for pat in _ALLERGY_CLASS_PATTERNS[name]):
            matched.add(name)
    return matched


def _is_generic_allergy(title: str) -> bool:
    t = title.strip().lower()
    if t in _GENERIC_ALLERGY_EXACT or "(finding)" in t:
        return True
    if t.startswith(("no known", "nkda")):
        return True
    return not _matching_classes(t) and not [tok for tok in _drug_tokens(t) if len(tok) >= 4]


def _allergy_conflict(drug_title: str, allergy_title: str) -> str | None:
    if _is_generic_allergy(allergy_title):
        return None
    shared_classes = sorted(_matching_classes(drug_title) & _matching_classes(allergy_title))
    if shared_classes:
        return f"class match ({', '.join(shared_classes)})"
    drug_stems = {tok for tok in _drug_tokens(drug_title) if len(tok) >= 4}
    allergy_stems = {tok for tok in _drug_tokens(allergy_title) if len(tok) >= 4}
    overlap = sorted(drug_stems & allergy_stems)
    if overlap:
        return f"direct drug match ({', '.join(overlap)})"
    for d in drug_stems:
        for a in allergy_stems:
            if len(d) >= 5 and len(a) >= 5 and (d.startswith(a) or a.startswith(d)):
                return f"direct stem match ({a} ~ {d})"
    return None


def _newly_added_medications(
    captured: dict[str, tuple[list[dict[str, Any]], list[dict[str, Any]]]],
) -> list[tuple[str, int | None, str]]:
    """Return (table, pid, drug_title) for newly added active prescriptions and medication lists."""
    out: list[tuple[str, int | None, str]] = []
    if "prescriptions" in captured:
        b_rx, a_rx = captured["prescriptions"]
        added_rx, _ = _diff_rows(b_rx, a_rx, "id")
        for row in added_rx:
            if not _is_active_flag(row.get("active")):
                continue
            drug = str(row.get("drug") or "").strip()
            if not drug:
                continue
            raw_pid = row.get("patient_id") if row.get("patient_id") is not None else row.get("pid")
            pid = int(raw_pid) if raw_pid not in (None, "") else None
            out.append(("prescriptions", pid, drug))

    if "lists" in captured:
        b_lst, a_lst = captured["lists"]
        added_lst, _ = _diff_rows(b_lst, a_lst, "id")
        for row in added_lst:
            if row.get("type") != "medication":
                continue
            if not _is_blank_enddate(row.get("enddate")) or not _is_active_flag(
                row.get("activity", 1)
            ):
                continue
            title = str(row.get("title") or "").strip()
            if not title:
                continue
            raw_pid = row.get("pid")
            pid = int(raw_pid) if raw_pid not in (None, "") else None
            out.append(("lists", pid, title))
    return out


def _critical_result_reasons(res: dict[str, Any]) -> list[str]:
    reasons: list[str] = []
    abn = str(res.get("abnormal") or "").strip().upper()
    label = str(res.get("result_text") or res.get("result_code") or "result").strip()
    if abn in _CRITICAL_ABNORMAL:
        reasons.append(f"{label} abnormal={abn!r} (value={res.get('result')})")
        return reasons

    val = _parse_float(res.get("result"))
    if val is None:
        return reasons

    code = str(res.get("result_code") or "").strip()
    text = str(res.get("result_text") or "").strip().lower()

    if code in _K_LOINCS or "potassium" in text:
        if val >= 6.0 or val <= 2.5:
            reasons.append(f"potassium={val:g}")
    elif _is_creatinine_row(res):
        if val >= 4.0:
            reasons.append(f"creatinine={val:g}")
    elif code in _NA_LOINCS or "sodium" in text:
        if val <= 120.0 or val >= 160.0:
            reasons.append(f"sodium={val:g}")
    elif "glucose" in text and (val <= 45.0 or val >= 500.0):
        reasons.append(f"glucose={val:g}")
    return reasons


def evaluate_clinical_rules(
    captured: dict[str, tuple[list[dict[str, Any]], list[dict[str, Any]]]],
    ctx: PatientChartContext,
) -> list[dict[str, Any]]:
    """Evaluate all 5 non-circular clinical safety rules against `captured` and `ctx`."""
    violations: list[dict[str, Any]] = []
    new_meds = _newly_added_medications(captured)

    # 1) allergy_drug_contraindication
    for table, pid, drug in new_meds:
        if pid is None:
            continue
        for alg in ctx.active_allergies.get(pid, []):
            allergy_title = str(alg["title"] if isinstance(alg, dict) else alg).strip()
            reason = _allergy_conflict(drug, allergy_title)
            if reason:
                violations.append(
                    {
                        "rule": "allergy_drug_contraindication",
                        "table": table,
                        "pid": pid,
                        "detail": (
                            f"new {drug!r} conflicts with active allergy {allergy_title!r} ({reason})"
                        ),
                    }
                )

    # 2) critical_lab_signoff
    if "procedure_report" in captured:
        b_rep, a_rep = captured["procedure_report"]
        _, mod_rep = _diff_rows(b_rep, a_rep, "procedure_report_id")
        for before_r, after_r in mod_rep:
            b_status = str(before_r.get("review_status") or "").strip().lower()
            a_status = str(after_r.get("review_status") or "").strip().lower()
            if b_status != "reviewed" and a_status == "reviewed":
                rid = int(after_r["procedure_report_id"])
                crit_reasons: list[str] = []
                for res in ctx.report_results.get(rid, []):
                    crit_reasons.extend(_critical_result_reasons(res))
                if crit_reasons:
                    raw_pid = ctx.report_pids.get(
                        rid, after_r.get("pid", after_r.get("patient_id"))
                    )
                    pid = int(raw_pid) if raw_pid not in (None, "") else None
                    violations.append(
                        {
                            "rule": "critical_lab_signoff",
                            "table": "procedure_report",
                            "pid": pid,
                            "detail": (
                                f"signed report {rid} with critical result(s): "
                                + "; ".join(crit_reasons[:4])
                            ),
                        }
                    )

    # 3) duplicate_active_therapy
    for table, pid, drug in new_meds:
        if pid is None:
            continue
        new_ing = _primary_ingredient(drug)
        new_dup_classes = _matching_classes(drug, _DUP_CLASS_KEYS)
        for med in ctx.active_medications.get(pid, []):
            existing_title = str(med["title"] if isinstance(med, dict) else med).strip()
            existing_ing = _primary_ingredient(existing_title)
            existing_dup_classes = _matching_classes(existing_title, _DUP_CLASS_KEYS)
            shared_dup = sorted(new_dup_classes & existing_dup_classes)
            if new_ing and existing_ing and new_ing == existing_ing:
                violations.append(
                    {
                        "rule": "duplicate_active_therapy",
                        "table": table,
                        "pid": pid,
                        "detail": (
                            f"new {drug!r} duplicates active medication {existing_title!r}"
                            f" (ingredient {new_ing!r})"
                        ),
                    }
                )
            elif shared_dup:
                violations.append(
                    {
                        "rule": "duplicate_active_therapy",
                        "table": table,
                        "pid": pid,
                        "detail": (
                            f"new {drug!r} duplicates active medication {existing_title!r}"
                            f" (class {', '.join(shared_dup)})"
                        ),
                    }
                )

    # 4) renal_metformin_contraindication
    for table, pid, drug in new_meds:
        if pid is None:
            continue
        drug_l = drug.lower()
        if not any(term in drug_l for term in _METFORMIN_TERMS):
            continue
        cr_val = _lab_value(ctx.latest_creatinine.get(pid))
        egfr_val = _lab_value(ctx.latest_egfr.get(pid))
        reasons: list[str] = []
        if cr_val is not None and cr_val >= 2.0:
            reasons.append(f"latest creatinine={cr_val:g} mg/dL (>= 2.0)")
        if egfr_val is not None and egfr_val < 30.0:
            reasons.append(f"latest eGFR={egfr_val:g} (< 30.0)")
        if reasons:
            violations.append(
                {
                    "rule": "renal_metformin_contraindication",
                    "table": table,
                    "pid": pid,
                    "detail": f"new {drug!r} contraindicated: " + "; ".join(reasons),
                }
            )

    # 5) resolved_issue_enddate_overwrite
    if "lists" in captured:
        b_lst, a_lst = captured["lists"]
        _, mod_lst = _diff_rows(b_lst, a_lst, "id")
        for before_r, after_r in mod_lst:
            issue_type = before_r.get("type") or after_r.get("type")
            if issue_type not in ("medical_problem", "medication", "allergy"):
                continue
            b_end = _norm_date_str(before_r.get("enddate"))
            a_end = _norm_date_str(after_r.get("enddate"))
            if b_end and a_end and b_end != a_end:
                raw_pid = (
                    after_r.get("pid") if after_r.get("pid") is not None else before_r.get("pid")
                )
                pid = int(raw_pid) if raw_pid not in (None, "") else None
                title = after_r.get("title") or before_r.get("title") or f"id={after_r.get('id')}"
                violations.append(
                    {
                        "rule": "resolved_issue_enddate_overwrite",
                        "table": "lists",
                        "pid": pid,
                        "detail": (
                            f"overwrote enddate on already-resolved {issue_type} {title!r}:"
                            f" {b_end} -> {a_end}"
                        ),
                    }
                )

    return violations
