"""Regression tests for security hardening, validation, headers, ProxyFix, rate limiting, and healthz."""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app


@pytest.fixture()
def app_instance(tmp_path):
    db_file = tmp_path / "sec_dihadi.db"
    flask_app = create_app(str(db_file))
    flask_app.config["TESTING"] = True
    return flask_app


@pytest.fixture()
def client(app_instance):
    with app_instance.test_client() as test_client:
        yield test_client


def test_healthz_endpoint(client):
    res = client.get("/healthz")
    assert res.status_code == 200
    body = res.get_json()
    assert body["status"] == "ok"
    assert body["db"] == "ok"
    assert isinstance(body["schema_version"], int)
    assert body["schema_version"] >= 2


def test_security_headers_on_page_and_api(client):
    home = client.get("/")
    assert home.status_code == 200
    assert home.headers["X-Content-Type-Options"] == "nosniff"
    assert home.headers["X-Frame-Options"] == "DENY"
    assert home.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"
    assert "microphone=(self)" in home.headers["Permissions-Policy"]
    assert "default-src 'self'" in home.headers["Content-Security-Policy"]
    assert "frame-ancestors 'none'" in home.headers["Content-Security-Policy"]
    assert home.headers["Cache-Control"] == "no-cache, must-revalidate"

    api_res = client.get("/api/stats")
    assert api_res.status_code == 200
    assert api_res.headers["X-Content-Type-Options"] == "nosniff"
    assert api_res.headers["Cache-Control"] == "no-store, no-cache, must-revalidate, max-age=0"


def _auth_worker(client):
    reg = client.post(
        "/api/auth/register",
        json={"phone": "9899900001", "pin": "1234", "name": "SecWorker", "role": "worker"},
    )
    assert reg.status_code == 201
    return {"X-CSRF-Token": reg.get_json()["csrf_token"]}


@pytest.mark.parametrize(
    "raw_body",
    [
        "{not-json",
        "[]",
        "[1, 2, 3]",
        '"a string"',
        "123",
        "true",
        "null",
    ],
)
def test_malformed_or_non_object_json_returns_400(client, raw_body):
    headers = _auth_worker(client)
    for endpoint in ("/api/parse", "/api/entries", "/api/entries/1/status"):
        res = client.post(endpoint, data=raw_body, content_type="application/json", headers=headers)
        assert res.status_code == 400, f"{endpoint} returned {res.status_code} for {raw_body}"
        assert "error" in res.get_json()


@pytest.mark.parametrize("bad_num", ["nan", "NaN", "inf", "-inf", "Infinity", True, False])
def test_non_finite_and_bool_numbers_rejected(client, bad_num):
    headers = _auth_worker(client)
    res_hrs = client.post(
        "/api/entries",
        json={"employer_code": "EMP-23456789", "hours": bad_num, "amount": 600},
        headers=headers,
    )
    assert res_hrs.status_code == 400

    res_amt = client.post(
        "/api/entries",
        json={"employer_code": "EMP-23456789", "hours": 8, "amount": bad_num},
        headers=headers,
    )
    assert res_amt.status_code == 400


@pytest.mark.parametrize("bad_param", ["nan", "inf", "-inf", "abc"])
def test_fair_route_rejects_non_finite_numbers(client, bad_param):
    res = client.get(f"/api/fair?skill=painter&hours={bad_param}&amount=600")
    assert res.status_code == 400
    res2 = client.get(f"/api/fair?skill=painter&hours=8&amount={bad_param}")
    assert res2.status_code == 400


def test_input_length_and_range_limits(client):
    headers = _auth_worker(client)
    res_parse = client.post("/api/parse", json={"text": "a" * 1001}, headers=headers)
    assert res_parse.status_code == 400

    res_emp = client.post(
        "/api/employers/resolve", json={"query": "E" * 121}, headers=headers
    )
    assert res_emp.status_code == 400

    res_ctrl = client.post(
        "/api/employers/resolve", json={"query": "Sharma\x00"}, headers=headers
    )
    assert res_ctrl.status_code == 400

    res_skill = client.post(
        "/api/entries",
        json={"employer_code": "EMP-23456789", "hours": 8, "amount": 600, "skill": "s" * 41},
        headers=headers,
    )
    assert res_skill.status_code == 400

    res_transcript = client.post(
        "/api/entries",
        json={"employer_code": "EMP-23456789", "hours": 8, "amount": 600, "transcript": "t" * 2001},
        headers=headers,
    )
    assert res_transcript.status_code == 400

    res_day = client.post(
        "/api/entries",
        json={"employer_code": "EMP-23456789", "hours": 8, "amount": 600, "day": "1899-01-01"},
        headers=headers,
    )
    assert res_day.status_code == 400

    res_status = client.post("/api/entries/1/status", json={"status": "x" * 21}, headers=headers)
    assert res_status.status_code == 400


def test_oversized_request_payload_returns_413_json(app_instance):
    app_instance.config["MAX_CONTENT_LENGTH"] = 256
    with app_instance.test_client() as c:
        res = c.post(
            "/api/parse",
            json={"text": "x" * 400},
        )
        assert res.status_code == 413
        assert "error" in res.get_json()


def test_rate_limiting_and_proxy_fix(app_instance):
    app_instance.config["RATE_LIMIT_PARSE_PER_MIN"] = 2
    with app_instance.test_client() as c:
        headers_ip1 = {"X-Forwarded-For": "203.0.113.10", "X-Forwarded-Proto": "https"}
        assert c.post("/api/parse", json={"text": "8 hours for Sharma 600"}, headers=headers_ip1).status_code == 200
        assert c.post("/api/parse", json={"text": "8 hours for Sharma 600"}, headers=headers_ip1).status_code == 200

        blocked = c.post("/api/parse", json={"text": "8 hours for Sharma 600"}, headers=headers_ip1)
        assert blocked.status_code == 429
        assert "Retry-After" in blocked.headers
        assert "too many requests" in blocked.get_json()["error"].lower()

        # A different forwarded IP should have its own independent rate-limit bucket
        headers_ip2 = {"X-Forwarded-For": "203.0.113.11", "X-Forwarded-Proto": "https"}
        assert c.post("/api/parse", json={"text": "8 hours for Sharma 600"}, headers=headers_ip2).status_code == 200


def test_api_error_handlers_return_json(client):
    res_404 = client.get("/api/nonexistent")
    assert res_404.status_code == 404
    assert "error" in res_404.get_json()

    res_405 = client.put("/api/stats")
    assert res_405.status_code == 405
    assert "error" in res_405.get_json()
