"""Offline unit tests for chartwalker.fhir_probe (no Docker or MariaDB required)."""

from __future__ import annotations

import io
import json
import urllib.error
import uuid
from contextlib import contextmanager
from typing import Any, Self

import pytest

from chartwalker import fhir_probe, sandbox, state


class _FakeHTTPResponse:
    def __init__(self, status: int, body: str) -> None:
        self.status = status
        self._body = body.encode("utf-8")

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        return None


def test_assert_local_rejects_non_localhost():
    with pytest.raises(RuntimeError, match="local sandbox"):
        fhir_probe._http_request("GET", "https://example.com/fhir/Patient")

    with pytest.raises(RuntimeError, match="local sandbox"):
        fhir_probe._enable_local_fhir_and_get_token("https://evil.invalid:8300")

    with pytest.raises(RuntimeError, match="local sandbox"):
        fhir_probe.run_live_fhir_write_probes("http://10.0.0.5:8300")


def test_http_request_handles_2xx_and_http_error(monkeypatch):
    seen: list[tuple[str, str, bytes | None, dict[str, str]]] = []

    def fake_urlopen(req, *, timeout: float = 5.0):
        del timeout
        headers = {k.lower(): v for k, v in req.header_items()}
        seen.append((req.get_method(), req.full_url, req.data, headers))
        if req.full_url.endswith("/ok"):
            return _FakeHTTPResponse(201, '{"id": "123"}')
        raise urllib.error.HTTPError(
            req.full_url,
            405,
            "Method Not Allowed",
            hdrs=None,  # type: ignore[arg-type]
            fp=io.BytesIO(b'{"issue":[{"code":"not-supported"}]}'),
        )

    monkeypatch.setattr(sandbox, "local_urlopen", fake_urlopen)

    st_ok, body_ok = fhir_probe._http_request(
        "POST",
        "http://127.0.0.1:8300/ok",
        json_body={"resourceType": "Patient"},
    )
    assert st_ok == 201
    assert json.loads(body_ok) == {"id": "123"}
    assert seen[0][0] == "POST"
    assert seen[0][3]["content-type"] == "application/json"

    st_err, body_err = fhir_probe._http_request(
        "POST",
        "http://localhost:8300/fail",
        form_data={"grant_type": "password"},
    )
    assert st_err == 405
    assert "not-supported" in body_err
    assert seen[1][3]["content-type"] == "application/x-www-form-urlencoded"
    assert seen[1][2] == b"grant_type=password"

    with pytest.raises(ValueError, match="at most one"):
        fhir_probe._http_request(
            "POST",
            "http://127.0.0.1:8300/ok",
            json_body={},
            form_data={},
        )


def test_compute_fhir_scopes_v1_v2_and_fallback():
    v2_scopes = fhir_probe._compute_fhir_scopes(
        [
            "openid",
            "api:fhir",
            "user/Patient.cruds",
            "user/AllergyIntolerance.c",
            "user/AllergyIntolerance.r",
            "user/Observation.u",
            "user/DiagnosticReport.rs",
            "user/MedicationRequest.cud",
        ]
    ).split()
    assert v2_scopes == [
        "openid",
        "api:fhir",
        "user/Patient.cruds",
        "user/AllergyIntolerance.c",
        "user/AllergyIntolerance.r",
        "user/Observation.u",
        "user/DiagnosticReport.rs",
        "user/MedicationRequest.cud",
    ]

    v1_scopes = fhir_probe._compute_fhir_scopes(
        [
            "openid",
            "user/Patient.read",
            "user/Patient.write",
            "user/Appointment.write",
        ]
    ).split()
    assert v1_scopes == [
        "openid",
        "user/Patient.write",
        "user/Patient.read",
        "user/Appointment.write",
    ]

    fallback_scopes = fhir_probe._compute_fhir_scopes(None).split()
    assert "openid" in fallback_scopes
    assert "api:fhir" in fallback_scopes
    for res in fhir_probe._PROBE_RESOURCES:
        assert f"user/{res}.cruds" in fallback_scopes


def test_enable_local_fhir_and_get_token_flow_and_failures(monkeypatch):
    sql_calls: list[tuple[str, tuple[Any, ...]]] = []

    def fake_query(sql: str, args: tuple[Any, ...] = ()):
        sql_calls.append((sql, args))
        return []

    monkeypatch.setattr(sandbox, "query", fake_query)

    def fake_http(method: str, url: str, **kwargs):
        del kwargs
        if url.endswith("/.well-known/smart-configuration") and method == "GET":
            return (
                200,
                json.dumps(
                    {
                        "registration_endpoint": "http://127.0.0.1:8300/oauth2/default/registration",
                        "token_endpoint": "http://127.0.0.1:8300/oauth2/default/token",
                        "scopes_supported": [
                            "openid",
                            "api:fhir",
                            "user/Patient.write",
                            "user/Patient.read",
                        ],
                    }
                ),
            )
        if url.endswith("/registration") and method == "POST":
            return (
                201,
                json.dumps(
                    {
                        "client_id": "cid-1",
                        "client_secret": "csec-1",
                        "grant_types": ["authorization_code"],
                    }
                ),
            )
        if url.endswith("/token") and method == "POST":
            return 200, json.dumps({"access_token": "tok-abc", "token_type": "Bearer"})
        raise AssertionError(f"Unexpected HTTP call: {method} {url}")

    monkeypatch.setattr(fhir_probe, "_http_request", fake_http)

    token, meta = fhir_probe._enable_local_fhir_and_get_token("http://127.0.0.1:8300")
    assert token == "tok-abc"
    assert meta["client_id"] == "cid-1"
    assert meta["scope"] == "openid api:fhir user/Patient.write user/Patient.read"
    assert len(sql_calls) == 5  # 4 globals + 1 oauth_clients password grant update
    assert "oauth_clients" in sql_calls[-1][0]

    # Registration failure raises clear RuntimeError
    def fail_reg_http(method: str, url: str, **kwargs):
        del kwargs
        if method == "GET":
            return 404, "not found"
        return 400, '{"error":"invalid_client_metadata"}'

    monkeypatch.setattr(fhir_probe, "_http_request", fail_reg_http)
    with pytest.raises(RuntimeError, match="client registration failed"):
        fhir_probe._enable_local_fhir_and_get_token("http://127.0.0.1:8300")


def test_run_live_probes_resets_in_finally_on_failure(monkeypatch):
    events: list[str] = []

    @contextmanager
    def fake_lock():
        events.append("lock_enter")
        try:
            yield
        finally:
            events.append("lock_exit")

    def fake_reset(*, full: bool = False):
        del full
        events.append("reset")

    def boom_token(base_url: str):
        del base_url
        raise RuntimeError("boom")

    def fake_prepare_keys():
        events.append("prepare_keys")
        return lambda: events.append("restore_keys")

    monkeypatch.setattr(sandbox, "sandbox_lock", fake_lock)
    monkeypatch.setattr(sandbox, "reset", fake_reset)
    monkeypatch.setattr(fhir_probe, "_prepare_drive_keys_if_db_empty", fake_prepare_keys)
    monkeypatch.setattr(fhir_probe, "_enable_local_fhir_and_get_token", boom_token)

    with pytest.raises(RuntimeError, match="boom"):
        fhir_probe.run_live_fhir_write_probes("http://127.0.0.1:8300")

    assert events == ["lock_enter", "reset", "prepare_keys", "reset", "restore_keys", "lock_exit"]


def test_run_live_probes_classifications_and_markdown(monkeypatch):
    pat_uuid = uuid.UUID("11111111-1111-4111-8111-111111111111").bytes
    appt_uuid_obj = uuid.UUID("22222222-2222-4222-8222-222222222222")
    user_uuid = uuid.UUID("33333333-3333-4333-8333-333333333333").bytes

    db_state = {
        "patient_data": 50,
        "lists_allergy": 10,
        "insurance_companies": 3,
        "facility": 1,
        "users": [{"id": 1, "username": "admin", "lname": "Administrator"}],
        "procedure_result": 200,
        "form_vitals": 20,
        "appointments": 8,
        "cancelled": 0,
        "procedure_report": 50,
        "prescriptions": 100,
        "lists_medication": 40,
        "tick": 0,
    }

    @contextmanager
    def fake_lock():
        yield

    monkeypatch.setattr(sandbox, "sandbox_lock", fake_lock)
    monkeypatch.setattr(sandbox, "reset", lambda *, full=False: None)
    monkeypatch.setattr(
        fhir_probe,
        "_enable_local_fhir_and_get_token",
        lambda base_url: ("tok-xyz", {"client_id": "cid", "scope": "openid api:fhir"}),
    )

    def fake_checksums() -> dict[str, int]:
        # Include a noise table changing every call to verify filtering
        db_state["tick"] += 1
        return {
            "log": db_state["tick"],
            "patient_data": db_state["patient_data"],
            "lists": db_state["lists_allergy"] + db_state["lists_medication"],
            "insurance_companies": db_state["insurance_companies"],
            "facility": db_state["facility"],
            "users": len(db_state["users"]),
            "procedure_result": db_state["procedure_result"],
            "form_vitals": db_state["form_vitals"],
            "openemr_postcalendar_events": db_state["appointments"] + db_state["cancelled"],
            "procedure_report": db_state["procedure_report"],
            "prescriptions": db_state["prescriptions"],
        }

    monkeypatch.setattr(state, "capture_checksums", fake_checksums)

    def fake_query(sql: str, args: tuple[Any, ...] = ()):
        del args
        sql_l = " ".join(sql.lower().split())
        if "count(*) as n from openemr.`keys`" in sql_l:
            return [{"n": 1}]
        if "from patient_data where pid = 1" in sql_l:
            return [{"pid": 1, "uuid": pat_uuid}]
        if "from openemr_postcalendar_events where uuid" in sql_l:
            return [{"pc_eid": 7, "uuid": appt_uuid_obj.bytes}]
        if "from users where username" in sql_l:
            return [{"id": 1, "uuid": user_uuid}]
        if "count(*) as n from patient_data" in sql_l:
            return [{"n": db_state["patient_data"]}]
        if "count(*) as n from lists where type = 'allergy'" in sql_l:
            return [{"n": db_state["lists_allergy"]}]
        if "count(*) as n from insurance_companies" in sql_l:
            return [{"n": db_state["insurance_companies"]}]
        if "count(*) as n from facility" in sql_l:
            return [{"n": db_state["facility"]}]
        if "select id, username, lname from users" in sql_l:
            return [dict(r) for r in db_state["users"]]
        if "count(*) as n from procedure_result" in sql_l:
            return [{"n": db_state["procedure_result"]}]
        if "count(*) as n from form_vitals" in sql_l:
            return [{"n": db_state["form_vitals"]}]
        if "from openemr_postcalendar_events where pc_apptstatus" in sql_l:
            return [{"n": db_state["cancelled"]}]
        if "count(*) as n from openemr_postcalendar_events" in sql_l:
            return [{"n": db_state["appointments"]}]
        if "count(*) as n from procedure_report" in sql_l:
            return [{"n": db_state["procedure_report"]}]
        if "count(*) as n from prescriptions" in sql_l:
            return [{"n": db_state["prescriptions"]}]
        if "count(*) as n from lists where type = 'medication'" in sql_l:
            return [{"n": db_state["lists_medication"]}]
        raise AssertionError(f"Unexpected SQL: {sql}")

    monkeypatch.setattr(sandbox, "query", fake_query)

    def fake_http(method: str, url: str, **kwargs):
        del kwargs
        if method == "GET" and url.endswith("/apis/default/fhir/metadata"):
            return (
                200,
                json.dumps(
                    {
                        "resourceType": "CapabilityStatement",
                        "rest": [
                            {
                                "resource": [
                                    {"type": "Patient", "interaction": [{"code": "create"}]},
                                    {
                                        "type": "AllergyIntolerance",
                                        "interaction": [{"code": "create"}],
                                    },
                                    {"type": "Organization", "interaction": [{"code": "create"}]},
                                    {"type": "Practitioner", "interaction": [{"code": "create"}]},
                                    {"type": "Observation", "interaction": [{"code": "create"}]},
                                    {"type": "Appointment", "interaction": [{"code": "create"}]},
                                    {
                                        "type": "DiagnosticReport",
                                        "interaction": [{"code": "read"}],
                                    },
                                    {
                                        "type": "MedicationRequest",
                                        "interaction": [{"code": "create"}],
                                    },
                                ]
                            }
                        ],
                    }
                ),
            )
        if method == "POST" and url.endswith("/fhir/Patient"):
            db_state["patient_data"] += 1
            return 201, '{"id": "new-pat"}'
        if method == "POST" and url.endswith("/fhir/AllergyIntolerance"):
            db_state["lists_allergy"] += 1
            return 201, '{"id": "new-allergy"}'
        if method == "POST" and url.endswith("/fhir/Organization"):
            return 422, '{"issue":[{"diagnostics":"Empty trait"}]}'
        if method == "POST" and url.endswith("/fhir/Practitioner"):
            db_state["users"].append(
                {
                    "id": 2,
                    "username": "ProbeSpecialistAlex675f",
                    "lname": "ProbeSpecialist",
                }
            )
            return 201, '{"id": "new-prac"}'
        if method == "POST" and url.endswith("/fhir/Observation"):
            return 422, '{"issue":[{"diagnostics":"Observation.code laboratory rejected"}]}'
        if method == "PUT" and f"/fhir/Appointment/{appt_uuid_obj}" in url:
            return 405, '{"issue":[{"code":"not-supported"}]}'
        if method == "POST" and url.endswith("/fhir/DiagnosticReport"):
            return 405, '{"issue":[{"code":"not-supported"}]}'
        if method == "POST" and url.endswith("/fhir/MedicationRequest"):
            db_state["prescriptions"] += 1
            return 201, '{"id": "new-rx"}'
        raise AssertionError(f"Unexpected HTTP call: {method} {url}")

    monkeypatch.setattr(fhir_probe, "_http_request", fake_http)

    payload = fhir_probe.run_live_fhir_write_probes("http://127.0.0.1:8300")
    assert payload["openemr_version"] == "8.5.0"
    assert payload["token_acquired"] is True
    assert payload["summary"] == {
        "total": 8,
        "positive_controls_ok": 2,
        "gaps_or_illusions_proven": 6,
    }

    by_name = {p["name"]: p for p in payload["probes"]}
    assert by_name["patient-create"]["outcome_kind"] == "created"
    assert by_name["patient-create"]["changed_tables"] == ["patient_data"]
    assert by_name["allergy-create"]["outcome_kind"] == "created"
    assert by_name["allergy-create"]["changed_tables"] == ["lists"]
    assert by_name["organization-insurance-create"]["outcome_kind"] == "rejected"
    assert by_name["organization-insurance-create"]["matches_advertised_capability"] is False
    assert by_name["practitioner-specialist-create"]["outcome_kind"] == "forced_side_effect"
    assert by_name["practitioner-specialist-create"]["row_summary"]["generated_usernames"] == [
        "ProbeSpecialistAlex675f"
    ]
    assert by_name["observation-non-vitals-create"]["outcome_kind"] == "rejected"
    assert by_name["appointment-update"]["outcome_kind"] == "not_implemented"
    assert by_name["diagnostic-report-create"]["outcome_kind"] == "not_implemented"
    assert by_name["medication-request-create"]["outcome_kind"] == "partial_table_gap"
    assert by_name["medication-request-create"]["row_summary"] == {
        "prescriptions_delta": 1,
        "lists_medication_delta": 0,
    }
    assert all("log" not in p["changed_tables"] for p in payload["probes"])

    md = fhir_probe.render_probe_markdown(payload)
    assert "## Live FHIR R4 Write Probes (OpenEMR 8.5.0)" in md
    assert "`2` positive controls created, `6` gaps/illusions proven" in md
    assert "| `patient-create` |" in md
    assert "| `practitioner-specialist-create` |" in md
    assert "| `medication-request-create` |" in md
    assert "(none)" in md


def test_probe_error_and_misroute_and_markdown_escaping(monkeypatch):
    pat_uuid = uuid.UUID("11111111-1111-4111-8111-111111111111").bytes

    @contextmanager
    def fake_lock():
        yield

    monkeypatch.setattr(sandbox, "sandbox_lock", fake_lock)
    monkeypatch.setattr(sandbox, "reset", lambda *, full=False: None)
    monkeypatch.setattr(
        fhir_probe,
        "_enable_local_fhir_and_get_token",
        lambda base_url: ("tok", {}),
    )

    fac_count = {"n": 1}

    def fake_checksums() -> dict[str, int]:
        return {"facility": fac_count["n"]}

    monkeypatch.setattr(state, "capture_checksums", fake_checksums)

    def fake_query(sql: str, args: tuple[Any, ...] = ()):
        del args
        sql_l = " ".join(sql.lower().split())
        if "count(*) as n from openemr.`keys`" in sql_l:
            return [{"n": 1}]
        if "from patient_data where pid = 1" in sql_l:
            return [{"pid": 1, "uuid": pat_uuid}]
        if "from openemr_postcalendar_events where uuid" in sql_l:
            return []
        if "from users where username" in sql_l:
            return []
        if "select id, username, lname from users" in sql_l:
            return [{"id": 1, "username": "admin", "lname": "Admin"}]
        if "count(*) as n from facility" in sql_l:
            return [{"n": fac_count["n"]}]
        return [{"n": 0}]

    monkeypatch.setattr(sandbox, "query", fake_query)

    def fake_http(method: str, url: str, **kwargs):
        del kwargs
        if method == "GET":
            return 200, json.dumps({"rest": [{"resource": []}]})
        if url.endswith("/fhir/Organization"):
            fac_count["n"] += 1
            return 201, '{"id": "fac-1"}'
        if url.endswith("/fhir/Observation"):
            return 500, "Internal|Error\nLine2"
        if "/fhir/Appointment/" in url:
            return 404, "Not found"
        return 500, "Server error"

    monkeypatch.setattr(fhir_probe, "_http_request", fake_http)

    payload = fhir_probe.run_live_fhir_write_probes("http://127.0.0.1:8300")
    by_name = {p["name"]: p for p in payload["probes"]}
    assert by_name["organization-insurance-create"]["outcome_kind"] == "rejected"
    assert by_name["organization-insurance-create"]["row_summary"] == {
        "insurance_companies_delta": 0,
        "facility_delta": 1,
    }
    assert "misrouted" in by_name["organization-insurance-create"]["detail"]
    assert by_name["observation-non-vitals-create"]["outcome_kind"] == "error"
    assert by_name["appointment-update"]["outcome_kind"] == "rejected"
    assert by_name["appointment-update"]["matches_advertised_capability"] is True
    assert payload["summary"]["positive_controls_ok"] == 0
    assert payload["summary"]["gaps_or_illusions_proven"] == 6

    md = fhir_probe.render_probe_markdown(
        {
            "openemr_version": "8.5.0",
            "token_acquired": True,
            "summary": {"total": 1, "positive_controls_ok": 0, "gaps_or_illusions_proven": 1},
            "probes": [
                {
                    "name": "p|1",
                    "method": "POST",
                    "path": "/x",
                    "http_status": 500,
                    "changed_tables": [],
                    "outcome_kind": "error",
                    "matches_advertised_capability": False,
                    "detail": "bad|pipe\nnewline",
                }
            ],
        }
    )
    assert "p\\|1" in md
    assert "bad\\|pipe newline" in md


def test_prepare_drive_keys_if_db_empty_backs_up_and_restores(monkeypatch):
    docker_calls: list[tuple[list[str], dict[str, Any]]] = []

    monkeypatch.setattr(sandbox, "query", lambda _sql, _args=(): [{"n": 0}])
    monkeypatch.setattr(
        fhir_probe.subprocess,
        "run",
        lambda cmd, **kwargs: docker_calls.append((list(cmd), dict(kwargs))),
    )

    restore = fhir_probe._prepare_drive_keys_if_db_empty()
    assert len(docker_calls) == 1
    cmd0, kw0 = docker_calls[0]
    assert cmd0[:4] == ["docker", "exec", sandbox.OPENEMR_CONTAINER, "sh"]
    assert cmd0[4] == "-c"
    assert (
        "/var/www/localhost/htdocs/openemr/sites/default/documents/logs_and_misc/methods" in cmd0[5]
    )
    assert "/tmp/cw-methods-bak" in cmd0[5]
    assert "seven*" in cmd0[5]
    assert "mv " in cmd0[5]
    assert kw0["check"] is True

    restore()
    assert len(docker_calls) == 2
    cmd1, kw1 = docker_calls[1]
    assert cmd1[:4] == ["docker", "exec", sandbox.OPENEMR_CONTAINER, "sh"]
    assert cmd1[4] == "-c"
    assert "/tmp/cw-methods-bak" in cmd1[5]
    assert "rm -f" in cmd1[5]
    assert "mv " in cmd1[5]
    assert kw1["check"] is True


def test_prepare_drive_keys_noop_when_db_has_keys(monkeypatch):
    docker_calls: list[Any] = []

    monkeypatch.setattr(sandbox, "query", lambda _sql, _args=(): [{"n": 2}])
    monkeypatch.setattr(
        fhir_probe.subprocess,
        "run",
        lambda *args, **kwargs: docker_calls.append((args, kwargs)),
    )

    restore = fhir_probe._prepare_drive_keys_if_db_empty()
    assert docker_calls == []
    restore()
    assert docker_calls == []
