"""API smoke and edge-case tests for Dihadi."""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app


@pytest.fixture()
def app_instance(tmp_path):
    db_file = tmp_path / "test_dihadi.db"
    flask_app = create_app(str(db_file))
    flask_app.config["TESTING"] = True
    return flask_app


@pytest.fixture()
def client(app_instance):
    with app_instance.test_client() as test_client:
        yield test_client


def _register_user(app_instance, phone, role, name, pin="1234"):
    c = app_instance.test_client()
    res = c.post(
        "/api/auth/register",
        json={"phone": phone, "pin": pin, "name": name, "role": role},
    )
    assert res.status_code == 201
    data = res.get_json()
    return c, data["user"], {"X-CSRF-Token": data["csrf_token"]}


def _register_and_connect(app_instance, worker_phone="9800011101", emp_phone="9800011102", emp_name="Mehta"):
    wc, w_user, w_hdr = _register_user(app_instance, worker_phone, "worker", "Raju")
    ec, e_user, e_hdr = _register_user(app_instance, emp_phone, "employer", emp_name)
    req = wc.post(
        "/api/connections/request",
        json={"employer_code": e_user["identity_code"]},
        headers=w_hdr,
    )
    assert req.status_code == 201
    conn_id = req.get_json()["connection"]["id"]
    resp = ec.post(
        f"/api/connections/{conn_id}/respond",
        json={"decision": "approved"},
        headers=e_hdr,
    )
    assert resp.status_code == 200
    return wc, w_user, w_hdr, ec, e_user, e_hdr


def test_index_serves_html(client):
    res = client.get("/")
    assert res.status_code == 200
    assert b"Dihadi" in res.data


def test_seeded_demo_entries_and_stats(client):
    entries_res = client.get("/api/entries")
    assert entries_res.status_code == 200
    entries = entries_res.get_json()["entries"]
    assert len(entries) == 3

    sharma_res = client.get("/api/entries?employer=sharma")
    assert sharma_res.status_code == 200
    assert len(sharma_res.get_json()["entries"]) == 1
    assert sharma_res.get_json()["entries"][0]["employer"] == "Sharma"

    stats_res = client.get("/api/stats")
    assert stats_res.status_code == 200
    stats = stats_res.get_json()
    assert stats["days_logged"] == 3
    assert stats["confirmed_count"] == 2
    assert stats["unpaid_total"] == 600
    assert stats["score"] == 22


def test_parse_and_fair_routes(client):
    parse_res = client.post(
        "/api/parse",
        json={"text": "Today I worked 8 hours for Sharma, 600 rupees"},
    )
    assert parse_res.status_code == 200
    assert parse_res.get_json()["employer"] == "Sharma"

    fair_res = client.get("/api/fair?skill=painter&hours=8&amount=600")
    assert fair_res.status_code == 200
    fair = fair_res.get_json()
    assert fair["below_range"] is True
    assert fair["low"] == 700


def test_create_entry_validation_and_duplicate_force(app_instance):
    wc, _w, w_hdr, _ec, e_user, _e_hdr = _register_and_connect(app_instance, emp_name="Mehta")
    emp_code = e_user["identity_code"]

    bad_code = wc.post("/api/entries", json={"employer_code": "", "hours": 8, "amount": 600}, headers=w_hdr)
    assert bad_code.status_code == 400

    bad_hours = wc.post("/api/entries", json={"employer_code": emp_code, "hours": 25, "amount": 600}, headers=w_hdr)
    assert bad_hours.status_code == 400

    bad_amount = wc.post("/api/entries", json={"employer_code": emp_code, "hours": 8, "amount": 0}, headers=w_hdr)
    assert bad_amount.status_code == 400

    ok_res = wc.post(
        "/api/entries",
        json={"employer_code": emp_code, "hours": 8, "amount": 750, "skill": "painter"},
        headers=w_hdr,
    )
    assert ok_res.status_code == 201
    assert ok_res.get_json()["entry"]["status"] == "pending"
    assert ok_res.get_json()["entry"]["employer"] == "Mehta"

    dup_res = wc.post(
        "/api/entries",
        json={"employer_code": emp_code, "hours": 4, "amount": 350},
        headers=w_hdr,
    )
    assert dup_res.status_code == 409

    force_res = wc.post(
        "/api/entries",
        json={"employer_code": emp_code, "hours": 4, "amount": 350, "force": True},
        headers=w_hdr,
    )
    assert force_res.status_code == 201


def test_status_transitions_and_employers(app_instance):
    wc, _w, w_hdr, ec, e_user, e_hdr = _register_and_connect(app_instance, emp_name="Kapoor")
    emp_code = e_user["identity_code"]

    # Create fresh pending entry as linked worker
    create_res = wc.post(
        "/api/entries",
        json={"employer_code": emp_code, "hours": 8, "amount": 800},
        headers=w_hdr,
    )
    entry_id = create_res.get_json()["entry"]["id"]

    # Illegal pending -> paid by employer
    bad = ec.post(f"/api/entries/{entry_id}/status", json={"status": "paid"}, headers=e_hdr)
    assert bad.status_code == 400

    # pending -> disputed (employer) -> pending (worker) -> confirmed (employer) -> paid (employer)
    assert ec.post(f"/api/entries/{entry_id}/status", json={"status": "disputed"}, headers=e_hdr).status_code == 200
    assert wc.post(f"/api/entries/{entry_id}/status", json={"status": "pending"}, headers=w_hdr).status_code == 200
    assert ec.post(f"/api/entries/{entry_id}/status", json={"status": "confirmed"}, headers=e_hdr).status_code == 200

    employers_res = wc.get("/api/employers")
    names = [e["employer"] for e in employers_res.get_json()["employers"]]
    assert "Kapoor" in names

    paid_res = ec.post(
        f"/api/entries/{entry_id}/status",
        json={"status": "paid", "payment_amount": 800},
        headers=e_hdr,
    )
    assert paid_res.status_code == 200
    assert paid_res.get_json()["entry"]["payment_amount"] == 800

    # Illegal paid -> pending
    assert wc.post(f"/api/entries/{entry_id}/status", json={"status": "pending"}, headers=w_hdr).status_code == 400

    # Missing entry -> 404
    assert ec.post("/api/entries/999999/status", json={"status": "confirmed"}, headers=e_hdr).status_code == 404


def test_score_updates_on_confirm_and_new_day(app_instance):
    wc, _w, w_hdr, ec, e_user, e_hdr = _register_and_connect(app_instance, emp_name="Gupta")
    emp_code = e_user["identity_code"]

    initial = wc.get("/api/stats").get_json()
    assert initial == {"days_logged": 0, "confirmed_count": 0, "unpaid_total": 0, "score": 0}

    create_res = wc.post(
        "/api/entries",
        json={"employer_code": emp_code, "hours": 8, "amount": 700, "day": "2026-11-19"},
        headers=w_hdr,
    )
    assert create_res.status_code == 201
    entry_id = create_res.get_json()["entry"]["id"]

    after_create = wc.get("/api/stats").get_json()
    assert after_create["days_logged"] == 1
    assert after_create["score"] == 2

    # Confirm the entry as approved employer
    assert ec.post(f"/api/entries/{entry_id}/status", json={"status": "confirmed"}, headers=e_hdr).status_code == 200

    after_confirm = wc.get("/api/stats").get_json()
    assert after_confirm["confirmed_count"] == 1
    assert after_confirm["unpaid_total"] == 700
    assert after_confirm["score"] == 10

    # Mark paid keeps score at 10 and lowers unpaid_total
    assert ec.post(f"/api/entries/{entry_id}/status", json={"status": "paid"}, headers=e_hdr).status_code == 200
    after_paid = wc.get("/api/stats").get_json()
    assert after_paid["score"] == 10
    assert after_paid["unpaid_total"] == 0

    # Adding a pending entry on a new day increases days_logged and score by 2
    res_new = wc.post(
        "/api/entries",
        json={"employer_code": emp_code, "hours": 8, "amount": 700, "day": "2026-11-20"},
        headers=w_hdr,
    )
    assert res_new.status_code == 201
    after_new_day = wc.get("/api/stats").get_json()
    assert after_new_day["days_logged"] == 2
    assert after_new_day["score"] == 12


def test_global_delete_is_disabled_without_admin_token(client):
    del_res = client.delete("/api/data")
    assert del_res.status_code == 503
    assert "disabled" in del_res.get_json()["error"].lower()


def test_global_delete_requires_admin_token(client):
    flask_app = client.application
    flask_app.config["ADMIN_DELETE_TOKEN"] = "test-admin-secret"

    denied = client.delete("/api/data", headers={"Authorization": "Bearer wrong-token"})
    assert denied.status_code == 403

    del_res = client.delete(
        "/api/data", headers={"Authorization": "Bearer test-admin-secret"}
    )
    assert del_res.status_code == 200
    assert del_res.get_json()["deleted"] is True

    entries_res = client.get("/api/entries")
    assert entries_res.get_json()["entries"] == []

    stats = client.get("/api/stats").get_json()
    assert stats == {"days_logged": 0, "confirmed_count": 0, "unpaid_total": 0, "score": 0}
