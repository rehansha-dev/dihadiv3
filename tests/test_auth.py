"""Comprehensive authentication, session, CSRF, brute-force, and demo-isolation tests."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app
import auth
import db


@pytest.fixture()
def app_instance(tmp_path):
    db_file = tmp_path / "auth_dihadi.db"
    flask_app = create_app(str(db_file))
    flask_app.config["TESTING"] = True
    return flask_app


@pytest.fixture()
def client(app_instance):
    with app_instance.test_client() as test_client:
        yield test_client


def _extract_cookie(res, name=auth.SESSION_COOKIE_NAME):
    for header in res.headers.getlist("Set-Cookie"):
        if header.startswith(f"{name}="):
            return header.split("=", 1)[1].split(";", 1)[0]
    return ""


def test_registration_pin_hashing_and_duplicate_rejection(app_instance, client):
    # Leading-zero PIN preserved; +91 normalized to 10-digit canonical phone
    res = client.post(
        "/api/auth/register",
        json={
            "phone": "+91 98765-43210",
            "pin": "0123",
            "name": "Asha Devi",
            "role": "worker",
        },
    )
    assert res.status_code == 201
    data = res.get_json()
    assert data["user"]["phone"] == "9876543210"
    assert data["user"]["role"] == "worker"
    assert data["user"]["name"] == "Asha Devi"
    assert data["user"]["is_demo"] is False
    assert "pin" not in data["user"]
    assert "pin_hash" not in data["user"]
    assert data["csrf_token"]

    # Stored PIN must be hashed with scrypt/pbkdf2, never plaintext
    stored = db.get_auth_user_by_phone(app_instance.config["DB_PATH"], "9876543210")
    assert stored is not None
    assert stored["pin_hash"] != "0123"
    assert stored["pin_hash"].startswith(("scrypt:", "pbkdf2:"))
    assert auth.verify_pin(stored["pin_hash"], "0123") is True
    assert auth.verify_pin(stored["pin_hash"], "9999") is False

    # Duplicate phone rejected regardless of formatting or role
    dup = client.post(
        "/api/auth/register",
        json={
            "phone": "09876543210",
            "pin": "4567",
            "name": "Duplicate",
            "role": "employer",
        },
    )
    assert dup.status_code == 409


def test_login_anti_enumeration_cookie_flags_and_role_separation(app_instance, client):
    reg_emp = client.post(
        "/api/auth/register",
        json={"phone": "9811122233", "pin": "4321", "name": "Contractor Rao", "role": "employer"},
    )
    assert reg_emp.status_code == 201

    # Logout so cookie jar is clean
    csrf = reg_emp.get_json()["csrf_token"]
    assert client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf}).status_code == 200

    # Unknown phone vs wrong PIN must return identical 401 message (no enumeration)
    unknown_res = client.post("/api/auth/login", json={"phone": "9999988888", "pin": "4321"})
    wrong_pin_res = client.post("/api/auth/login", json={"phone": "9811122233", "pin": "0000"})
    assert unknown_res.status_code == 401
    assert wrong_pin_res.status_code == 401
    assert unknown_res.get_json() == wrong_pin_res.get_json()

    # Valid login under HTTPS proxy headers sets HttpOnly, SameSite=Lax, and Secure
    login_res = client.post(
        "/api/auth/login",
        json={"phone": "9811122233", "pin": "4321"},
        headers={"X-Forwarded-Proto": "https"},
    )
    assert login_res.status_code == 200
    cookie_header = next(
        h for h in login_res.headers.getlist("Set-Cookie") if h.startswith(f"{auth.SESSION_COOKIE_NAME}=")
    )
    assert "HttpOnly" in cookie_header
    assert "SameSite=Lax" in cookie_header
    assert "Secure" in cookie_header

    me = client.get("/api/auth/me")
    assert me.status_code == 200
    assert me.get_json()["authenticated"] is True
    assert me.get_json()["user"]["role"] == "employer"

    # Optional role mismatch rejected only after valid PIN check
    mismatch = client.post(
        "/api/auth/login",
        json={"phone": "9811122233", "pin": "4321", "role": "worker"},
    )
    assert mismatch.status_code == 403


def test_session_fixation_rotation_expiration_and_logout_invalidation(app_instance):
    db_path = app_instance.config["DB_PATH"]

    c1 = app_instance.test_client()
    c2 = app_instance.test_client()

    # 1. Attacker attempts session fixation by planting a bogus cookie before login
    c1.set_cookie(auth.SESSION_COOKIE_NAME, "attacker-fixed-token")
    reg = c1.post(
        "/api/auth/register",
        json={"phone": "9822233344", "pin": "1122", "name": "Sita", "role": "worker"},
    )
    assert reg.status_code == 201
    tok1 = _extract_cookie(reg)
    csrf1 = reg.get_json()["csrf_token"]
    assert tok1 and tok1 != "attacker-fixed-token"

    # 2. Session rotation on login revokes tok1 and issues a fresh tok2 + csrf2
    login = c1.post(
        "/api/auth/login",
        json={"phone": "9822233344", "pin": "1122"},
    )
    assert login.status_code == 200
    tok2 = _extract_cookie(login)
    csrf2 = login.get_json()["csrf_token"]
    assert tok2 and tok2 != tok1
    assert csrf2 and csrf2 != csrf1

    # Replaying rotated-out tok1 in another client must fail (and /api/auth/me clears stale cookies)
    c2.set_cookie(auth.SESSION_COOKIE_NAME, tok1)
    assert c2.get("/api/auth/me").get_json()["authenticated"] is False
    c2.set_cookie(auth.SESSION_COOKIE_NAME, tok1)
    assert c2.post("/api/entries", json={"employer": "NewEmp", "hours": 8, "amount": 600}).status_code == 401

    # 3. Active tok2 works, then logout invalidates it on server
    assert c1.get("/api/auth/me").get_json()["authenticated"] is True
    logout = c1.post("/api/auth/logout", headers={"X-CSRF-Token": csrf2})
    assert logout.status_code == 200
    assert c1.get("/api/auth/me").get_json()["authenticated"] is False

    # Replaying logged-out tok2 must fail
    c2.set_cookie(auth.SESSION_COOKIE_NAME, tok2)
    assert c2.get("/api/auth/me").get_json()["authenticated"] is False

    # 4. Expired session is rejected and cleared
    login2 = c1.post("/api/auth/login", json={"phone": "9822233344", "pin": "1122"})
    tok3 = _extract_cookie(login2)
    past = (datetime.now(timezone.utc) - timedelta(minutes=5)).replace(microsecond=0).isoformat()
    with db._open_db(db_path) as conn:
        conn.execute(
            "UPDATE sessions SET expires_at = ? WHERE token_hash = ?",
            (past, auth.hash_session_token(tok3)),
        )
        conn.commit()
    me_expired = c1.get("/api/auth/me")
    assert me_expired.get_json()["authenticated"] is False


def test_csrf_protection_on_cookie_authenticated_requests(app_instance, client):
    app_instance.config["ADMIN_DELETE_TOKEN"] = "admin-secret"

    # Unauthenticated guest writes to /api/entries are blocked with 401
    guest_create = client.post(
        "/api/entries",
        json={"employer_code": "EMP-23456789", "hours": 8, "amount": 700},
    )
    assert guest_create.status_code == 401

    # Register worker and approved employer to test authenticated writes with/without CSRF
    emp_client = app_instance.test_client()
    emp_reg = emp_client.post(
        "/api/auth/register",
        json={"phone": "9833344456", "pin": "5567", "name": "Emp", "role": "employer"},
    )
    assert emp_reg.status_code == 201
    emp_code = emp_reg.get_json()["user"]["identity_code"]
    emp_csrf = emp_reg.get_json()["csrf_token"]

    reg = client.post(
        "/api/auth/register",
        json={"phone": "9833344455", "pin": "5566", "name": "Ravi", "role": "worker"},
    )
    assert reg.status_code == 201
    csrf = reg.get_json()["csrf_token"]

    req_conn = client.post(
        "/api/connections/request",
        json={"employer_code": emp_code},
        headers={"X-CSRF-Token": csrf},
    )
    assert req_conn.status_code == 201
    conn_id = req_conn.get_json()["connection"]["id"]
    assert (
        emp_client.post(
            f"/api/connections/{conn_id}/respond",
            json={"decision": "approved"},
            headers={"X-CSRF-Token": emp_csrf},
        ).status_code
        == 200
    )

    # State-changing endpoints with cookie but missing/wrong CSRF token must return 403
    for method, url, body in [
        ("POST", "/api/entries", {"employer_code": emp_code, "hours": 8, "amount": 700}),
        ("POST", "/api/entries/1/status", {"status": "confirmed"}),
        ("POST", "/api/connections/request", {"employer_code": emp_code}),
        ("POST", "/api/parse", {"text": "8 hours for Sharma 600"}),
        ("POST", "/api/auth/logout", {}),
        ("DELETE", "/api/data", None),
    ]:
        bad_missing = client.open(url, method=method, json=body)
        assert bad_missing.status_code == 403, f"{method} {url} allowed without CSRF"

        bad_wrong = client.open(
            url, method=method, json=body, headers={"X-CSRF-Token": "wrong-token"}
        )
        assert bad_wrong.status_code == 403, f"{method} {url} allowed with wrong CSRF"

    # With valid X-CSRF-Token, authenticated writes succeed
    ok_parse = client.post(
        "/api/parse",
        json={"text": "8 hours for Sharma 600"},
        headers={"X-CSRF-Token": csrf},
    )
    assert ok_parse.status_code == 200

    ok_entry = client.post(
        "/api/entries",
        json={"employer_code": emp_code, "hours": 8, "amount": 700},
        headers={"X-CSRF-Token": csrf},
    )
    assert ok_entry.status_code == 201


def test_brute_force_concurrent_pin_failures_lockout_expiry_and_rate_limits(app_instance):
    app_instance.config["RATE_LIMIT_AUTH_PER_MIN"] = 100
    app_instance.config["RATE_LIMIT_AUTH_PHONE_PER_MIN"] = 100
    app_instance.config["MAX_PIN_ATTEMPTS"] = 4
    app_instance.config["PIN_LOCKOUT_SECONDS"] = 120

    with app_instance.test_client() as c:
        assert (
            c.post(
                "/api/auth/register",
                json={"phone": "9844455566", "pin": "7788", "name": "Mohan", "role": "worker"},
            ).status_code
            == 201
        )

    # Fire 6 concurrent invalid-PIN logins
    def attempt_wrong_pin(_):
        with app_instance.test_client() as c:
            return c.post(
                "/api/auth/login",
                json={"phone": "9844455566", "pin": "0000"},
            ).status_code

    with ThreadPoolExecutor(max_workers=6) as pool:
        codes = list(pool.map(attempt_wrong_pin, range(6)))

    assert 401 in codes
    assert 429 in codes

    # Even the correct PIN is blocked while lockout is active
    with app_instance.test_client() as c:
        blocked = c.post("/api/auth/login", json={"phone": "9844455566", "pin": "7788"})
        assert blocked.status_code == 429
        assert "Retry-After" in blocked.headers

    # Simulate lockout expiration -> valid PIN succeeds and resets failed_attempts
    expired_ts = (datetime.now(timezone.utc) - timedelta(seconds=5)).replace(microsecond=0).isoformat()
    with db._open_db(app_instance.config["DB_PATH"]) as conn:
        conn.execute("UPDATE users SET locked_until = ? WHERE phone = ?", (expired_ts, "9844455566"))
        conn.commit()

    with app_instance.test_client() as c:
        ok = c.post("/api/auth/login", json={"phone": "9844455566", "pin": "7788"})
        assert ok.status_code == 200
        user_row = db.get_auth_user_by_phone(app_instance.config["DB_PATH"], "9844455566")
        assert user_row is not None
        assert user_row["failed_attempts"] == 0
        assert user_row["locked_until"] is None


def test_ip_and_phone_rate_limits_on_login(app_instance):
    app_instance.config["RATE_LIMIT_AUTH_PER_MIN"] = 3
    app_instance.config["RATE_LIMIT_AUTH_PHONE_PER_MIN"] = 2

    with app_instance.test_client() as c:
        # Phone-based rate limit triggers across distinct IPs for the same phone (even if unregistered)
        assert (
            c.post(
                "/api/auth/login",
                json={"phone": "9855566677", "pin": "1111"},
                headers={"X-Forwarded-For": "198.51.100.1"},
            ).status_code
            == 401
        )
        assert (
            c.post(
                "/api/auth/login",
                json={"phone": "9855566677", "pin": "1111"},
                headers={"X-Forwarded-For": "198.51.100.2"},
            ).status_code
            == 401
        )
        phone_throttled = c.post(
            "/api/auth/login",
            json={"phone": "9855566677", "pin": "1111"},
            headers={"X-Forwarded-For": "198.51.100.3"},
        )
        assert phone_throttled.status_code == 429

        # IP-based rate limit triggers across distinct phones from the same IP
        ip = {"X-Forwarded-For": "198.51.100.99"}
        assert c.post("/api/auth/login", json={"phone": "9800000001", "pin": "1111"}, headers=ip).status_code == 401
        assert c.post("/api/auth/login", json={"phone": "9800000002", "pin": "1111"}, headers=ip).status_code == 401
        assert c.post("/api/auth/login", json={"phone": "9800000003", "pin": "1111"}, headers=ip).status_code == 401
        ip_throttled = c.post("/api/auth/login", json={"phone": "9800000004", "pin": "1111"}, headers=ip)
        assert ip_throttled.status_code == 429


def test_demo_mode_disabled_by_default_and_isolated_when_enabled(app_instance, client):
    # Disabled by default
    assert app_instance.config["DEMO_LOGIN_ENABLED"] is False
    me_default = client.get("/api/auth/me").get_json()
    assert me_default["demo_enabled"] is False
    assert client.post("/api/auth/demo", json={"role": "worker"}).status_code == 403

    # Register a real user and verify demo mode cannot touch or authenticate real users
    reg = client.post(
        "/api/auth/register",
        json={"phone": "9866677788", "pin": "2468", "name": "Real Worker", "role": "worker"},
    )
    assert reg.status_code == 201
    real_id = reg.get_json()["user"]["id"]
    real_csrf = reg.get_json()["csrf_token"]
    client.post("/api/auth/logout", headers={"X-CSRF-Token": real_csrf})

    # Enable demo mode explicitly
    app_instance.config["DEMO_LOGIN_ENABLED"] = True
    assert client.get("/api/auth/me").get_json()["demo_enabled"] is True

    demo_w = client.post("/api/auth/demo", json={"role": "worker"})
    assert demo_w.status_code == 200
    dw_user = demo_w.get_json()["user"]
    assert dw_user["is_demo"] is True
    assert dw_user["role"] == "worker"
    assert dw_user["id"] != real_id
    assert dw_user["phone"] != "9866677788"

    # Switching to demo employer rotates session and returns synthetic employer
    demo_e = client.post("/api/auth/demo", json={"role": "employer"})
    assert demo_e.status_code == 200
    de_user = demo_e.get_json()["user"]
    assert de_user["is_demo"] is True
    assert de_user["role"] == "employer"
    assert de_user["id"] != real_id

    # Normal login cannot authenticate into synthetic demo identifiers
    assert (
        client.post("/api/auth/login", json={"phone": dw_user["phone"], "pin": "0000"}).status_code
        == 400
    )
