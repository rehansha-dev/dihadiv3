"""Stage 3 tests: First-open Welcome gate, Guest DEMO MODE, responsiveness, and UI/API safety."""

import os
import re
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app


@pytest.fixture()
def app_instance(tmp_path):
    db_file = tmp_path / "stage3_dihadi.db"
    flask_app = create_app(str(db_file))
    flask_app.config["TESTING"] = True
    return flask_app


@pytest.fixture()
def client(app_instance):
    with app_instance.test_client() as test_client:
        yield test_client


def test_first_open_welcome_screen_hides_dashboard_by_default(client):
    res = client.get("/")
    assert res.status_code == 200
    html = res.get_data(as_text=True)

    # Welcome screen is rendered and visible initially
    assert 'id="welcome-screen" class="welcome-screen"' in html
    assert 'id="welcome-title"' in html
    assert 'id="welcome-guest-btn"' in html
    assert 'id="welcome-login-btn"' in html
    assert 'id="welcome-register-btn"' in html
    assert 'id="welcome-lang-btn"' in html

    # Dashboard main & tab bar start hidden so data is not immediately displayed
    assert 'class="app-main hidden" id="app-main"' in html
    assert 'class="tab-bar glass-light hidden"' in html

    # Persistent DEMO MODE banner is present
    assert 'id="demo-mode-banner"' in html
    assert "DEMO MODE" in html


def test_styles_include_demo_banner_and_responsive_breakpoints(client):
    res = client.get("/static/styles.css")
    assert res.status_code == 200
    css = res.get_data(as_text=True)
    assert ".demo-mode-banner" in css
    assert ".welcome-screen" in css
    assert "@media (max-width: 480px)" in css
    assert "@media (min-width: 768px)" in css


def test_guest_mode_sees_only_seeded_demo_and_cannot_mutate(app_instance):
    # Create real users and a real entry to ensure guests never see or touch real data
    wc = app_instance.test_client()
    ec = app_instance.test_client()

    w_res = wc.post(
        "/api/auth/register",
        json={"phone": "9877700001", "pin": "0420", "name": "RealW", "role": "worker"},
    )
    assert w_res.status_code == 201
    w_hdr = {"X-CSRF-Token": w_res.get_json()["csrf_token"]}

    e_res = ec.post(
        "/api/auth/register",
        json={"phone": "9877700002", "pin": "1357", "name": "RealE", "role": "employer"},
    )
    assert e_res.status_code == 201
    e_code = e_res.get_json()["user"]["identity_code"]
    e_hdr = {"X-CSRF-Token": e_res.get_json()["csrf_token"]}

    conn_res = wc.post("/api/connections/request", json={"employer_code": e_code}, headers=w_hdr)
    assert conn_res.status_code == 201
    conn_id = conn_res.get_json()["connection"]["id"]
    assert ec.post(
        f"/api/connections/{conn_id}/respond", json={"decision": "approved"}, headers=e_hdr
    ).status_code == 200

    assert wc.post(
        "/api/entries",
        json={"employer_code": e_code, "hours": 8, "amount": 900},
        headers=w_hdr,
    ).status_code == 201

    # Guest mode reads only the 3 original demo records
    guest = app_instance.test_client()
    entries = guest.get("/api/entries").get_json()["entries"]
    assert [e["employer"] for e in entries] == ["Gupta", "Sharma", "Verma"]
    assert all(e["is_demo"] is True for e in entries)

    stats = guest.get("/api/stats").get_json()
    assert stats == {"days_logged": 3, "confirmed_count": 2, "unpaid_total": 600, "score": 22}

    # Guest can try stateless sample parsing
    parse_res = guest.post("/api/parse", json={"text": "Worked 8 hours for Sharma, 600 rupees"})
    assert parse_res.status_code == 200
    assert parse_res.get_json()["employer"] == "Sharma"

    # Guest cannot create, edit, confirm, dispute, pay, or connect
    assert guest.post(
        "/api/entries", json={"employer_code": e_code, "hours": 8, "amount": 600}
    ).status_code == 401
    assert guest.post("/api/entries/1/status", json={"status": "confirmed"}).status_code == 401
    assert guest.post("/api/entries/1/status", json={"status": "disputed"}).status_code == 401
    assert guest.post("/api/entries/2/status", json={"status": "paid"}).status_code == 401
    assert guest.post("/api/connections/request", json={"employer_code": e_code}).status_code == 401


def test_worker_and_employer_login_logout_session_lifecycle(app_instance):
    c = app_instance.test_client()
    # Register worker with leading-zero PIN
    reg = c.post(
        "/api/auth/register",
        json={"phone": "9877700011", "pin": "0077", "name": "Meera", "role": "worker"},
    )
    assert reg.status_code == 201
    csrf = reg.get_json()["csrf_token"]
    assert re.fullmatch(r"WRK-[A-Z0-9]{8}", reg.get_json()["user"]["identity_code"])

    # Logout clears session
    assert c.post("/api/auth/logout", json={}, headers={"X-CSRF-Token": csrf}).status_code == 200
    me_out = c.get("/api/auth/me").get_json()
    assert me_out["authenticated"] is False

    # Login back in
    login = c.post("/api/auth/login", json={"phone": "9877700011", "pin": "0077"})
    assert login.status_code == 200
    me_in = c.get("/api/auth/me").get_json()
    assert me_in["authenticated"] is True
    assert me_in["user"]["role"] == "worker"
    assert me_in["user"]["name"] == "Meera"


def test_frontend_js_safety_guest_guards_and_multilingual_ui(client):
    app_js = client.get("/static/app.js").get_data(as_text=True)
    lang_js = client.get("/static/languages.js").get_data(as_text=True)

    # Guest mode guards and welcome screen lifecycle present
    assert "showWelcomeScreen" in app_js
    assert "enterGuestMode" in app_js
    assert "isGuestMode" in app_js
    assert "promptGuestSignIn" in app_js

    # PIN value must never be passed to speak()
    assert not re.search(r"speak\([^)]*pin", app_js, flags=re.IGNORECASE)

    # Multilingual UI catalog covers core 6 languages
    assert "window.DIHADI_UI" in lang_js
    for code in ("en:", "hi:", "te:", "ta:", "bn:", "mr:"):
        assert code in lang_js

    node_bin = shutil.which("node")
    if node_bin:
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for js_file in ("static/languages.js", "static/app.js"):
            proc = subprocess.run(
                [node_bin, "--check", os.path.join(base_dir, js_file)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            assert proc.returncode == 0, f"node --check failed on {js_file}: {proc.stderr}"
