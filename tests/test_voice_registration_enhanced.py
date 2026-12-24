"""Tests for the enhanced conversational voice-first registration and single-field manual fallback."""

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
    db_file = tmp_path / "enhanced_voice_auth.db"
    flask_app = create_app(str(db_file))
    flask_app.config["TESTING"] = True
    return flask_app


@pytest.fixture()
def client(app_instance):
    with app_instance.test_client() as test_client:
        yield test_client


def test_enhanced_ui_controls_and_progress_markers_present(client):
    res = client.get("/")
    assert res.status_code == 200
    html = res.get_data(as_text=True)

    for marker in (
        'id="auth-progress-wrap"',
        'id="auth-progress-fill"',
        'id="auth-confirmed-chips"',
        'id="auth-recognized-card"',
        'id="auth-single-manual-box"',
        'id="auth-single-role-worker"',
        'id="auth-single-role-employer"',
        'id="auth-single-name-input"',
        'id="auth-single-phone-input"',
        'id="auth-single-submit-btn"',
        'id="auth-confirm-controls"',
        'id="auth-voice-confirm-btn"',
        'id="auth-voice-reject-btn"',
        'id="auth-voice-controls"',
        'id="auth-voice-start-btn"',
        'id="auth-type-instead-btn"',
        'id="auth-voice-cancel-btn"',
        'id="conn-voice-yesno"',
        'id="conn-voice-yes-btn"',
        'id="conn-voice-no-btn"',
        'Start Speaking',
        'Enter Manually',
    ):
        assert marker in html

    # No duplicate or obsolete controls remain anywhere in index.html
    for forbidden in (
        'id="auth-retry-choice-box"',
        'id="auth-choice-try-speaking-btn"',
        'id="auth-choice-enter-manual-btn"',
        'id="auth-voice-repeat-btn"',
        'id="auth-voice-retry-btn"',
        'Repeat Question',
        'A. Try Speaking Again',
        'B. Enter Manually',
    ):
        assert forbidden not in html

    # Confirm screen container holds ONLY exact YES and NO buttons
    conf_start = html.index('id="auth-confirm-controls"')
    conf_end = html.index("</div>", conf_start)
    conf_html = html[conf_start:conf_end]
    assert conf_html.count("<button") == 2
    assert 'btn-yes' in conf_html and 'btn-no' in conf_html

    # Normal voice control row holds exact 3 actions (Start Speaking / Try Speaking Again, Enter Manually, Cancel)
    start_idx = html.index('id="auth-voice-controls"')
    end_idx = html.index("</section>", start_idx)
    controls_html = html[start_idx:end_idx]
    assert controls_html.count("<button") == 3

    # Connection confirmation row also holds exact 2 YES / NO buttons
    conn_start = html.index('id="conn-voice-yesno"')
    conn_end = html.index("</div>", conn_start)
    conn_html = html[conn_start:conn_end]
    assert conn_html.count("<button") == 2


def test_standardized_yes_no_confirmation_and_six_language_localization():
    script = r"""
    global.window = global;
    require('./static/languages.js');
    const VA = require('./static/voice_auth.js');

    (async () => {
      // 1. Verify localization across all 6 languages
      const langs = ['en', 'hi', 'te', 'ta', 'bn', 'mr'];
      const localeCheck = {};
      for (const code of langs) {
        const p = global.DIHADI_AUTH_PROMPTS[code];
        localeCheck[code] = {
          yesLabel: p && p.yesLabel,
          noLabel: p && p.noLabel,
          summarySample: p && typeof p.summaryAsk === 'function'
            ? p.summaryAsk(p.roleWorkerLabel, 'Ramesh', '9 8 7 6 5 4 3 2 1 0')
            : '',
        };
      }

      // 2. Verify confirmation screen separation & YES/NO state machine:
      //    - Role confirmed with YES (preserves confirmed.role)
      //    - Name entered manually -> transitions to YES/NO confirming -> user clicks NO -> rejects name, returns to 'name' via voice, preserves role!
      //    - Name spoken 'Suresh' -> user clicks YES -> advances to 'phone' -> spoken -> YES -> keypad PIN + confirm -> summary -> YES!
      const screenButtonsLog = [];
      const spokenAll = [];
      const submitted = [];
      const listenReplies = [
        'worker',               // voice role
        // voice role confirm -> clicked via confirmCurrent() (YES)
        // Name -> Enter Manually clicked immediately -> typed 'Wrong Name' -> NO clicked -> returned to voice 'name'!
        'Suresh',               // re-asked 'name' via voice after NO!
        '9876543210',           // phone via voice after name YES!
      ];
      let lIdx = 0;
      let rejectManualOnce = true;

      let manualTriggered = false;
      const ctrl = VA.createVoiceAuthController({
        speak: async (t, lang) => { spokenAll.push({ t, lang }); },
        listen: async () => {
          if (ctrl.getState().subState === 'confirming') {
            return new Promise(() => {}); // wait for YES / NO button tap on confirmation screens
          }
          // First time entering 'name' listening, pause until Enter Manually interrupts cleanly
          if (ctrl.getState().step === 'name' && !manualTriggered) {
            return new Promise(() => {});
          }
          const val = listenReplies[lIdx++];
          if (val !== undefined) return val;
          return new Promise(() => {});
        },
        abortListen: () => {},
        stopSpeak: () => {},
        detectYesNo: (t) => global.DIHADI_YES_NO.detect(t),
        getLang: () => ({ code: 'en-IN', base: 'en', hasPrompts: true }),
        onStepChange: (info) => {
          // Record mutually exclusive control visibility per subState
          const buttonsShown = info.subState === 'confirming'
            ? ['YES', 'NO']
            : info.subState === 'manual_field'
            ? ['Submit', 'Start Speaking', 'Cancel']
            : info.subState === 'keypad'
            ? ['Keypad', 'Cancel']
            : ['Start Speaking', 'Enter Manually', 'Cancel'];
          screenButtonsLog.push({ step: info.step, subState: info.subState, buttonsShown, confirmed: info.confirmed });
        },
        onAwaitConfirm: (isAwaiting) => {
          if (!isAwaiting) return;
          const st = ctrl.getState();
          setTimeout(() => {
            const cur = ctrl.getState();
            if (cur.subState !== 'confirming') return;
            if (st.step === 'name' && cur.name === 'Wrong Name' && rejectManualOnce) {
              rejectManualOnce = false;
              ctrl.rejectCurrent(); // Click NO after manual entry
            } else {
              ctrl.confirmCurrent(); // Click YES
            }
          }, 5);
        },
        onSubmitRegister: async (p) => submitted.push(p),
      });

      ctrl.start('register');
      for (let i = 0; i < 60 && !(ctrl.getState().step === 'name' && ctrl.getState().subState === 'listening'); i++) {
        await new Promise((r) => setTimeout(r, 5));
      }
      // Switch to manual for name right while listening -> submit 'Wrong Name' -> YES/NO screen -> NO clicked -> voice re-asks name -> Suresh -> YES -> Phone -> YES -> Keypad!
      manualTriggered = true;
      ctrl.enterManualForCurrentField();
      await ctrl.submitManualField('Wrong Name');
      for (let i = 0; i < 120 && ctrl.getState().step !== 'pin'; i++) {
        await new Promise((r) => setTimeout(r, 5));
      }
      const confirmedBeforePin = ctrl.getState().confirmed;
      await ctrl.submitKeypadPin('0420');
      await ctrl.submitKeypadConfirm('0420');

      const confirmScreens = screenButtonsLog.filter((s) => s.subState === 'confirming');
      const noPinInConfirmSpeech = spokenAll.every((s) => !s.t.includes('0420'));

      console.log(JSON.stringify({
        localeCheck,
        confirmScreens,
        confirmedBeforePin,
        submitted,
        noPinInConfirmSpeech,
        sawNameVoiceReturnAfterNo: screenButtonsLog.some(
          (s) => s.step === 'name' && s.subState === 'listening' && s.confirmed.role === 'worker' && s.confirmed.name === ''
        ),
      }));
    })();
    """
    out = _run_node(script)
    for lang in ("en", "hi", "te", "ta", "bn", "mr"):
        assert out["localeCheck"][lang]["yesLabel"]
        assert out["localeCheck"][lang]["noLabel"]
        assert "0420" not in out["localeCheck"][lang]["summarySample"]

    assert len(out["confirmScreens"]) >= 4
    assert all(s["buttonsShown"] == ["YES", "NO"] for s in out["confirmScreens"])
    assert out["sawNameVoiceReturnAfterNo"] is True
    assert out["confirmedBeforePin"] == {
        "role": "worker",
        "name": "Suresh",
        "phone": "9876543210",
    }
    assert out["submitted"] == [
        {"role": "worker", "name": "Suresh", "phone": "9876543210", "pin": "0420"}
    ]
    assert out["noPinInConfirmSpeech"] is True


def test_simplified_three_button_state_transitions_and_counter_reset():
    script = r"""
    global.window = global;
    require('./static/languages.js');
    const VA = require('./static/voice_auth.js');

    (async () => {
      const statesSeen = [];
      let round = 0;
      const ctrl = VA.createVoiceAuthController({
        speak: async () => {},
        listen: async () => {
          round += 1;
          if (round === 1) throw { code: 'no-speech' }; // attempt 1 fails
          if (round <= 3) throw { code: 'no-speech' }; // hits 3 attempts -> retry_choice
          return new Promise(() => {}); // hangs after retrySpeakingAfterLimit
        },
        abortListen: () => {},
        stopSpeak: () => {},
        detectYesNo: (t) => global.DIHADI_YES_NO.detect(t),
        getLang: () => ({ code: 'en-IN', base: 'en', name: 'English', hasPrompts: true }),
        onStepChange: (info) => statesSeen.push({ subState: info.subState, failedAttempts: info.failedAttempts, step: info.step }),
        onRetryLimitChoice: () => {},
      });

      const visibleButtons = (s) => {
        const startLabel = (s.failedAttempts > 0 || s.subState === 'retry_choice' || s.subState === 'confirming')
          ? 'Try Speaking Again'
          : 'Start Speaking';
        return [startLabel, 'Enter Manually', 'Cancel'];
      };

      ctrl.start('register');
      for (let i = 0; i < 60 && ctrl.getState().subState !== 'retry_choice'; i++) {
        await new Promise((r) => setTimeout(r, 5));
      }
      const stateAtLimit = ctrl.getState();

      // Clicking Try Speaking Again resets attempt counter to 0 and restarts listening on same field
      ctrl.retrySpeakingAfterLimit();
      await new Promise((r) => setTimeout(r, 15));
      const stateAfterRetry = ctrl.getState();
      ctrl.cancel();

      const beforeFailButtons = visibleButtons(statesSeen.find((s) => s.subState === 'listening' && s.failedAttempts === 0));
      const afterOneFailButtons = visibleButtons(statesSeen.find((s) => s.failedAttempts === 1));
      const atLimitButtons = visibleButtons(stateAtLimit);

      console.log(JSON.stringify({
        beforeFailButtons,
        afterOneFailButtons,
        atLimitButtons,
        limitFailedCount: stateAtLimit.failedAttempts,
        stateAfterRetryFailedCount: stateAfterRetry.failedAttempts,
        stateAfterRetrySubState: stateAfterRetry.subState,
        stateAfterRetryStep: stateAfterRetry.step,
        cancelActive: ctrl.getState().active,
      }));
    })();
    """
    out = _run_node(script)
    assert out["beforeFailButtons"] == ["Start Speaking", "Enter Manually", "Cancel"]
    assert out["afterOneFailButtons"] == ["Try Speaking Again", "Enter Manually", "Cancel"]
    assert out["atLimitButtons"] == ["Try Speaking Again", "Enter Manually", "Cancel"]
    assert out["limitFailedCount"] == 3
    assert out["stateAfterRetryFailedCount"] == 0
    assert out["stateAfterRetrySubState"] == "listening"
    assert out["stateAfterRetryStep"] == "role"
    assert out["cancelActive"] is False


def test_full_six_step_voice_registration_and_pin_privacy():
    script = r"""
    global.window = global;
    require('./static/languages.js');
    const VA = require('./static/voice_auth.js');

    (async () => {
      const spoken = [];
      const statuses = [];
      const stepsSeen = [];
      const keypadEvents = [];
      const submitted = [];
      const listens = [
        'worker',               // role
        'yes',                  // confirm role
        'Ramesh',               // name (misread / rejected)
        'no',                   // reject readback
        'Suresh Reddy',         // name retry
        'yes',                  // confirm name
        '9876543210',           // phone
        'yes',                  // confirm phone
        'yes',                  // confirm final summary
      ];
      let idx = 0;

      const ctrl = VA.createVoiceAuthController({
        speak: async (text, lang) => { spoken.push({ text, lang }); },
        listen: async () => listens[idx++],
        abortListen: () => {},
        stopSpeak: () => {},
        detectYesNo: (t) => global.DIHADI_YES_NO.detect(t),
        getLang: () => ({ code: 'en-IN', base: 'en', name: 'English', hasPrompts: true }),
        onStepChange: (info) => stepsSeen.push({ step: info.step, sub: info.subState, idx: info.stepIndex, total: info.totalSteps, confirmed: info.confirmed }),
        onStatus: (m) => statuses.push(m),
        onShowPinKeypad: (info) => keypadEvents.push(info),
        onRetryLimitChoice: () => {},
        onRequestManualField: () => {},
        onSubmitRegister: async (payload) => submitted.push(payload),
      });

      ctrl.start('register');
      for (let i = 0; i < 60 && ctrl.getState().step !== 'pin'; i++) {
        await new Promise((r) => setTimeout(r, 5));
      }

      // Step 4: Enter leading-zero PIN on keypad -> Step 5: mismatch preserves confirmed fields -> re-enter & match -> Step 6 summary
      await ctrl.submitKeypadPin('0042');
      const stepBeforeMismatch = ctrl.getState().step;
      const mismatch = await ctrl.submitKeypadConfirm('0099');
      const confirmedAfterMismatch = ctrl.getState().confirmed;
      await ctrl.submitKeypadPin('0042');
      const confirmRes = await ctrl.submitKeypadConfirm('0042');

      const pinLeaked = spoken.some((s) => s.text.includes('0042') || s.text.includes('0099')) ||
                        statuses.some((m) => m.includes('0042') || m.includes('0099')) ||
                        JSON.stringify(stepsSeen).includes('0042');

      console.log(JSON.stringify({
        stepBeforeMismatch,
        mismatch,
        confirmedAfterMismatch,
        confirmRes,
        submitted,
        keypadEvents,
        pinLeaked,
        totalStepsSeen: stepsSeen.map((s) => `${s.step}:${s.sub}:${s.idx}/${s.total}`),
      }));
    })();
    """
    out = _run_node(script)
    assert out["stepBeforeMismatch"] == "pin_confirm"
    assert out["mismatch"]["ok"] is False
    assert out["mismatch"]["code"] == "mismatch"
    # Confirmed Role, Name, Phone MUST be preserved across PIN mismatch
    assert out["confirmedAfterMismatch"] == {
        "role": "worker",
        "name": "Suresh Reddy",
        "phone": "9876543210",
    }
    assert out["confirmRes"]["ok"] is True
    assert out["submitted"] == [
        {"role": "worker", "name": "Suresh Reddy", "phone": "9876543210", "pin": "0042"}
    ]
    assert out["keypadEvents"][0] == {"mode": "register"}
    assert out["keypadEvents"][1] == {"mode": "register", "step": "pin_confirm"}
    assert out["pinLeaked"] is False


def test_three_failed_attempts_choice_and_manual_entry_auto_resumes_voice():
    script = r"""
    global.window = global;
    require('./static/languages.js');
    const VA = require('./static/voice_auth.js');

    (async () => {
      const spoken = [];
      const retryChoices = [];
      const manualRequests = [];
      const keypadEvents = [];
      // Role captured by voice ('employer' + 'yes'), then Name fails 3 times -> A (retry speaking) -> fails 3 times -> B (enter manually)
      // Manual name 'Lakshmi Devi' -> TTS confirm -> auto resumes Step 3 (Phone) via voice!
      const scriptReplies = [
        'employer', 'yes',
        // Name round 1 (3 failures):
        '...', '', '123',
        // Name round 2 after Option A (3 silences):
        { err: 'no-speech' }, { err: 'no-speech' }, { err: 'no-speech' },
        // Confirm manually-entered name:
        'yes',
        // Automatic return to Step 3 (Phone) via voice WITHOUT clicking Start Speaking again!
        '9876501234', 'yes',
      ];
      let idx = 0;

      const ctrl = VA.createVoiceAuthController({
        speak: async (text, lang) => spoken.push({ text, lang }),
        listen: async () => {
          const item = scriptReplies[idx++];
          if (item && typeof item === 'object' && item.err) throw { code: item.err };
          return item;
        },
        abortListen: () => {},
        stopSpeak: () => {},
        detectYesNo: (t) => global.DIHADI_YES_NO.detect(t),
        getLang: () => ({ code: 'hi-IN', base: 'hi', name: 'Hindi', hasPrompts: true }),
        onRetryLimitChoice: (info) => retryChoices.push(info),
        onRequestManualField: (info) => manualRequests.push(info),
        onShowPinKeypad: (info) => keypadEvents.push(info),
      });

      ctrl.start('register');
      for (let i = 0; i < 60 && ctrl.getState().subState !== 'retry_choice'; i++) {
        await new Promise((r) => setTimeout(r, 5));
      }
      const after3Failures = ctrl.getState();

      // Choose A: Try Speaking Again -> fails 3 silences -> back to retry_choice
      ctrl.retrySpeakingAfterLimit();
      for (let i = 0; i < 60 && retryChoices.length < 2; i++) {
        await new Promise((r) => setTimeout(r, 5));
      }
      const after3Silences = ctrl.getState();

      // Choose B: Enter Manually -> opens manual entry for ONLY 'name'
      ctrl.enterManualForCurrentField();
      await new Promise((r) => setTimeout(r, 15));
      const duringManual = ctrl.getState();

      // Invalid manual name rejected without advancing; valid manual name reads back via TTS, confirms, and auto-resumes voice to Step 4!
      const badManual = await ctrl.submitManualField('1');
      const okManual = await ctrl.submitManualField('Lakshmi Devi');

      for (let i = 0; i < 60 && ctrl.getState().step !== 'pin'; i++) {
        await new Promise((r) => setTimeout(r, 5));
      }
      const finalState = ctrl.getState();

      console.log(JSON.stringify({
        after3Failures,
        after3Silences,
        duringManual,
        retryChoicesCount: retryChoices.length,
        manualRequests,
        badManual,
        okManual,
        finalState,
        keypadEvents,
        spokenHiCount: spoken.filter((s) => s.lang === 'hi-IN').length,
        readBackManualName: spoken.some((s) => s.text.includes('Lakshmi Devi')),
      }));
    })();
    """
    out = _run_node(script)
    assert out["after3Failures"]["step"] == "name"
    assert out["after3Failures"]["subState"] == "retry_choice"
    assert out["after3Failures"]["confirmed"]["role"] == "employer"

    # Silence NEVER confirms or advances past retry_choice
    assert out["retryChoicesCount"] == 2
    assert out["after3Silences"]["subState"] == "retry_choice"
    assert out["after3Silences"]["step"] == "name"

    # Option B opens ONLY 'name' manual field while preserving confirmed role
    assert out["duringManual"]["subState"] == "manual_field"
    assert out["manualRequests"] == [
        {
            "mode": "register",
            "step": "name",
            "field": "name",
            "currentValue": "",
            "confirmed": {"role": "employer", "name": "", "phone": ""},
            "hint": out["manualRequests"][0]["hint"],
        }
    ]
    assert out["badManual"]["ok"] is False
    assert out["okManual"] == {"ok": True, "confirmed": True, "nextStep": "phone"}
    assert out["readBackManualName"] is True

    # Automatically continued voice phone step and reached private PIN keypad without clicking Start Speaking
    assert out["finalState"]["step"] == "pin"
    assert out["finalState"]["confirmed"] == {
        "role": "employer",
        "name": "Lakshmi Devi",
        "phone": "9876501234",
    }
    assert out["keypadEvents"] == [{"mode": "register"}]
    assert out["spokenHiCount"] >= 6


def test_manual_entry_any_time_login_fallback_cancel_and_languages():
    script = r"""
    global.window = global;
    require('./static/languages.js');
    const VA = require('./static/voice_auth.js');

    (async () => {
      // Test 1: Login flow -> user taps Enter Manually anytime on Phone -> types number -> confirms -> auto moves to keypad -> submits login
      const logins = [];
      const spokenTe = [];
      const ctrl = VA.createVoiceAuthController({
        speak: async (text, lang) => spokenTe.push({ text, lang }),
        listen: async () => new Promise(() => {}), // listening hangs cleanly until interrupted by Enter Manually or Confirm button
        abortListen: () => {},
        stopSpeak: () => {},
        detectYesNo: (t) => global.DIHADI_YES_NO.detect(t),
        getLang: () => ({ code: 'te-IN', base: 'te', name: 'Telugu', hasPrompts: true }),
        onAwaitConfirm: (awaiting) => {
          if (awaiting) setTimeout(() => ctrl.confirmCurrent(), 10);
        },
        onSubmitLogin: async (payload) => logins.push(payload),
      });

      ctrl.start('login');
      await new Promise((r) => setTimeout(r, 15));
      ctrl.enterManualForCurrentField();
      await new Promise((r) => setTimeout(r, 20));
      const manualSubState = ctrl.getState().subState;

      await ctrl.submitManualField('9988776655');
      for (let i = 0; i < 40 && ctrl.getState().step !== 'pin'; i++) {
        await new Promise((r) => setTimeout(r, 5));
      }
      const stepAtLoginKeypad = ctrl.getState().step;
      await ctrl.submitKeypadPin('0123');

      // Test 2: Cancel mid-flow clears active state and never submits
      let cancelledCalled = false;
      const ctrlCancel = VA.createVoiceAuthController({
        speak: async () => {},
        listen: async () => 'cancel',
        abortListen: () => {},
        stopSpeak: () => {},
        detectYesNo: (t) => global.DIHADI_YES_NO.detect(t),
        getLang: () => ({ code: 'en-IN', base: 'en', name: 'English', hasPrompts: true }),
        onCancel: () => { cancelledCalled = true; },
      });
      ctrlCancel.start('register');
      for (let i = 0; i < 30 && ctrlCancel.getState().active; i++) {
        await new Promise((r) => setTimeout(r, 5));
      }

      console.log(JSON.stringify({
        manualSubState,
        stepAtLoginKeypad,
        logins,
        spokenAllTe: spokenTe.every((s) => s.lang === 'te-IN'),
        cancelledCalled,
        cancelState: ctrlCancel.getState(),
        teRetryHint: Boolean(global.DIHADI_AUTH_PROMPTS.te.retryChoiceAsk),
        hiRetryHint: Boolean(global.DIHADI_AUTH_PROMPTS.hi.retryChoiceAsk),
        enRetryHint: Boolean(global.DIHADI_AUTH_PROMPTS.en.retryChoiceAsk),
      }));
    })();
    """
    out = _run_node(script)
    assert out["manualSubState"] == "manual_field"
    assert out["stepAtLoginKeypad"] == "pin"
    assert out["logins"] == [{"phone": "9988776655", "pin": "0123"}]
    assert out["spokenAllTe"] is True
    assert out["cancelledCalled"] is True
    assert out["cancelState"]["active"] is False
    assert out["teRetryHint"] and out["hiRetryHint"] and out["enRetryHint"]
