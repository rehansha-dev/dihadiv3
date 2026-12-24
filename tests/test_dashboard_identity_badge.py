"""Tests for dashboard header WRK/EMP identity badge display, persistence, role isolation, and copy action."""

import json
import os
import re
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _run_node(script_source: str) -> dict:
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js not installed in PATH")
    res = subprocess.run(
        [node, "-e", script_source],
        cwd=ROOT_DIR,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert res.returncode == 0, f"Node failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    assert res.stdout is not None and res.stdout.strip(), "Node produced no stdout output"
    return json.loads(res.stdout.strip().splitlines()[-1])


@pytest.fixture()
def app_instance(tmp_path):
    db_file = tmp_path / "identity_badge.db"
    flask_app = create_app(str(db_file))
    flask_app.config["TESTING"] = True
    return flask_app


@pytest.fixture()
def client(app_instance):
    with app_instance.test_client() as test_client:
        yield test_client


def test_dashboard_header_identity_card_markup_and_styles(client):
    res = client.get("/")
    assert res.status_code == 200
    html = res.get_data(as_text=True)

    header_start = html.index('<header class="app-header')
    header_end = html.index("</header>", header_start)
    header_html = html[header_start:header_end]

    for marker in (
        'id="header-identity-card"',
        'class="header-id-card hidden"',
        'id="header-id-code"',
        'id="header-id-role"',
        'id="header-id-copy-btn"',
        'id="header-id-copy-label"',
        "Copy Code",
    ):
        assert marker in header_html

    css = client.get("/static/styles.css").get_data(as_text=True)
    assert ".header-id-card" in css
    assert ".header-id-code" in css
    assert ".header-id-copy-btn" in css

    app_js = client.get("/static/app.js").get_data(as_text=True)
    assert "renderHeaderIdentityCard" in app_js
    assert "copyHeaderIdentityCode" in app_js
    assert '"Copied!"' in app_js


def test_identity_code_returned_on_register_login_refresh_and_hidden_for_guest(app_instance):
    wc = app_instance.test_client()
    ec = app_instance.test_client()

    # 1. Guest sees authenticated=False and no identity code
    guest_me = wc.get("/api/auth/me").get_json()
    assert guest_me["authenticated"] is False
    assert guest_me["user"] is None

    # 2. Register worker -> immediate WRK-XXXXXXXX code
    w_reg = wc.post(
        "/api/auth/register",
        json={"phone": "9555500001", "pin": "0420", "name": "Raju", "role": "worker"},
    )
    assert w_reg.status_code == 201
    w_data = w_reg.get_json()
    w_code = w_data["user"]["identity_code"]
    assert re.match(r"^WRK-[A-Z0-9]{8}$", w_code)

    # Logout, then Login -> immediate same WRK-XXXXXXXX code in /api/auth/login response AND on refresh (/api/auth/me)
    assert wc.post("/api/auth/logout", json={}, headers={"X-CSRF-Token": w_data["csrf_token"]}).status_code == 200
    assert wc.get("/api/auth/me").get_json()["user"] is None

    w_login = wc.post("/api/auth/login", json={"phone": "9555500001", "pin": "0420"})
    assert w_login.status_code == 200
    w_login_user = w_login.get_json()["user"]
    assert w_login_user["identity_code"] == w_code
    assert w_login_user["role"] == "worker"

    w_refresh = wc.get("/api/auth/me").get_json()
    assert w_refresh["authenticated"] is True
    assert w_refresh["user"]["identity_code"] == w_code

    # 3. Register employer -> EMP-XXXXXXXX code; login & refresh preserve EMP-XXXXXXXX, completely isolated from worker
    e_reg = ec.post(
        "/api/auth/register",
        json={"phone": "9555500002", "pin": "1357", "name": "Mehta", "role": "employer"},
    )
    assert e_reg.status_code == 201
    e_data = e_reg.get_json()
    e_code = e_data["user"]["identity_code"]
    assert re.match(r"^EMP-[A-Z0-9]{8}$", e_code)
    assert e_code != w_code

    assert ec.post("/api/auth/logout", json={}, headers={"X-CSRF-Token": e_data["csrf_token"]}).status_code == 200
    e_login = ec.post("/api/auth/login", json={"phone": "9555500002", "pin": "1357"})
    assert e_login.status_code == 200
    assert e_login.get_json()["user"]["identity_code"] == e_code
    assert ec.get("/api/auth/me").get_json()["user"]["identity_code"] == e_code


def test_role_isolation_guest_hiding_and_copy_button_behavior():
    script = r"""
    global.window = global;
    const C = require('./static/connections.js');

    (async () => {
      const workerView = C.resolveIdentityDisplay({ role: 'worker', identity_code: 'WRK-AB12CD34', is_demo: false });
      const employerView = C.resolveIdentityDisplay({ role: 'employer', identity_code: 'EMP-9988ZZAA', is_demo: false });
      const guestView = C.resolveIdentityDisplay(null);
      const demoView = C.resolveIdentityDisplay({ role: 'worker', identity_code: 'WRK-11223344', is_demo: true });
      const mismatchedWorker = C.resolveIdentityDisplay({ role: 'worker', identity_code: 'EMP-9988ZZAA', is_demo: false });
      const mismatchedEmployer = C.resolveIdentityDisplay({ role: 'employer', identity_code: 'WRK-AB12CD34', is_demo: false });

      // Simulate Copy Code button writing exact user code to clipboard
      let clipboardText = '';
      const mockClipboard = {
        writeText: async (val) => { clipboardText = val; },
      };
      const copyTarget = C.resolveIdentityDisplay({ role: 'employer', identity_code: 'EMP-7766QW12', is_demo: false });
      await mockClipboard.writeText(copyTarget.code);

      console.log(JSON.stringify({
        workerView,
        employerView,
        guestView,
        demoView,
        mismatchedWorker,
        mismatchedEmployer,
        clipboardText,
      }));
    })();
    """
    out = _run_node(script)
    assert out["workerView"] == {"visible": True, "code": "WRK-AB12CD34", "roleLabel": "WORKER ID"}
    assert out["employerView"] == {"visible": True, "code": "EMP-9988ZZAA", "roleLabel": "EMPLOYER ID"}
    assert out["guestView"] == {"visible": False, "code": "", "roleLabel": ""}
    assert out["demoView"] == {"visible": False, "code": "", "roleLabel": ""}
    assert out["mismatchedWorker"] == {"visible": False, "code": "", "roleLabel": ""}
    assert out["mismatchedEmployer"] == {"visible": False, "code": "", "roleLabel": ""}
    assert out["clipboardText"] == "EMP-7766QW12"
