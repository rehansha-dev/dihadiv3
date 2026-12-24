"""Stage 5 tests: Worker-Employer Connection UI, Voice Resolution, RBAC, and End-to-End Workflows."""

import json
import os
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
    db_file = tmp_path / "stage5_dihadi.db"
    flask_app = create_app(str(db_file))
    flask_app.config["TESTING"] = True
    return flask_app


@pytest.fixture()
def client(app_instance):
    with app_instance.test_client() as test_client:
        yield test_client


def _register(app_instance, phone, pin, name, role):
    c = app_instance.test_client()
    r = c.post("/api/auth/register", json={"phone": phone, "pin": pin, "name": name, "role": role})
    assert r.status_code == 201, r.get_data(as_text=True)
    data = r.get_json()
    return c, data["user"], {"X-CSRF-Token": data["csrf_token"]}


def test_stage5_html_and_assets_served(client):
    res = client.get("/")
    assert res.status_code == 200
    html = res.get_data(as_text=True)

    for marker in (
        'id="worker-connections-section"',
        'id="worker-own-code"',
        'id="conn-emp-code-input"',
        'id="conn-lookup-btn"',
        'id="conn-voice-btn"',
        'id="conn-lookup-preview"',
        'id="conn-send-request-btn"',
        'id="worker-connections-list"',
        'id="employer-connections-section"',
        'id="employer-own-code"',
        'id="employer-requests-list"',
        'id="employer-workers-list"',
        'id="field-employer-code"',
        'id="entry-employer-disambig"',
        'id="entry-no-employer-offer"',
        'id="field-work-desc"',
        '<script src="/static/connections.js"></script>',
    ):
        assert marker in html

    assert client.get("/static/connections.js").status_code == 200


def test_stage5_js_connection_parsing_disambiguation_and_voice_safety():
    script = r"""
    global.window = global;
    require('./static/languages.js');
    const C = require('./static/connections.js');

    (async () => {
      const code1 = C.normalizeIdentityCode('Add employer EMP-A1B2C3D4', 'EMP');
      const code2 = C.normalizeIdentityCode('connect e m p dash ab12 cd34', 'EMP');
      const codeIndic = C.normalizeIdentityCode('EMP १234ABCD', 'EMP');
      const badCode = C.normalizeIdentityCode('Add employer Arun', 'EMP');

      const intentWithCode = C.detectConnectionVoiceIntent('Add employer EMP-A1B2C3D4');
      const intentNameOnly = C.detectConnectionVoiceIntent('Add employer Arun');
      const workUtterance = C.detectConnectionVoiceIntent('Worked 8 hours for Arun, 600 rupees');

      const matches = [
        { name: 'Arun Kumar', identity_code: 'EMP-1111AAAA' },
        { name: 'Arun Sharma', identity_code: 'EMP-2222BBBB' },
      ];
      // Simulate worker saying "second" after multiple matches read back
      const spokenPrompts = [];
      let listenStep = 0;
      const picked = await C.promptVoiceEmployerChoice({
        matches,
        query: 'Arun',
        speak: async (t, lang) => spokenPrompts.push({ t, lang }),
        listen: async () => (listenStep++ === 0 ? 'invalid blurb' : 'second'),
        getLang: () => ({ code: 'hi-IN', base: 'hi', hasPrompts: true }),
        isStillActive: () => true,
      });

      // Simulate 3 consecutive silences (no-speech) -> must stop at MAX_VOICE_ATTEMPTS and NOT pick any match
      let silenceCalls = 0;
      const silenceRes = await C.promptVoiceEmployerChoice({
        matches,
        query: 'Arun',
        speak: async () => {},
        listen: async () => { silenceCalls += 1; throw { code: 'no-speech' }; },
        getLang: () => ({ code: 'te-IN', base: 'te', hasPrompts: true }),
        isStillActive: () => true,
      });

      // Simulate user saying cancel
      const cancelRes = await C.promptVoiceEmployerChoice({
        matches,
        query: 'Arun',
        speak: async () => {},
        listen: async () => 'cancel',
        getLang: () => ({ code: 'en-IN', base: 'en', hasPrompts: true }),
        isStillActive: () => true,
      });

      console.log(JSON.stringify({
        code1,
        code2,
        codeIndic,
        badCode,
        intentWithCode,
        intentNameOnly,
        workUtterance,
        picked,
        spokenLangs: spokenPrompts.map((s) => s.lang),
        silenceCalls,
        silenceRes,
        cancelRes,
        promptKeys: Object.keys(global.DIHADI_CONN_PROMPTS),
      }));
    })();
    """
    out = _run_node(script)
    assert out["code1"] == "EMP-A1B2C3D4"
    assert out["code2"] == "EMP-AB12CD34"
    assert out["codeIndic"] == "EMP-1234ABCD"
    assert out["badCode"] is None

    assert out["intentWithCode"] == {"isConnectionIntent": True, "employerCode": "EMP-A1B2C3D4"}
    # Never link by spoken name alone!
    assert out["intentNameOnly"] == {"isConnectionIntent": True, "employerCode": None}
    assert out["workUtterance"] == {"isConnectionIntent": False, "employerCode": None}

    assert out["picked"]["status"] == "selected"
    assert out["picked"]["match"]["identity_code"] == "EMP-2222BBBB"
    assert all(lang == "hi-IN" for lang in out["spokenLangs"])

    assert out["silenceCalls"] == 3
    assert out["silenceRes"]["status"] == "max_retries"
    assert out["cancelRes"]["status"] == "cancel"
    for lang in ("en", "hi", "te", "ta", "bn", "mr"):
        assert lang in out["promptKeys"]


def test_worker_connection_request_approval_rejection_and_disconnection(app_instance):
    wc1, w1, wh1 = _register(app_instance, "9777700001", "1111", "Kiran", "worker")
    wc2, w2, wh2 = _register(app_instance, "9777700002", "2222", "Manoj", "worker")
    ec1, e1, eh1 = _register(app_instance, "9777700003", "3333", "Arun Builder", "employer")
    ec2, e2, eh2 = _register(app_instance, "9777700004", "4444", "Other Boss", "employer")

    assert w1["identity_code"].startswith("WRK-")
    assert e1["identity_code"].startswith("EMP-")

    # 1. Lookup resolves employer name + code without leaking phone/PIN
    lk = wc1.get(f"/api/connections/lookup?code={e1['identity_code']}")
    assert lk.status_code == 200
    emp_info = lk.get_json()["employer"]
    assert emp_info["name"] == "Arun Builder"
    assert emp_info["identity_code"] == e1["identity_code"]
    assert "phone" not in emp_info
    assert "pin" not in json.dumps(emp_info).lower()

    # Employer role cannot lookup or send connection request
    assert ec1.get(f"/api/connections/lookup?code={e2['identity_code']}").status_code == 403
    assert ec1.post("/api/connections/request", json={"employer_code": e2["identity_code"]}, headers=eh1).status_code == 403

    # 2. Both workers send connection requests -> both appear as pending
    rq1 = wc1.post("/api/connections/request", json={"employer_code": e1["identity_code"]}, headers=wh1)
    assert rq1.status_code == 201
    c1_id = rq1.get_json()["connection"]["id"]
    assert rq1.get_json()["connection"]["status"] == "pending"

    rq2 = wc2.post("/api/connections/request", json={"employer_code": e1["identity_code"]}, headers=wh2)
    assert rq2.status_code == 201
    c2_id = rq2.get_json()["connection"]["id"]

    # Unrelated employer cannot respond to e1's connection request
    assert ec2.post(f"/api/connections/{c1_id}/respond", json={"decision": "approved"}, headers=eh2).status_code == 403

    # Employer sees pending requests with WRK-XXXXXXXX codes
    e_conns = ec1.get("/api/connections").get_json()["connections"]
    assert len(e_conns) == 2
    assert {c["worker_code"] for c in e_conns} == {w1["identity_code"], w2["identity_code"]}
    assert all(c["status"] == "pending" for c in e_conns)

    # 3. Employer approves Kiran, rejects Manoj
    ap = ec1.post(f"/api/connections/{c1_id}/respond", json={"decision": "approved"}, headers=eh1)
    assert ap.status_code == 200
    assert ap.get_json()["connection"]["status"] == "approved"

    rj = ec1.post(f"/api/connections/{c2_id}/respond", json={"decision": "rejected"}, headers=eh1)
    assert rj.status_code == 200
    assert rj.get_json()["connection"]["status"] == "rejected"

    # Rejected worker cannot submit work for e1
    denied = wc2.post(
        "/api/entries",
        json={"employer_code": e1["identity_code"], "hours": 8, "amount": 700},
        headers=wh2,
    )
    assert denied.status_code == 403

    # 4. Approved worker logs work with EMP code -> worker cannot self-confirm!
    entry_res = wc1.post(
        "/api/entries",
        json={
            "employer_code": e1["identity_code"],
            "hours": 8,
            "amount": 750,
            "work_description": "Plastering site A",
        },
        headers=wh1,
    )
    assert entry_res.status_code == 201
    entry = entry_res.get_json()["entry"]
    assert entry["employer_code"] == e1["identity_code"]
    assert entry["work_description"] == "Plastering site A"

    self_conf = wc1.post(f"/api/entries/{entry['id']}/status", json={"status": "confirmed"}, headers=wh1)
    assert self_conf.status_code == 403

    # Employer confirms & marks paid
    assert ec1.post(f"/api/entries/{entry['id']}/status", json={"status": "confirmed"}, headers=eh1).status_code == 200
    paid = ec1.post(f"/api/entries/{entry['id']}/status", json={"status": "paid", "payment_amount": 750}, headers=eh1)
    assert paid.status_code == 200
    assert paid.get_json()["entry"]["status"] == "paid"

    # 5. Worker disconnects -> status becomes disconnected, historical record preserved, new logging blocked
    dc = wc1.post(f"/api/connections/{c1_id}/disconnect", json={}, headers=wh1)
    assert dc.status_code == 200
    assert dc.get_json()["connection"]["status"] == "disconnected"

    blocked_after = wc1.post(
        "/api/entries",
        json={"employer_code": e1["identity_code"], "hours": 6, "amount": 600},
        headers=wh1,
    )
    assert blocked_after.status_code == 403

    w_conns = wc1.get("/api/connections").get_json()["connections"]
    assert w_conns[0]["status"] == "disconnected"


def test_similar_employer_names_resolution_and_guest_isolation(app_instance):
    wc, w, wh = _register(app_instance, "9666600001", "1234", "Sita", "worker")
    ec1, e1, eh1 = _register(app_instance, "9666600002", "1234", "Arun Kumar", "employer")
    ec2, e2, eh2 = _register(app_instance, "9666600003", "1234", "Arun Sharma", "employer")
    ec3, e3, eh3 = _register(app_instance, "9666600004", "1234", "Arun Unlinked", "employer")

    for ec, emp, eh in ((ec1, e1, eh1), (ec2, e2, eh2)):
        rq = wc.post("/api/connections/request", json={"employer_code": emp["identity_code"]}, headers=wh)
        assert rq.status_code == 201
        cid = rq.get_json()["connection"]["id"]
        assert ec.post(f"/api/connections/{cid}/respond", json={"decision": "approved"}, headers=eh).status_code == 200

    # CSRF token required on POST /api/employers/resolve
    assert wc.post("/api/employers/resolve", json={"query": "Arun"}).status_code == 403

    # Resolving "Arun" returns ONLY the 2 approved matches (never Arun Unlinked)
    amb = wc.post("/api/employers/resolve", json={"query": "Arun"}, headers=wh)
    assert amb.status_code == 200
    amb_data = amb.get_json()
    assert amb_data["status"] == "multiple"
    codes = {m["identity_code"] for m in amb_data["matches"]}
    assert codes == {e1["identity_code"], e2["identity_code"]}
    assert e3["identity_code"] not in codes

    # Resolving exact code returns single match
    exact = wc.post("/api/employers/resolve", json={"query": e2["identity_code"]}, headers=wh)
    assert exact.status_code == 200
    assert exact.get_json()["status"] == "single"
    assert exact.get_json()["matches"][0]["identity_code"] == e2["identity_code"]

    # Unknown name returns none
    none_res = wc.post("/api/employers/resolve", json={"query": "UnknownBoss"}, headers=wh)
    assert none_res.status_code == 200
    assert none_res.get_json()["status"] == "none"

    # Guest cannot lookup, list connections, resolve, request, or mutate entries
    guest = app_instance.test_client()
    assert guest.get(f"/api/connections/lookup?code={e1['identity_code']}").status_code == 401
    assert guest.get("/api/connections").status_code == 401
    assert guest.post("/api/employers/resolve", json={"query": "Arun"}).status_code == 401
    assert guest.post("/api/connections/request", json={"employer_code": e1["identity_code"]}).status_code == 401
    assert guest.post("/api/entries", json={"employer_code": e1["identity_code"], "hours": 8, "amount": 500}).status_code == 401
    g_entries = guest.get("/api/entries").get_json()["entries"]
    assert [e["employer"] for e in g_entries] == ["Gupta", "Sharma", "Verma"]
    assert all(e["is_demo"] is True for e in g_entries)
