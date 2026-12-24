"""Stage 4 tests: Voice-first authentication state machine, safety bounds, PIN privacy, and auth security."""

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
LANG_JS_PATH = os.path.join(ROOT_DIR, "static", "languages.js")
VOICE_AUTH_JS_PATH = os.path.join(ROOT_DIR, "static", "voice_auth.js")
APP_JS_PATH = os.path.join(ROOT_DIR, "static", "app.js")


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
    assert res.returncode == 0, f"Node script failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    assert res.stdout is not None and res.stdout.strip(), "Node produced no stdout output"
    return json.loads(res.stdout.strip().splitlines()[-1])


@pytest.fixture()
def app_instance(tmp_path):
    db_file = tmp_path / "stage4_dihadi.db"
    flask_app = create_app(str(db_file))
    flask_app.config["TESTING"] = True
    return flask_app


@pytest.fixture()
def client(app_instance):
    with app_instance.test_client() as test_client:
        yield test_client


def test_stage4_html_and_assets_served(client):
    res = client.get("/")
    assert res.status_code == 200
    html = res.get_data(as_text=True)

    for marker in (
        'id="auth-modal"',
        'id="auth-lang-btn"',
        'id="auth-voice-cap-note"',
        'id="auth-voice-panel"',
        'id="auth-voice-start-btn"',
        'id="auth-voice-status"',
        'id="auth-confirm-controls"',
        'id="auth-voice-confirm-btn"',
        'id="auth-voice-reject-btn"',
        'id="auth-type-instead-btn"',
        'id="auth-voice-cancel-btn"',
        'id="auth-pin-input"',
        'id="auth-pin-confirm-input"',
        '<script src="/static/voice_auth.js"></script>',
    ):
        assert marker in html

    for removed in (
        'id="auth-voice-repeat-btn"',
        'id="auth-voice-retry-btn"',
        'id="auth-retry-choice-box"',
    ):
        assert removed not in html

    assert client.get("/static/voice_auth.js").status_code == 200
    assert client.get("/static/languages.js").status_code == 200
    assert client.get("/static/app.js").status_code == 200


def test_javascript_files_pass_syntax_check():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js not installed in PATH")
    for path in (LANG_JS_PATH, VOICE_AUTH_JS_PATH, APP_JS_PATH):
        res = subprocess.run(
            [node, "--check", path],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        assert res.returncode == 0, f"Syntax check failed for {path}: {res.stderr}"


def test_pin_privacy_static_checks():
    for path in (APP_JS_PATH, VOICE_AUTH_JS_PATH):
        with open(path, "r", encoding="utf-8") as f:
            src = f.read()
        # Never pass PIN variables or values to speak() / speakStep() or console.log()
        assert not re.search(r"speak(?:Step)?\([^)]*\bpin(?:1|2|Confirm)?\b", src, re.IGNORECASE)
        assert not re.search(r"console\.\w+\([^)]*\bpin(?:1|2|Confirm)?\b", src, re.IGNORECASE)


def test_voice_registration_full_flow_and_pin_privacy():
    script = r"""
    global.window = global;
    require('./static/languages.js');
    const VA = require('./static/voice_auth.js');

    (async () => {
      const spoken = [];
      const statuses = [];
      const fieldUpdates = [];
      const keypadEvents = [];
      const submitted = [];
      const listens = [
        'worker',               // role
        'yes',                  // confirm role
        'Ramesh Kumar',         // name
        'no',                   // reject name -> re-ask
        'Suresh',               // name retry
        'yes',                  // confirm name
        '98765 43210',          // phone
        'yes',                  // confirm phone
        // After PIN keypad step, summary confirm:
        'yes',
      ];
      let listenIdx = 0;
      let ctrl;

      ctrl = VA.createVoiceAuthController({
        speak: async (text, lang) => { spoken.push({ text, lang }); },
        listen: async () => {
          const next = listens[listenIdx++];
          if (next === undefined) return Promise.reject({ code: 'no-speech' });
          return next;
        },
        abortListen: () => {},
        stopSpeak: () => {},
        detectYesNo: (t) => global.DIHADI_YES_NO.detect(t),
        getLang: () => ({ code: 'en-IN', base: 'en', name: 'English', hasPrompts: true }),
        friendlyError: (e) => String(e && e.code || e),
        onFieldUpdate: (k, v) => fieldUpdates.push([k, v]),
        onStatus: (m, w) => statuses.push({ m, w }),
        onShowPinKeypad: async (info) => keypadEvents.push(info),
        onSubmitRegister: async (payload) => submitted.push(payload),
        onFallbackToManual: () => {},
        onCancel: () => {},
      });

      const sid = ctrl.start('register');
      // Wait for async voice steps up to keypad entry
      for (let i = 0; i < 40 && ctrl.getState().step !== 'pin'; i++) {
        await new Promise((r) => setTimeout(r, 5));
      }
      const stepAtKeypad = ctrl.getState().step;

      // Mismatched PIN must fail privately and NOT submit
      const badPin = await ctrl.finishRegistrationSummaryAndConfirm(sid, {
        role: 'worker',
        name: 'Suresh',
        phone: '9876543210',
        pin1: '0420',
        pin2: '0421',
      });

      // Matching PIN with leading zero triggers summary confirmation WITHOUT speaking PIN
      const okSummary = await ctrl.finishRegistrationSummaryAndConfirm(sid, {
        role: 'worker',
        name: 'Suresh',
        phone: '9876543210',
        pin1: '0420',
        pin2: '0420',
      });

      const pinSpoken = spoken.some((s) => s.text.includes('0420') || s.text.includes('0421'));
      const pinInStatus = statuses.some((s) => s.m.includes('0420') || s.m.includes('0421'));

      console.log(JSON.stringify({
        stepAtKeypad,
        keypadEvents,
        badPin,
        okSummary,
        submitted,
        pinSpoken,
        pinInStatus,
        spokenTexts: spoken.map((s) => s.text),
      }));
    })();
    """
    out = _run_node(script)
    assert out["stepAtKeypad"] == "pin"
    assert out["keypadEvents"] == [{"mode": "register"}]
    assert out["badPin"]["ok"] is False
    assert out["badPin"]["code"] == "mismatch"
    assert out["okSummary"]["ok"] is True
    assert out["submitted"] == [
        {"role": "worker", "name": "Suresh", "phone": "9876543210", "pin": "0420"}
    ]
    assert out["pinSpoken"] is False
    assert out["pinInStatus"] is False
    assert any("Suresh" in t for t in out["spokenTexts"])


def test_voice_login_flow_phone_confirm_and_keypad():
    script = r"""
    global.window = global;
    require('./static/languages.js');
    const VA = require('./static/voice_auth.js');

    (async () => {
      const spoken = [];
      const fields = [];
      const keypadEvents = [];
      const listens = ['తొమ్మిది ఎనిమిది ఏడు ఆరు ఐదు నాలుగు మూడు రెండు ఒకటి సున్నా', 'అవును'];
      let idx = 0;

      const ctrl = VA.createVoiceAuthController({
        speak: async (text, lang) => spoken.push({ text, lang }),
        listen: async () => listens[idx++],
        abortListen: () => {},
        stopSpeak: () => {},
        detectYesNo: (t) => global.DIHADI_YES_NO.detect(t),
        getLang: () => ({ code: 'te-IN', base: 'te', name: 'Telugu', hasPrompts: true }),
        friendlyError: (e) => String(e),
        onFieldUpdate: (k, v) => fields.push([k, v]),
        onShowPinKeypad: (info) => keypadEvents.push(info),
        onSubmitRegister: async () => {},
        onFallbackToManual: () => {},
      });

      ctrl.start('login');
      for (let i = 0; i < 30 && ctrl.getState().step !== 'pin'; i++) {
        await new Promise((r) => setTimeout(r, 5));
      }
      console.log(JSON.stringify({
        state: ctrl.getState(),
        fields,
        keypadEvents,
        speakLangs: spoken.map((s) => s.lang),
      }));
    })();
    """
    out = _run_node(script)
    assert out["state"]["step"] == "pin"
    assert out["fields"] == [["phone", "9876543210"]]
    assert out["keypadEvents"] == [{"mode": "login"}]
    assert all(lang == "te-IN" for lang in out["speakLangs"])


def test_three_attempt_limit_silence_never_confirms_and_fallbacks():
    script = r"""
    global.window = global;
    require('./static/languages.js');
    const VA = require('./static/voice_auth.js');

    (async () => {
      // Scenario A: 3 consecutive silence (no-speech) events on role capture -> manual fallback
      let fallbackCountA = 0;
      let submittedA = false;
      let listenCallsA = 0;
      const ctrlA = VA.createVoiceAuthController({
        speak: async () => {},
        listen: async () => { listenCallsA += 1; throw { code: 'no-speech' }; },
        abortListen: () => {},
        stopSpeak: () => {},
        detectYesNo: (t) => global.DIHADI_YES_NO.detect(t),
        getLang: () => ({ code: 'en-IN', base: 'en', name: 'English', hasPrompts: true }),
        onSubmitRegister: async () => { submittedA = true; },
        onFallbackToManual: () => { fallbackCountA += 1; },
      });
      ctrlA.start('register');
      for (let i = 0; i < 40 && ctrlA.getState().active; i++) {
        await new Promise((r) => setTimeout(r, 5));
      }

      // Scenario B: Valid role, then 3 consecutive silences during confirmation -> NEVER auto-confirms!
      let fallbackCountB = 0;
      let listenCallsB = 0;
      const ctrlB = VA.createVoiceAuthController({
        speak: async () => {},
        listen: async () => {
          listenCallsB += 1;
          if (listenCallsB === 1) return 'worker';
          throw { code: 'no-speech' };
        },
        abortListen: () => {},
        stopSpeak: () => {},
        detectYesNo: (t) => global.DIHADI_YES_NO.detect(t),
        getLang: () => ({ code: 'hi-IN', base: 'hi', name: 'Hindi', hasPrompts: true }),
        onFallbackToManual: () => { fallbackCountB += 1; },
      });
      ctrlB.start('register');
      for (let i = 0; i < 40 && ctrlB.getState().active; i++) {
        await new Promise((r) => setTimeout(r, 5));
      }

      // Scenario C: Cancellation mid-flow + Confirm button override
      let cancelledC = 0;
      const ctrlC = VA.createVoiceAuthController({
        speak: async () => {},
        listen: async () => 'cancel',
        abortListen: () => {},
        stopSpeak: () => {},
        detectYesNo: (t) => global.DIHADI_YES_NO.detect(t),
        getLang: () => ({ code: 'en-IN', base: 'en', name: 'English', hasPrompts: true }),
        onCancel: () => { cancelledC += 1; },
      });
      ctrlC.start('login');
      for (let i = 0; i < 30 && ctrlC.getState().active; i++) {
        await new Promise((r) => setTimeout(r, 5));
      }

      console.log(JSON.stringify({
        maxAttempts: VA.MAX_VOICE_ATTEMPTS,
        listenCallsA,
        fallbackCountA,
        submittedA,
        stateA: ctrlA.getState(),
        listenCallsB,
        fallbackCountB,
        stateB: ctrlB.getState(),
        cancelledC,
        stateC: ctrlC.getState(),
      }));
    })();
    """
    out = _run_node(script)
    assert out["maxAttempts"] == 3
    assert out["listenCallsA"] == 3
    assert out["fallbackCountA"] == 1
    assert out["submittedA"] is False
    assert out["stateA"]["active"] is False
    assert out["stateA"]["step"] == "manual"

    # 1 initial listen ("worker") + 3 silence confirmation retries = 4 calls, never moved to name
    assert out["listenCallsB"] == 4
    assert out["fallbackCountB"] == 1
    assert out["stateB"]["step"] == "manual"
    assert out["stateB"]["name"] == ""

    assert out["cancelledC"] == 1
    assert out["stateC"]["active"] is False


def test_controls_confirm_button_type_instead_and_language_fallbacks():
    script = r"""
    global.window = global;
    require('./static/languages.js');
    const VA = require('./static/voice_auth.js');

    (async () => {
      // Capability checks: no SpeechRecognition, insecure context, and local unavailable language
      const noSr = await VA.detectRecognitionSupport(null, true, 'te-IN');
      const insecure = await VA.detectRecognitionSupport(function() {}, false, 'hi-IN');
      const localUnavail = await VA.detectRecognitionSupport(
        { available: async () => 'unavailable' },
        true,
        'mr-IN'
      );
      const localReady = await VA.detectRecognitionSupport(
        { available: async () => 'available' },
        true,
        'te-IN'
      );

      // Confirm button (tap fallback during confirmation) + Type Instead button
      let awaiting = false;
      let fallbackReason = '';
      let calls = 0;
      const ctrl = VA.createVoiceAuthController({
        speak: async () => {},
        listen: async () => {
          calls += 1;
          if (calls === 1) return '9876543210';
          return new Promise(() => {}); // hangs until Confirm button clicked!
        },
        abortListen: () => {},
        stopSpeak: () => {},
        detectYesNo: (t) => global.DIHADI_YES_NO.detect(t),
        getLang: () => ({ code: 'mr-IN', base: 'mr', name: 'Marathi', hasPrompts: false }),
        onAwaitConfirm: (flag) => {
          awaiting = flag;
          if (flag) setTimeout(() => ctrl.confirmCurrent(), 10);
        },
        onFallbackToManual: (reason) => { fallbackReason = reason || 'manual'; },
      });
      ctrl.start('login');
      for (let i = 0; i < 40 && ctrl.getState().step !== 'pin'; i++) {
        await new Promise((r) => setTimeout(r, 5));
      }
      const stepAfterConfirmBtn = ctrl.getState().step;
      ctrl.switchToManual('User chose Type Instead');

      console.log(JSON.stringify({
        noSr,
        insecure,
        localUnavail,
        localReady,
        tePromptsLang: VA.getAuthPrompts({ code: 'te-IN', base: 'te', hasPrompts: true }).speakLang,
        hiPromptsLang: VA.getAuthPrompts({ code: 'hi-IN', base: 'hi', hasPrompts: true }).speakLang,
        mrPromptsLang: VA.getAuthPrompts({ code: 'mr-IN', base: 'mr', hasPrompts: false }).speakLang,
        stepAfterConfirmBtn,
        manualState: ctrl.getState(),
        fallbackReason,
      }));
    })();
    """
    out = _run_node(script)
    assert out["noSr"]["available"] is False
    assert out["noSr"]["reason"] == "unsupported"
    assert out["insecure"]["available"] is False
    assert out["insecure"]["reason"] == "insecure"
    assert out["localUnavail"]["available"] is False
    assert out["localUnavail"]["reason"] == "lang-unsupported"
    assert out["localReady"]["available"] is True
    assert out["localReady"]["onDevice"] is True
    assert out["localReady"]["autoDetectSupported"] is False
    assert out["tePromptsLang"] == "te-IN"
    assert out["hiPromptsLang"] == "hi-IN"
    assert out["mrPromptsLang"] == "en-IN"
    assert out["stepAfterConfirmBtn"] == "pin"
    assert out["manualState"]["active"] is False
    assert out["manualState"]["step"] == "manual"
    assert out["fallbackReason"] == "User chose Type Instead"


def test_backend_leading_zero_pin_and_csrf_preserved(app_instance):
    c = app_instance.test_client()

    # Register worker with leading-zero PIN "0079"
    reg = c.post(
        "/api/auth/register",
        json={"phone": "9888811111", "pin": "0079", "name": "Lakshmi", "role": "worker"},
    )
    assert reg.status_code == 201
    data = reg.get_json()
    assert data["user"]["name"] == "Lakshmi"
    assert "pin" not in json.dumps(data).lower()
    csrf = data["csrf_token"]

    # State-changing logout requires CSRF header
    bad_logout = c.post("/api/auth/logout", json={})
    assert bad_logout.status_code == 403

    good_logout = c.post("/api/auth/logout", json={}, headers={"X-CSRF-Token": csrf})
    assert good_logout.status_code == 200

    # Login with exact leading-zero PIN "0079" succeeds; stripped/wrong variants fail
    bad_login = c.post("/api/auth/login", json={"phone": "9888811111", "pin": "0790"})
    assert bad_login.status_code == 401

    good_login = c.post("/api/auth/login", json={"phone": "9888811111", "pin": "0079"})
    assert good_login.status_code == 200
    assert good_login.get_json()["user"]["phone"] == "9888811111"
