// Voice-first authentication helpers and bounded state machine for Dihadi (Stage 4).
// Works in browser (window.DihadiVoiceAuth) and Node.js CommonJS for automated testing.

((root, factory) => {
  const api = factory(
    typeof window !== "undefined" ? window : globalThis
  );
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  }
  root.DihadiVoiceAuth = api;
})(typeof window !== "undefined" ? window : globalThis, (globalRef) => {
  "use strict";

  const MAX_VOICE_ATTEMPTS = 3;

  const INDIC_DIGITS_MAP = {
    "०": "0", "१": "1", "२": "2", "३": "3", "४": "4", "५": "5", "६": "6", "७": "7", "८": "8", "९": "9",
    "০": "0", "১": "1", "২": "2", "৩": "3", "৪": "4", "৫": "5", "৬": "6", "৭": "7", "৮": "8", "৯": "9",
    "௦": "0", "௧": "1", "௨": "2", "௩": "3", "௪": "4", "௫": "5", "௬": "6", "௭": "7", "௮": "8", "௯": "9",
    "౦": "0", "౧": "1", "౨": "2", "౩": "3", "౪": "4", "౫": "5", "౬": "6", "౭": "7", "౮": "8", "౯": "9",
  };

  const DIGIT_WORDS = {
    // English
    zero: "0", oh: "0", o: "0",
    one: "1", two: "2", three: "3", four: "4", five: "5",
    six: "6", seven: "7", eight: "8", nine: "9",
    // Hindi / Marathi (Latin & Devanagari)
    shunya: "0", sunna: "0", ek: "1", do: "2", don: "2", teen: "3",
    chaar: "4", char: "4", paanch: "5", panch: "5", chhah: "6", chhe: "6", che: "6", saha: "6",
    saat: "7", sat: "7", aath: "8", ath: "8", nau: "9",
    "शून्य": "0", "एक": "1", "दो": "2", "दोन": "2", "तीन": "3", "चार": "4",
    "पांच": "5", "पाँच": "5", "पाच": "5", "छह": "6", "छे": "6", "सहा": "6",
    "सात": "7", "आठ": "8", "नौ": "9", "नऊ": "9",
    // Telugu (Script & Latin)
    sunna_te: "0", okati: "1", oka: "1", rendu: "2", moodu: "3", naalugu: "4",
    aidu: "5", aaru: "6", yedu: "7", enimidi: "8", tommidi: "9",
    "సున్నా": "0", "ఒకటి": "1", "ఒక": "1", "రెండు": "2", "మూడు": "3", "నాలుగు": "4",
    "ఐదు": "5", "అయిదు": "5", "ఆరు": "6", "ఏడు": "7", "ఎనిమిది": "8", "తొమ్మిది": "9",
    // Tamil (Script & Latin)
    onnu: "1", onru: "1", irandu: "2", moonu: "3", naalu: "4", anju: "5",
    ezhu: "7", ettu: "8", onbathu: "9",
    "பூஜ்ஜியம்": "0", "ஒன்று": "1", "ஒண்ணு": "1", "இரண்டு": "2", "ரெண்டு": "2",
    "மூன்று": "3", "மூணு": "3", "நான்கு": "4", "நாலு": "4", "ஐந்து": "5", "அஞ்சு": "5",
    "ஆறு": "6", "ஏழு": "7", "எட்டு": "8", "ஒன்பது": "9",
    // Bengali
    "শূন্য": "0", "এক": "1", "দুই": "2", "তিন": "3", "চার": "4",
    "পাঁচ": "5", "ছয়": "6", "সাত": "7", "আট": "8", "নয়": "9",
  };

  const WORKER_WORDS = [
    "worker", "work", "labourer", "laborer", "labour", "helper", "mazdoor", "majdoor", "kaamgar",
    "मजदूर", "मज़दूर", "कामगार", "लेबर",
    "కార్మికుడు", "కార్మికురాలు", "వర్కర్", "కూలీ", "పనివాడు",
    "தொழிலாளி", "பணியாளர்", "கூலி",
    "কর্মী", "শ্রমিক", "মজুর",
    "कामगार", "मजूर",
  ];

  const EMPLOYER_WORDS = [
    "employer", "owner", "boss", "contractor", "maalik", "malik", "thekedar", "seth",
    "मालिक", "ठेकेदार", "सेठ",
    "యజమాని", "ఓనర్", "కాంట్రాక్టర్",
    "முதலாளி", "உரிமையாளர்",
    "মালিক", "ঠিকাদার",
    "मालक", "कंत्राटदार",
  ];

  function translateIndicDigits(str) {
    return String(str || "").replace(/[०-९০-৯௦-௯౦-౯]/g, (ch) => INDIC_DIGITS_MAP[ch] || ch);
  }

  function parseSpokenRole(transcript) {
    const cleaned = String(transcript || "").trim().toLowerCase();
    if (!cleaned) return null;
    const matchesWord = (words) =>
      words.some((w) => {
        const esc = w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
        return new RegExp(`(?:^|[\\s,.;:!?'"()\\-])${esc}(?=$|[\\s,.;:!?'"()\\-])`, "iu").test(cleaned);
      });

    const isWorker = matchesWord(WORKER_WORDS);
    const isEmployer = matchesWord(EMPLOYER_WORDS);
    if (isWorker && !isEmployer) return "worker";
    if (isEmployer && !isWorker) return "employer";
    return null;
  }

  function parseSpokenPhoneDigits(transcript) {
    const normalized = translateIndicDigits(transcript).toLowerCase();
    const tokens = normalized.split(/[\s,.;:!?'"()\-/+]+/).filter(Boolean);
    let digits = "";
    let multiplier = 1;

    for (const tok of tokens) {
      if (tok === "double") {
        multiplier = 2;
        continue;
      }
      if (tok === "triple") {
        multiplier = 3;
        continue;
      }
      if (/^\d+$/.test(tok)) {
        digits += tok.repeat(multiplier);
        multiplier = 1;
        continue;
      }
      if (Object.prototype.hasOwnProperty.call(DIGIT_WORDS, tok)) {
        digits += DIGIT_WORDS[tok].repeat(multiplier);
        multiplier = 1;
        continue;
      }
      multiplier = 1;
    }

    if (digits.startsWith("91") && digits.length === 12) {
      digits = digits.slice(2);
    } else if (digits.startsWith("0") && digits.length === 11) {
      digits = digits.slice(1);
    }

    const valid = /^[6-9]\d{9}$/.test(digits);
    return { phone: digits, valid };
  }

  function formatPhoneForSpeech(phone) {
    const clean = String(phone || "").replace(/\D+/g, "");
    if (clean.length === 10) {
      return `${clean.slice(0, 5).split("").join(" ")}, ${clean.slice(5).split("").join(" ")}`;
    }
    return clean.split("").join(" ");
  }

  function cleanSpokenAuthName(raw, yesNoDetector = null) {
    let text = String(raw || "").trim();
    text = text
      .replace(
        /^(?:my\s+name\s+is|i\s+am|i'm|this\s+is|name\s+is|mera\s+naam|main|naa\s+peru|en\s+peyar|amar\s+naam|mazhe\s+naav|मेरा\s+नाम|मैं|నా\s+పేరు|என்\s+பெயர்|আমার\s+নাম|माझे\s+नाव)\s+/iu,
        ""
      )
      .replace(/\s+(?:hai|hu|hoon|है|हूँ|అండి|ங்க)$/iu, "")
      .replace(/^[.,!?\s]+|[.,!?\s]+$/g, "")
      .trim();

    if (!text) return "";
    if (/^\d+$/.test(text.replace(/\s+/g, ""))) return "";
    if (typeof yesNoDetector === "function" && yesNoDetector(text) !== null) return "";
    return text.slice(0, 80);
  }

  function isCancelCommand(transcript) {
    const cleaned = String(transcript || "").trim().toLowerCase();
    return /^(?:cancel|stop|close|exit|quit|band karo|ruko|raddu|aapu|niruthu|रद्द|बंद करो|रुको|ఆపు|రద్దు|நிறுத்து|বাতিল|रद्द करा)$/i.test(
      cleaned
    );
  }

  function isRepeatCommand(transcript) {
    const cleaned = String(transcript || "").trim().toLowerCase();
    return /^(?:repeat|again|say again|phir se|dobara|malli|marubadiyum|फिर से|दोबारा|మళ్ళీ|மறுபடியும்|আবার|पुन्हा)$/i.test(
      cleaned
    );
  }

  function isTypeInsteadCommand(transcript) {
    const cleaned = String(transcript || "").trim().toLowerCase();
    return /^(?:type|type instead|keyboard|manual|likhna|type karo|టైప్|टाइप|தட்டச்சு)$/i.test(
      cleaned
    );
  }

  function getAuthPrompts(langObj, promptsCatalog = globalRef.DIHADI_AUTH_PROMPTS) {
    const catalog = promptsCatalog || {};
    const base = langObj && langObj.base ? langObj.base : "en";
    if (langObj && langObj.hasPrompts && catalog[base]) {
      return { prompts: catalog[base], speakLang: langObj.code || "en-IN", isTranslated: true };
    }
    return { prompts: catalog.en || {}, speakLang: "en-IN", isTranslated: base === "en" };
  }

  async function detectRecognitionSupport(SR, isSecureContext, langCode) {
    if (!isSecureContext) {
      return {
        available: false,
        reason: "insecure",
        onDevice: false,
        autoDetectSupported: false,
        effectiveLang: langCode,
      };
    }
    if (!SR) {
      return {
        available: false,
        reason: "unsupported",
        onDevice: false,
        autoDetectSupported: false,
        effectiveLang: langCode,
      };
    }

    let onDevice = false;
    let langSupported = true;
    if (typeof SR.available === "function") {
      try {
        const res = await SR.available({ langs: [langCode], processLocally: true });
        if (res === "available") {
          onDevice = true;
        } else if (res === "unavailable") {
          langSupported = false;
        }
      } catch (_) {}
    }

    return {
      available: langSupported,
      reason: langSupported ? "ready" : "lang-unsupported",
      onDevice,
      autoDetectSupported: false, // Web Speech API SpeechRecognition binds explicitly to recognition.lang
      effectiveLang: langCode,
    };
  }

  async function detectSpeechProviderStatus({
    sarvamConfig = null,
    canRecord = false,
    srCtor = null,
    isSecureContext = false,
    langCode = "en-IN",
  } = {}) {
    if (!isSecureContext) {
      return {
        provider: "none",
        sarvamActive: false,
        autoDetectSupported: false,
        browserFallbackAvailable: false,
        reason: "insecure",
        effectiveLang: langCode,
      };
    }

    const sarvamReady = Boolean(sarvamConfig && sarvamConfig.sarvam_configured && canRecord);
    const browserInfo = await detectRecognitionSupport(srCtor, isSecureContext, langCode);

    if (sarvamReady) {
      return {
        provider: "sarvam",
        model: sarvamConfig.model || "saaras:v4",
        sarvamActive: true,
        autoDetectSupported: true,
        browserFallbackAvailable: Boolean(browserInfo.available),
        reason: "sarvam-ready",
        effectiveLang: langCode,
      };
    }

    return {
      provider: browserInfo.available ? "browser-web-speech" : "none",
      model: null,
      sarvamActive: false,
      autoDetectSupported: false,
      browserFallbackAvailable: Boolean(browserInfo.available),
      reason: browserInfo.reason,
      effectiveLang: langCode,
    };
  }

  function validatePinPair(pin1, pin2) {
    const p1 = String(pin1 || "").trim();
    const p2 = String(pin2 || "").trim();
    if (!/^\d{4}$/.test(p1)) {
      return { ok: false, code: "invalid_format" };
    }
    if (!/^\d{4}$/.test(p2)) {
      return { ok: false, code: "invalid_confirm" };
    }
    if (p1 !== p2) {
      return { ok: false, code: "mismatch" };
    }
    return { ok: true, code: "ok" };
  }

  /**
   * Pluggable Speech Recognition Adapter interface (currently wraps browser Web Speech API;
   * allows swapping in a dedicated multilingual STT provider without changing state logic).
   */
  function createSpeechProviderAdapter(deps) {
    return {
      listenOnce: (opts) => deps.listen(opts),
      abort: () => {
        if (typeof deps.abortListen === "function") deps.abortListen();
      },
      detectSupport: (SR, isSecure, langCode) =>
        detectRecognitionSupport(SR, isSecure, langCode),
    };
  }

  /**
   * Pure Speech-to-Text Interpreter separated from recognition transport and UI.
   */
  const interpretAuthUtterance = {
    role: parseSpokenRole,
    name: (transcript, yesNoDetector) => cleanSpokenAuthName(transcript, yesNoDetector),
    phone: (transcript) => {
      const res = parseSpokenPhoneDigits(transcript);
      return res.valid ? res.phone : null;
    },
    isCancel: isCancelCommand,
    isRepeat: isRepeatCommand,
    isTypeInstead: isTypeInsteadCommand,
  };

  /**
   * Pure Field Validators for manual fallback & keypad entry.
   */
  function validateAuthField(field, rawValue, prompts = {}) {
    if (field === "role") {
      const clean = String(rawValue || "").trim().toLowerCase();
      if (clean === "worker" || clean === "employer") {
        return { ok: true, value: clean, displayValue: clean === "employer" ? (prompts.roleEmployerLabel || "Employer") : (prompts.roleWorkerLabel || "Worker") };
      }
      return { ok: false, error: prompts.manualRoleHint || "Choose Worker or Employer." };
    }
    if (field === "name") {
      const cleaned = cleanSpokenAuthName(rawValue, null) || String(rawValue || "").trim();
      if (!cleaned || cleaned.length < 2 || /^\d+$/.test(cleaned)) {
        return { ok: false, error: prompts.invalidManualName || "Please enter your full name (at least 2 characters)." };
      }
      return { ok: true, value: cleaned, displayValue: cleaned };
    }
    if (field === "phone") {
      const normalized = translateIndicDigits(String(rawValue || "")).replace(/[\s\-()+]/g, "");
      let digits = normalized;
      if (digits.startsWith("91") && digits.length === 12) digits = digits.slice(2);
      else if (digits.startsWith("0") && digits.length === 11) digits = digits.slice(1);
      if (!/^[6-9]\d{9}$/.test(digits)) {
        return { ok: false, error: prompts.invalidManualPhone || "Please enter a valid 10-digit mobile number." };
      }
      return { ok: true, value: digits, displayValue: digits };
    }
    return { ok: false, error: "Unsupported field." };
  }

  const REGISTER_STEPS = ["role", "name", "phone", "pin", "pin_confirm", "summary"];
  const LOGIN_STEPS = ["phone", "pin"];

  /**
   * Deterministic conversational voice-first authentication state machine.
   * Supports 3-attempt fallback choice, single-field manual entry with TTS confirmation,
   * automatic resume into the next voice question, and strict private PIN handling.
   */
  function createVoiceAuthController(deps) {
    const stt = deps.speechAdapter || createSpeechProviderAdapter(deps);

    const state = {
      active: false,
      mode: "login", // "login" | "register"
      step: "idle", // "role" | "name" | "phone" | "pin" | "pin_confirm" | "summary" | "manual" | "idle"
      subState: "idle", // "listening" | "confirming" | "retry_choice" | "manual_field" | "keypad" | "manual" | "idle"
      sessionId: 0,
      listenToken: 0,
      role: "worker",
      name: "",
      phone: "",
      confirmed: {
        role: null,
        name: "",
        phone: "",
      },
      recognizedDisplay: "",
      lastPrompt: "",
      pendingConfirmValue: null,
      confirmResolver: null,
      tryAgainRequested: false,
      manualRequested: false,
      failedAttempts: 0,
    };

    let privatePin = "";
    let activeListenInterrupt = null;
    const maxAttempts = deps.maxAttempts || MAX_VOICE_ATTEMPTS;

    function interruptActiveListen(reasonCode) {
      state.listenToken += 1;
      if (activeListenInterrupt) {
        const fn = activeListenInterrupt;
        activeListenInterrupt = null;
        fn(reasonCode);
      }
    }

    function isActive(sid) {
      return state.active && state.sessionId === sid;
    }

    function stepMeta() {
      const steps = state.mode === "register" ? REGISTER_STEPS : LOGIN_STEPS;
      const idx = steps.indexOf(state.step);
      return {
        stepIndex: idx >= 0 ? idx + 1 : 0,
        totalSteps: steps.length,
      };
    }

    function promptsPack() {
      const langObj = typeof deps.getLang === "function" ? deps.getLang() : { code: "en-IN", base: "en", hasPrompts: true };
      return getAuthPrompts(langObj, deps.authPrompts || globalRef.DIHADI_AUTH_PROMPTS);
    }

    function emitStep() {
      if (typeof deps.onStepChange === "function") {
        const meta = stepMeta();
        deps.onStepChange({
          active: state.active,
          mode: state.mode,
          step: state.step,
          subState: state.subState,
          stepIndex: meta.stepIndex,
          totalSteps: meta.totalSteps,
          role: state.role,
          name: state.name,
          phone: state.phone,
          confirmed: { ...state.confirmed },
          recognizedDisplay: state.recognizedDisplay,
          failedAttempts: state.failedAttempts,
        });
      }
    }

    function setStatus(msg, isWarning = false) {
      if (typeof deps.onStatus === "function") {
        deps.onStatus(msg, isWarning);
      }
    }

    function emitRecognized(field, displayValue) {
      state.recognizedDisplay = displayValue || "";
      if (typeof deps.onRecognizedPreview === "function") {
        deps.onRecognizedPreview({
          field,
          displayValue: state.recognizedDisplay,
          confirmed: { ...state.confirmed },
        });
      }
    }

    function cancelPendingConfirm(result) {
      if (state.confirmResolver) {
        const fn = state.confirmResolver;
        state.confirmResolver = null;
        fn(result);
      }
    }

    async function speakStep(sid, text) {
      state.lastPrompt = text;
      setStatus(text, false);
      const { speakLang } = promptsPack();
      await deps.speak(text, speakLang);
      return isActive(sid);
    }

    // Bounded Yes/No confirmation (max 3 attempts; silence NEVER counts as confirmation)
    async function askExplicitConfirmation(sid, promptText, onConfirmValue) {
      state.subState = "confirming";
      state.pendingConfirmValue = onConfirmValue;
      state.failedAttempts = 0;
      emitStep();
      if (typeof deps.onAwaitConfirm === "function") {
        deps.onAwaitConfirm(true, promptText);
      }

      const { prompts } = promptsPack();
      if (!(await speakStep(sid, promptText))) {
        if (typeof deps.onAwaitConfirm === "function") deps.onAwaitConfirm(false, "");
        return "aborted";
      }

      let attempts = 0;
      while (isActive(sid) && attempts < maxAttempts) {
        if (state.manualRequested) {
          if (typeof deps.onAwaitConfirm === "function") deps.onAwaitConfirm(false, "");
          return "manual_field";
        }
        attempts += 1;
        const myToken = (state.listenToken += 1);

        const manualOrVoice = await new Promise((resolve) => {
          let settled = false;
          state.confirmResolver = (choice) => {
            if (settled) return;
            settled = true;
            stt.abort();
            resolve({ source: "button", choice });
          };

          setStatus(`${promptText} (${attempts}/${maxAttempts})`, false);
          stt
            .listenOnce({
              onInterim: (partial) => {
                if (!settled && isActive(sid) && state.listenToken === myToken) {
                  setStatus(`${promptText} — "${partial}"`, false);
                }
              },
            })
            .then((transcript) => {
              if (settled) return;
              settled = true;
              state.confirmResolver = null;
              resolve({ source: "voice", transcript });
            })
            .catch((err) => {
              if (settled) return;
              settled = true;
              state.confirmResolver = null;
              resolve({ source: "error", err });
            });
        });

        if (!isActive(sid)) {
          if (typeof deps.onAwaitConfirm === "function") deps.onAwaitConfirm(false, "");
          return "aborted";
        }

        if (manualOrVoice.source === "button") {
          if (typeof deps.onAwaitConfirm === "function") deps.onAwaitConfirm(false, "");
          return manualOrVoice.choice;
        }

        if (state.manualRequested) {
          if (typeof deps.onAwaitConfirm === "function") deps.onAwaitConfirm(false, "");
          return "manual_field";
        }

        if (manualOrVoice.source === "error") {
          const err = manualOrVoice.err || {};
          if (err.code === "aborted") {
            if (state.tryAgainRequested) {
              state.tryAgainRequested = false;
              attempts = 0;
              continue;
            }
            if (typeof deps.onAwaitConfirm === "function") deps.onAwaitConfirm(false, "");
            return "aborted";
          }
          if (err.code === "no-speech") {
            state.failedAttempts += 1;
            emitStep();
            if (attempts >= maxAttempts) {
              if (typeof deps.onAwaitConfirm === "function") deps.onAwaitConfirm(false, "");
              return "max_retries";
            }
            const retryMsg = prompts.unclearChoice || "Please say Yes or No.";
            if (!(await speakStep(sid, retryMsg))) {
              if (typeof deps.onAwaitConfirm === "function") deps.onAwaitConfirm(false, "");
              return "aborted";
            }
            continue;
          }
          if (typeof deps.onAwaitConfirm === "function") deps.onAwaitConfirm(false, "");
          return { hardError: err };
        }

        const reply = manualOrVoice.transcript || "";
        if (interpretAuthUtterance.isCancel(reply)) {
          if (typeof deps.onAwaitConfirm === "function") deps.onAwaitConfirm(false, "");
          return "cancel";
        }
        if (interpretAuthUtterance.isTypeInstead(reply)) {
          if (typeof deps.onAwaitConfirm === "function") deps.onAwaitConfirm(false, "");
          return "manual_field";
        }
        if (interpretAuthUtterance.isRepeat(reply)) {
          attempts = Math.max(0, attempts - 1);
          if (!(await speakStep(sid, promptText))) {
            if (typeof deps.onAwaitConfirm === "function") deps.onAwaitConfirm(false, "");
            return "aborted";
          }
          continue;
        }

        const yn = deps.detectYesNo(reply);
        if (yn === "yes" || yn === "no") {
          if (typeof deps.onAwaitConfirm === "function") deps.onAwaitConfirm(false, "");
          return yn;
        }

        state.failedAttempts += 1;
        emitStep();
        if (attempts >= maxAttempts) {
          if (typeof deps.onAwaitConfirm === "function") deps.onAwaitConfirm(false, "");
          return "max_retries";
        }
        const retryMsg = prompts.unclearChoice || "Please say Yes or No.";
        if (!(await speakStep(sid, retryMsg))) {
          if (typeof deps.onAwaitConfirm === "function") deps.onAwaitConfirm(false, "");
          return "aborted";
        }
      }

      if (typeof deps.onAwaitConfirm === "function") deps.onAwaitConfirm(false, "");
      return "max_retries";
    }

    // Bounded spoken field capture (max 3 attempts; silence never counts as success)
    async function captureSpokenValue(sid, promptText, parserFn) {
      state.subState = "listening";
      state.failedAttempts = 0;
      emitStep();
      const { prompts } = promptsPack();

      if (!(await speakStep(sid, promptText))) {
        if (state.manualRequested) return { status: "manual_field" };
        return { status: "aborted" };
      }

      let attempts = 0;
      while (isActive(sid) && attempts < maxAttempts) {
        if (state.manualRequested) return { status: "manual_field" };
        attempts += 1;
        const myToken = (state.listenToken += 1);
        setStatus(`${promptText} (${attempts}/${maxAttempts})`, false);

        let settled = false;
        let transcript = "";
        try {
          transcript = await new Promise((resolve, reject) => {
            activeListenInterrupt = (code) => {
              if (settled) return;
              settled = true;
              reject({ code });
            };
            stt
              .listenOnce({
                onInterim: (partial) => {
                  if (!settled && isActive(sid) && state.listenToken === myToken) {
                    setStatus(`${promptText} — "${partial}"`, false);
                  }
                },
              })
              .then((res) => {
                if (settled) return;
                settled = true;
                activeListenInterrupt = null;
                resolve(res);
              })
              .catch((err) => {
                if (settled) return;
                settled = true;
                activeListenInterrupt = null;
                reject(err);
              });
          });
        } catch (err) {
          if (err && err.code === "superseded") return { status: "superseded" };
          if (state.listenToken !== myToken && !(err && err.code === "aborted" && state.tryAgainRequested)) {
            return { status: "superseded" };
          }
          if (state.manualRequested) return { status: "manual_field" };
          if (!isActive(sid)) return { status: "aborted" };
          if (err && err.code === "aborted") {
            if (state.tryAgainRequested) {
              state.tryAgainRequested = false;
              attempts = 0;
              continue;
            }
            return { status: "aborted" };
          }
          if (err && err.code === "no-speech") {
            state.failedAttempts += 1;
            emitStep();
            if (attempts >= maxAttempts) return { status: "max_retries" };
            if (!(await speakStep(sid, promptText))) {
              if (state.listenToken !== myToken) return { status: "superseded" };
              if (state.manualRequested) return { status: "manual_field" };
              return { status: "aborted" };
            }
            if (state.listenToken !== myToken) return { status: "superseded" };
            continue;
          }
          return { status: "hard_error", err };
        }

        if (state.listenToken !== myToken) return { status: "superseded" };

        if (state.manualRequested) return { status: "manual_field" };
        if (!isActive(sid)) return { status: "aborted" };
        if (interpretAuthUtterance.isCancel(transcript)) return { status: "cancel" };
        if (interpretAuthUtterance.isTypeInstead(transcript)) return { status: "manual_field" };
        if (interpretAuthUtterance.isRepeat(transcript)) {
          attempts = Math.max(0, attempts - 1);
          if (!(await speakStep(sid, promptText))) return { status: "aborted" };
          continue;
        }

        const parsed = parserFn(transcript);
        if (parsed !== null && parsed !== "") {
          state.failedAttempts = 0;
          return { status: "ok", value: parsed };
        }

        state.failedAttempts += 1;
        emitStep();
        if (attempts >= maxAttempts) {
          return { status: "max_retries" };
        }
        if (!(await speakStep(sid, promptText))) {
          if (state.manualRequested) return { status: "manual_field" };
          return { status: "aborted" };
        }
      }

      return { status: "max_retries" };
    }

    async function handleExitOutcome(sid, outcome) {
      const { prompts, speakLang } = promptsPack();
      if (outcome === "superseded" || outcome === "aborted" || !isActive(sid)) return false;
      if (outcome === "cancel") {
        cancel(prompts.cancelled || "Cancelled.");
        return false;
      }
      if (outcome === "manual_field") {
        state.manualRequested = false;
        openSingleManualField(sid);
        return false;
      }
      if (outcome === "manual") {
        switchToManual();
        return false;
      }
      if (outcome === "max_retries") {
        if (typeof deps.onRetryLimitChoice === "function") {
          state.subState = "retry_choice";
          emitStep();
          const msg = prompts.retryChoiceAsk || prompts.retryLimitReached || "Tap Try Speaking Again or Enter Manually.";
          setStatus(msg, true);
          await deps.speak(msg, speakLang);
          if (isActive(sid) && state.subState === "retry_choice") {
            deps.onRetryLimitChoice({
              step: state.step,
              field: state.step,
              confirmed: { ...state.confirmed },
              message: msg,
            });
          }
          return false;
        }
        const fallbackMsg = prompts.retryLimitReached || "Please use the buttons or type below.";
        setStatus(fallbackMsg, true);
        await deps.speak(fallbackMsg, speakLang);
        switchToManual(fallbackMsg);
        return false;
      }
      if (outcome && outcome.hardError) {
        const msg = deps.friendlyError ? deps.friendlyError(outcome.hardError) : "Voice input unavailable.";
        setStatus(msg, true);
        await deps.speak(msg, speakLang);
        if (typeof deps.onRequestManualField === "function" && ["role", "name", "phone"].includes(state.step)) {
          openSingleManualField(sid, msg);
        } else {
          switchToManual(msg);
        }
        return false;
      }
      return true;
    }

    function openSingleManualField(sid, customStatus = null) {
      if (!isActive(sid)) return;
      const { prompts } = promptsPack();
      const field = ["role", "name", "phone"].includes(state.step) ? state.step : "name";
      state.subState = "manual_field";
      emitStep();
      const hintMap = {
        role: prompts.manualRoleHint || "Tap Worker or Employer below.",
        name: prompts.manualNameHint || "Type your full name below, then tap Continue.",
        phone: prompts.manualPhoneHint || "Type your 10-digit mobile number below, then tap Continue.",
      };
      const hint = customStatus || hintMap[field];
      setStatus(hint, Boolean(customStatus));
      if (!customStatus) {
        deps.speak(hint, promptsPack().speakLang);
      }
      if (typeof deps.onRequestManualField === "function") {
        deps.onRequestManualField({
          mode: state.mode,
          step: state.step,
          field,
          currentValue: state[field] || "",
          confirmed: { ...state.confirmed },
          hint,
        });
      }
    }

    function getFieldConfirmPrompt(field, value) {
      const { prompts } = promptsPack();
      if (field === "role") {
        const roleLabel = value === "employer" ? prompts.roleEmployerLabel : prompts.roleWorkerLabel;
        return {
          prompt: prompts.roleConfirm(roleLabel),
          display: roleLabel,
        };
      }
      if (field === "name") {
        return {
          prompt: prompts.nameConfirm(value),
          display: value,
        };
      }
      return {
        prompt: prompts.phoneConfirm(formatPhoneForSpeech(value)),
        display: value,
      };
    }

    async function runVoiceFieldStep(sid, field) {
      const { prompts } = promptsPack();
      const askText =
        field === "role"
          ? prompts.roleAsk
          : field === "name"
          ? prompts.nameAsk
          : state.mode === "login"
          ? prompts.phoneLoginAsk
          : prompts.phoneAsk;

      const parserFn =
        field === "role"
          ? interpretAuthUtterance.role
          : field === "name"
          ? (t) => interpretAuthUtterance.name(t, deps.detectYesNo)
          : interpretAuthUtterance.phone;

      while (isActive(sid)) {
        state.step = field;
        state.manualRequested = false;
        emitRecognized(field, "");

        const cap = await captureSpokenValue(sid, askText, parserFn);
        if (cap.status !== "ok") {
          await handleExitOutcome(sid, cap.status === "hard_error" ? { hardError: cap.err } : cap.status);
          return false;
        }

        state[field] = cap.value;
        if (typeof deps.onFieldUpdate === "function") deps.onFieldUpdate(field, cap.value);

        const confMeta = getFieldConfirmPrompt(field, cap.value);
        emitRecognized(field, confMeta.display);

        const conf = await askExplicitConfirmation(sid, confMeta.prompt, cap.value);
        if (conf === "yes") {
          state.confirmed[field] = cap.value;
          emitStep();
          return true;
        }
        if (conf === "no") {
          if (field !== "role") {
            state[field] = "";
            if (typeof deps.onFieldUpdate === "function") deps.onFieldUpdate(field, "");
          }
          emitRecognized(field, "");
          continue;
        }
        await handleExitOutcome(sid, conf);
        return false;
      }
      return false;
    }

    async function runKeypadPinStep(sid) {
      if (!isActive(sid)) return;
      const { prompts } = promptsPack();
      state.step = "pin";
      state.subState = "keypad";
      emitRecognized("pin", "");
      emitStep();
      if (typeof deps.onShowPinKeypad === "function") {
        deps.onShowPinKeypad({ mode: state.mode });
      }
      await speakStep(sid, state.mode === "login" ? prompts.pinLoginAsk : prompts.pinAsk);
    }

    async function runKeypadPinConfirmStep(sid) {
      if (!isActive(sid)) return;
      const { prompts } = promptsPack();
      state.step = "pin_confirm";
      state.subState = "keypad";
      emitStep();
      if (typeof deps.onShowPinKeypad === "function") {
        deps.onShowPinKeypad({ mode: "register", step: "pin_confirm" });
      }
      await speakStep(sid, prompts.pinConfirmAsk);
    }

    async function runRegisterFlow(sid, startStep = "role") {
      const steps = ["role", "name", "phone"];
      const startIdx = Math.max(0, steps.indexOf(startStep));

      if (startStep === "pin") {
        await runKeypadPinStep(sid);
        return;
      }
      if (startStep === "pin_confirm") {
        await runKeypadPinConfirmStep(sid);
        return;
      }
      if (startStep === "summary") {
        await finishRegistrationSummaryAndConfirm(sid, {
          role: state.confirmed.role || state.role,
          name: state.confirmed.name || state.name,
          phone: state.confirmed.phone || state.phone,
          pin1: privatePin,
          pin2: privatePin,
        });
        return;
      }

      for (let i = startIdx; i < steps.length; i += 1) {
        const ok = await runVoiceFieldStep(sid, steps[i]);
        if (!ok) return;
      }

      await runKeypadPinStep(sid);
    }

    async function runLoginFlow(sid, startStep = "phone") {
      if (startStep !== "pin") {
        const ok = await runVoiceFieldStep(sid, "phone");
        if (!ok) return;
      }
      await runKeypadPinStep(sid);
    }

    function nextStepAfter(field) {
      if (state.mode === "login") {
        return field === "phone" ? "pin" : "pin";
      }
      if (field === "role") return "name";
      if (field === "name") return "phone";
      if (field === "phone") return "pin";
      return "pin";
    }

    /**
     * Validate a single manually entered field (role, name, or phone),
     * read it back using text-to-speech, ask explicit confirmation,
     * and upon confirmation AUTOMATICALLY resume the next voice question!
     */
    async function submitManualField(rawValue) {
      const sid = state.sessionId;
      if (!isActive(sid)) return { ok: false, code: "inactive" };
      const field = ["role", "name", "phone"].includes(state.step) ? state.step : "name";
      const { prompts, speakLang } = promptsPack();

      const check = validateAuthField(field, rawValue, prompts);
      if (!check.ok) {
        setStatus(check.error, true);
        await deps.speak(check.error, speakLang);
        return { ok: false, code: "invalid", error: check.error };
      }

      state[field] = check.value;
      if (typeof deps.onFieldUpdate === "function") {
        deps.onFieldUpdate(field, check.value);
      }

      const confMeta = getFieldConfirmPrompt(field, check.value);
      emitRecognized(field, confMeta.display);

      const conf = await askExplicitConfirmation(sid, confMeta.prompt, check.value);
      if (conf === "yes") {
        state.confirmed[field] = check.value;
        emitStep();
        const nextStep = nextStepAfter(field);
        if (state.mode === "register") {
          runRegisterFlow(sid, nextStep);
        } else {
          runLoginFlow(sid, nextStep);
        }
        return { ok: true, confirmed: true, nextStep };
      }
      if (conf === "no") {
        if (field !== "role") {
          state[field] = "";
          if (typeof deps.onFieldUpdate === "function") deps.onFieldUpdate(field, "");
        }
        emitRecognized(field, "");
        if (state.mode === "register") {
          runRegisterFlow(sid, field);
        } else {
          runLoginFlow(sid, field);
        }
        return { ok: false, code: "rejected" };
      }
      await handleExitOutcome(sid, conf);
      return { ok: false, code: String(conf) };
    }

    async function submitKeypadPin(rawPin) {
      const sid = state.sessionId;
      if (!isActive(sid)) return { ok: false, code: "inactive" };
      const pinStr = String(rawPin || "").trim();
      const { prompts, speakLang } = promptsPack();

      if (!/^\d{4}$/.test(pinStr)) {
        const err = prompts.invalidPin || "PIN must be exactly 4 digits.";
        setStatus(err, true);
        await deps.speak(err, speakLang);
        return { ok: false, code: "invalid_format", error: err };
      }

      privatePin = pinStr;
      if (state.mode === "login") {
        const phoneToUse = state.confirmed.phone || state.phone;
        state.active = false;
        state.step = "idle";
        state.subState = "idle";
        emitStep();
        if (typeof deps.onSubmitLogin === "function") {
          await deps.onSubmitLogin({ phone: phoneToUse, pin: privatePin });
        }
        privatePin = "";
        return { ok: true };
      }

      await runKeypadPinConfirmStep(sid);
      return { ok: true, nextStep: "pin_confirm" };
    }

    async function submitKeypadConfirm(rawPinConfirm) {
      const sid = state.sessionId;
      if (!isActive(sid)) return { ok: false, code: "inactive" };
      const pin2 = String(rawPinConfirm || "").trim();
      const pinCheck = validatePinPair(privatePin, pin2);
      const { prompts, speakLang } = promptsPack();

      if (!pinCheck.ok) {
        if (pinCheck.code === "mismatch") {
          privatePin = "";
          state.step = "pin";
          state.subState = "keypad";
          emitStep();
          if (typeof deps.onShowPinKeypad === "function") {
            deps.onShowPinKeypad({ mode: "register", step: "pin", resetConfirm: true });
          }
          setStatus(prompts.pinMismatch, true);
          await deps.speak(prompts.pinMismatch, speakLang);
          return { ok: false, code: "mismatch", error: prompts.pinMismatch };
        }
        const err = prompts.invalidPin || "Re-enter your 4-digit PIN.";
        setStatus(err, true);
        await deps.speak(err, speakLang);
        return { ok: false, code: pinCheck.code, error: err };
      }

      return await finishRegistrationSummaryAndConfirm(sid, {
        role: state.confirmed.role || state.role,
        name: state.confirmed.name || state.name,
        phone: state.confirmed.phone || state.phone,
        pin1: privatePin,
        pin2,
      });
    }

    async function finishRegistrationSummaryAndConfirm(sid, { role, name, phone, pin1, pin2 }) {
      const { prompts } = promptsPack();
      const pinCheck = validatePinPair(pin1, pin2);
      if (!pinCheck.ok) {
        if (pinCheck.code === "mismatch") {
          await speakStep(sid, prompts.pinMismatch);
        }
        return { ok: false, code: pinCheck.code };
      }

      state.role = role;
      state.name = name;
      state.phone = phone;
      state.confirmed = { role, name, phone };
      state.step = "summary";
      emitStep();

      const roleLabel = role === "employer" ? prompts.roleEmployerLabel : prompts.roleWorkerLabel;
      const summaryText = prompts.summaryAsk(roleLabel, name, formatPhoneForSpeech(phone));
      const ans = await askExplicitConfirmation(sid, summaryText, "summary");
      if (ans === "yes") {
        state.active = false;
        state.step = "idle";
        state.subState = "idle";
        privatePin = "";
        emitStep();
        await deps.onSubmitRegister({ role, name, phone, pin: pin1 });
        return { ok: true };
      }
      if (ans === "no") {
        switchToManual("Please update any detail below and tap Create account.");
        return { ok: false, code: "rejected" };
      }
      await handleExitOutcome(sid, ans);
      return { ok: false, code: "aborted" };
    }

    function start(mode = "login", { fromStep = null } = {}) {
      const resuming = Boolean(fromStep && state.sessionId);
      if (!resuming) {
        stop();
        state.sessionId += 1;
        state.mode = mode === "register" ? "register" : "login";
        state.role = "worker";
        state.name = "";
        state.phone = "";
        state.confirmed = { role: null, name: "", phone: "" };
        privatePin = "";
      } else {
        state.listenToken += 1;
        cancelPendingConfirm("aborted");
        stt.abort();
      }
      const sid = state.sessionId;
      state.active = true;
      state.lastPrompt = "";
      state.tryAgainRequested = false;
      state.manualRequested = false;
      state.failedAttempts = 0;

      const stepToRun = fromStep || (state.mode === "register" ? "role" : "phone");
      if (state.mode === "register") {
        runRegisterFlow(sid, stepToRun);
      } else {
        runLoginFlow(sid, stepToRun);
      }
      return sid;
    }

    function retrySpeakingAfterLimit() {
      state.failedAttempts = 0;
      if (!state.active) return start(state.mode);
      const stepToRun = ["role", "name", "phone"].includes(state.step)
        ? state.step
        : state.mode === "register"
        ? "role"
        : "phone";
      return start(state.mode, { fromStep: stepToRun });
    }

    function enterManualForCurrentField() {
      if (!state.active) {
        state.sessionId += 1;
        state.active = true;
        state.confirmed = { role: null, name: "", phone: "" };
        privatePin = "";
        state.step = state.mode === "register" ? "role" : "phone";
        state.subState = "idle";
      }
      const sid = state.sessionId;
      if (state.step === "pin" || state.step === "pin_confirm") {
        if (typeof deps.onShowPinKeypad === "function") {
          deps.onShowPinKeypad(
            state.step === "pin_confirm"
              ? { mode: state.mode, step: "pin_confirm" }
              : { mode: state.mode }
          );
        }
        return;
      }
      state.manualRequested = false;
      interruptActiveListen("superseded");
      cancelPendingConfirm("superseded");
      stt.abort();
      if (typeof deps.stopSpeak === "function") deps.stopSpeak();
      openSingleManualField(sid);
    }

    function stop() {
      state.active = false;
      state.sessionId += 1;
      interruptActiveListen("aborted");
      state.step = "idle";
      state.subState = "idle";
      state.recognizedDisplay = "";
      state.manualRequested = false;
      state.tryAgainRequested = false;
      state.failedAttempts = 0;
      privatePin = "";
      cancelPendingConfirm("aborted");
      stt.abort();
      if (typeof deps.stopSpeak === "function") deps.stopSpeak();
      emitStep();
    }

    function cancel(msg = null) {
      const { prompts } = promptsPack();
      stop();
      setStatus(msg || prompts.cancelled || "Cancelled.", false);
      if (typeof deps.onCancel === "function") {
        deps.onCancel();
      }
    }

    function switchToManual(reason = "") {
      state.active = false;
      state.sessionId += 1;
      state.listenToken += 1;
      state.step = "manual";
      state.subState = "manual";
      privatePin = "";
      cancelPendingConfirm("manual");
      stt.abort();
      if (typeof deps.onFallbackToManual === "function") {
        deps.onFallbackToManual(reason);
      }
      emitStep();
    }

    function repeat() {
      if (!state.lastPrompt) return;
      const { speakLang } = promptsPack();
      deps.speak(state.lastPrompt, speakLang);
    }

    function confirmCurrent() {
      cancelPendingConfirm("yes");
    }

    function rejectCurrent() {
      cancelPendingConfirm("no");
    }

    function tryAgain() {
      if (state.subState === "confirming") {
        cancelPendingConfirm("no");
        return;
      }
      if (state.subState === "retry_choice" || state.subState === "manual_field") {
        retrySpeakingAfterLimit();
        return;
      }
      state.tryAgainRequested = true;
      stt.abort();
    }

    function promptConfirmSecret() {
      if (!state.active || state.mode !== "register" || state.step !== "pin") return;
      const { prompts } = promptsPack();
      if (prompts.pinConfirmAsk) {
        speakStep(state.sessionId, prompts.pinConfirmAsk);
      }
    }

    return {
      MAX_VOICE_ATTEMPTS,
      start,
      stop,
      cancel,
      repeat,
      confirmCurrent,
      rejectCurrent,
      tryAgain,
      retrySpeakingAfterLimit,
      enterManualForCurrentField,
      submitManualField,
      submitKeypadPin,
      submitKeypadConfirm,
      promptConfirmSecret,
      switchToManual,
      finishRegistrationSummaryAndConfirm,
      getState: () => ({
        ...state,
        confirmed: { ...state.confirmed },
        ...stepMeta(),
      }),
    };
  }

  /**
   * Completely separate Login state machine.
   * Handles ONLY: (1) Mobile number -> (2) Mobile number YES/NO confirmation -> (3) Private PIN keypad -> (4) Login.
   * Never requests or stores Role or Full Name.
   */
  function createLoginController(deps) {
    const stt = deps.speechAdapter || createSpeechProviderAdapter(deps);

    const state = {
      active: false,
      mode: "login",
      step: "idle", // "phone" | "pin" | "manual" | "idle"
      subState: "idle", // "listening" | "confirming" | "retry_choice" | "manual_field" | "keypad" | "manual" | "idle"
      sessionId: 0,
      listenToken: 0,
      phone: "",
      confirmed: { phone: "" },
      recognizedDisplay: "",
      lastPrompt: "",
      confirmResolver: null,
      tryAgainRequested: false,
      manualRequested: false,
      failedAttempts: 0,
    };

    const maxAttempts = deps.maxAttempts || MAX_VOICE_ATTEMPTS;
    let activeListenInterrupt = null;

    function isActive(sid) {
      return state.active && state.sessionId === sid;
    }

    function interruptActiveListen(reasonCode) {
      state.listenToken += 1;
      if (activeListenInterrupt) {
        const fn = activeListenInterrupt;
        activeListenInterrupt = null;
        fn(reasonCode);
      }
    }

    function promptsPack() {
      const langObj = typeof deps.getLang === "function" ? deps.getLang() : { code: "en-IN", base: "en", hasPrompts: true };
      return getAuthPrompts(langObj, deps.authPrompts || globalRef.DIHADI_AUTH_PROMPTS);
    }

    function emitStep() {
      if (typeof deps.onStepChange === "function") {
        const idx = state.step === "phone" ? 1 : state.step === "pin" ? 2 : 0;
        deps.onStepChange({
          active: state.active,
          mode: "login",
          step: state.step,
          subState: state.subState,
          stepIndex: idx,
          totalSteps: 2,
          phone: state.phone,
          confirmed: { phone: state.confirmed.phone },
          recognizedDisplay: state.recognizedDisplay,
          failedAttempts: state.failedAttempts,
        });
      }
    }

    function setStatus(msg, isWarning = false) {
      if (typeof deps.onStatus === "function") deps.onStatus(msg, isWarning);
    }

    function emitRecognized(displayValue) {
      state.recognizedDisplay = displayValue || "";
      if (typeof deps.onRecognizedPreview === "function") {
        deps.onRecognizedPreview({
          field: "phone",
          displayValue: state.recognizedDisplay,
          confirmed: { phone: state.confirmed.phone },
        });
      }
    }

    function cancelPendingConfirm(result) {
      if (state.confirmResolver) {
        const fn = state.confirmResolver;
        state.confirmResolver = null;
        fn(result);
      }
    }

    async function speakStep(sid, text) {
      state.lastPrompt = text;
      setStatus(text, false);
      const { speakLang } = promptsPack();
      await deps.speak(text, speakLang);
      return isActive(sid);
    }

    async function askPhoneConfirmation(sid, phoneValue) {
      const { prompts } = promptsPack();
      const promptText = prompts.phoneConfirm(formatPhoneForSpeech(phoneValue));
      state.subState = "confirming";
      state.failedAttempts = 0;
      emitStep();
      if (typeof deps.onAwaitConfirm === "function") {
        deps.onAwaitConfirm(true, promptText);
      }

      if (!(await speakStep(sid, promptText))) {
        if (typeof deps.onAwaitConfirm === "function") deps.onAwaitConfirm(false, "");
        return "aborted";
      }

      let attempts = 0;
      while (isActive(sid) && attempts < maxAttempts) {
        if (state.manualRequested) {
          if (typeof deps.onAwaitConfirm === "function") deps.onAwaitConfirm(false, "");
          return "manual_field";
        }
        attempts += 1;
        const myToken = (state.listenToken += 1);

        const outcome = await new Promise((resolve) => {
          let settled = false;
          state.confirmResolver = (choice) => {
            if (settled) return;
            settled = true;
            stt.abort();
            resolve({ source: "button", choice });
          };
          setStatus(`${promptText} (${attempts}/${maxAttempts})`, false);
          stt
            .listenOnce({
              onInterim: (partial) => {
                if (!settled && isActive(sid) && state.listenToken === myToken) {
                  setStatus(`${promptText} — "${partial}"`, false);
                }
              },
            })
            .then((transcript) => {
              if (settled) return;
              settled = true;
              state.confirmResolver = null;
              resolve({ source: "voice", transcript });
            })
            .catch((err) => {
              if (settled) return;
              settled = true;
              state.confirmResolver = null;
              resolve({ source: "error", err });
            });
        });

        if (!isActive(sid)) {
          if (typeof deps.onAwaitConfirm === "function") deps.onAwaitConfirm(false, "");
          return "aborted";
        }
        if (outcome.source === "button") {
          if (typeof deps.onAwaitConfirm === "function") deps.onAwaitConfirm(false, "");
          return outcome.choice;
        }
        if (outcome.source === "error") {
          const err = outcome.err || {};
          if (err.code === "aborted") {
            if (typeof deps.onAwaitConfirm === "function") deps.onAwaitConfirm(false, "");
            return "aborted";
          }
          if (err.code === "no-speech") {
            state.failedAttempts += 1;
            emitStep();
            if (attempts >= maxAttempts) {
              if (typeof deps.onAwaitConfirm === "function") deps.onAwaitConfirm(false, "");
              return "max_retries";
            }
            const retryMsg = prompts.unclearChoice || "Please say Yes or No.";
            if (!(await speakStep(sid, retryMsg))) {
              if (typeof deps.onAwaitConfirm === "function") deps.onAwaitConfirm(false, "");
              return "aborted";
            }
            continue;
          }
          if (typeof deps.onAwaitConfirm === "function") deps.onAwaitConfirm(false, "");
          return { hardError: err };
        }

        const reply = outcome.transcript || "";
        if (interpretAuthUtterance.isCancel(reply)) {
          if (typeof deps.onAwaitConfirm === "function") deps.onAwaitConfirm(false, "");
          return "cancel";
        }
        const yn = deps.detectYesNo(reply);
        if (yn === "yes" || yn === "no") {
          if (typeof deps.onAwaitConfirm === "function") deps.onAwaitConfirm(false, "");
          return yn;
        }
        state.failedAttempts += 1;
        emitStep();
        if (attempts >= maxAttempts) {
          if (typeof deps.onAwaitConfirm === "function") deps.onAwaitConfirm(false, "");
          return "max_retries";
        }
        const retryMsg = prompts.unclearChoice || "Please say Yes or No.";
        if (!(await speakStep(sid, retryMsg))) {
          if (typeof deps.onAwaitConfirm === "function") deps.onAwaitConfirm(false, "");
          return "aborted";
        }
      }

      if (typeof deps.onAwaitConfirm === "function") deps.onAwaitConfirm(false, "");
      return "max_retries";
    }

    async function capturePhoneNumber(sid) {
      const { prompts } = promptsPack();
      state.step = "phone";
      state.subState = "listening";
      state.failedAttempts = 0;
      emitRecognized("");
      emitStep();

      if (!(await speakStep(sid, prompts.phoneLoginAsk))) {
        return { status: state.manualRequested ? "manual_field" : "aborted" };
      }

      let attempts = 0;
      while (isActive(sid) && attempts < maxAttempts) {
        if (state.manualRequested) return { status: "manual_field" };
        attempts += 1;
        const myToken = (state.listenToken += 1);
        setStatus(`${prompts.phoneLoginAsk} (${attempts}/${maxAttempts})`, false);

        let settled = false;
        let transcript = "";
        try {
          transcript = await new Promise((resolve, reject) => {
            activeListenInterrupt = (code) => {
              if (settled) return;
              settled = true;
              reject({ code });
            };
            stt
              .listenOnce({
                onInterim: (partial) => {
                  if (!settled && isActive(sid) && state.listenToken === myToken) {
                    setStatus(`${prompts.phoneLoginAsk} — "${partial}"`, false);
                  }
                },
              })
              .then((res) => {
                if (settled) return;
                settled = true;
                activeListenInterrupt = null;
                resolve(res);
              })
              .catch((err) => {
                if (settled) return;
                settled = true;
                activeListenInterrupt = null;
                reject(err);
              });
          });
        } catch (err) {
          if (err && err.code === "superseded") return { status: "superseded" };
          if (state.listenToken !== myToken) return { status: "superseded" };
          if (!isActive(sid)) return { status: "aborted" };
          if (err && err.code === "aborted") {
            if (state.tryAgainRequested) {
              state.tryAgainRequested = false;
              attempts = 0;
              continue;
            }
            return { status: "aborted" };
          }
          if (err && err.code === "no-speech") {
            state.failedAttempts += 1;
            emitStep();
            if (attempts >= maxAttempts) return { status: "max_retries" };
            if (!(await speakStep(sid, prompts.phoneLoginAsk))) {
              return { status: state.listenToken !== myToken ? "superseded" : "aborted" };
            }
            if (state.listenToken !== myToken) return { status: "superseded" };
            continue;
          }
          return { status: "hard_error", err };
        }

        if (state.listenToken !== myToken) return { status: "superseded" };
        if (!isActive(sid)) return { status: "aborted" };
        if (interpretAuthUtterance.isCancel(transcript)) return { status: "cancel" };
        if (interpretAuthUtterance.isTypeInstead(transcript)) return { status: "manual_field" };

        const parsed = interpretAuthUtterance.phone(transcript);
        if (parsed) {
          state.failedAttempts = 0;
          return { status: "ok", value: parsed };
        }

        state.failedAttempts += 1;
        emitStep();
        if (attempts >= maxAttempts) return { status: "max_retries" };
        if (!(await speakStep(sid, prompts.phoneLoginAsk))) {
          return { status: state.listenToken !== myToken ? "superseded" : "aborted" };
        }
      }
      return { status: "max_retries" };
    }

    function openPhoneManualEntry(sid, customMsg = null) {
      if (!isActive(sid)) return;
      const { prompts, speakLang } = promptsPack();
      state.step = "phone";
      state.subState = "manual_field";
      emitStep();
      const hint = customMsg || prompts.manualPhoneHint || "Type your 10-digit mobile number below, then tap Submit.";
      setStatus(hint, Boolean(customMsg));
      if (!customMsg) {
        deps.speak(hint, speakLang);
      }
      if (typeof deps.onRequestManualField === "function") {
        deps.onRequestManualField({
          mode: "login",
          step: "phone",
          field: "phone",
          currentValue: state.phone || "",
          confirmed: { phone: state.confirmed.phone },
          hint,
        });
      }
    }

    async function handleExit(sid, outcome) {
      const { prompts, speakLang } = promptsPack();
      if (outcome === "superseded" || outcome === "aborted" || !isActive(sid)) return;
      if (outcome === "cancel") {
        cancel(prompts.cancelled || "Cancelled.");
        return;
      }
      if (outcome === "manual_field") {
        state.manualRequested = false;
        openPhoneManualEntry(sid);
        return;
      }
      if (outcome === "max_retries") {
        if (typeof deps.onRetryLimitChoice === "function") {
          state.subState = "retry_choice";
          emitStep();
          const msg = prompts.retryChoiceAsk || prompts.retryLimitReached || "Tap Try Speaking Again, Enter Manually, or Cancel.";
          setStatus(msg, true);
          await deps.speak(msg, speakLang);
          if (isActive(sid) && state.subState === "retry_choice") {
            deps.onRetryLimitChoice({
              step: "phone",
              field: "phone",
              confirmed: { phone: state.confirmed.phone },
              message: msg,
            });
          }
          return;
        }
        switchToManual(prompts.retryLimitReached);
        return;
      }
      if (outcome && outcome.hardError) {
        const msg = deps.friendlyError ? deps.friendlyError(outcome.hardError) : "Voice input unavailable.";
        setStatus(msg, true);
        await deps.speak(msg, speakLang);
        openPhoneManualEntry(sid, msg);
      }
    }

    async function enterPinKeypadStep(sid) {
      if (!isActive(sid)) return;
      const { prompts } = promptsPack();
      state.step = "pin";
      state.subState = "keypad";
      emitRecognized("");
      emitStep();
      if (typeof deps.onShowPinKeypad === "function") {
        deps.onShowPinKeypad({ mode: "login" });
      }
      await speakStep(sid, prompts.pinLoginAsk);
    }

    async function runPhoneLoop(sid) {
      while (isActive(sid)) {
        const cap = await capturePhoneNumber(sid);
        if (cap.status !== "ok") {
          await handleExit(sid, cap.status === "hard_error" ? { hardError: cap.err } : cap.status);
          return;
        }
        state.phone = cap.value;
        if (typeof deps.onFieldUpdate === "function") deps.onFieldUpdate("phone", state.phone);
        emitRecognized(state.phone);

        const conf = await askPhoneConfirmation(sid, state.phone);
        if (conf === "yes") {
          state.confirmed.phone = state.phone;
          emitStep();
          await enterPinKeypadStep(sid);
          return;
        }
        if (conf === "no") {
          state.phone = "";
          state.confirmed.phone = "";
          if (typeof deps.onFieldUpdate === "function") deps.onFieldUpdate("phone", "");
          emitRecognized("");
          continue;
        }
        await handleExit(sid, conf);
        return;
      }
    }

    function start(modeIgnored = "login", { fromStep = null } = {}) {
      if (fromStep !== "phone") {
        stop();
        state.sessionId += 1;
        state.phone = "";
        state.confirmed = { phone: "" };
      } else {
        interruptActiveListen("superseded");
        cancelPendingConfirm("superseded");
        stt.abort();
      }
      const sid = state.sessionId;
      state.active = true;
      state.lastPrompt = "";
      state.tryAgainRequested = false;
      state.manualRequested = false;
      state.failedAttempts = 0;

      runPhoneLoop(sid);
      return sid;
    }

    function retrySpeakingAfterLimit() {
      state.failedAttempts = 0;
      if (!state.active) return start("login");
      return start("login", { fromStep: "phone" });
    }

    function enterManualForCurrentField() {
      if (!state.active) {
        state.sessionId += 1;
        state.active = true;
        state.confirmed = { phone: "" };
        state.step = "phone";
      }
      if (state.step === "pin") {
        if (typeof deps.onShowPinKeypad === "function") deps.onShowPinKeypad({ mode: "login" });
        return;
      }
      state.manualRequested = false;
      interruptActiveListen("superseded");
      cancelPendingConfirm("superseded");
      stt.abort();
      if (typeof deps.stopSpeak === "function") deps.stopSpeak();
      openPhoneManualEntry(state.sessionId);
    }

    async function submitManualField(rawPhone) {
      const sid = state.sessionId;
      if (!isActive(sid)) return { ok: false, code: "inactive" };
      const { prompts, speakLang } = promptsPack();

      const check = validateAuthField("phone", rawPhone, prompts);
      if (!check.ok) {
        setStatus(check.error, true);
        await deps.speak(check.error, speakLang);
        return { ok: false, code: "invalid", error: check.error };
      }

      state.phone = check.value;
      if (typeof deps.onFieldUpdate === "function") deps.onFieldUpdate("phone", state.phone);
      emitRecognized(state.phone);

      const conf = await askPhoneConfirmation(sid, state.phone);
      if (conf === "yes") {
        state.confirmed.phone = state.phone;
        emitStep();
        await enterPinKeypadStep(sid);
        return { ok: true, confirmed: true, nextStep: "pin" };
      }
      if (conf === "no") {
        state.phone = "";
        state.confirmed.phone = "";
        if (typeof deps.onFieldUpdate === "function") deps.onFieldUpdate("phone", "");
        emitRecognized("");
        runPhoneLoop(sid);
        return { ok: false, code: "rejected" };
      }
      await handleExit(sid, conf);
      return { ok: false, code: String(conf) };
    }

    async function submitKeypadPin(rawPin) {
      const sid = state.sessionId;
      if (!isActive(sid)) return { ok: false, code: "inactive" };
      const pinStr = String(rawPin || "").trim();
      const { prompts, speakLang } = promptsPack();

      if (!/^\d{4}$/.test(pinStr)) {
        const err = prompts.invalidPin || "PIN must be exactly 4 digits.";
        setStatus(err, true);
        await deps.speak(err, speakLang);
        return { ok: false, code: "invalid_format", error: err };
      }

      const phoneToUse = state.confirmed.phone || state.phone;
      let ok = true;
      if (typeof deps.onSubmitLogin === "function") {
        ok = await deps.onSubmitLogin({ phone: phoneToUse, pin: pinStr });
      }
      if (ok !== false) {
        state.active = false;
        state.step = "idle";
        state.subState = "idle";
        emitStep();
      }
      return { ok: Boolean(ok) };
    }

    function stop() {
      state.active = false;
      state.sessionId += 1;
      interruptActiveListen("aborted");
      state.step = "idle";
      state.subState = "idle";
      state.recognizedDisplay = "";
      state.manualRequested = false;
      state.tryAgainRequested = false;
      state.failedAttempts = 0;
      cancelPendingConfirm("aborted");
      stt.abort();
      if (typeof deps.stopSpeak === "function") deps.stopSpeak();
      emitStep();
    }

    function cancel(msg = null) {
      const { prompts } = promptsPack();
      stop();
      setStatus(msg || prompts.cancelled || "Cancelled.", false);
      if (typeof deps.onCancel === "function") deps.onCancel();
    }

    function switchToManual(reason = "") {
      state.active = false;
      state.sessionId += 1;
      state.listenToken += 1;
      state.step = "manual";
      state.subState = "manual";
      cancelPendingConfirm("manual");
      stt.abort();
      if (typeof deps.onFallbackToManual === "function") deps.onFallbackToManual(reason);
      emitStep();
    }

    function confirmCurrent() {
      cancelPendingConfirm("yes");
    }

    function rejectCurrent() {
      cancelPendingConfirm("no");
    }

    function tryAgain() {
      if (state.subState === "confirming") {
        cancelPendingConfirm("no");
        return;
      }
      retrySpeakingAfterLimit();
    }

    return {
      MAX_VOICE_ATTEMPTS,
      start,
      stop,
      cancel,
      confirmCurrent,
      rejectCurrent,
      tryAgain,
      retrySpeakingAfterLimit,
      enterManualForCurrentField,
      submitManualField,
      submitKeypadPin,
      switchToManual,
      getState: () => ({
        ...state,
        confirmed: { phone: state.confirmed.phone },
        stepIndex: state.step === "phone" ? 1 : state.step === "pin" ? 2 : 0,
        totalSteps: 2,
      }),
    };
  }

  return {
    MAX_VOICE_ATTEMPTS,
    translateIndicDigits,
    parseSpokenRole,
    parseSpokenPhoneDigits,
    formatPhoneForSpeech,
    cleanSpokenAuthName,
    isCancelCommand,
    isRepeatCommand,
    isTypeInsteadCommand,
    getAuthPrompts,
    detectRecognitionSupport,
    detectSpeechProviderStatus,
    createSpeechProviderAdapter,
    interpretAuthUtterance,
    validateAuthField,
    validatePinPair,
    createLoginController,
    createVoiceAuthController,
  };
});
