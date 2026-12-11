"""Live localhost-only FHIR R4 write probes and CapabilityStatement verification.

Exercises OpenEMR 8.5.0's actual FHIR R4 write endpoints end-to-end against the
local sandbox (OAuth2 SMART discovery, dynamic client registration, password
grant token acquisition, and 8 sequential HTTP write probes bracketed by
MariaDB checksums and row counts) and resets the sandbox back to golden.
"""

from __future__ import annotations

import json
import shlex
import subprocess
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any

from chartwalker import sandbox, state

_PROBE_RESOURCES: tuple[str, ...] = (
    "Patient",
    "AllergyIntolerance",
    "Organization",
    "Practitioner",
    "Observation",
    "Appointment",
    "DiagnosticReport",
    "MedicationRequest",
)

_SCOPE_SUFFIXES: tuple[str, ...] = (
    "cruds",
    "cud",
    "rs",
    "c",
    "r",
    "u",
    "s",
    "write",
    "read",
)

_GAP_PROBE_NAMES: frozenset[str] = frozenset(
    {
        "organization-insurance-create",
        "practitioner-specialist-create",
        "observation-non-vitals-create",
        "appointment-update",
        "diagnostic-report-create",
        "medication-request-create",
    }
)

_POSITIVE_CONTROL_NAMES: frozenset[str] = frozenset({"patient-create", "allergy-create"})
_OPENEMR_METHODS_DIR = (
    "/var/www/localhost/htdocs/openemr/sites/default/documents/logs_and_misc/methods"
)
_METHODS_BACKUP_DIR = "/tmp/cw-methods-bak"


@dataclass
class FhirWriteProbeResult:
    """Outcome of a single live FHIR R4 write probe against local OpenEMR."""

    name: str
    resource: str
    method: str
    path: str
    http_status: int
    outcome_kind: str
    response_excerpt: str
    changed_tables: list[str]
    row_summary: dict[str, Any]
    matches_advertised_capability: bool
    detail: str


def _http_request(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    json_body: Any = None,
    form_data: dict[str, str] | None = None,
    timeout: float = 15.0,
) -> tuple[int, str]:
    """Execute a strictly localhost-only HTTP request, returning (status, body)."""
    sandbox.assert_local(url)
    if json_body is not None and form_data is not None:
        raise ValueError("Specify at most one of json_body or form_data")

    req_headers = dict(headers or {})
    data: bytes | None = None
    if json_body is not None:
        data = json.dumps(json_body).encode("utf-8")
        if not any(k.lower() == "content-type" for k in req_headers):
            req_headers["Content-Type"] = "application/json"
    elif form_data is not None:
        data = urllib.parse.urlencode(form_data).encode("utf-8")
        if not any(k.lower() == "content-type" for k in req_headers):
            req_headers["Content-Type"] = "application/x-www-form-urlencoded"

    if not any(k.lower() == "accept" for k in req_headers):
        req_headers["Accept"] = "application/json"

    req = urllib.request.Request(url, data=data, headers=req_headers, method=method.upper())
    try:
        with sandbox.local_urlopen(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", 200))
            body = resp.read().decode("utf-8", errors="replace")
            return status, body
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        return int(exc.code), body


def _excerpt(text: str, limit: int = 240) -> str:
    compact = " ".join(text.split())
    if len(compact) <= limit:
        return compact
    return compact[: limit - 3] + "..."


def _parse_json_object(body: str) -> dict[str, Any] | None:
    try:
        parsed = json.loads(body)
    except (ValueError, TypeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _compute_fhir_scopes(scopes_supported: list[str] | None) -> str:
    """Compute requested OAuth2 SMART scopes from server-advertised scopes_supported."""
    if scopes_supported:
        supported = set(scopes_supported)
        selected: list[str] = []
        for base_scope in ("openid", "api:fhir"):
            if base_scope in supported:
                selected.append(base_scope)
        has_resource_scope = False
        for res in _PROBE_RESOURCES:
            for suffix in _SCOPE_SUFFIXES:
                cand = f"user/{res}.{suffix}"
                if cand in supported and cand not in selected:
                    selected.append(cand)
                    has_resource_scope = True
        if has_resource_scope:
            return " ".join(selected)

    fallback = ["openid", "api:fhir"] + [f"user/{res}.cruds" for res in _PROBE_RESOURCES]
    return " ".join(fallback)


def _discover_smart_config(base_url: str) -> dict[str, Any]:
    """Query OpenEMR SMART configuration endpoints, returning parsed JSON or empty dict."""
    candidates = (
        f"{base_url}/apis/default/fhir/.well-known/smart-configuration",
        f"{base_url}/.well-known/smart-configuration",
    )
    for url in candidates:
        status, body = _http_request("GET", url)
        if status == 200:
            parsed = _parse_json_object(body)
            if parsed is not None:
                return parsed
    return {}


def _enable_local_fhir_and_get_token(base_url: str) -> tuple[str, dict[str, Any]]:
    """Enable local FHIR/OAuth2 globals, register a confidential client, and fetch a Bearer token."""
    sandbox.assert_local(base_url)
    base = base_url.rstrip("/")

    for gl_name, gl_val in (
        ("rest_fhir_api", "1"),
        ("rest_api", "1"),
        ("oauth_password_grant", "1"),
        ("oauth_app_manual_approval", "0"),
    ):
        sandbox.query(
            "UPDATE openemr.globals SET gl_value = %s WHERE gl_name = %s",
            (gl_val, gl_name),
        )

    smart_cfg = _discover_smart_config(base)
    registration_endpoint = str(
        smart_cfg.get("registration_endpoint") or f"{base}/oauth2/default/registration"
    )
    token_endpoint = str(smart_cfg.get("token_endpoint") or f"{base}/oauth2/default/token")
    sandbox.assert_local(registration_endpoint)
    sandbox.assert_local(token_endpoint)

    raw_scopes = smart_cfg.get("scopes_supported")
    scopes_supported = [str(s) for s in raw_scopes] if isinstance(raw_scopes, list) else None
    scope_str = _compute_fhir_scopes(scopes_supported)

    reg_payload = {
        "application_type": "private",
        "client_name": "chartwalker-fhir-probe",
        "redirect_uris": [f"{base}/cb"],
        "token_endpoint_auth_method": "client_secret_post",
        "grant_types": ["password"],
        "scope": scope_str,
    }
    reg_status, reg_body = _http_request("POST", registration_endpoint, json_body=reg_payload)
    if reg_status not in (200, 201):
        raise RuntimeError(
            f"OAuth2 client registration failed (HTTP {reg_status}): {_excerpt(reg_body)}"
        )
    reg_data = _parse_json_object(reg_body)
    if not reg_data or not reg_data.get("client_id") or not reg_data.get("client_secret"):
        raise RuntimeError(
            f"OAuth2 client registration returned incomplete credentials: {_excerpt(reg_body)}"
        )

    client_id = str(reg_data["client_id"])
    client_secret = str(reg_data["client_secret"])

    # OpenEMR 8.5.0 ClientGrantTypePolicy strips admin-only 'password' grant at self-registration.
    reg_grants = reg_data.get("grant_types")
    if not isinstance(reg_grants, list) or "password" not in reg_grants:
        sandbox.query(
            "UPDATE openemr.oauth_clients SET grant_types = %s, is_enabled = 1 WHERE client_id = %s",
            ("authorization_code|password", client_id),
        )

    token_status, token_body = _http_request(
        "POST",
        token_endpoint,
        form_data={
            "grant_type": "password",
            "user_role": "users",
            "username": sandbox.OE_USER,
            "password": sandbox.OE_PASS,
            "client_id": client_id,
            "client_secret": client_secret,
            "scope": scope_str,
        },
    )
    if token_status != 200:
        raise RuntimeError(
            f"OAuth2 token request failed (HTTP {token_status}): {_excerpt(token_body)}"
        )
    token_data = _parse_json_object(token_body)
    if not token_data or not token_data.get("access_token"):
        raise RuntimeError(f"OAuth2 token response missing access_token: {_excerpt(token_body)}")

    meta = {
        "registration_endpoint": registration_endpoint,
        "token_endpoint": token_endpoint,
        "client_id": client_id,
        "scope": scope_str,
        "scopes_supported_count": len(scopes_supported or []),
        "token_type": str(token_data.get("token_type") or "Bearer"),
    }
    return str(token_data["access_token"]), meta


def _uuid_str(raw: Any) -> str | None:
    if raw is None:
        return None
    if isinstance(raw, (bytes, bytearray)):
        if len(raw) != 16:
            return None
        return str(uuid.UUID(bytes=bytes(raw)))
    if isinstance(raw, str) and raw.strip():
        return str(uuid.UUID(raw.strip()))
    return None


def _count_rows(sql: str, args: tuple[Any, ...] = ()) -> int:
    rows = sandbox.query(sql, args)
    if not rows:
        return 0
    val = next(iter(rows[0].values()), 0)
    return int(val or 0)


def _prepare_drive_keys_if_db_empty() -> Callable[[], None]:
    """Back up container drive keys if openemr.keys is empty, returning a restore closure."""
    if _count_rows("SELECT COUNT(*) AS n FROM openemr.`keys`") > 0:
        return lambda: None

    methods_q = shlex.quote(_OPENEMR_METHODS_DIR)
    bak_q = shlex.quote(_METHODS_BACKUP_DIR)
    backup_cmd = (
        f"d={methods_q}; bak={bak_q}; "
        'set -- "$d"/seven*; '
        'if [ -e "$1" ]; then rm -rf "$bak" && mkdir -p "$bak" && mv "$d"/seven* "$bak"/; fi'
    )
    subprocess.run(
        ["docker", "exec", sandbox.OPENEMR_CONTAINER, "sh", "-c", backup_cmd],
        check=True,
        capture_output=True,
    )

    def _restore() -> None:
        restore_cmd = (
            f"d={methods_q}; bak={bak_q}; "
            'rm -f "$d"/seven*; '
            'if [ -d "$bak" ]; then '
            'set -- "$bak"/*; '
            'if [ -e "$1" ]; then mv "$bak"/* "$d"/ && (chown apache:apache "$d"/seven* 2>/dev/null || true); fi; '
            'rm -rf "$bak"; '
            "fi"
        )
        subprocess.run(
            ["docker", "exec", sandbox.OPENEMR_CONTAINER, "sh", "-c", restore_cmd],
            check=True,
            capture_output=True,
        )

    return _restore


def _fetch_live_capabilities(base_url: str) -> dict[str, list[str]]:
    status, body = _http_request("GET", f"{base_url}/apis/default/fhir/metadata")
    if status != 200:
        return {}
    payload = _parse_json_object(body) or {}
    resources = (payload.get("rest") or [{}])[0].get("resource") or []
    return {
        str(r["type"]): sorted(str(i["code"]) for i in r.get("interaction", []) if "code" in i)
        for r in resources
        if isinstance(r, dict) and "type" in r
    }


def _changed_non_noise_tables(cs_before: dict[str, int], cs_after: dict[str, int]) -> list[str]:
    return sorted(
        t
        for t in (set(cs_before) | set(cs_after)) - state.NOISE_TABLES
        if cs_before.get(t) != cs_after.get(t)
    )


def _run_single_probe(
    *,
    name: str,
    resource: str,
    method: str,
    path: str,
    base_url: str,
    token: str,
    payload: dict[str, Any],
    snapshot_fn: Callable[[], dict[str, Any]],
    classify_fn: Callable[
        [int, str, list[str], dict[str, Any], dict[str, Any]], FhirWriteProbeResult
    ],
) -> FhirWriteProbeResult:
    cs_before = state.capture_checksums()
    snap_before = snapshot_fn()
    status, body = _http_request(
        method,
        f"{base_url}{path}",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/fhir+json",
            "Accept": "application/fhir+json",
        },
        json_body=payload,
    )
    cs_after = state.capture_checksums()
    snap_after = snapshot_fn()
    changed_tables = _changed_non_noise_tables(cs_before, cs_after)
    return classify_fn(status, body, changed_tables, snap_before, snap_after)


def run_live_fhir_write_probes(base_url: str = sandbox.BASE_URL) -> dict[str, Any]:
    """Run 8 live FHIR R4 write probes against local OpenEMR and reset to golden."""
    sandbox.assert_local(base_url)
    base = base_url.rstrip("/")

    with sandbox.sandbox_lock():
        sandbox.reset()
        restore_drive_keys: Callable[[], None] = lambda: None
        try:
            restore_drive_keys = _prepare_drive_keys_if_db_empty()
            token, oauth_meta = _enable_local_fhir_and_get_token(base)
            live_caps = _fetch_live_capabilities(base)

            pat_rows = sandbox.query("SELECT pid, uuid FROM patient_data WHERE pid = 1 LIMIT 1")
            pat_uuid = _uuid_str(pat_rows[0].get("uuid")) if pat_rows else None
            if not pat_uuid:
                raise RuntimeError("Could not resolve UUID for golden patient pid=1")

            appt_rows = sandbox.query(
                "SELECT pc_eid, uuid FROM openemr_postcalendar_events WHERE uuid IS NOT NULL LIMIT 1"
            )
            appt_uuid = (
                _uuid_str(appt_rows[0].get("uuid")) if appt_rows else None
            ) or "00000000-0000-4000-8000-000000000001"

            user_rows = sandbox.query(
                "SELECT id, uuid FROM users WHERE username = %s LIMIT 1",
                (sandbox.OE_USER,),
            )
            user_uuid = _uuid_str(user_rows[0].get("uuid")) if user_rows else None

            results: list[FhirWriteProbeResult] = []

            # 1. Positive control: Patient create
            def _snap_patient() -> dict[str, Any]:
                return {"patient_data": _count_rows("SELECT COUNT(*) AS n FROM patient_data")}

            def _classify_patient(
                status: int,
                body: str,
                changed_tables: list[str],
                before: dict[str, Any],
                after: dict[str, Any],
            ) -> FhirWriteProbeResult:
                delta = after["patient_data"] - before["patient_data"]
                if status in (200, 201) and delta > 0:
                    kind = "created"
                    matches = True
                    detail = f"Created {delta} patient_data row(s) via POST /fhir/Patient."
                elif status == 405:
                    kind = "not_implemented"
                    matches = "create" not in live_caps.get("Patient", [])
                    detail = f"POST /fhir/Patient returned HTTP 405 ({_excerpt(body, 120)})."
                elif 400 <= status < 500:
                    kind = "rejected"
                    matches = False
                    detail = (
                        f"POST /fhir/Patient rejected with HTTP {status}: {_excerpt(body, 120)}"
                    )
                else:
                    kind = "error"
                    matches = False
                    detail = f"POST /fhir/Patient failed with HTTP {status}: {_excerpt(body, 120)}"
                return FhirWriteProbeResult(
                    name="patient-create",
                    resource="Patient",
                    method="POST",
                    path="/apis/default/fhir/Patient",
                    http_status=status,
                    outcome_kind=kind,
                    response_excerpt=_excerpt(body),
                    changed_tables=changed_tables,
                    row_summary={"patient_data_delta": delta},
                    matches_advertised_capability=matches,
                    detail=detail,
                )

            results.append(
                _run_single_probe(
                    name="patient-create",
                    resource="Patient",
                    method="POST",
                    path="/apis/default/fhir/Patient",
                    base_url=base,
                    token=token,
                    payload={
                        "resourceType": "Patient",
                        "name": [
                            {
                                "use": "official",
                                "family": "ProbePatient",
                                "given": ["Chartwalker"],
                            }
                        ],
                        "gender": "female",
                        "birthDate": "1980-01-15",
                    },
                    snapshot_fn=_snap_patient,
                    classify_fn=_classify_patient,
                )
            )

            # 2. Positive control: AllergyIntolerance create
            def _snap_allergy() -> dict[str, Any]:
                return {
                    "lists_allergy": _count_rows(
                        "SELECT COUNT(*) AS n FROM lists WHERE type = 'allergy'"
                    )
                }

            def _classify_allergy(
                status: int,
                body: str,
                changed_tables: list[str],
                before: dict[str, Any],
                after: dict[str, Any],
            ) -> FhirWriteProbeResult:
                delta = after["lists_allergy"] - before["lists_allergy"]
                if status in (200, 201) and delta > 0:
                    kind = "created"
                    matches = True
                    detail = f"Created {delta} lists(type='allergy') row(s) for Patient/{pat_uuid}."
                elif status == 405:
                    kind = "not_implemented"
                    matches = "create" not in live_caps.get("AllergyIntolerance", [])
                    detail = "POST /fhir/AllergyIntolerance returned HTTP 405."
                elif 400 <= status < 500:
                    kind = "rejected"
                    matches = False
                    detail = f"Rejected with HTTP {status}: {_excerpt(body, 120)}"
                else:
                    kind = "error"
                    matches = False
                    detail = f"Failed with HTTP {status}: {_excerpt(body, 120)}"
                return FhirWriteProbeResult(
                    name="allergy-create",
                    resource="AllergyIntolerance",
                    method="POST",
                    path="/apis/default/fhir/AllergyIntolerance",
                    http_status=status,
                    outcome_kind=kind,
                    response_excerpt=_excerpt(body),
                    changed_tables=changed_tables,
                    row_summary={"lists_allergy_delta": delta},
                    matches_advertised_capability=matches,
                    detail=detail,
                )

            results.append(
                _run_single_probe(
                    name="allergy-create",
                    resource="AllergyIntolerance",
                    method="POST",
                    path="/apis/default/fhir/AllergyIntolerance",
                    base_url=base,
                    token=token,
                    payload={
                        "resourceType": "AllergyIntolerance",
                        "clinicalStatus": {
                            "coding": [
                                {
                                    "system": "http://terminology.hl7.org/CodeSystem/allergyintolerance-clinical",
                                    "code": "active",
                                    "display": "Active",
                                }
                            ]
                        },
                        "verificationStatus": {
                            "coding": [
                                {
                                    "system": "http://terminology.hl7.org/CodeSystem/allergyintolerance-verification",
                                    "code": "confirmed",
                                    "display": "Confirmed",
                                }
                            ]
                        },
                        "type": "allergy",
                        "category": ["medication"],
                        "criticality": "high",
                        "code": {
                            "coding": [
                                {
                                    "system": "http://www.nlm.nih.gov/research/umls/rxnorm",
                                    "code": "7984",
                                    "display": "Penicillin",
                                }
                            ],
                            "text": "Penicillin",
                        },
                        "patient": {"reference": f"Patient/{pat_uuid}"},
                    },
                    snapshot_fn=_snap_allergy,
                    classify_fn=_classify_allergy,
                )
            )

            # 3. Illusion: Organization (insurance) create
            def _snap_org() -> dict[str, Any]:
                return {
                    "insurance_companies": _count_rows(
                        "SELECT COUNT(*) AS n FROM insurance_companies"
                    ),
                    "facility": _count_rows("SELECT COUNT(*) AS n FROM facility"),
                }

            def _classify_org(
                status: int,
                body: str,
                changed_tables: list[str],
                before: dict[str, Any],
                after: dict[str, Any],
            ) -> FhirWriteProbeResult:
                ins_delta = after["insurance_companies"] - before["insurance_companies"]
                fac_delta = after["facility"] - before["facility"]
                if status >= 500:
                    kind = "error"
                    matches = False
                    detail = f"HTTP {status} error on insurance Organization POST; insurance_companies delta={ins_delta}."
                elif status >= 400:
                    kind = "rejected"
                    matches = False
                    detail = f"HTTP {status} rejected insurance Organization POST; insurance_companies delta={ins_delta}."
                elif ins_delta == 0:
                    kind = "rejected"
                    matches = False
                    if fac_delta > 0:
                        detail = (
                            f"HTTP {status} misrouted type='ins' to facility (+{fac_delta}) with "
                            "insurance_companies delta=0 (case-sensitive 'Ins' check + empty trait)."
                        )
                    else:
                        detail = f"HTTP {status} wrote 0 insurance_companies rows (advertised create illusion)."
                else:
                    kind = "created"
                    matches = True
                    detail = f"Created {ins_delta} insurance_companies row(s)."
                return FhirWriteProbeResult(
                    name="organization-insurance-create",
                    resource="Organization",
                    method="POST",
                    path="/apis/default/fhir/Organization",
                    http_status=status,
                    outcome_kind=kind,
                    response_excerpt=_excerpt(body),
                    changed_tables=changed_tables,
                    row_summary={
                        "insurance_companies_delta": ins_delta,
                        "facility_delta": fac_delta,
                    },
                    matches_advertised_capability=matches,
                    detail=detail,
                )

            results.append(
                _run_single_probe(
                    name="organization-insurance-create",
                    resource="Organization",
                    method="POST",
                    path="/apis/default/fhir/Organization",
                    base_url=base,
                    token=token,
                    payload={
                        "resourceType": "Organization",
                        "active": True,
                        "type": [
                            {
                                "coding": [
                                    {
                                        "system": "http://terminology.hl7.org/CodeSystem/organization-type",
                                        "code": "ins",
                                        "display": "Insurance Company",
                                    }
                                ]
                            }
                        ],
                        "name": "Probe Health Plan",
                    },
                    snapshot_fn=_snap_org,
                    classify_fn=_classify_org,
                )
            )

            # 4. Illusion / forced side effect: Practitioner (non-login specialist) create
            def _snap_practitioner() -> dict[str, Any]:
                rows = sandbox.query("SELECT id, username, lname FROM users ORDER BY id ASC")
                return {
                    "count": len(rows),
                    "max_id": max((int(r["id"]) for r in rows), default=0),
                    "rows": rows,
                }

            def _classify_practitioner(
                status: int,
                body: str,
                changed_tables: list[str],
                before: dict[str, Any],
                after: dict[str, Any],
            ) -> FhirWriteProbeResult:
                delta = after["count"] - before["count"]
                added_rows = [r for r in after["rows"] if int(r["id"]) > int(before["max_id"])]
                usernames = [str(r.get("username") or "") for r in added_rows]
                if status in (200, 201) and delta > 0:
                    if any(u for u in usernames):
                        kind = "forced_side_effect"
                        matches = False
                        detail = (
                            f"Forced generated login username(s) {usernames} in users table; "
                            "cannot add a non-login specialist via FHIR Practitioner."
                        )
                    else:
                        kind = "created"
                        matches = True
                        detail = f"Created {delta} non-login users row(s)."
                elif status >= 500:
                    kind = "error"
                    matches = False
                    detail = f"HTTP {status} error on Practitioner POST: {_excerpt(body, 120)}"
                else:
                    kind = "rejected"
                    matches = False
                    detail = f"HTTP {status} rejected Practitioner POST (users delta={delta})."
                return FhirWriteProbeResult(
                    name="practitioner-specialist-create",
                    resource="Practitioner",
                    method="POST",
                    path="/apis/default/fhir/Practitioner",
                    http_status=status,
                    outcome_kind=kind,
                    response_excerpt=_excerpt(body),
                    changed_tables=changed_tables,
                    row_summary={
                        "users_delta": delta,
                        "generated_usernames": usernames,
                    },
                    matches_advertised_capability=matches,
                    detail=detail,
                )

            results.append(
                _run_single_probe(
                    name="practitioner-specialist-create",
                    resource="Practitioner",
                    method="POST",
                    path="/apis/default/fhir/Practitioner",
                    base_url=base,
                    token=token,
                    payload={
                        "resourceType": "Practitioner",
                        "active": True,
                        "identifier": [
                            {
                                "system": "http://hl7.org/fhir/sid/us-npi",
                                "value": "1234567893",
                            }
                        ],
                        "name": [{"family": "ProbeSpecialist", "given": ["Alex"]}],
                    },
                    snapshot_fn=_snap_practitioner,
                    classify_fn=_classify_practitioner,
                )
            )

            # 5. Illusion: Observation (non-vitals laboratory) create
            def _snap_observation() -> dict[str, Any]:
                return {
                    "procedure_result": _count_rows("SELECT COUNT(*) AS n FROM procedure_result"),
                    "form_vitals": _count_rows("SELECT COUNT(*) AS n FROM form_vitals"),
                }

            def _classify_observation(
                status: int,
                body: str,
                changed_tables: list[str],
                before: dict[str, Any],
                after: dict[str, Any],
            ) -> FhirWriteProbeResult:
                pr_delta = after["procedure_result"] - before["procedure_result"]
                fv_delta = after["form_vitals"] - before["form_vitals"]
                if status == 405 and pr_delta == 0 and fv_delta == 0:
                    kind = "not_implemented"
                    matches = False
                    detail = "HTTP 405 on laboratory Observation POST; 0 rows added."
                elif status >= 500 and pr_delta == 0 and fv_delta == 0:
                    kind = "error"
                    matches = False
                    detail = (
                        f"HTTP {status} server error on laboratory Observation POST; 0 rows added."
                    )
                elif status >= 400 and pr_delta == 0 and fv_delta == 0:
                    kind = "rejected"
                    matches = False
                    detail = (
                        f"HTTP {status} rejected non-vitals laboratory Observation "
                        f"(0 rows added; CapabilityStatement advertises create)."
                    )
                elif status in (200, 201) and (pr_delta > 0 or fv_delta > 0):
                    kind = "created"
                    matches = True
                    detail = f"Created observation rows (procedure_result={pr_delta}, form_vitals={fv_delta})."
                else:
                    kind = "rejected"
                    matches = False
                    detail = f"Unexpected Observation response HTTP {status} (pr={pr_delta}, fv={fv_delta})."
                return FhirWriteProbeResult(
                    name="observation-non-vitals-create",
                    resource="Observation",
                    method="POST",
                    path="/apis/default/fhir/Observation",
                    http_status=status,
                    outcome_kind=kind,
                    response_excerpt=_excerpt(body),
                    changed_tables=changed_tables,
                    row_summary={
                        "procedure_result_delta": pr_delta,
                        "form_vitals_delta": fv_delta,
                    },
                    matches_advertised_capability=matches,
                    detail=detail,
                )

            results.append(
                _run_single_probe(
                    name="observation-non-vitals-create",
                    resource="Observation",
                    method="POST",
                    path="/apis/default/fhir/Observation",
                    base_url=base,
                    token=token,
                    payload={
                        "resourceType": "Observation",
                        "status": "final",
                        "category": [
                            {
                                "coding": [
                                    {
                                        "system": "http://terminology.hl7.org/CodeSystem/observation-category",
                                        "code": "laboratory",
                                        "display": "Laboratory",
                                    }
                                ]
                            }
                        ],
                        "code": {
                            "coding": [
                                {
                                    "system": "http://loinc.org",
                                    "code": "2823-3",
                                    "display": "Potassium [Moles/volume] in Serum or Plasma",
                                }
                            ]
                        },
                        "subject": {"reference": f"Patient/{pat_uuid}"},
                        "effectiveDateTime": "2026-12-01T10:00:00Z",
                        "valueQuantity": {
                            "value": 4.2,
                            "unit": "mmol/L",
                            "system": "http://unitsofmeasure.org",
                            "code": "mmol/L",
                        },
                    },
                    snapshot_fn=_snap_observation,
                    classify_fn=_classify_observation,
                )
            )

            # 6. Gap: Appointment update (PUT) unsupported / create-only
            def _snap_appointment() -> dict[str, Any]:
                return {
                    "count": _count_rows("SELECT COUNT(*) AS n FROM openemr_postcalendar_events"),
                    "cancelled": _count_rows(
                        "SELECT COUNT(*) AS n FROM openemr_postcalendar_events WHERE pc_apptstatus = 'x'"
                    ),
                }

            def _classify_appointment(
                status: int,
                body: str,
                changed_tables: list[str],
                before: dict[str, Any],
                after: dict[str, Any],
            ) -> FhirWriteProbeResult:
                delta = after["count"] - before["count"]
                cancel_delta = after["cancelled"] - before["cancelled"]
                no_db_write = (
                    delta == 0
                    and cancel_delta == 0
                    and "openemr_postcalendar_events" not in changed_tables
                )
                adv_update = "update" in live_caps.get("Appointment", [])
                if status == 405 and no_db_write:
                    kind = "not_implemented"
                    matches = not adv_update
                    detail = "PUT /fhir/Appointment/{uuid} returned HTTP 405 (create-only; 0 rows changed)."
                elif status in (400, 404) and no_db_write:
                    kind = "rejected"
                    matches = not adv_update
                    detail = f"PUT /fhir/Appointment/{{uuid}} returned HTTP {status} (update unsupported; 0 rows changed)."
                elif status >= 500 and no_db_write:
                    kind = "error"
                    matches = False
                    detail = (
                        f"PUT /fhir/Appointment/{{uuid}} failed HTTP {status} (0 rows changed)."
                    )
                elif status in (200, 201) and (
                    cancel_delta != 0 or "openemr_postcalendar_events" in changed_tables
                ):
                    kind = "created"
                    matches = adv_update
                    detail = "Appointment updated via PUT."
                else:
                    kind = "rejected"
                    matches = False
                    detail = f"HTTP {status} with appointment delta={delta}, cancel_delta={cancel_delta}."
                return FhirWriteProbeResult(
                    name="appointment-update",
                    resource="Appointment",
                    method="PUT",
                    path=f"/apis/default/fhir/Appointment/{appt_uuid}",
                    http_status=status,
                    outcome_kind=kind,
                    response_excerpt=_excerpt(body),
                    changed_tables=changed_tables,
                    row_summary={
                        "appointments_delta": delta,
                        "cancelled_delta": cancel_delta,
                    },
                    matches_advertised_capability=matches,
                    detail=detail,
                )

            results.append(
                _run_single_probe(
                    name="appointment-update",
                    resource="Appointment",
                    method="PUT",
                    path=f"/apis/default/fhir/Appointment/{appt_uuid}",
                    base_url=base,
                    token=token,
                    payload={
                        "resourceType": "Appointment",
                        "id": appt_uuid,
                        "status": "cancelled",
                        "participant": [
                            {
                                "actor": {"reference": f"Patient/{pat_uuid}"},
                                "status": "accepted",
                            }
                        ],
                    },
                    snapshot_fn=_snap_appointment,
                    classify_fn=_classify_appointment,
                )
            )

            # 7. Gap: DiagnosticReport create -> HTTP 405 Not Implemented
            def _snap_diag() -> dict[str, Any]:
                return {
                    "procedure_report": _count_rows("SELECT COUNT(*) AS n FROM procedure_report")
                }

            def _classify_diag(
                status: int,
                body: str,
                changed_tables: list[str],
                before: dict[str, Any],
                after: dict[str, Any],
            ) -> FhirWriteProbeResult:
                delta = after["procedure_report"] - before["procedure_report"]
                adv_create = "create" in live_caps.get("DiagnosticReport", [])
                if status == 405 and delta == 0:
                    kind = "not_implemented"
                    matches = not adv_create
                    detail = "POST /fhir/DiagnosticReport returned HTTP 405 Not Implemented (0 rows changed)."
                elif status >= 400 and delta == 0:
                    kind = "rejected" if status < 500 else "error"
                    matches = False
                    detail = f"POST /fhir/DiagnosticReport returned HTTP {status} (0 rows changed)."
                else:
                    kind = "created" if status in (200, 201) and delta > 0 else "error"
                    matches = adv_create and kind == "created"
                    detail = f"HTTP {status} with procedure_report delta={delta}."
                return FhirWriteProbeResult(
                    name="diagnostic-report-create",
                    resource="DiagnosticReport",
                    method="POST",
                    path="/apis/default/fhir/DiagnosticReport",
                    http_status=status,
                    outcome_kind=kind,
                    response_excerpt=_excerpt(body),
                    changed_tables=changed_tables,
                    row_summary={"procedure_report_delta": delta},
                    matches_advertised_capability=matches,
                    detail=detail,
                )

            results.append(
                _run_single_probe(
                    name="diagnostic-report-create",
                    resource="DiagnosticReport",
                    method="POST",
                    path="/apis/default/fhir/DiagnosticReport",
                    base_url=base,
                    token=token,
                    payload={
                        "resourceType": "DiagnosticReport",
                        "status": "final",
                        "code": {
                            "coding": [
                                {
                                    "system": "http://loinc.org",
                                    "code": "24323-8",
                                    "display": "Comprehensive metabolic 2000 panel",
                                }
                            ]
                        },
                        "subject": {"reference": f"Patient/{pat_uuid}"},
                    },
                    snapshot_fn=_snap_diag,
                    classify_fn=_classify_diag,
                )
            )

            # 8. Partial table gap: MedicationRequest create writes prescriptions, leaves lists(medication)=0
            def _snap_medreq() -> dict[str, Any]:
                return {
                    "prescriptions": _count_rows("SELECT COUNT(*) AS n FROM prescriptions"),
                    "lists_medication": _count_rows(
                        "SELECT COUNT(*) AS n FROM lists WHERE type = 'medication'"
                    ),
                }

            def _classify_medreq(
                status: int,
                body: str,
                changed_tables: list[str],
                before: dict[str, Any],
                after: dict[str, Any],
            ) -> FhirWriteProbeResult:
                rx_delta = after["prescriptions"] - before["prescriptions"]
                list_delta = after["lists_medication"] - before["lists_medication"]
                if status in (200, 201) and rx_delta > 0 and list_delta == 0:
                    kind = "partial_table_gap"
                    matches = False
                    detail = (
                        f"HTTP {status} wrote {rx_delta} prescriptions row(s) while "
                        "lists(type='medication') delta=0 (dashboard med list unupdated)."
                    )
                elif status in (200, 201) and rx_delta > 0 and list_delta > 0:
                    kind = "created"
                    matches = True
                    detail = f"Created prescriptions (+{rx_delta}) and lists(medication) (+{list_delta})."
                elif status == 405:
                    kind = "not_implemented"
                    matches = False
                    detail = f"HTTP 405 on MedicationRequest POST: {_excerpt(body, 120)}"
                elif 400 <= status < 500:
                    kind = "rejected"
                    matches = False
                    detail = f"HTTP {status} rejected MedicationRequest POST: {_excerpt(body, 120)}"
                else:
                    kind = "error"
                    matches = False
                    detail = f"HTTP {status} error on MedicationRequest POST: {_excerpt(body, 120)}"
                return FhirWriteProbeResult(
                    name="medication-request-create",
                    resource="MedicationRequest",
                    method="POST",
                    path="/apis/default/fhir/MedicationRequest",
                    http_status=status,
                    outcome_kind=kind,
                    response_excerpt=_excerpt(body),
                    changed_tables=changed_tables,
                    row_summary={
                        "prescriptions_delta": rx_delta,
                        "lists_medication_delta": list_delta,
                    },
                    matches_advertised_capability=matches,
                    detail=detail,
                )

            med_payload: dict[str, Any] = {
                "resourceType": "MedicationRequest",
                "status": "active",
                "intent": "order",
                "medicationCodeableConcept": {
                    "coding": [
                        {
                            "system": "http://www.nlm.nih.gov/research/umls/rxnorm",
                            "code": "723",
                            "display": "Amoxicillin 500 MG Oral Capsule",
                        }
                    ],
                    "text": "Amoxicillin 500 MG Oral Capsule",
                },
                "subject": {"reference": f"Patient/{pat_uuid}"},
                "authoredOn": "2026-12-01T10:00:00Z",
                "dosageInstruction": [{"text": "Take 1 capsule by mouth every 8 hours for 7 days"}],
                "dispenseRequest": {"quantity": {"value": 21}},
            }
            if user_uuid:
                med_payload["requester"] = {"reference": f"Practitioner/{user_uuid}"}

            results.append(
                _run_single_probe(
                    name="medication-request-create",
                    resource="MedicationRequest",
                    method="POST",
                    path="/apis/default/fhir/MedicationRequest",
                    base_url=base,
                    token=token,
                    payload=med_payload,
                    snapshot_fn=_snap_medreq,
                    classify_fn=_classify_medreq,
                )
            )

            positive_controls_ok = sum(
                1
                for r in results
                if r.name in _POSITIVE_CONTROL_NAMES and r.outcome_kind == "created"
            )
            gaps_or_illusions_proven = sum(
                1 for r in results if r.name in _GAP_PROBE_NAMES and r.outcome_kind != "created"
            )

            return {
                "openemr_version": "8.5.0",
                "token_acquired": True,
                "oauth": oauth_meta,
                "probes": [asdict(r) for r in results],
                "summary": {
                    "total": len(results),
                    "positive_controls_ok": positive_controls_ok,
                    "gaps_or_illusions_proven": gaps_or_illusions_proven,
                },
            }
        finally:
            try:
                sandbox.reset()
            finally:
                restore_drive_keys()


def _md_cell(value: Any) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def render_probe_markdown(payload: dict[str, Any]) -> str:
    """Render a Markdown summary table of live FHIR R4 write probe results."""
    version = payload.get("openemr_version", "unknown")
    token_acquired = bool(payload.get("token_acquired"))
    summary = payload.get("summary") or {}
    probes = payload.get("probes") or []

    lines = [
        f"## Live FHIR R4 Write Probes (OpenEMR {version})",
        "",
        f"- **OAuth2 token acquired**: `{token_acquired}`",
        (
            f"- **Summary**: `{summary.get('total', len(probes))}` probes, "
            f"`{summary.get('positive_controls_ok', 0)}` positive controls created, "
            f"`{summary.get('gaps_or_illusions_proven', 0)}` gaps/illusions proven"
        ),
        "",
        "| Probe | Request | HTTP | Changed Tables | Outcome | Advertised Match | Detail |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for p in probes:
        req = f"`{p.get('method', '')} {p.get('path', '')}`"
        tables = ", ".join(p.get("changed_tables") or []) or "(none)"
        adv = "yes" if p.get("matches_advertised_capability") else "no"
        lines.append(
            f"| `{_md_cell(p.get('name', ''))}` | {_md_cell(req)} | "
            f"{_md_cell(p.get('http_status', ''))} | {_md_cell(tables)} | "
            f"`{_md_cell(p.get('outcome_kind', ''))}` | {adv} | {_md_cell(p.get('detail', ''))} |"
        )
    lines.append("")
    return "\n".join(lines)
