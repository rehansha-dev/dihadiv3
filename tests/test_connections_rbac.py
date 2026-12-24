"""Stage 2 tests: Guest isolation, server-side RBAC, connections, revocation, and audit logs."""

import os
import re
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app


@pytest.fixture()
def app_instance(tmp_path):
    db_file = tmp_path / "rbac_dihadi.db"
    flask_app = create_app(str(db_file))
    flask_app.config["TESTING"] = True
    return flask_app


def _register(app_instance, phone, role, name, pin="1234", extra=None):
    c = app_instance.test_client()
    payload = {"phone": phone, "pin": pin, "name": name, "role": role}
    if extra:
        payload.update(extra)
    res = c.post("/api/auth/register", json=payload)
    assert res.status_code == 201
    data = res.get_json()
    return c, data["user"], {"X-CSRF-Token": data["csrf_token"]}


def _connect(worker_client, w_hdr, emp_client, e_hdr, emp_code):
    req = worker_client.post(
        "/api/connections/request",
        json={"employer_code": emp_code},
        headers=w_hdr,
    )
    assert req.status_code == 201
    conn_id = req.get_json()["connection"]["id"]
    resp = emp_client.post(
        f"/api/connections/{conn_id}/respond",
        json={"decision": "approved"},
        headers=e_hdr,
    )
    assert resp.status_code == 200
    return conn_id


def test_guest_read_only_and_real_data_isolation(app_instance):
    wc, _w, w_hdr = _register(app_instance, "9800001001", "worker", "RealWorker")
    ec, e_user, e_hdr = _register(app_instance, "9800001002", "employer", "RealEmployer")
    _connect(wc, w_hdr, ec, e_hdr, e_user["identity_code"])

    create = wc.post(
        "/api/entries",
        json={"employer_code": e_user["identity_code"], "hours": 8, "amount": 950, "work_description": "Private job"},
        headers=w_hdr,
    )
    assert create.status_code == 201
    real_entry_id = create.get_json()["entry"]["id"]

    guest = app_instance.test_client()
    # Guest reads ONLY the 3 seeded demo rows, never real worker data
    guest_entries = guest.get("/api/entries").get_json()["entries"]
    assert len(guest_entries) == 3
    assert all(e["is_demo"] is True for e in guest_entries)
    assert all(e["id"] != real_entry_id for e in guest_entries)

    guest_stats = guest.get("/api/stats").get_json()
    assert guest_stats == {"days_logged": 3, "confirmed_count": 2, "unpaid_total": 600, "score": 22}

    # Guest cannot mutate or access protected connection/audit/resolution endpoints
    for method, url, body in [
        ("POST", "/api/entries", {"employer_code": e_user["identity_code"], "hours": 8, "amount": 700}),
        ("POST", "/api/entries/1/status", {"status": "confirmed"}),
        ("POST", f"/api/entries/{real_entry_id}/status", {"status": "confirmed"}),
        ("GET", "/api/connections", None),
        ("GET", f"/api/connections/lookup?code={e_user['identity_code']}", None),
        ("POST", "/api/connections/request", {"employer_code": e_user["identity_code"]}),
        ("POST", "/api/connections/1/respond", {"decision": "approved"}),
        ("POST", "/api/connections/1/disconnect", {}),
        ("POST", "/api/employers/resolve", {"query": "RealEmployer"}),
        ("GET", "/api/audit", None),
    ]:
        res = guest.open(url, method=method, json=body)
        assert res.status_code == 401, f"Guest {method} {url} returned {res.status_code}"
        assert res.get_json().get("auth_required") is True


def test_never_trust_client_supplied_ids_roles_or_demo_flags(app_instance):
    wc, w_user, w_hdr = _register(
        app_instance,
        "9800001003",
        "worker",
        "TrustedName",
        extra={
            "is_demo": True,
            "verification_status": "identity_verified",
            "identity_code": "WRK-SPOOFED1",
            "id": 9999,
        },
    )
    assert w_user["is_demo"] is False
    assert w_user["verification_status"] == "registered"
    assert w_user["identity_code"] != "WRK-SPOOFED1"
    assert re.fullmatch(r"WRK-[A-Z0-9]{8}", w_user["identity_code"])

    # Identity code cannot be used as an authentication credential
    anon = app_instance.test_client()
    assert (
        anon.post(
            "/api/auth/login",
            json={"phone": w_user["identity_code"], "pin": "1234"},
        ).status_code
        == 400
    )

    ec, e_user, e_hdr = _register(app_instance, "9800001004", "employer", "TrueBoss")
    _connect(wc, w_hdr, ec, e_hdr, e_user["identity_code"])

    # Client-supplied worker_id / employer / is_demo in POST /api/entries must be ignored
    res = wc.post(
        "/api/entries",
        json={
            "employer_code": e_user["identity_code"],
            "employer": "SpoofedEmployer",
            "worker_id": 999,
            "employer_id": 999,
            "is_demo": True,
            "hours": 8,
            "amount": 750,
        },
        headers=w_hdr,
    )
    assert res.status_code == 201
    entry = res.get_json()["entry"]
    assert entry["employer"] == "TrueBoss"
    assert entry["worker_name"] == "TrustedName"
    assert entry["is_demo"] is False


def test_role_boundaries_and_cross_account_isolation(app_instance):
    w1c, w1, w1_hdr = _register(app_instance, "9800001011", "worker", "WorkerOne")
    w2c, w2, w2_hdr = _register(app_instance, "9800001012", "worker", "WorkerTwo")
    e1c, e1, e1_hdr = _register(app_instance, "9800001013", "employer", "EmployerOne")
    e2c, e2, e2_hdr = _register(app_instance, "9800001014", "employer", "EmployerTwo")

    _connect(w1c, w1_hdr, e1c, e1_hdr, e1["identity_code"])
    _connect(w2c, w2_hdr, e2c, e2_hdr, e2["identity_code"])

    # Employer cannot call worker-only endpoints
    assert e1c.post(
        "/api/entries",
        json={"employer_code": e1["identity_code"], "hours": 8, "amount": 700},
        headers=e1_hdr,
    ).status_code == 403
    assert e1c.get(f"/api/connections/lookup?code={e2['identity_code']}").status_code == 403
    assert e1c.post("/api/connections/request", json={"employer_code": e2["identity_code"]}, headers=e1_hdr).status_code == 403
    assert e1c.post("/api/employers/resolve", json={"query": "EmployerTwo"}, headers=e1_hdr).status_code == 403

    # Worker 1 logs an entry for Employer 1
    e_res = w1c.post(
        "/api/entries",
        json={"employer_code": e1["identity_code"], "hours": 8, "amount": 800, "work_description": "Plastering"},
        headers=w1_hdr,
    )
    assert e_res.status_code == 201
    entry_id = e_res.get_json()["entry"]["id"]

    # Worker 1 cannot confirm, dispute, or mark paid their own work
    for forbidden_status in ("confirmed", "disputed", "paid"):
        self_res = w1c.post(
            f"/api/entries/{entry_id}/status",
            json={"status": forbidden_status},
            headers=w1_hdr,
        )
        assert self_res.status_code == 403

    # Worker 2 and Employer 2 cannot see or modify Worker 1's entry
    assert w2c.get("/api/entries").get_json()["entries"] == []
    assert e2c.get("/api/entries").get_json()["entries"] == []
    assert w2c.post(f"/api/entries/{entry_id}/status", json={"status": "pending"}, headers=w2_hdr).status_code == 403
    assert e2c.post(f"/api/entries/{entry_id}/status", json={"status": "confirmed"}, headers=e2_hdr).status_code == 403

    # Worker 1 cannot log work for Employer 2 (not connected)
    unlinked = w1c.post(
        "/api/entries",
        json={"employer_code": e2["identity_code"], "hours": 8, "amount": 800},
        headers=w1_hdr,
    )
    assert unlinked.status_code == 403


def test_connection_lifecycle_revocation_and_historical_access_policy(app_instance):
    wc, w_user, w_hdr = _register(app_instance, "9800001021", "worker", "Asha")
    ec, e_user, e_hdr = _register(app_instance, "9800001022", "employer", "VermaSite")

    # Lookup returns minimal public identity only (never phone or sequential ID)
    lookup = wc.get(f"/api/connections/lookup?code={e_user['identity_code']}")
    assert lookup.status_code == 200
    emp_info = lookup.get_json()["employer"]
    assert emp_info["identity_code"] == e_user["identity_code"]
    assert emp_info["name"] == "VermaSite"
    assert emp_info["verification_status"] == "registered"
    assert "phone" not in emp_info
    assert "id" not in emp_info

    # Worker requests connection; worker cannot approve own request
    req1 = wc.post(
        "/api/connections/request",
        json={"employer_code": e_user["identity_code"]},
        headers=w_hdr,
    )
    assert req1.status_code == 201
    c1_id = req1.get_json()["connection"]["id"]
    assert wc.post(
        f"/api/connections/{c1_id}/respond",
        json={"decision": "approved"},
        headers=w_hdr,
    ).status_code == 403

    # Pending connection does not allow logging work
    assert (
        wc.post(
            "/api/entries",
            json={"employer_code": e_user["identity_code"], "hours": 8, "amount": 700},
            headers=w_hdr,
        ).status_code
        == 403
    )

    # Employer rejects first request -> still cannot log work
    rej = ec.post(f"/api/connections/{c1_id}/respond", json={"decision": "rejected"}, headers=e_hdr)
    assert rej.status_code == 200
    assert rej.get_json()["connection"]["status"] == "rejected"

    # Worker re-requests -> Employer approves
    c2_id = _connect(wc, w_hdr, ec, e_hdr, e_user["identity_code"])
    entry_res = wc.post(
        "/api/entries",
        json={"employer_code": e_user["identity_code"], "hours": 8, "amount": 700, "work_description": "Brickwork"},
        headers=w_hdr,
    )
    assert entry_res.status_code == 201
    entry_id = entry_res.get_json()["entry"]["id"]

    # Employer confirms
    assert ec.post(f"/api/entries/{entry_id}/status", json={"status": "confirmed"}, headers=e_hdr).status_code == 200

    # Employer (or worker) disconnects active connection
    disc = ec.post(f"/api/connections/{c2_id}/disconnect", json={}, headers=e_hdr)
    assert disc.status_code == 200
    assert disc.get_json()["connection"]["status"] == "disconnected"

    # Historical Access Policy:
    # 1. Both rejected and disconnected connection rows are preserved
    w_conns = wc.get("/api/connections").get_json()["connections"]
    assert {c["status"] for c in w_conns} == {"rejected", "disconnected"}

    # 2. Worker retains read access to own historical entry
    assert len(wc.get("/api/entries").get_json()["entries"]) == 1
    assert wc.get("/api/stats").get_json()["confirmed_count"] == 1

    # 3. Worker cannot create new entries against disconnected employer
    assert (
        wc.post(
            "/api/entries",
            json={"employer_code": e_user["identity_code"], "hours": 4, "amount": 350},
            headers=w_hdr,
        ).status_code
        == 403
    )

    # 4. Disconnected employer loses active access to entries and cannot mutate historical entry
    assert ec.get("/api/entries").get_json()["entries"] == []
    assert ec.get("/api/stats").get_json()["confirmed_count"] == 0
    assert (
        ec.post(
            f"/api/entries/{entry_id}/status",
            json={"status": "paid", "payment_amount": 700},
            headers=e_hdr,
        ).status_code
        == 403
    )


def test_duplicate_employer_names_resolution_and_audit_logs(app_instance):
    wc, _w, w_hdr = _register(app_instance, "9800001031", "worker", "Kiran")
    e1c, arun1, e1_hdr = _register(app_instance, "9800001032", "employer", "Arun")
    e2c, arun2, e2_hdr = _register(app_instance, "9800001033", "employer", "Arun")

    # 0 linked -> none
    r0 = wc.post("/api/employers/resolve", json={"query": "Arun"}, headers=w_hdr)
    assert r0.status_code == 200
    assert r0.get_json()["status"] == "none"

    # 1 linked -> single
    c1_id = _connect(wc, w_hdr, e1c, e1_hdr, arun1["identity_code"])
    r1 = wc.post("/api/employers/resolve", json={"query": "Arun"}, headers=w_hdr)
    assert r1.get_json()["status"] == "single"
    assert r1.get_json()["matches"][0]["identity_code"] == arun1["identity_code"]

    # 2 linked -> multiple with distinct codes
    _connect(wc, w_hdr, e2c, e2_hdr, arun2["identity_code"])
    r2 = wc.post("/api/employers/resolve", json={"query": "Arun"}, headers=w_hdr)
    body2 = r2.get_json()
    assert body2["status"] == "multiple"
    assert {m["identity_code"] for m in body2["matches"]} == {arun1["identity_code"], arun2["identity_code"]}

    # Log entry for Arun #1, dispute -> resend -> confirm -> pay -> disconnect
    ent = wc.post(
        "/api/entries",
        json={"employer_code": arun1["identity_code"], "hours": 8, "amount": 850},
        headers=w_hdr,
    )
    eid = ent.get_json()["entry"]["id"]
    assert e1c.post(f"/api/entries/{eid}/status", json={"status": "disputed"}, headers=e1_hdr).status_code == 200
    assert wc.post(f"/api/entries/{eid}/status", json={"status": "pending", "work_description": "Updated"}, headers=w_hdr).status_code == 200
    assert e1c.post(f"/api/entries/{eid}/status", json={"status": "confirmed"}, headers=e1_hdr).status_code == 200
    assert e1c.post(f"/api/entries/{eid}/status", json={"status": "paid", "payment_amount": 850}, headers=e1_hdr).status_code == 200
    assert wc.post(f"/api/connections/{c1_id}/disconnect", json={}, headers=w_hdr).status_code == 200

    # Verify audit trail captured every action cleanly
    audit_res = wc.get("/api/audit")
    assert audit_res.status_code == 200
    actions = {log["action"] for log in audit_res.get_json()["audit_logs"]}
    assert {
        "connection_requested",
        "connection_approved",
        "entry_created",
        "entry_disputed",
        "entry_resent",
        "entry_confirmed",
        "entry_paid",
        "connection_disconnected",
    } <= actions
