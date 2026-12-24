(() => {
  "use strict";

  // Detect low-memory devices to disable translucent blur fallbacks
  if (typeof navigator.deviceMemory === "number" && navigator.deviceMemory <= 1) {
    document.body.classList.add("no-glass");
  }

  // Progressive enhancement: enable Chromium SVG refraction on Speak orb
  const isChromium =
    Boolean(window.chrome) &&
    /Chrome|Chromium|Edg/.test(navigator.userAgent) &&
    CSS.supports("backdrop-filter", "blur(1px)");
  if (isChromium) {
    document.body.classList.add("chromium-lens");
  }

  const STORAGE_CONSENT = "dihadi_consent";
  const STORAGE_LANG = "dihadi_lang";
  const STORAGE_USER_NAME = "dihadi_user_name";
  const STORAGE_VOICE_MODE = "dihadi_voice_mode";

  const state = {
    consent: localStorage.getItem(STORAGE_CONSENT), // "yes" | "no" | null
    langCode: localStorage.getItem(STORAGE_LANG) || "en-IN",
    userName: localStorage.getItem(STORAGE_USER_NAME) || "Ramesh",
    activeTab: "worker",
    entries: [],
    employers: [],
    selectedEmployer: "ALL",
    stats: { days_logged: 0, confirmed_count: 0, unpaid_total: 0, score: 0 },
    currentTranscript: "",
    isListening: false,
    activeRecognition: null,
    activeUtterance: null,
    onboardingPending: false,
    entrySessionId: 0,
    speakSessionId: 0,
    consentVoiceSessionId: 0,
    nameVoiceSessionId: 0,
    employerVoiceSessionId: 0,
    lastScore: null,
    isLoading: true,
    voices: [],
    voiceMode: localStorage.getItem(STORAGE_VOICE_MODE) || "device",
    confirmResolver: null,
    authUser: null,
    csrfToken: null,
    demoEnabled: false,
    authMode: "login",
    registerRole: "worker",
    appMode: "welcome", // "welcome" | "guest" | "authenticated"
    connections: [],
    pendingLookupEmployer: null,
    connVoiceSessionId: 0,
    selectedEntryEmployerCode: "",
  };

  // DOM helpers
  const $ = (id) => document.getElementById(id);

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function getLangObj(code = state.langCode) {
    return (
      window.DIHADI_LANGUAGES.find((l) => l.code === code) ||
      window.DIHADI_LANGUAGES[0]
    );
  }

  function getPrompts() {
    const lang = getLangObj();
    if (lang.hasPrompts && window.DIHADI_PROMPTS[lang.base]) {
      return { prompts: { ...window.DIHADI_PROMPTS.en, ...window.DIHADI_PROMPTS[lang.base] }, speakLang: lang.code };
    }
    return { prompts: window.DIHADI_PROMPTS.en, speakLang: "en-IN" };
  }

  // Toast
  let toastTimer = null;
  function showToast(message) {
    const toast = $("toast");
    toast.textContent = message;
    toast.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      toast.classList.add("hidden");
    }, 3400);
  }

  // Voices loading
  function refreshVoices() {
    if (!("speechSynthesis" in window)) return [];
    state.voices = window.speechSynthesis.getVoices() || [];
    // Voice lists often arrive asynchronously. Refresh the open picker when they do.
    const sheet = $("language-sheet");
    if (sheet && !sheet.classList.contains("hidden") && typeof renderLanguageList === "function") {
      renderLanguageList($("lang-search-input")?.value || "");
    }
    return state.voices;
  }
  refreshVoices();
  if ("speechSynthesis" in window) {
    window.speechSynthesis.addEventListener?.("voiceschanged", refreshVoices);
    // Older Chromium builds expose only the event property.
    if (typeof window.speechSynthesis.onvoiceschanged !== "undefined") {
      window.speechSynthesis.onvoiceschanged = refreshVoices;
    }
    // Chrome can return an empty list on the first call; retry briefly after startup.
    [250, 750, 1500].forEach((delay) => setTimeout(refreshVoices, delay));
  }

  function voicesForLang(code) {
    const normalized = String(code || "").toLowerCase();
    const base = normalized.split("-")[0];
    return (state.voices || []).filter((voice) => {
      const voiceLang = String(voice.lang || "").toLowerCase();
      return voiceLang === normalized || voiceLang === base || voiceLang.startsWith(base + "-");
    });
  }

  function hasVoiceForLang(code) {
    return voicesForLang(code).length > 0;
  }

  function sleep(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
  }

  function abortActiveListening() {
    if (state.activeRecognition) {
      try {
        state.activeRecognition.abort();
      } catch (_) {}
      state.activeRecognition = null;
    }
  }

  function pickVoice(targetLang) {
    const matches = voicesForLang(targetLang);
    if (!matches.length) return null;
    const exact = String(targetLang || "").toLowerCase();
    // Prefer a locally installed OS voice. Some browsers incorrectly mark locally
    // available voices as non-local, so fall back to another matching voice exposed
    // by the device rather than silently speaking in an unrelated default language.
    const localExact = matches.find((v) => v.localService && String(v.lang).toLowerCase() === exact);
    const localAny = matches.find((v) => v.localService);
    const exactAny = matches.find((v) => String(v.lang).toLowerCase() === exact);
    return state.voiceMode === "device"
      ? (localExact || localAny || exactAny || matches[0] || null)
      : (exactAny || localExact || matches[0] || null);
  }

  // Speech output helper: stops prior speech, resolves on end or 9-second timeout
  function speak(text, forcedLang = null) {
    return new Promise((resolve) => {
      if (!("speechSynthesis" in window) || !text) {
        resolve();
        return;
      }

      refreshVoices();
      const synth = window.speechSynthesis;
      const wasActive = synth.speaking || synth.pending;
      if (wasActive) {
        try {
          synth.cancel();
        } catch (_) {}
      }

      const { speakLang } = getPrompts();
      const targetLang = forcedLang || speakLang;
      const utter = new SpeechSynthesisUtterance(text);
      utter.lang = targetLang;
      utter.rate = 0.96;

      const match = pickVoice(targetLang);
      if (match) utter.voice = match;

      state.activeUtterance = utter;

      let done = false;
      const finish = () => {
        if (done) return;
        done = true;
        clearTimeout(timer);
        if (state.activeUtterance === utter) {
          state.activeUtterance = null;
        }
        resolve();
      };

      const timer = setTimeout(finish, 9000);
      utter.onend = finish;
      utter.onerror = finish;

      const startSpeaking = () => {
        if (done) return;
        try {
          if (synth.paused) synth.resume();
          synth.speak(utter);
        } catch (_) {
          finish();
        }
      };

      if (wasActive) {
        setTimeout(startSpeaking, 60);
      } else {
        startSpeaking();
      }
    });
  }

  function friendlyVoiceError(err) {
    const { prompts } = getPrompts();
    switch (err?.code) {
      case "permission":
        return prompts.errPermission;
      case "no-mic":
        return prompts.errNoMic;
      case "unsupported":
        return prompts.errUnsupported;
      case "insecure":
        return prompts.errInsecure;
      case "lang-unsupported":
        return prompts.errLangUnsupported;
      case "offline":
        return prompts.errOffline;
      case "network":
        return prompts.errServer;
      default:
        return prompts.errNoSpeech;
    }
  }

  // Speech input helper: listens for one utterance (with live interim results) and returns transcript
  function listenOnce({ onInterim = null, langOverride = null } = {}) {
    return new Promise(async (resolve, reject) => {
      if (!window.isSecureContext) {
        reject({ code: "insecure", message: "Secure context required" });
        return;
      }
      const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
      if (!SR) {
        reject({ code: "unsupported", message: "Unsupported browser" });
        return;
      }
      if (!navigator.onLine) {
        reject({ code: "offline", message: "Offline" });
        return;
      }

      abortActiveListening();

      const recognition = new SR();
      const langCode = langOverride || getLangObj().code;
      recognition.lang = langCode;
      recognition.interimResults = true;
      recognition.maxAlternatives = 1;
      recognition.continuous = false;

      // Progressive enhancement: use on-device recognition when browser reports it available
      if (typeof SR.available === "function") {
        try {
          const avail = await SR.available({ langs: [langCode], processLocally: true });
          if (avail === "available" && "processLocally" in recognition) {
            recognition.processLocally = true;
          }
        } catch (_) {}
      }

      state.activeRecognition = recognition;
      let latestTranscript = "";
      let finalTranscript = "";
      let settled = false;

      const cleanup = () => {
        clearTimeout(safetyTimer);
        if (state.activeRecognition === recognition) {
          state.activeRecognition = null;
        }
      };

      const safetyTimer = setTimeout(() => {
        if (settled) return;
        settled = true;
        cleanup();
        try {
          recognition.abort();
        } catch (_) {}
        const best = (finalTranscript || latestTranscript).trim();
        if (best) {
          resolve(best);
        } else {
          reject({ code: "no-speech", message: "No speech heard" });
        }
      }, 12000);

      recognition.onresult = (event) => {
        let interim = "";
        let finalized = "";
        for (let i = 0; i < event.results.length; i += 1) {
          const part = event.results[i][0]?.transcript || "";
          if (event.results[i].isFinal) {
            finalized += (finalized ? " " : "") + part;
          } else {
            interim += (interim ? " " : "") + part;
          }
        }
        if (finalized.trim()) {
          finalTranscript = finalized.trim();
        }
        latestTranscript = (finalTranscript || interim).trim();

        if (latestTranscript && typeof onInterim === "function") {
          onInterim(latestTranscript);
        }

        if (finalTranscript && !settled) {
          settled = true;
          cleanup();
          try {
            recognition.stop();
          } catch (_) {}
          resolve(finalTranscript);
        }
      };

      recognition.onerror = (event) => {
        if (settled) return;
        settled = true;
        cleanup();
        const err = event.error || "";
        if (err === "not-allowed" || err === "service-not-allowed") {
          reject({ code: "permission", message: "Permission denied" });
        } else if (err === "audio-capture") {
          reject({ code: "no-mic", message: "No microphone found" });
        } else if (err === "language-not-supported") {
          reject({ code: "lang-unsupported", message: "Language not supported" });
        } else if (err === "network") {
          reject({ code: "network", message: "Network error" });
        } else if (err === "aborted") {
          const best = (finalTranscript || latestTranscript).trim();
          if (best) resolve(best);
          else reject({ code: "aborted", message: "Listening stopped" });
        } else {
          reject({ code: "no-speech", message: "No speech heard" });
        }
      };

      recognition.onend = () => {
        if (settled) return;
        settled = true;
        cleanup();
        const best = (finalTranscript || latestTranscript).trim();
        if (best) {
          resolve(best);
        } else {
          reject({ code: "no-speech", message: "No speech heard" });
        }
      };

      try {
        recognition.start();
      } catch (_) {
        settled = true;
        cleanup();
        reject({ code: "unsupported", message: "Could not start speech recognition" });
      }
    });
  }

  // Localized YES / NO labels (EN, HI, TE, TA, BN, MR)
  function getLocalizedYesNoLabels() {
    if (window.DihadiVoiceAuth) {
      const pack = window.DihadiVoiceAuth.getAuthPrompts(getLangObj());
      if (pack && pack.prompts) {
        return {
          yesLabel: pack.prompts.yesLabel || "YES",
          noLabel: pack.prompts.noLabel || "NO",
        };
      }
    }
    return { yesLabel: "YES", noLabel: "NO" };
  }

  function applyLocalizedYesNoLabels() {
    const { yesLabel, noLabel } = getLocalizedYesNoLabels();
    const pairs = [
      ["auth-voice-confirm-btn", "auth-voice-reject-btn"],
      ["conn-voice-yes-btn", "conn-voice-no-btn"],
      ["conn-send-request-btn", "conn-cancel-preview-btn"],
    ];
    for (const [yId, nId] of pairs) {
      const yEl = $(yId);
      const nEl = $(nId);
      if (yEl) {
        yEl.textContent = yesLabel;
        yEl.setAttribute("aria-label", `Yes (${yesLabel})`);
      }
      if (nEl) {
        nEl.textContent = noLabel;
        nEl.setAttribute("aria-label", `No (${noLabel})`);
      }
    }
  }

  // Accessible Confirmation Dialog
  function askConfirm({ title, message, yesLabel = null, noLabel = null }) {
    const labels = getLocalizedYesNoLabels();
    return new Promise((resolve) => {
      state.confirmResolver = resolve;
      $("confirm-dialog-title").textContent = title;
      $("confirm-dialog-message").textContent = message;
      $("confirm-dialog-yes-label").textContent = yesLabel || labels.yesLabel;
      $("confirm-dialog-no-label").textContent = noLabel || labels.noLabel;
      $("confirm-dialog").classList.remove("hidden");
      $("confirm-dialog-yes").focus();
    });
  }

  function resolveConfirm(answer) {
    $("confirm-dialog").classList.add("hidden");
    if (state.confirmResolver) {
      const fn = state.confirmResolver;
      state.confirmResolver = null;
      fn(answer);
    }
  }

  // API helpers
  async function apiFetch(url, options = {}) {
    if (!navigator.onLine) {
      throw new Error("OFFLINE");
    }
    const method = String(options.method || "GET").toUpperCase();
    const headers = { "Content-Type": "application/json", ...(options.headers || {}) };
    if (state.csrfToken && !["GET", "HEAD", "OPTIONS"].includes(method)) {
      headers["X-CSRF-Token"] = state.csrfToken;
    }
    const res = await fetch(url, {
      cache: "no-store",
      credentials: "same-origin",
      ...options,
      headers,
    });
    const data = await res.json().catch(() => ({}));
    if (res.status === 401 && state.authUser) {
      state.authUser = null;
      state.csrfToken = null;
      renderAuthState();
      showWelcomeScreen();
    }
    return { status: res.status, ok: res.ok, data };
  }

  async function loadAllData({ silent = false } = {}) {
    if (!silent) {
      state.isLoading = true;
      renderLedger();
    }
    try {
      const requests = [
        apiFetch("/api/stats"),
        apiFetch("/api/entries"),
        apiFetch("/api/employers"),
      ];
      if (state.authUser) {
        requests.push(apiFetch("/api/connections"));
      }
      const [statsRes, entriesRes, empRes, connRes] = await Promise.all(requests);
      if (statsRes.ok) state.stats = statsRes.data;
      if (entriesRes.ok) state.entries = entriesRes.data.entries || [];
      if (empRes.ok) state.employers = empRes.data.employers || [];
      state.connections = connRes && connRes.ok ? connRes.data.connections || [] : [];
    } catch (err) {
      const { prompts } = getPrompts();
      const msg = err.message === "OFFLINE" ? prompts.errOffline : prompts.errServer;
      showToast(msg);
      speak(msg);
    } finally {
      state.isLoading = false;
      renderStats();
      renderLedger();
      renderEmployerView();
      renderConnectionsViews();
    }
  }

  function isGuestMode() {
    return !state.authUser;
  }

  function applyUiLanguage() {
    const lang = getLangObj();
    const ui = (window.DIHADI_UI && window.DIHADI_UI[lang.base]) || (window.DIHADI_UI && window.DIHADI_UI.en) || {};
    if (ui.welcomeIntro) $("welcome-intro").textContent = ui.welcomeIntro;
    if (ui.welcomeGuest) $("welcome-guest-label").textContent = ui.welcomeGuest;
    if (ui.welcomeGuestSub) $("welcome-guest-sub").textContent = ui.welcomeGuestSub;
    if (ui.welcomeLogin) $("welcome-login-label").textContent = ui.welcomeLogin;
    if (ui.welcomeRegister) $("welcome-register-label").textContent = ui.welcomeRegister;
    if (ui.welcomeLangPrefix) $("welcome-lang-prefix").textContent = ui.welcomeLangPrefix;
    $("welcome-lang-label").textContent = lang.name;
    if (ui.demoBannerText) $("demo-banner-text").textContent = ui.demoBannerText;
    if (ui.demoSignInBtn) $("demo-banner-login-label").textContent = ui.demoSignInBtn;
    const wSpan = $("tab-worker").querySelector("span");
    const eSpan = $("tab-employer").querySelector("span");
    if (wSpan && ui.tabWorker) wSpan.textContent = ui.tabWorker;
    if (eSpan && ui.tabEmployer) eSpan.textContent = ui.tabEmployer;
  }

  function showWelcomeScreen() {
    state.appMode = "welcome";
    $("welcome-screen").classList.remove("hidden");
    $("app-main").classList.add("hidden");
    document.querySelector(".tab-bar").classList.add("hidden");
    $("demo-mode-banner").classList.add("hidden");
    applyUiLanguage();
  }

  function enterGuestMode() {
    state.appMode = "guest";
    $("welcome-screen").classList.add("hidden");
    $("app-main").classList.remove("hidden");
    document.querySelector(".tab-bar").classList.remove("hidden");
    $("demo-mode-banner").classList.remove("hidden");
    state.activeTab = "worker";
    renderAuthState();
    renderConsentState();
    renderHeaderIdentityCard();
    loadAllData();
  }

  function enterAuthenticatedMode() {
    state.appMode = "authenticated";
    $("welcome-screen").classList.add("hidden");
    $("app-main").classList.remove("hidden");
    document.querySelector(".tab-bar").classList.remove("hidden");
    $("demo-mode-banner").classList.add("hidden");
    renderAuthState();
    renderConsentState();
    loadAllData();
  }

  function promptGuestSignIn(reason = "", mode = "login") {
    const { prompts } = getPrompts();
    const msg = reason || prompts.guestLoginRequired || "Please sign in or create an account to save or change records.";
    showToast(msg);
    speak(msg);
    openAuthModal({ mode, guestNotice: msg });
  }

  // Rendering
  function renderConsentState() {
    const guest = isGuestMode();
    const isOff = !guest && state.consent !== "yes";
    $("consent-off-banner").classList.toggle("hidden", guest || state.consent !== "no");
    $("entry-consent-warning").classList.toggle("hidden", guest || !isOff);
    $("entry-guest-notice").classList.toggle("hidden", !guest);
    $("save-entry-btn").disabled = guest || isOff;
  }

  function renderLanguageLabel() {
    const lang = getLangObj();
    $("current-lang-label").textContent = lang.name;
    const authLangLabel = $("auth-lang-label");
    if (authLangLabel) authLangLabel.textContent = lang.name;
    refreshAuthVoiceCapabilities();
    applyUiLanguage();
    applyLocalizedYesNoLabels();
  }

  let authLangSupportNote = "";

  async function refreshAuthVoiceCapabilities() {
    const noteEl = $("auth-voice-cap-note");
    if (!noteEl || !window.DihadiVoiceAuth) return;
    const lang = getLangObj();
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition || null;
    const info = await window.DihadiVoiceAuth.detectRecognitionSupport(
      SR,
      Boolean(window.isSecureContext),
      lang.code
    );
    if (!info.available) {
      if (info.reason === "insecure") {
        authLangSupportNote = "Voice recognition needs HTTPS or localhost. You can type all fields below.";
      } else if (info.reason === "lang-unsupported") {
        authLangSupportNote = `Browser speech pack for ${lang.name} is unavailable here. Try English or type below.`;
      } else {
        authLangSupportNote = "Voice recognition is not supported in this browser. You can type all fields below.";
      }
    } else {
      authLangSupportNote = `Browser recognition language: ${lang.name} (${info.effectiveLang}). Voice is optional.`;
    }
    noteEl.textContent = authLangSupportNote;
  }

  function renderUserName() {
    const name = isGuestMode()
      ? "Guest (Demo)"
      : state.authUser?.name || state.userName || "Worker";
    $("greeting-name").textContent = name;
    $("employer-sub-name").textContent = isGuestMode() ? "Ramesh (Sample)" : name;
    $("edit-name-btn").disabled = isGuestMode() || Boolean(state.authUser);
    renderEmployerView();
  }

  function applyRoleNavigation() {
    const role = state.authUser ? state.authUser.role : null;
    const tabBar = document.querySelector(".tab-bar");
    const workerTab = $("tab-worker");
    const employerTab = $("tab-employer");

    if (role === "worker") {
      tabBar.classList.add("single-role");
      workerTab.classList.remove("hidden");
      employerTab.classList.add("hidden");
      state.activeTab = "worker";
    } else if (role === "employer") {
      tabBar.classList.add("single-role");
      workerTab.classList.add("hidden");
      employerTab.classList.remove("hidden");
      state.activeTab = "employer";
    } else {
      tabBar.classList.remove("single-role");
      workerTab.classList.remove("hidden");
      employerTab.classList.remove("hidden");
    }

    const isEmployer = state.activeTab === "employer";
    $("worker-view").classList.toggle("hidden", isEmployer);
    $("employer-view").classList.toggle("hidden", !isEmployer);
    workerTab.classList.toggle("active", !isEmployer);
    employerTab.classList.toggle("active", isEmployer);
    workerTab.setAttribute("aria-selected", String(!isEmployer));
    employerTab.setAttribute("aria-selected", String(isEmployer));
    tabBar.classList.toggle("employer-active", isEmployer);
  }

  let headerCopyResetTimer = null;

  function renderHeaderIdentityCard() {
    const card = $("header-identity-card");
    const codeEl = $("header-id-code");
    const roleEl = $("header-id-role");
    const copyBtn = $("header-id-copy-btn");
    const copyLabel = $("header-id-copy-label");
    if (!card || !codeEl || !roleEl) return;

    const info =
      window.DihadiConnections && typeof window.DihadiConnections.resolveIdentityDisplay === "function"
        ? window.DihadiConnections.resolveIdentityDisplay(state.authUser)
        : { visible: false, code: "", roleLabel: "" };

    if (!info.visible || state.appMode === "guest") {
      codeEl.textContent = "";
      roleEl.textContent = "";
      card.classList.add("hidden");
      if (copyBtn) copyBtn.classList.remove("is-copied");
      if (copyLabel) copyLabel.textContent = "Copy Code";
      return;
    }

    codeEl.textContent = info.code;
    roleEl.textContent = info.roleLabel;
    card.classList.remove("hidden");
  }

  async function copyHeaderIdentityCode() {
    const info =
      window.DihadiConnections && typeof window.DihadiConnections.resolveIdentityDisplay === "function"
        ? window.DihadiConnections.resolveIdentityDisplay(state.authUser)
        : { visible: false, code: "" };
    if (!info.visible || !info.code) return;

    let copied = false;
    try {
      if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
        await navigator.clipboard.writeText(info.code);
        copied = true;
      }
    } catch (_) {}

    if (!copied) {
      try {
        const ta = document.createElement("textarea");
        ta.value = info.code;
        ta.setAttribute("readonly", "");
        ta.style.position = "fixed";
        ta.style.opacity = "0";
        document.body.appendChild(ta);
        ta.select();
        copied = document.execCommand("copy");
        document.body.removeChild(ta);
      } catch (_) {}
    }

    const copyBtn = $("header-id-copy-btn");
    const copyLabel = $("header-id-copy-label");
    if (copied) {
      if (copyBtn) copyBtn.classList.add("is-copied");
      if (copyLabel) copyLabel.textContent = "Copied!";
      clearTimeout(headerCopyResetTimer);
      headerCopyResetTimer = setTimeout(() => {
        if (copyBtn) copyBtn.classList.remove("is-copied");
        if (copyLabel) copyLabel.textContent = "Copy Code";
      }, 2000);
      showToast(`Copied ${info.code}`);
    } else {
      showToast("Copy failed. You can read the code above.");
    }
  }

  function renderAuthState() {
    const user = state.authUser;
    const pillLabel = $("auth-pill-label");
    if (user) {
      const roleTag = user.role === "employer" ? "Employer" : "Worker";
      pillLabel.textContent = `${user.name} · ${roleTag}`;
      $("auth-signed-out-panel").classList.add("hidden");
      $("auth-signed-in-panel").classList.remove("hidden");
      $("auth-profile-name").textContent = user.name;
      const demoTag = user.is_demo ? " · Synthetic Demo" : "";
      const verStatus = user.verification_status === "identity_verified"
        ? "Verified"
        : user.verification_status === "phone_verified"
        ? "Phone verified"
        : "Registered";
      $("auth-profile-meta").textContent = `${roleTag} · ${verStatus}${demoTag}`;
      if (user.identity_code) {
        $("auth-profile-code").textContent = `ID: ${user.identity_code}`;
        $("auth-profile-code").classList.remove("hidden");
      } else {
        $("auth-profile-code").classList.add("hidden");
      }
      $("auth-demo-switch-box").classList.toggle("hidden", !state.demoEnabled);
      if (state.appMode !== "welcome") {
        $("demo-mode-banner").classList.add("hidden");
      }
    } else {
      pillLabel.textContent = state.appMode === "guest" ? "Guest · Sign in" : "Sign in";
      $("auth-signed-out-panel").classList.remove("hidden");
      $("auth-signed-in-panel").classList.add("hidden");
      $("auth-demo-section").classList.toggle("hidden", !state.demoEnabled);
      if (state.appMode === "guest") {
        $("demo-mode-banner").classList.remove("hidden");
      }
    }
    applyRoleNavigation();
    renderUserName();
    renderConsentState();
    renderConnectionsViews();
    renderHeaderIdentityCard();
  }

  async function loadAuthState() {
    try {
      const res = await apiFetch("/api/auth/me");
      if (res.ok) {
        state.demoEnabled = Boolean(res.data.demo_enabled);
        state.authUser = res.data.authenticated ? res.data.user : null;
        state.csrfToken = res.data.csrf_token || null;
        if (state.authUser && state.authUser.role === "worker" && state.authUser.name) {
          state.userName = state.authUser.name;
        }
      }
    } catch (_) {}
    renderAuthState();
  }

  function renderStats() {
    const score = Number(state.stats.score ?? 0);
    $("unpaid-total").textContent = `₹${state.stats.unpaid_total ?? 0}`;
    $("stat-days").textContent = String(state.stats.days_logged ?? 0);
    $("stat-confirmed").textContent = String(state.stats.confirmed_count ?? 0);
    $("stat-score").textContent = String(score);
    const clamped = Math.max(0, Math.min(100, score));
    $("score-bar-fill").style.width = `${clamped}%`;

    const tile = $("score-tile");
    if (state.lastScore !== null && score > state.lastScore) {
      tile.classList.remove("score-boost");
      void tile.offsetWidth;
      tile.classList.add("score-boost");
    }
    state.lastScore = score;
  }

  function statusStampHtml(status) {
    const icons = {
      pending: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><polyline points="12 7 12 12 15 14"/></svg>`,
      confirmed: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="20 6 9 17 4 12"/></svg>`,
      paid: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><polyline points="8.5 12.5 11 15 15.5 9.5"/></svg>`,
      disputed: `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>`,
    };
    const label = status.charAt(0).toUpperCase() + status.slice(1);
    return `<span class="status-stamp stamp-${escapeHtml(status)}">${icons[status] || ""}<span>${escapeHtml(label)}</span></span>`;
  }

  function renderLedger() {
    const container = $("ledger-list");
    if (state.isLoading) {
      container.innerHTML = `<div class="skeleton-card"></div><div class="skeleton-card"></div>`;
      return;
    }

    if (!state.entries.length) {
      container.innerHTML = `
        <div class="empty-state glass-strong">
          <svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3Z" />
            <path d="M19 10v2a7 7 0 0 1-14 0v-2" />
          </svg>
          <div>No entries yet. Tap Speak and say what work you did today.</div>
        </div>`;
      return;
    }

    container.innerHTML = state.entries
      .map((entry) => {
        const skillPart = entry.skill ? `<span>Skill: ${escapeHtml(entry.skill)}</span>` : "";
        const codePart = entry.employer_code
          ? `<span class="conn-code-pill">${escapeHtml(entry.employer_code)}</span>`
          : "";
        const descPart = entry.work_description
          ? `<div class="entry-sub"><span>Work: ${escapeHtml(entry.work_description)}</span></div>`
          : "";
        const resendBtn =
          entry.status === "disputed"
            ? `<div class="entry-actions">
                <button type="button" class="btn btn-primary btn-full js-resend-btn" data-id="${entry.id}">
                  <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                    <polyline points="23 4 23 10 17 10"/><path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"/>
                  </svg>
                  <span>Send again</span>
                </button>
              </div>`
            : "";

        return `
          <article class="entry-card glass-strong status-${escapeHtml(entry.status)}">
            <div class="entry-top">
              <div>
                <h3 class="entry-employer" dir="auto">${escapeHtml(entry.employer)} ${codePart}</h3>
                <div class="entry-meta">${escapeHtml(entry.hours)} hrs · ₹${escapeHtml(entry.amount)}</div>
                <div class="entry-sub">
                  <span>Date: ${escapeHtml(entry.day)}</span>
                  ${skillPart}
                </div>
                ${descPart}
              </div>
              ${statusStampHtml(entry.status)}
            </div>
            ${resendBtn}
          </article>`;
      })
      .join("");
  }

  function renderEmployerView() {
    const pillsEl = $("employer-pills");
    const listEl = $("employer-list");

    const waitingEntries = state.entries.filter(
      (e) => e.status === "pending" || e.status === "confirmed"
    );
    const isAuthEmployer = state.authUser && state.authUser.role === "employer";

    if (!waitingEntries.length || (!isAuthEmployer && !state.employers.length)) {
      $("employer-picker-wrap").classList.add("hidden");
      listEl.innerHTML = `
        <div class="empty-state glass-strong">
          <svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <polyline points="20 6 9 17 4 12" />
          </svg>
          <div>Nothing is waiting for employer confirmation or payment.</div>
        </div>`;
      return;
    }

    let pills = [];
    if (isAuthEmployer) {
      const workerCounts = new Map();
      for (const e of waitingEntries) {
        const w = (e.worker_name || "Worker").trim();
        workerCounts.set(w, (workerCounts.get(w) || 0) + 1);
      }
      pills = [
        { key: "ALL", label: `All (${waitingEntries.length})` },
        ...Array.from(workerCounts.entries()).map(([wName, cnt]) => ({
          key: wName,
          label: `${wName} (${cnt})`,
        })),
      ];
      $("employer-picker-wrap").classList.toggle("hidden", workerCounts.size <= 1);
      if (state.selectedEmployer !== "ALL" && !workerCounts.has(state.selectedEmployer)) {
        state.selectedEmployer = "ALL";
      }
    } else {
      $("employer-picker-wrap").classList.remove("hidden");
      const validSelected =
        state.selectedEmployer === "ALL" ||
        state.employers.some(
          (emp) => emp.employer.toLowerCase() === state.selectedEmployer.toLowerCase()
        );
      if (!validSelected) {
        state.selectedEmployer = "ALL";
      }
      pills = [
        { key: "ALL", label: `All (${waitingEntries.length})` },
        ...state.employers.map((emp) => ({
          key: emp.employer,
          label: `${emp.employer} (${emp.pending_count + emp.confirmed_count})`,
        })),
      ];
    }

    pillsEl.innerHTML = pills
      .map((p) => {
        const active =
          p.key.toLowerCase() === state.selectedEmployer.toLowerCase() ? "active" : "";
        return `<button type="button" class="employer-pill ${active}" data-employer="${escapeHtml(p.key)}" role="option" aria-selected="${Boolean(active)}">${escapeHtml(p.label)}</button>`;
      })
      .join("");

    const filtered =
      state.selectedEmployer === "ALL"
        ? waitingEntries
        : waitingEntries.filter((e) => {
            const cmp = isAuthEmployer ? e.worker_name || "Worker" : e.employer || "";
            return cmp.toLowerCase() === state.selectedEmployer.toLowerCase();
          });

    listEl.innerHTML = filtered
      .map((entry) => {
        const workerDisplay = entry.worker_name || (isGuestMode() ? "Ramesh" : "Worker");
        const descLine = entry.work_description
          ? `<div class="entry-sub"><span>Work: ${escapeHtml(entry.work_description)}</span></div>`
          : "";
        let actionsHtml = "";
        if (entry.status === "pending") {
          actionsHtml = `
            <div class="entry-actions">
              <div class="yes-no-row">
                <button type="button" class="btn btn-yes js-emp-status" data-id="${entry.id}" data-status="confirmed">
                  <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                    <polyline points="20 6 9 17 4 12"/>
                  </svg>
                  <span>Yes</span>
                </button>
                <button type="button" class="btn btn-no js-emp-status" data-id="${entry.id}" data-status="disputed">
                  <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                    <line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/>
                  </svg>
                  <span>No</span>
                </button>
              </div>
              <button type="button" class="btn btn-glass-strong btn-full js-emp-voice" data-id="${entry.id}" data-amount="${escapeHtml(entry.amount)}" data-worker="${escapeHtml(workerDisplay)}">
                <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                  <path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3Z"/>
                  <path d="M19 10v2a7 7 0 0 1-14 0v-2"/>
                </svg>
                <span>Answer by voice</span>
              </button>
            </div>`;
        } else if (entry.status === "confirmed") {
          actionsHtml = `
            <div class="entry-actions">
              <button type="button" class="btn btn-primary btn-full js-emp-status" data-id="${entry.id}" data-status="paid">
                <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                  <polyline points="20 6 9 17 4 12"/>
                </svg>
                <span>Mark paid</span>
              </button>
            </div>`;
        }

        return `
          <article class="entry-card glass-strong status-${escapeHtml(entry.status)}">
            <div class="entry-top">
              <div>
                <h3 class="entry-employer">Worker: <span dir="auto">${escapeHtml(workerDisplay)}</span> · For <span dir="auto">${escapeHtml(entry.employer)}</span></h3>
                <div class="entry-meta">${escapeHtml(entry.hours)} hrs · ₹${escapeHtml(entry.amount)}</div>
                <div class="entry-sub"><span>Date: ${escapeHtml(entry.day)}</span></div>
                ${descLine}
              </div>
              ${statusStampHtml(entry.status)}
            </div>
            ${actionsHtml}
          </article>`;
      })
      .join("");
  }

  // Stage 5: Worker-Employer Connection Rendering & Actions
  function getConnLangPack() {
    const lang = getLangObj();
    if (window.DihadiConnections) {
      return window.DihadiConnections.getConnPrompts(lang);
    }
    return { prompts: {}, speakLang: "en-IN" };
  }

  function connStatusBadgeHtml(status) {
    const lang = getLangObj();
    const label = window.DihadiConnections
      ? window.DihadiConnections.formatStatusLabel(status, lang)
      : status;
    return `<span class="conn-status-badge conn-status-${escapeHtml(status)}">${escapeHtml(label)}</span>`;
  }

  function renderApprovedEmployerOptions() {
    const wrap = $("entry-approved-emp-wrap");
    const select = $("field-employer-code");
    if (!wrap || !select) return;

    const isWorkerAuth = Boolean(state.authUser && state.authUser.role === "worker");
    wrap.classList.toggle("hidden", !isWorkerAuth);
    if (!isWorkerAuth) {
      select.innerHTML = `<option value="">Select connected employer...</option>`;
      return;
    }

    const approved = window.DihadiConnections
      ? window.DihadiConnections.getApprovedEmployers(state.connections)
      : [];
    const cur = state.selectedEntryEmployerCode || "";
    const options = [`<option value="">Select connected employer (${approved.length} approved)...</option>`];
    for (const emp of approved) {
      const sel = emp.identity_code === cur ? "selected" : "";
      options.push(
        `<option value="${escapeHtml(emp.identity_code)}" ${sel}>${escapeHtml(emp.name)} (${escapeHtml(emp.identity_code)})</option>`
      );
    }
    select.innerHTML = options.join("");
  }

  function renderConnectionsViews() {
    const user = state.authUser;
    const isGuest = !user;

    // 1. Worker Connection Panel
    const ownW = $("worker-own-code");
    const wNote = $("conn-guest-note");
    const wList = $("worker-connections-list");
    const wControls = $("conn-worker-controls");
    if (ownW && wList) {
      if (isGuest) {
        ownW.classList.add("hidden");
        wNote.classList.remove("hidden");
        wControls.classList.remove("hidden");
        wList.innerHTML = `
          <div class="empty-state">
            <div>Sample employers in Demo Mode: Gupta, Sharma, Verma. Sign in to connect with real employers via EMP codes.</div>
          </div>`;
      } else if (user.role === "worker") {
        if (user.identity_code) {
          ownW.textContent = `Your code: ${user.identity_code}`;
          ownW.classList.remove("hidden");
        }
        wNote.classList.add("hidden");
        wControls.classList.remove("hidden");
        if (!state.connections.length) {
          wList.innerHTML = `
            <div class="empty-state">
              <div>No employer connections yet. Enter or speak an EMP-XXXXXXXX code above to request a connection.</div>
            </div>`;
        } else {
          wList.innerHTML = state.connections
            .map((c) => {
              const canDisc = c.status === "pending" || c.status === "approved";
              const discBtn = canDisc
                ? `<button type="button" class="btn btn-quiet btn-compact js-conn-disconnect" data-id="${c.id}" data-name="${escapeHtml(c.employer_name)}" data-code="${escapeHtml(c.employer_code)}">Disconnect</button>`
                : "";
              return `
                <div class="conn-card">
                  <div class="conn-card-main">
                    <div class="conn-card-title-row">
                      <strong dir="auto">${escapeHtml(c.employer_name)}</strong>
                      <span class="conn-code-pill">${escapeHtml(c.employer_code)}</span>
                      ${connStatusBadgeHtml(c.status)}
                    </div>
                  </div>
                  <div class="conn-card-actions">${discBtn}</div>
                </div>`;
            })
            .join("");
        }
      } else {
        ownW.classList.add("hidden");
        wNote.classList.add("hidden");
        wList.innerHTML = "";
      }
    }

    // 2. Employer Connection Panel
    const ownE = $("employer-own-code");
    const eNote = $("emp-conn-guest-note");
    const reqWrap = $("employer-requests-wrap");
    const reqList = $("employer-requests-list");
    const eWorkersList = $("employer-workers-list");
    if (ownE && reqList && eWorkersList) {
      if (isGuest) {
        ownE.classList.add("hidden");
        eNote.classList.remove("hidden");
        reqWrap.classList.add("hidden");
        eWorkersList.innerHTML = `
          <div class="empty-state">
            <div>Sample worker records shown below. Sign in as an employer to review connection requests and manage your workers.</div>
          </div>`;
      } else if (user.role === "employer") {
        if (user.identity_code) {
          ownE.textContent = `Employer code: ${user.identity_code}`;
          ownE.classList.remove("hidden");
        }
        eNote.classList.add("hidden");
        const pending = state.connections.filter((c) => c.status === "pending");
        const rest = state.connections.filter((c) => c.status !== "pending");

        reqWrap.classList.toggle("hidden", pending.length === 0);
        reqList.innerHTML = pending
          .map(
            (c) => `
              <div class="conn-card">
                <div class="conn-card-main">
                  <div class="conn-card-title-row">
                    <strong dir="auto">${escapeHtml(c.worker_name)}</strong>
                    <span class="conn-code-pill">${escapeHtml(c.worker_code)}</span>
                    ${connStatusBadgeHtml(c.status)}
                  </div>
                </div>
                <div class="conn-card-actions">
                  <button type="button" class="btn btn-yes btn-compact js-conn-respond" data-id="${c.id}" data-decision="approved" data-name="${escapeHtml(c.worker_name)}" data-code="${escapeHtml(c.worker_code)}">Approve</button>
                  <button type="button" class="btn btn-no btn-compact js-conn-respond" data-id="${c.id}" data-decision="rejected" data-name="${escapeHtml(c.worker_name)}" data-code="${escapeHtml(c.worker_code)}">Reject</button>
                </div>
              </div>`
          )
          .join("");

        if (!rest.length) {
          eWorkersList.innerHTML = pending.length
            ? ""
            : `<div class="empty-state"><div>No connected workers yet. Share <strong>${escapeHtml(user.identity_code || "your EMP code")}</strong> with workers so they can request to connect.</div></div>`;
        } else {
          eWorkersList.innerHTML = rest
            .map((c) => {
              const discBtn =
                c.status === "approved"
                  ? `<button type="button" class="btn btn-quiet btn-compact js-conn-disconnect" data-id="${c.id}" data-name="${escapeHtml(c.worker_name)}" data-code="${escapeHtml(c.worker_code)}">Disconnect</button>`
                  : "";
              return `
                <div class="conn-card">
                  <div class="conn-card-main">
                    <div class="conn-card-title-row">
                      <strong dir="auto">${escapeHtml(c.worker_name)}</strong>
                      <span class="conn-code-pill">${escapeHtml(c.worker_code)}</span>
                      ${connStatusBadgeHtml(c.status)}
                    </div>
                  </div>
                  <div class="conn-card-actions">${discBtn}</div>
                </div>`;
            })
            .join("");
        }
      } else {
        ownE.classList.add("hidden");
        eNote.classList.add("hidden");
        reqWrap.classList.add("hidden");
        eWorkersList.innerHTML = "";
      }
    }

    renderApprovedEmployerOptions();
  }

  function clearLookupPreview() {
    state.pendingLookupEmployer = null;
    const prev = $("conn-lookup-preview");
    if (prev) prev.classList.add("hidden");
  }

  let connVoiceConfirmResolver = null;

  async function askBoundedVoiceYesNo(promptText, isStillActive) {
    const { prompts } = getPrompts();
    const connPack = getConnLangPack();
    const yesNoRow = $("conn-voice-yesno");
    const cancelBtn = $("conn-voice-cancel-btn");
    applyLocalizedYesNoLabels();
    if (yesNoRow) yesNoRow.classList.remove("hidden");
    if (cancelBtn) cancelBtn.classList.add("hidden");

    const cleanupButtons = () => {
      connVoiceConfirmResolver = null;
      if (yesNoRow) yesNoRow.classList.add("hidden");
      if (cancelBtn) cancelBtn.classList.remove("hidden");
    };

    try {
      await speak(promptText, connPack.speakLang);
      for (let attempt = 1; attempt <= 3; attempt += 1) {
        if (isStillActive && !isStillActive()) return "aborted";
        const result = await new Promise((resolve) => {
          let settled = false;
          connVoiceConfirmResolver = (choice) => {
            if (settled) return;
            settled = true;
            abortActiveListening();
            resolve({ source: "button", choice });
          };
          listenOnce({
            onInterim: (partial) => {
              const box = $("conn-voice-status");
              if (!settled && box) box.textContent = `${promptText} — "${partial}"`;
            },
          })
            .then((reply) => {
              if (settled) return;
              settled = true;
              connVoiceConfirmResolver = null;
              resolve({ source: "voice", reply });
            })
            .catch((err) => {
              if (settled) return;
              settled = true;
              connVoiceConfirmResolver = null;
              resolve({ source: "error", err });
            });
        });

        if (isStillActive && !isStillActive()) return "aborted";
        if (result.source === "button") return result.choice;
        if (result.source === "error") {
          const err = result.err || {};
          if (err.code === "aborted") return "aborted";
          if (err.code === "no-speech") {
            if (attempt >= 3) return "max_retries";
            await speak(promptText, connPack.speakLang);
            continue;
          }
          return "error";
        }
        if (isCancelUtterance(result.reply)) return "cancel";
        const yn = window.DIHADI_YES_NO ? window.DIHADI_YES_NO.detect(result.reply) : null;
        if (yn === "yes" || yn === "no") return yn;
        if (attempt >= 3) return "max_retries";
        await speak(prompts.confirmUnclear || "Please say Yes or No.", connPack.speakLang);
      }
      return "max_retries";
    } finally {
      cleanupButtons();
    }
  }

  async function sendConnectionRequestDirect(emp) {
    const { prompts, speakLang } = getConnLangPack();
    try {
      const res = await apiFetch("/api/connections/request", {
        method: "POST",
        body: JSON.stringify({ employer_code: emp.identity_code }),
      });
      if (!res.ok) {
        const msg = res.data.error || "Could not send connection request.";
        showToast(msg);
        speak(msg, speakLang);
        return false;
      }
      $("conn-emp-code-input").value = "";
      clearLookupPreview();
      const sentMsg = prompts.requestSent
        ? prompts.requestSent(emp.name, emp.identity_code)
        : `Connection request sent to ${emp.name} (${emp.identity_code}).`;
      showToast(sentMsg);
      speak(sentMsg, speakLang);
      await loadAllData({ silent: true });
      return true;
    } catch (err) {
      showToast(err.message === "OFFLINE" ? getPrompts().prompts.errOffline : getPrompts().prompts.errServer);
      return false;
    }
  }

  async function requestConnectionWithConfirm(emp) {
    if (!emp || !emp.identity_code) return false;
    const { yesLabel, noLabel } = getLocalizedYesNoLabels();
    const ok = await askConfirm({
      title: "Send connection request?",
      message: `Employer: ${emp.name} (${emp.identity_code}). Send a request so you can log work together?`,
      yesLabel,
      noLabel,
    });
    if (!ok) return false;
    return await sendConnectionRequestDirect(emp);
  }

  async function lookupEmployerByCode(rawInput, { speakConfirm = false } = {}) {
    if (isGuestMode()) {
      promptGuestSignIn("Demo Mode is read-only. Sign in as a worker to connect with employers.");
      return null;
    }
    if (state.authUser.role !== "worker") {
      showToast("Only workers can send employer connection requests.");
      return null;
    }

    const { prompts, speakLang } = getConnLangPack();
    const code = window.DihadiConnections
      ? window.DihadiConnections.normalizeIdentityCode(rawInput, "EMP")
      : String(rawInput || "").trim().toUpperCase();

    if (!code || !/^EMP-[A-Z0-9]{8}$/.test(code)) {
      const msg = prompts.invalidCode || "Enter a valid EMP-XXXXXXXX code.";
      showToast(msg);
      speak(msg, speakLang);
      $("conn-emp-code-input").focus();
      return null;
    }

    $("conn-emp-code-input").value = code;
    clearLookupPreview();

    try {
      const res = await apiFetch(`/api/connections/lookup?code=${encodeURIComponent(code)}`);
      if (!res.ok || !res.data.employer) {
        const msg = res.data.error || prompts.lookupNotFound || "No employer found with that code.";
        showToast(msg);
        speak(msg, speakLang);
        return null;
      }
      const emp = res.data.employer;
      state.pendingLookupEmployer = emp;
      $("conn-preview-name").textContent = emp.name;
      $("conn-preview-code").textContent = emp.identity_code;
      $("conn-preview-status").textContent =
        emp.verification_status === "identity_verified"
          ? "Verified"
          : emp.verification_status === "phone_verified"
          ? "Phone verified"
          : "Registered";
      $("conn-lookup-preview").classList.remove("hidden");

      if (speakConfirm) {
        state.connVoiceSessionId += 1;
        const sid = state.connVoiceSessionId;
        const spokenCode = window.DihadiConnections
          ? window.DihadiConnections.formatCodeForSpeech(emp.identity_code)
          : emp.identity_code;
        const confirmPrompt = prompts.lookupFound
          ? prompts.lookupFound(emp.name, spokenCode)
          : `Found ${emp.name} (${emp.identity_code}). Send connection request?`;
        $("conn-voice-status").textContent = confirmPrompt;
        $("conn-voice-box").classList.remove("hidden");
        const yn = await askBoundedVoiceYesNo(confirmPrompt, () => state.connVoiceSessionId === sid);
        $("conn-voice-box").classList.add("hidden");
        if (yn === "yes") {
          await sendConnectionRequestDirect(emp);
        } else if (yn === "no" || yn === "cancel") {
          clearLookupPreview();
          showToast(prompts.cancelled || "Cancelled.");
        }
      }
      return emp;
    } catch (err) {
      showToast(err.message === "OFFLINE" ? getPrompts().prompts.errOffline : getPrompts().prompts.errServer);
      return null;
    }
  }

  async function startConnectionVoiceFlow() {
    if (isGuestMode()) {
      promptGuestSignIn("Demo Mode is read-only. Sign in as a worker to connect with employers.");
      return;
    }
    if (state.authUser.role !== "worker") {
      showToast("Only workers can connect using an employer code.");
      return;
    }

    state.connVoiceSessionId += 1;
    const sid = state.connVoiceSessionId;
    const { prompts, speakLang } = getConnLangPack();
    const box = $("conn-voice-box");
    const statusEl = $("conn-voice-status");
    const isActive = () => state.connVoiceSessionId === sid;

    box.classList.remove("hidden");
    const askText = prompts.askEmpCode || "Please say the employer's EMP code.";
    statusEl.textContent = askText;
    await speak(askText, speakLang);

    for (let attempt = 1; attempt <= 3; attempt += 1) {
      if (!isActive()) return;
      statusEl.textContent = `${askText} (${attempt}/3)`;
      let reply = "";
      try {
        reply = await listenOnce({
          onInterim: (partial) => {
            if (isActive()) statusEl.textContent = `${askText} — "${partial}"`;
          },
        });
      } catch (err) {
        if (!isActive() || (err && err.code === "aborted")) {
          box.classList.add("hidden");
          return;
        }
        if (err && err.code === "no-speech") {
          if (attempt >= 3) break;
          await speak(askText, speakLang);
          continue;
        }
        const msg = friendlyVoiceError(err);
        statusEl.textContent = msg;
        speak(msg, speakLang);
        return;
      }

      if (!isActive()) return;
      if (isCancelUtterance(reply)) {
        box.classList.add("hidden");
        showToast(prompts.cancelled || "Cancelled.");
        return;
      }

      const code = window.DihadiConnections
        ? window.DihadiConnections.normalizeIdentityCode(reply, "EMP")
        : null;
      if (code) {
        box.classList.add("hidden");
        await lookupEmployerByCode(code, { speakConfirm: true });
        return;
      }

      if (attempt < 3) {
        const retryMsg = prompts.invalidCode || "Please give a valid EMP code.";
        statusEl.textContent = retryMsg;
        await speak(retryMsg, speakLang);
      }
    }

    if (isActive()) {
      const limitMsg = prompts.retryLimit || "Please type the EMP code below.";
      statusEl.textContent = limitMsg;
      speak(limitMsg, speakLang);
      $("conn-emp-code-input").focus();
    }
  }

  async function respondToConnectionWithConfirm(connId, decision, workerName, workerCode) {
    if (isGuestMode()) {
      promptGuestSignIn("Demo Mode is read-only. Sign in as an employer to approve or reject requests.");
      return;
    }
    const { prompts, speakLang } = getConnLangPack();
    const promptMsg =
      decision === "approved"
        ? (prompts.confirmApprove ? prompts.confirmApprove(workerName, workerCode) : `Approve ${workerName} (${workerCode})?`)
        : (prompts.confirmReject ? prompts.confirmReject(workerName, workerCode) : `Reject ${workerName} (${workerCode})?`);

    const { yesLabel, noLabel } = getLocalizedYesNoLabels();
    speak(promptMsg, speakLang);
    const ok = await askConfirm({
      title: decision === "approved" ? "Approve worker connection?" : "Reject connection request?",
      message: promptMsg,
      yesLabel,
      noLabel,
    });
    if (!ok) return;

    try {
      const res = await apiFetch(`/api/connections/${connId}/respond`, {
        method: "POST",
        body: JSON.stringify({ decision }),
      });
      if (!res.ok) {
        showToast(res.data.error || "Could not update connection.");
        return;
      }
      const msg =
        decision === "approved"
          ? (prompts.approvedToast ? prompts.approvedToast(workerName) : `Approved ${workerName}.`)
          : (prompts.rejectedToast ? prompts.rejectedToast(workerName) : `Rejected ${workerName}.`);
      showToast(msg);
      speak(msg, speakLang);
      await loadAllData({ silent: true });
    } catch (err) {
      showToast(err.message === "OFFLINE" ? getPrompts().prompts.errOffline : getPrompts().prompts.errServer);
    }
  }

  async function disconnectConnectionWithConfirm(connId, otherName, otherCode) {
    if (isGuestMode()) {
      promptGuestSignIn("Demo Mode is read-only. Sign in to manage connections.");
      return;
    }
    const { prompts, speakLang } = getConnLangPack();
    const msg = prompts.confirmDisconnect
      ? prompts.confirmDisconnect(otherName, otherCode)
      : `Disconnect from ${otherName} (${otherCode})? Historical records will stay preserved.`;
    const { yesLabel, noLabel } = getLocalizedYesNoLabels();
    speak(msg, speakLang);
    const ok = await askConfirm({
      title: "Disconnect relationship?",
      message: msg,
      yesLabel,
      noLabel,
    });
    if (!ok) return;

    try {
      const res = await apiFetch(`/api/connections/${connId}/disconnect`, {
        method: "POST",
        body: JSON.stringify({}),
      });
      if (!res.ok) {
        showToast(res.data.error || "Could not disconnect.");
        return;
      }
      const doneMsg = prompts.disconnectedToast
        ? prompts.disconnectedToast(otherName)
        : `Disconnected from ${otherName}.`;
      showToast(doneMsg);
      speak(doneMsg, speakLang);
      await loadAllData({ silent: true });
    } catch (err) {
      showToast(err.message === "OFFLINE" ? getPrompts().prompts.errOffline : getPrompts().prompts.errServer);
    }
  }

  // Language Picker
  function renderLanguageList(query = "") {
    const q = query.trim().toLowerCase();
    const items = window.DIHADI_LANGUAGES.filter(
      (l) =>
        !q ||
        l.name.toLowerCase().includes(q) ||
        l.native.toLowerCase().includes(q) ||
        l.code.toLowerCase().includes(q)
    );

    $("lang-list").innerHTML = items
      .map((l) => {
        const active = l.code === state.langCode ? "active" : "";
        const promptBadge = l.hasPrompts
          ? `<span class="lang-badge badge-prompts">Voice prompts</span>`
          : "";
        const matchingVoices = voicesForLang(l.code);
        const voiceBadge = matchingVoices.some((v) => v.localService)
          ? `<span class="lang-badge badge-prompts">Device voice</span>`
          : matchingVoices.length
            ? `<span class="lang-badge badge-prompts">Available voice</span>`
            : state.voices.length
              ? `<span class="lang-badge badge-no-voice">No device voice installed</span>`
              : `<span class="lang-badge badge-no-voice">Checking voices…</span>`;
        return `
          <li>
            <button type="button" class="lang-row ${active}" data-code="${escapeHtml(l.code)}" role="option" aria-selected="${Boolean(active)}">
              <span class="lang-names">
                <span class="lang-native" dir="${l.rtl ? "rtl" : "ltr"}">${escapeHtml(l.native)}</span>
                <span class="lang-english">${escapeHtml(l.name)}</span>
              </span>
              <span class="lang-badges">${promptBadge}${voiceBadge}</span>
            </button>
          </li>`;
      })
      .join("");
  }

  function openLanguageSheet({ isOnboarding = false } = {}) {
    refreshVoices();
    if (isOnboarding) {
      state.onboardingPending = true;
      $("lang-sheet-title").textContent = "Choose your language";
    } else {
      $("lang-sheet-title").textContent = "Choose language";
    }
    $("lang-search-input").value = "";
    renderLanguageList("");
    $("language-sheet").classList.remove("hidden");
    $("lang-search-input").focus();
  }

  function closeLanguageSheet() {
    $("language-sheet").classList.add("hidden");
    state.onboardingPending = false;
    localStorage.setItem(STORAGE_LANG, state.langCode);
    renderLanguageLabel();
  }

  // Entry Sheet & Fair Wage
  function updateFieldNeededUI() {
    const isWorkerAuth = Boolean(state.authUser && state.authUser.role === "worker");
    const emp = $("field-employer").value.trim();
    const empCode =
      state.selectedEntryEmployerCode || ($("field-employer-code") ? $("field-employer-code").value : "");
    const hrs = Number($("field-hours").value);
    const amt = Number($("field-amount").value);

    const empMissing = isWorkerAuth ? !empCode : !emp;
    const hrsMissing = !Number.isFinite(hrs) || hrs <= 0;
    const amtMissing = !Number.isFinite(amt) || amt <= 0;

    $("group-employer").classList.toggle("is-needed", empMissing);
    $("needed-employer").classList.toggle("hidden", !empMissing);

    $("group-hours").classList.toggle("is-needed", hrsMissing);
    $("needed-hours").classList.toggle("hidden", !hrsMissing);

    $("group-amount").classList.toggle("is-needed", amtMissing);
    $("needed-amount").classList.toggle("hidden", !amtMissing);

    return { empMissing, hrsMissing, amtMissing };
  }

  function setSelectedEntryEmployer(emp) {
    state.selectedEntryEmployerCode = emp && emp.identity_code ? emp.identity_code : "";
    const sel = $("field-employer-code");
    if (sel) sel.value = state.selectedEntryEmployerCode;
    if (emp && emp.name) {
      $("field-employer").value = emp.name;
    }
    $("entry-employer-disambig").classList.add("hidden");
    $("entry-no-employer-offer").classList.add("hidden");
    updateFieldNeededUI();
  }

  function renderEntryDisambiguation(matches, query) {
    const wrap = $("entry-employer-disambig");
    if (!wrap) return;
    const buttons = matches
      .map(
        (m) =>
          `<button type="button" class="btn btn-glass-strong btn-compact js-disambig-pick" data-code="${escapeHtml(m.identity_code)}" data-name="${escapeHtml(m.name)}">${escapeHtml(m.name)} (${escapeHtml(m.identity_code)})</button>`
      )
      .join("");
    wrap.innerHTML = `<div class="conn-disambig-label">Multiple approved employers match "${escapeHtml(query)}". Choose one:</div><div class="conn-disambig-list">${buttons}</div>`;
    wrap.classList.remove("hidden");
  }

  async function resolveEntryEmployer({ query = null, fromVoice = false, sessionId = null } = {}) {
    if (!state.authUser || state.authUser.role !== "worker") {
      return { resolved: true };
    }
    const q = String(query !== null ? query : $("field-employer").value).trim();
    if (!q) {
      $("entry-employer-disambig").classList.add("hidden");
      $("entry-no-employer-offer").classList.add("hidden");
      return { resolved: false, reason: "empty" };
    }

    const isStillActive = () =>
      sessionId === null ||
      (state.entrySessionId === sessionId && !$("entry-sheet").classList.contains("hidden"));

    try {
      const res = await apiFetch("/api/employers/resolve", {
        method: "POST",
        body: JSON.stringify({ query: q }),
      });
      if (!isStillActive()) return { resolved: false, reason: "aborted" };
      if (!res.ok) return { resolved: false, reason: "error" };

      const { prompts, speakLang } = getConnLangPack();
      const status = res.data.status;
      const matches = res.data.matches || [];

      if (status === "single" && matches[0]) {
        const match = matches[0];
        setSelectedEntryEmployer(match);
        if (fromVoice) {
          const spokenCode = window.DihadiConnections
            ? window.DihadiConnections.formatCodeForSpeech(match.identity_code)
            : match.identity_code;
          const msg = prompts.resolveSingleAsk
            ? prompts.resolveSingleAsk(match.name, spokenCode)
            : `Matched ${match.name} (${match.identity_code}). Is this right?`;
          $("entry-voice-prompt").textContent = msg;
          $("entry-voice-prompt").classList.remove("hidden");
          const yn = await askBoundedVoiceYesNo(msg, isStillActive);
          if (yn === "yes") return { resolved: true, employer: match };
          if (yn === "no") {
            state.selectedEntryEmployerCode = "";
            if ($("field-employer-code")) $("field-employer-code").value = "";
            $("field-employer").value = "";
            updateFieldNeededUI();
            return { resolved: false, reason: "rejected" };
          }
          if (yn === "cancel") return { resolved: false, reason: "cancel" };
          return { resolved: false, reason: yn };
        }
        return { resolved: true, employer: match };
      }

      if (status === "multiple" && matches.length > 1) {
        state.selectedEntryEmployerCode = "";
        if ($("field-employer-code")) $("field-employer-code").value = "";
        $("entry-no-employer-offer").classList.add("hidden");
        renderEntryDisambiguation(matches, q);
        updateFieldNeededUI();

        if (fromVoice && window.DihadiConnections) {
          const pick = await window.DihadiConnections.promptVoiceEmployerChoice({
            matches,
            query: q,
            speak: (txt, l) => speak(txt, l),
            listen: (opts) => listenOnce(opts),
            getLang: () => getLangObj(),
            isStillActive,
            onStatus: (txt) => {
              $("entry-voice-prompt").textContent = txt;
              $("entry-voice-prompt").classList.remove("hidden");
            },
          });
          if (pick.status === "selected" && pick.match) {
            setSelectedEntryEmployer(pick.match);
            return { resolved: true, employer: pick.match };
          }
          if (pick.status === "cancel" || pick.status === "aborted") {
            return { resolved: false, reason: pick.status };
          }
        }
        return { resolved: false, reason: "multiple" };
      }

      // No approved employer matched -> offer connecting via EMP code (never auto-link by name!)
      state.selectedEntryEmployerCode = "";
      if ($("field-employer-code")) $("field-employer-code").value = "";
      $("entry-employer-disambig").classList.add("hidden");
      const noneMsg = prompts.resolveNoneOffer
        ? prompts.resolveNoneOffer(q)
        : `No approved employer named ${q}. Connect using their EMP code first.`;
      $("entry-no-employer-text").textContent = noneMsg;
      $("entry-no-employer-offer").classList.remove("hidden");
      updateFieldNeededUI();

      if (fromVoice) {
        $("entry-voice-prompt").textContent = noneMsg;
        $("entry-voice-prompt").classList.remove("hidden");
        const yn = await askBoundedVoiceYesNo(noneMsg, isStillActive);
        if (yn === "yes") {
          closeEntrySheet();
          const sec = $("worker-connections-section");
          if (sec && sec.scrollIntoView) sec.scrollIntoView({ behavior: "smooth" });
          await startConnectionVoiceFlow();
          return { resolved: false, reason: "connect_redirect" };
        }
        if (yn === "cancel") return { resolved: false, reason: "cancel" };
      }
      return { resolved: false, reason: "none" };
    } catch (_) {
      return { resolved: false, reason: "error" };
    }
  }

  async function refreshFairWageHint() {
    const skill = $("field-skill").value;
    const hours = Number($("field-hours").value);
    const amount = Number($("field-amount").value);
    const hintEl = $("fair-wage-hint");

    if (!skill || !Number.isFinite(hours) || hours <= 0 || !Number.isFinite(amount) || amount <= 0) {
      hintEl.classList.add("hidden");
      hintEl.classList.remove("is-below");
      return;
    }

    try {
      const params = new URLSearchParams({
        skill,
        hours: String(hours),
        amount: String(amount),
      });
      const res = await apiFetch(`/api/fair?${params.toString()}`);
      if (!res.ok || !res.data.known_skill) {
        hintEl.classList.add("hidden");
        return;
      }
      const { low, high, below_range } = res.data;
      hintEl.classList.remove("hidden");
      hintEl.classList.toggle("is-below", Boolean(below_range));
      if (below_range) {
        hintEl.textContent = `Pay looks low for ${hours} hrs as a ${skill}. Usual sample range: ₹${low} to ₹${high}.`;
      } else {
        hintEl.textContent = `Usual sample range for ${hours} hrs (${skill}): ₹${low} to ₹${high}.`;
      }
    } catch (_) {
      hintEl.classList.add("hidden");
    }
  }

  async function parseFollowUpReply(field, reply) {
    const clean = (reply || "").trim();
    if (!clean) return {};

    let parsed = {};
    try {
      const res = await apiFetch("/api/parse", {
        method: "POST",
        body: JSON.stringify({ text: clean }),
      });
      if (res.ok) parsed = res.data || {};
    } catch (_) {}

    if (field === "hours" && parsed.hours == null) {
      try {
        const res = await apiFetch("/api/parse", {
          method: "POST",
          body: JSON.stringify({ text: `${clean} hours` }),
        });
        if (res.ok && res.data?.hours != null) {
          parsed.hours = res.data.hours;
        }
      } catch (_) {}
    } else if (field === "amount" && parsed.amount == null) {
      try {
        const res = await apiFetch("/api/parse", {
          method: "POST",
          body: JSON.stringify({ text: `${clean} rupees` }),
        });
        if (res.ok && res.data?.amount != null) {
          parsed.amount = res.data.amount;
        }
      } catch (_) {}
    } else if (field === "employer" && !parsed.employer) {
      try {
        const res = await apiFetch("/api/parse", {
          method: "POST",
          body: JSON.stringify({ text: `for ${clean}` }),
        });
        if (res.ok && res.data?.employer) {
          parsed.employer = res.data.employer;
        }
      } catch (_) {}
      if (!parsed.employer) {
        parsed.employer = clean
          .replace(/^(?:it\s+is|it's|name\s+is|employer\s+is|for|at|with)\s+/i, "")
          .replace(/[.,!?]+$/, "")
          .trim();
      }
    }

    return parsed;
  }

  function isCancelUtterance(text) {
    const cleaned = String(text || "").trim().toLowerCase();
    return /^(?:cancel|stop|close|exit|quit|band karo|ruko|aapu|niruthu|रद्द|बंद करो|ఆపు|நிறுத்து)$/i.test(
      cleaned
    );
  }

  async function askYesNoUntilClear({
    promptText,
    unclearText,
    isStillActive,
    onStatus = null,
    onHardError = null,
  }) {
    const { prompts } = getPrompts();
    if (typeof onStatus === "function") onStatus(promptText, false);
    await speak(promptText);

    while (isStillActive()) {
      await sleep(180);
      if (!isStillActive()) return "aborted";

      if (typeof onStatus === "function") onStatus(`${promptText} (Listening...)`, false);

      let reply = "";
      try {
        reply = await listenOnce({
          onInterim: (partial) => {
            if (typeof onStatus === "function") {
              onStatus(`${promptText} — "${partial}"`, false);
            }
          },
        });
      } catch (err) {
        if (!isStillActive() || err?.code === "aborted") {
          return "aborted";
        }
        if (err?.code === "no-speech") {
          const retryLine = `${prompts.didNotCatchPrefix || "I did not catch that."} ${unclearText}`;
          if (typeof onStatus === "function") onStatus(retryLine, true);
          await speak(retryLine);
          continue;
        }
        if (typeof onHardError === "function") {
          onHardError(err);
        }
        return "error";
      }

      if (!isStillActive()) return "aborted";
      if (isCancelUtterance(reply)) return "cancel";

      const yn = window.DIHADI_YES_NO.detect(reply);
      if (yn === "yes" || yn === "no") {
        return yn;
      }

      const retryLine = `${prompts.didNotCatchPrefix || "I did not catch that."} ${unclearText}`;
      if (typeof onStatus === "function") onStatus(retryLine, true);
      await speak(retryLine);
    }

    return "aborted";
  }

  function getFieldConfig(field) {
    const { prompts } = getPrompts();
    if (field === "hours") {
      return {
        field: "hours",
        question: prompts.askMissingHours || prompts.fillEmpty,
        inputEl: $("field-hours"),
        isMissing: () => {
          const v = Number($("field-hours").value);
          return !Number.isFinite(v) || v <= 0;
        },
        sectionPrompt: (val) =>
          prompts.confirmSectionHours
            ? prompts.confirmSectionHours(val)
            : `Hours is ${val}. Is this correct?`,
      };
    }
    if (field === "amount") {
      return {
        field: "amount",
        question: prompts.askMissingAmount || prompts.fillEmpty,
        inputEl: $("field-amount"),
        isMissing: () => {
          const v = Number($("field-amount").value);
          return !Number.isFinite(v) || v <= 0;
        },
        sectionPrompt: (val) =>
          prompts.confirmSectionAmount
            ? prompts.confirmSectionAmount(val)
            : `Amount is ${val} rupees. Is this correct?`,
      };
    }
    return {
      field: "employer",
      question: prompts.askMissingEmployer || prompts.fillEmpty,
      inputEl: $("field-employer"),
      isMissing: () => updateFieldNeededUI().empMissing,
      sectionPrompt: (val) =>
        prompts.confirmSectionEmployer
          ? prompts.confirmSectionEmployer(val)
          : `Employer is ${val}. Is this correct?`,
    };
  }

  async function askFieldUntilFilled(field, sessionId, { fromVoice = false, allowMultipleFill = true } = {}) {
    const promptEl = $("entry-voice-prompt");
    const { prompts } = getPrompts();
    const cfg = getFieldConfig(field);
    const isStillActive = () =>
      state.entrySessionId === sessionId && !$("entry-sheet").classList.contains("hidden");
    let retrying = false;
    let attempts = 0;

    while (isStillActive() && cfg.isMissing() && attempts < 3) {
      attempts += 1;
      const spokenPrompt = retrying
        ? `${prompts.didNotCatchPrefix || "I did not catch that."} ${cfg.question}`
        : cfg.question;

      promptEl.textContent = spokenPrompt;
      promptEl.classList.remove("hidden");
      cfg.inputEl.focus();

      await speak(spokenPrompt);
      if (!fromVoice || !isStillActive()) return "aborted";

      await sleep(180);
      if (!isStillActive()) return "aborted";

      promptEl.textContent = `${cfg.question} (Listening...)`;
      let reply = "";
      try {
        reply = await listenOnce({
          onInterim: (partial) => {
            promptEl.textContent = `${cfg.question} — "${partial}"`;
          },
        });
      } catch (err) {
        if (!isStillActive() || err?.code === "aborted") return "aborted";
        if (err?.code === "no-speech") {
          retrying = true;
          continue;
        }
        const msg = friendlyVoiceError(err);
        promptEl.textContent = msg;
        await speak(msg);
        return "error";
      }

      if (!isStillActive()) return "aborted";
      if (isCancelUtterance(reply)) return "cancel";

      const followUp = await parseFollowUpReply(field, reply);
      if (!isStillActive()) return "aborted";

      if (field === "employer" || allowMultipleFill) {
        const spokenCode = window.DihadiConnections
          ? window.DihadiConnections.normalizeIdentityCode(reply, "EMP")
          : null;
        const query = spokenCode || followUp.employer;
        if (query && !state.selectedEntryEmployerCode) {
          $("field-employer").value = followUp.employer || spokenCode || query;
          if (state.authUser?.role === "worker") {
            const r = await resolveEntryEmployer({ query, fromVoice, sessionId });
            if (r.reason === "cancel") return "cancel";
            if (r.reason === "connect_redirect" || r.reason === "aborted") return "aborted";
          }
        }
      }
      if (field === "hours" || allowMultipleFill) {
        if (followUp.hours != null && !$("field-hours").value) {
          $("field-hours").value = followUp.hours;
        }
      }
      if (field === "amount" || allowMultipleFill) {
        if (followUp.amount != null && !$("field-amount").value) {
          $("field-amount").value = followUp.amount;
        }
      }
      if (followUp.skill && !$("field-skill").value) {
        $("field-skill").value = followUp.skill;
      }

      state.currentTranscript = [state.currentTranscript, reply]
        .filter(Boolean)
        .join(" | ")
        .slice(0, 500);

      updateFieldNeededUI();
      await refreshFairWageHint();

      if (cfg.isMissing()) {
        retrying = true;
        continue;
      }
      return "filled";
    }

    return cfg.isMissing() ? "aborted" : "filled";
  }

  async function runEntryVoiceAssistant(sessionId, { fromVoice = false } = {}) {
    const promptEl = $("entry-voice-prompt");
    const { prompts } = getPrompts();
    const isStillActive = () =>
      state.entrySessionId === sessionId && !$("entry-sheet").classList.contains("hidden");

    const setPromptStatus = (text) => {
      promptEl.textContent = text;
      promptEl.classList.remove("hidden");
    };

    const handleHardError = (err) => {
      const msg = friendlyVoiceError(err);
      setPromptStatus(msg);
      speak(msg);
    };

    // In Guest Mode, provide a read-only sample preview without saving/editing loops
    if (isGuestMode()) {
      const empVal = $("field-employer").value.trim() || "Unknown";
      const hrsVal = $("field-hours").value || "?";
      const amtVal = $("field-amount").value || "?";
      const previewMsg = `Demo preview: ${empVal}, ${hrsVal} hours, ${amtVal} rupees. Sign in to save records.`;
      setPromptStatus(previewMsg);
      await speak(previewMsg);
      return;
    }

    // 1. Ask for any missing required boxes until all three are understood and filled
    for (const field of ["employer", "hours", "amount"]) {
      if (!isStillActive()) return;
      const cfg = getFieldConfig(field);
      if (cfg.isMissing()) {
        const res = await askFieldUntilFilled(field, sessionId, {
          fromVoice,
          allowMultipleFill: true,
        });
        if (res === "cancel") {
          closeEntrySheet();
          showToast("Cancelled.");
          return;
        }
        if (res !== "filled") return;
      }
    }

    // 2. Full readback confirmation; if user says No (wrong), verify section by section
    while (isStillActive()) {
      const empName = $("field-employer").value.trim();
      const empVal = state.selectedEntryEmployerCode
        ? `${empName} (${state.selectedEntryEmployerCode})`
        : empName;
      const hrsVal = $("field-hours").value;
      const amtVal = $("field-amount").value;
      const confirmText = prompts.entryConfirm(empVal, hrsVal, amtVal);

      if (!fromVoice) {
        setPromptStatus(confirmText);
        await speak(confirmText);
        return;
      }

      const answer = await askYesNoUntilClear({
        promptText: confirmText,
        unclearText: prompts.confirmUnclear || "Please say Yes to save, or No if something is wrong.",
        isStillActive,
        onStatus: (txt) => setPromptStatus(txt),
        onHardError: handleHardError,
      });

      if (answer === "yes") {
        await submitEntryForm();
        return;
      }
      if (answer === "cancel") {
        closeEntrySheet();
        showToast("Cancelled.");
        return;
      }
      if (answer !== "no") {
        return;
      }

      // User said it is wrong -> check every section one by one; only advance when confirmed Yes
      for (const field of ["employer", "hours", "amount"]) {
        const cfg = getFieldConfig(field);
        let sectionConfirmed = false;

        while (isStillActive() && !sectionConfirmed) {
          if (cfg.isMissing()) {
            const fillRes = await askFieldUntilFilled(field, sessionId, {
              fromVoice: true,
              allowMultipleFill: false,
            });
            if (fillRes === "cancel") {
              closeEntrySheet();
              showToast("Cancelled.");
              return;
            }
            if (fillRes !== "filled") return;
          }

          cfg.inputEl.focus();
          const currentVal = cfg.inputEl.value.trim();
          const secAns = await askYesNoUntilClear({
            promptText: cfg.sectionPrompt(currentVal),
            unclearText: prompts.sectionUnclear || "Please say Yes if this is correct, or No to change it.",
            isStillActive,
            onStatus: (txt) => setPromptStatus(txt),
            onHardError: handleHardError,
          });

          if (secAns === "yes") {
            sectionConfirmed = true;
          } else if (secAns === "no") {
            cfg.inputEl.value = "";
            updateFieldNeededUI();
            await refreshFairWageHint();
            const refill = await askFieldUntilFilled(field, sessionId, {
              fromVoice: true,
              allowMultipleFill: false,
            });
            if (refill === "cancel") {
              closeEntrySheet();
              showToast("Cancelled.");
              return;
            }
            if (refill !== "filled") return;
            // Loop back to confirm the updated value for this same section
          } else if (secAns === "cancel") {
            closeEntrySheet();
            showToast("Cancelled.");
            return;
          } else {
            return;
          }
        }
      }
    }
  }

  async function openEntrySheet(parsed, transcript = "", { fromVoice = false } = {}) {
    state.entrySessionId += 1;
    const sessionId = state.entrySessionId;

    state.currentTranscript = transcript;
    state.selectedEntryEmployerCode = "";
    renderApprovedEmployerOptions();
    $("field-employer").value = parsed.employer || "";
    $("field-hours").value = parsed.hours ?? "";
    $("field-amount").value = parsed.amount ?? "";
    $("field-skill").value = parsed.skill || "";
    if ($("field-work-desc")) $("field-work-desc").value = "";
    $("entry-employer-disambig").classList.add("hidden");
    $("entry-no-employer-offer").classList.add("hidden");

    const guest = isGuestMode();
    $("field-employer").readOnly = guest;
    if ($("field-employer-code")) $("field-employer-code").disabled = guest;
    $("field-hours").readOnly = guest;
    $("field-amount").readOnly = guest;
    $("field-skill").disabled = guest;
    if ($("field-work-desc")) $("field-work-desc").readOnly = guest;
    $("entry-voice-resume-btn").disabled = guest;

    $("entry-voice-prompt").classList.add("hidden");

    renderConsentState();
    updateFieldNeededUI();
    await refreshFairWageHint();
    $("entry-sheet").classList.remove("hidden");

    if (!guest && state.authUser?.role === "worker") {
      const codeInTranscript = window.DihadiConnections
        ? window.DihadiConnections.normalizeIdentityCode(transcript, "EMP")
        : null;
      const empQuery = codeInTranscript || (parsed.employer || "").trim();
      if (empQuery) {
        const res = await resolveEntryEmployer({
          query: empQuery,
          fromVoice,
          sessionId,
        });
        if (res.reason === "cancel" || res.reason === "connect_redirect" || res.reason === "aborted") {
          if (res.reason === "cancel") closeEntrySheet();
          return;
        }
      }
    }

    await runEntryVoiceAssistant(sessionId, { fromVoice });
  }

  function closeEntrySheet() {
    state.entrySessionId += 1;
    abortActiveListening();
    $("entry-voice-prompt").classList.add("hidden");
    $("entry-sheet").classList.add("hidden");
    if ("speechSynthesis" in window) {
      try {
        window.speechSynthesis.cancel();
      } catch (_) {}
    }
  }

  async function parseAndOpenSheet(text, { fromVoice = false } = {}) {
    const clean = (text || "").trim();
    if (!clean) {
      showToast("Please say or type your day's work.");
      return;
    }

    if (
      state.authUser &&
      state.authUser.role === "worker" &&
      window.DihadiConnections
    ) {
      const connIntent = window.DihadiConnections.detectConnectionVoiceIntent(clean);
      if (connIntent.isConnectionIntent) {
        const sec = $("worker-connections-section");
        if (sec && sec.scrollIntoView) sec.scrollIntoView({ behavior: "smooth" });
        if (connIntent.employerCode) {
          await lookupEmployerByCode(connIntent.employerCode, { speakConfirm: true });
        } else {
          await startConnectionVoiceFlow();
        }
        return;
      }
    }

    try {
      const res = await apiFetch("/api/parse", {
        method: "POST",
        body: JSON.stringify({ text: clean }),
      });
      if (!res.ok) {
        showToast(res.data.error || "Could not check that text.");
        return;
      }
      await openEntrySheet(res.data, clean, { fromVoice });
    } catch (err) {
      const { prompts } = getPrompts();
      const msg = err.message === "OFFLINE" ? prompts.errOffline : prompts.errServer;
      showToast(msg);
      speak(msg);
    }
  }

  async function submitEntryForm(force = false) {
    state.entrySessionId += 1;
    abortActiveListening();
    if ("speechSynthesis" in window) {
      try {
        window.speechSynthesis.cancel();
      } catch (_) {}
    }

    if (isGuestMode()) {
      closeEntrySheet();
      promptGuestSignIn("Sign in or create an account to save or edit work records.");
      return;
    }

    if (state.consent !== "yes") {
      showToast("Turn saving on from Permission to save entries.");
      return;
    }

    if (
      state.authUser?.role === "worker" &&
      !(state.selectedEntryEmployerCode || ($("field-employer-code") && $("field-employer-code").value)) &&
      $("field-employer").value.trim()
    ) {
      const res = await resolveEntryEmployer({ fromVoice: false });
      if (!res.resolved) {
        const { prompts, speakLang } = getConnLangPack();
        const msg =
          res.reason === "multiple"
            ? "Choose the exact approved employer below before saving."
            : prompts.noApprovedYet || "Select or connect an approved employer first.";
        showToast(msg);
        speak(msg, speakLang);
        return;
      }
    }

    const { empMissing, hrsMissing, amtMissing } = updateFieldNeededUI();
    const { prompts } = getPrompts();
    if (empMissing || hrsMissing || amtMissing) {
      const msg = empMissing
        ? prompts.askMissingEmployer
        : hrsMissing
        ? prompts.askMissingHours
        : prompts.askMissingAmount;
      $("entry-voice-prompt").textContent = msg;
      $("entry-voice-prompt").classList.remove("hidden");
      speak(msg);
      if (empMissing) ($("field-employer-code") && !$("entry-approved-emp-wrap").classList.contains("hidden") ? $("field-employer-code") : $("field-employer")).focus();
      else if (hrsMissing) $("field-hours").focus();
      else $("field-amount").focus();
      return;
    }

    const employerCode =
      state.selectedEntryEmployerCode || ($("field-employer-code") ? $("field-employer-code").value : "");
    const employer = $("field-employer").value.trim();
    const hours = Number($("field-hours").value);
    const amount = Number($("field-amount").value);
    const skill = $("field-skill").value;
    const workDescription = $("field-work-desc") ? $("field-work-desc").value.trim() : "";

    if (hours <= 0 || hours > 24) {
      showToast("Hours must be between 0.5 and 24.");
      $("field-hours").focus();
      return;
    }
    if (amount <= 0 || amount > 100000) {
      showToast("Amount must be between 1 and 100000 rupees.");
      $("field-amount").focus();
      return;
    }

    if (!force && (hours > 16 || amount > 5000)) {
      const ok = await askConfirm({
        title: "Check unusual amount or hours",
        message: `You entered ${hours} hours and ₹${amount} for ${employer} (${employerCode}). Do you want to save this entry?`,
        yesLabel: "Yes, save it",
        noLabel: "Go back",
      });
      if (!ok) return;
    }

    try {
      const res = await apiFetch("/api/entries", {
        method: "POST",
        body: JSON.stringify({
          employer_code: employerCode,
          employer,
          hours,
          amount,
          skill,
          work_description: workDescription,
          transcript: state.currentTranscript,
          force,
        }),
      });

      if (res.status === 409) {
        const addAnother = await askConfirm({
          title: "Already logged today",
          message: `You already have an entry for ${employer} today. Add another entry?`,
          yesLabel: "Add another",
          noLabel: "Cancel",
        });
        if (addAnother) {
          await submitEntryForm(true);
        }
        return;
      }

      if (res.status === 403) {
        showToast(res.data.error || "Employer connection is not active.");
        await loadAllData({ silent: true });
        return;
      }

      if (!res.ok) {
        showToast(res.data.error || "Could not save entry.");
        return;
      }

      closeEntrySheet();
      $("work-text-input").value = "";
      $("voice-feedback").classList.add("hidden");
      showToast("Saved.");
      speak(prompts.saved);
      await loadAllData({ silent: true });
    } catch (err) {
      const msg = err.message === "OFFLINE" ? prompts.errOffline : prompts.errServer;
      showToast(msg);
      speak(msg);
    }
  }

  // Speak Orb handler (keeps asking on silence until speech is heard or stopped)
  async function handleSpeakTap() {
    if (state.isListening) {
      state.speakSessionId += 1;
      if (state.activeRecognition) {
        try {
          state.activeRecognition.stop();
        } catch (_) {
          abortActiveListening();
        }
      }
      if ("speechSynthesis" in window) {
        try {
          window.speechSynthesis.cancel();
        } catch (_) {}
      }
      return;
    }

    state.speakSessionId += 1;
    const mySession = state.speakSessionId;

    const wrap = $("orb-wrap");
    const orb = $("speak-orb");
    const label = $("orb-label");
    const feedback = $("voice-feedback");
    const { prompts } = getPrompts();

    state.isListening = true;
    wrap.classList.add("listening");
    orb.setAttribute("aria-pressed", "true");
    label.textContent = "Listening";
    feedback.classList.add("hidden");

    try {
      while (state.speakSessionId === mySession) {
        try {
          const transcript = await listenOnce({
            onInterim: (partial) => {
              feedback.textContent = `Listening: "${partial}"`;
              feedback.classList.remove("hidden");
            },
          });
          if (state.speakSessionId !== mySession) return;
          if (isCancelUtterance(transcript)) {
            feedback.classList.add("hidden");
            showToast("Cancelled.");
            return;
          }
          feedback.textContent = `Heard: "${transcript}"`;
          feedback.classList.remove("hidden");
          $("work-text-input").value = transcript;
          state.isListening = false;
          wrap.classList.remove("listening");
          orb.setAttribute("aria-pressed", "false");
          label.textContent = "Speak";
          await parseAndOpenSheet(transcript, { fromVoice: true });
          return;
        } catch (err) {
          if (state.speakSessionId !== mySession || err?.code === "aborted") {
            return;
          }
          if (err?.code === "no-speech") {
            const retryMsg = prompts.speakRetry || prompts.errNoSpeech;
            feedback.textContent = retryMsg;
            feedback.classList.remove("hidden");
            await speak(retryMsg);
            await sleep(180);
            continue;
          }
          const msg = friendlyVoiceError(err);
          feedback.textContent = msg;
          feedback.classList.remove("hidden");
          $("type-drawer").open = true;
          $("work-text-input").focus();
          await speak(msg);
          return;
        }
      }
    } finally {
      state.isListening = false;
      wrap.classList.remove("listening");
      orb.setAttribute("aria-pressed", "false");
      label.textContent = "Speak";
    }
  }

  // Status update helper
  async function changeEntryStatus(entryId, status) {
    if (isGuestMode()) {
      promptGuestSignIn("Demo Mode is read-only. Sign in to confirm, dispute, or record payments.");
      return;
    }
    try {
      const res = await apiFetch(`/api/entries/${entryId}/status`, {
        method: "POST",
        body: JSON.stringify({ status }),
      });
      if (!res.ok) {
        showToast(res.data.error || "Could not update status.");
        return;
      }
      await loadAllData({ silent: true });
      const messages = {
        confirmed: `Entry confirmed. Dihadi score: ${state.stats.score ?? 0}`,
        disputed: "Marked as disputed.",
        paid: "Marked as paid.",
        pending: "Sent again for confirmation.",
      };
      showToast(messages[status] || "Updated.");
    } catch (err) {
      const { prompts } = getPrompts();
      showToast(err.message === "OFFLINE" ? prompts.errOffline : prompts.errServer);
    }
  }

  // Employer Voice Confirm (keeps asking on silence or unclear speech until Yes/No)
  async function handleEmployerVoice(entryId, amount, triggerBtn = null, workerName = "") {
    if (isGuestMode()) {
      promptGuestSignIn("Demo Mode is read-only. Sign in to confirm or dispute work by voice.");
      return;
    }
    state.employerVoiceSessionId += 1;
    const mySession = state.employerVoiceSessionId;
    const { prompts } = getPrompts();
    const labelSpan = triggerBtn ? triggerBtn.querySelector("span") : null;
    const who = workerName || state.userName || "Worker";

    const isStillActive = () =>
      state.employerVoiceSessionId === mySession && state.activeTab === "employer";

    const answer = await askYesNoUntilClear({
      promptText: prompts.employerConfirm(amount, who),
      unclearText: prompts.employerUnclear || prompts.unclearTap,
      isStillActive,
      onStatus: (txt) => {
        if (labelSpan) {
          labelSpan.textContent = txt.includes("(Listening...)") ? "Listening..." : "Speaking...";
        }
      },
      onHardError: (err) => {
        const msg = friendlyVoiceError(err);
        showToast(msg);
        speak(msg);
      },
    });

    if (labelSpan) labelSpan.textContent = "Answer by voice";

    if (answer === "yes") {
      await changeEntryStatus(entryId, "confirmed");
    } else if (answer === "no") {
      await changeEntryStatus(entryId, "disputed");
    } else if (answer === "cancel") {
      showToast("Cancelled.");
    }
  }

  // Tab switching (role-locked when signed in)
  function switchTab(tab) {
    if (state.authUser?.role === "worker" && tab !== "worker") {
      showToast("Signed in as Worker. Sign out to view Employer mode.");
      return;
    }
    if (state.authUser?.role === "employer" && tab !== "employer") {
      showToast("Signed in as Employer. Sign out to view Worker mode.");
      return;
    }
    state.speakSessionId += 1;
    state.employerVoiceSessionId += 1;
    abortActiveListening();
    if ("speechSynthesis" in window) {
      try {
        window.speechSynthesis.cancel();
      } catch (_) {}
    }
    state.activeTab = tab;
    applyRoleNavigation();
    loadAllData({ silent: true });
  }

  // Consent Modal
  async function startConsentVoicePrompt({ autoStarted = false } = {}) {
    state.consentVoiceSessionId += 1;
    const mySession = state.consentVoiceSessionId;
    const { prompts } = getPrompts();
    const statusEl = $("consent-voice-status");

    const isStillActive = () =>
      state.consentVoiceSessionId === mySession && !$("consent-modal").classList.contains("hidden");

    const answer = await askYesNoUntilClear({
      promptText: prompts.consentRead,
      unclearText: prompts.consentUnclear || prompts.unclearTap,
      isStillActive,
      onStatus: (txt, isRetry) => {
        statusEl.textContent = txt;
        statusEl.classList.remove("hidden");
        statusEl.classList.toggle("is-below", Boolean(isRetry));
      },
      onHardError: (err) => {
        if (autoStarted && (err?.code === "permission" || err?.code === "unsupported")) {
          statusEl.textContent = "Tap Yes or No below.";
          statusEl.classList.remove("hidden");
          statusEl.classList.remove("is-below");
          return;
        }
        const msg = friendlyVoiceError(err);
        statusEl.textContent = msg;
        statusEl.classList.remove("hidden");
        statusEl.classList.add("is-below");
        speak(msg);
      },
    });

    if (answer === "yes") {
      statusEl.classList.add("hidden");
      showToast("Saving turned on.");
      await setConsent("yes", { spokenFeedback: prompts.voiceConsentSaved });
    } else if (answer === "no") {
      statusEl.classList.add("hidden");
      showToast("Saving is turned off.");
      await setConsent("no", { spokenFeedback: prompts.voiceConsentDeclined });
    } else if (answer === "cancel") {
      statusEl.classList.add("hidden");
    }
  }

  function openConsentModal({ autoVoice = true } = {}) {
    state.entrySessionId += 1;
    state.nameVoiceSessionId += 1;
    abortActiveListening();
    $("consent-voice-status").classList.add("hidden");
    $("consent-modal").classList.remove("hidden");
    $("consent-yes-btn").focus();
    if (autoVoice) {
      startConsentVoicePrompt({ autoStarted: true });
    }
  }

  async function setConsent(value, { spokenFeedback = null } = {}) {
    state.consentVoiceSessionId += 1;
    abortActiveListening();
    if ("speechSynthesis" in window) {
      try {
        window.speechSynthesis.cancel();
      } catch (_) {}
    }
    state.consent = value;
    localStorage.setItem(STORAGE_CONSENT, value);
    $("consent-voice-status").classList.add("hidden");
    $("consent-modal").classList.add("hidden");
    renderConsentState();

    if (spokenFeedback) {
      await speak(spokenFeedback);
    }
  }

  // Worker Name Modal (asked right after server permission)
  function cleanSpokenName(raw) {
    let text = String(raw || "").trim();
    text = text
      .replace(
        /^(?:my\s+name\s+is|i\s+am|i'm|this\s+is|name\s+is|mera\s+naam|main|naa\s+peru|en\s+peyar|amar\s+naam|mazhe\s+naav|मेरा\s+नाम|मैं|నా\s+పేరు|என்\s+பெயர்|আমার\s+নাম|माझे\s+नाव)\s+/iu,
        ""
      )
      .replace(/\s+(?:hai|hu|hoon|है|हूँ|అండి|ங்க)$/iu, "")
      .replace(/^[.,!?\s]+|[.,!?\s]+$/g, "")
      .trim();
    return text.slice(0, 60);
  }

  function saveUserName(rawName) {
    const clean = String(rawName || "").trim().slice(0, 60);
    if (!clean) {
      $("group-user-name").classList.add("is-needed");
      $("needed-user-name").classList.remove("hidden");
      $("user-name-input").focus();
      return false;
    }
    state.nameVoiceSessionId += 1;
    abortActiveListening();
    if ("speechSynthesis" in window) {
      try {
        window.speechSynthesis.cancel();
      } catch (_) {}
    }
    state.userName = clean;
    localStorage.setItem(STORAGE_USER_NAME, clean);
    $("name-voice-status").classList.add("hidden");
    $("name-modal").classList.add("hidden");
    renderUserName();
    showToast(`Hello, ${clean}`);
    return true;
  }

  async function startNameVoicePrompt({ autoStarted = false } = {}) {
    state.nameVoiceSessionId += 1;
    const mySession = state.nameVoiceSessionId;
    const { prompts } = getPrompts();
    const statusEl = $("name-voice-status");
    const speakBtn = $("name-speak-btn");
    const speakLabel = speakBtn ? speakBtn.querySelector("span") : null;
    const isStillActive = () =>
      state.nameVoiceSessionId === mySession && !$("name-modal").classList.contains("hidden");

    let retrying = false;

    try {
      while (isStillActive()) {
        const question = prompts.askUserName || "What is your name?";
        const spokenLine = retrying
          ? `${prompts.didNotCatchPrefix || "I did not catch that."} ${question}`
          : question;

        statusEl.textContent = spokenLine;
        statusEl.classList.remove("hidden");
        statusEl.classList.toggle("is-below", retrying);
        if (speakLabel) speakLabel.textContent = "Speaking...";
        $("user-name-input").focus();

        await speak(spokenLine);
        if (!isStillActive()) return;

        await sleep(180);
        if (!isStillActive()) return;

        statusEl.textContent = `${question} (Listening...)`;
        if (speakLabel) speakLabel.textContent = "Listening...";
        let reply = "";
        try {
          reply = await listenOnce({
            onInterim: (partial) => {
              statusEl.textContent = `${question} — "${partial}"`;
            },
          });
        } catch (err) {
          if (!isStillActive() || err?.code === "aborted") return;
          if (err?.code === "no-speech") {
            retrying = true;
            continue;
          }
          if (autoStarted && (err?.code === "permission" || err?.code === "unsupported")) {
            statusEl.textContent = "Tap Speak your name to answer by voice, or type below.";
            statusEl.classList.remove("is-below");
            return;
          }
          const msg = friendlyVoiceError(err);
          statusEl.textContent = msg;
          statusEl.classList.add("is-below");
          speak(msg);
          return;
        }

        if (!isStillActive()) return;
        const cleaned = cleanSpokenName(reply);
        if (!cleaned) {
          retrying = true;
          continue;
        }

        $("user-name-input").value = cleaned;
        $("group-user-name").classList.remove("is-needed");
        $("needed-user-name").classList.add("hidden");

        const confirmPrompt = prompts.confirmUserName
          ? prompts.confirmUserName(cleaned)
          : `Your name is ${cleaned}. Is this correct?`;

        const yn = await askYesNoUntilClear({
          promptText: confirmPrompt,
          unclearText: prompts.nameUnclear || "Please say Yes if that is your name, or No to say it again.",
          isStillActive,
          onStatus: (txt, isRetry) => {
            statusEl.textContent = txt;
            statusEl.classList.remove("hidden");
            statusEl.classList.toggle("is-below", Boolean(isRetry));
            if (speakLabel) {
              speakLabel.textContent = txt.includes("(Listening...)") ? "Listening..." : "Speaking...";
            }
          },
          onHardError: (err) => {
            const msg = friendlyVoiceError(err);
            statusEl.textContent = msg;
            statusEl.classList.add("is-below");
            speak(msg);
          },
        });

        if (yn === "yes") {
          saveUserName(cleaned);
          return;
        }
        if (yn === "no") {
          $("user-name-input").value = "";
          retrying = false;
          continue;
        }
        return;
      }
    } finally {
      if (speakLabel) speakLabel.textContent = "Speak your name";
    }
  }

  function openNameModal({ autoVoice = true } = {}) {
    state.nameVoiceSessionId += 1;
    abortActiveListening();
    $("user-name-input").value = localStorage.getItem(STORAGE_USER_NAME) || "";
    $("group-user-name").classList.remove("is-needed");
    $("needed-user-name").classList.add("hidden");
    $("name-voice-status").classList.add("hidden");
    $("name-modal").classList.remove("hidden");
    $("user-name-input").focus();
    if (autoVoice) {
      startNameVoicePrompt({ autoStarted: true });
    }
  }

  // Auth Modal helpers
  function setAuthError(msg = "") {
    const errEl = $("auth-error");
    if (!msg) {
      errEl.textContent = "";
      errEl.classList.add("hidden");
    } else {
      errEl.textContent = msg;
      errEl.classList.remove("hidden");
    }
  }

  function setAuthMode(mode) {
    const nextMode = mode === "register" ? "register" : "login";
    if (authVoiceController && authVoiceController.getState().active && state.authMode !== nextMode) {
      authVoiceController.stop();
      resetAuthVoiceUI();
    }
    state.authMode = nextMode;
    const isReg = state.authMode === "register";
    $("auth-mode-login").classList.toggle("active", !isReg);
    $("auth-mode-register").classList.toggle("active", isReg);
    $("auth-mode-login").setAttribute("aria-selected", String(!isReg));
    $("auth-mode-register").setAttribute("aria-selected", String(isReg));
    $("auth-register-fields").classList.toggle("hidden", !isReg);
    $("auth-pin-confirm-group").classList.toggle("hidden", !isReg);
    $("auth-submit-btn").querySelector("span").textContent = isReg ? "Create account" : "Sign in";
    $("auth-pin-input").setAttribute("autocomplete", isReg ? "new-password" : "current-password");
    $("auth-pin-confirm-input").value = "";
    setAuthError("");
  }

  function setRegisterRole(role) {
    state.registerRole = role === "employer" ? "employer" : "worker";
    const isEmp = state.registerRole === "employer";
    $("auth-role-worker").classList.toggle("active", !isEmp);
    $("auth-role-employer").classList.toggle("active", isEmp);
    $("auth-role-worker").setAttribute("aria-checked", String(!isEmp));
    $("auth-role-employer").setAttribute("aria-checked", String(isEmp));
  }

  let authVoiceController = null;
  let currentManualAuthField = null;

  function renderConfirmedChips(confirmed) {
    const chipsEl = $("auth-confirmed-chips");
    if (!chipsEl) return;
    const c = confirmed || {};
    const items = [];
    if (c.role) items.push(c.role === "employer" ? "Employer" : "Worker");
    if (c.name) items.push(c.name);
    if (c.phone) items.push(c.phone);
    if (!items.length) {
      chipsEl.innerHTML = "";
      chipsEl.classList.add("hidden");
      return;
    }
    chipsEl.innerHTML = items
      .map((txt) => `<span class="auth-confirmed-chip">${escapeHtml(txt)}</span>`)
      .join("");
    chipsEl.classList.remove("hidden");
  }

  function showRecognizedPreview(displayValue) {
    const card = $("auth-recognized-card");
    const valEl = $("auth-recognized-value");
    if (!card || !valEl) return;
    if (!displayValue) {
      valEl.textContent = "";
      card.classList.add("hidden");
      return;
    }
    valEl.textContent = displayValue;
    card.classList.remove("hidden");
  }

  function hideSingleFieldBox() {
    currentManualAuthField = null;
    if ($("auth-single-manual-box")) $("auth-single-manual-box").classList.add("hidden");
    if ($("auth-single-error")) $("auth-single-error").classList.add("hidden");
  }

  function updateAuthFormVisibility({ active, mode, step, subState }) {
    const form = $("auth-form");
    if (!form) return;
    const regFields = $("auth-register-fields");
    const roleGroup = $("auth-role-group");
    const nameGroup = $("auth-name-group");
    const phoneGroup = $("auth-phone-group");
    const pinGroup = $("auth-pin-group");
    const pinConfirmGroup = $("auth-pin-confirm-group");
    const submitSpan = $("auth-submit-btn").querySelector("span");
    const isReg = mode === "register";

    if (!active) {
      // Full accessible fallback / non-voice mode
      form.classList.remove("hidden");
      regFields.classList.toggle("hidden", !isReg);
      if (roleGroup) roleGroup.classList.remove("hidden");
      if (nameGroup) nameGroup.classList.remove("hidden");
      if (phoneGroup) phoneGroup.classList.remove("hidden");
      if (pinGroup) pinGroup.classList.remove("hidden");
      if (pinConfirmGroup) pinConfirmGroup.classList.toggle("hidden", !isReg);
      if (submitSpan) submitSpan.textContent = isReg ? "Create account" : "Sign in";
      return;
    }

    if (subState === "keypad") {
      // Private keypad steps show ONLY the current PIN input (never full registration form)
      form.classList.remove("hidden");
      regFields.classList.add("hidden");
      if (phoneGroup) phoneGroup.classList.add("hidden");
      if (step === "pin_confirm") {
        if (pinGroup) pinGroup.classList.add("hidden");
        if (pinConfirmGroup) pinConfirmGroup.classList.remove("hidden");
        if (submitSpan) submitSpan.textContent = "Review Summary";
        $("auth-pin-confirm-input").focus();
      } else {
        if (pinGroup) pinGroup.classList.remove("hidden");
        if (pinConfirmGroup) pinConfirmGroup.classList.add("hidden");
        if (submitSpan) submitSpan.textContent = isReg ? "Next: Confirm PIN" : "Sign in";
        $("auth-pin-input").focus();
      }
      return;
    }

    // Conversational voice / retry-choice / single-field manual steps hide the full form
    form.classList.add("hidden");
  }

  function resetAuthVoiceUI(statusText = "Tap Start Speaking to answer step by step.") {
    const panel = $("auth-voice-panel");
    const badge = $("auth-voice-step-badge");
    const startBtn = $("auth-voice-start-btn");
    const manualBtn = $("auth-type-instead-btn");
    const cancelBtn = $("auth-voice-cancel-btn");
    const status = $("auth-voice-status");
    const controls = $("auth-voice-controls");
    const confirmControls = $("auth-confirm-controls");
    const progFill = $("auth-progress-fill");
    if (!panel) return;
    panel.classList.remove("is-active", "is-listening");
    badge.textContent = "Voice Guide";
    startBtn.textContent = "Start Speaking";
    startBtn.classList.remove("hidden");
    if (manualBtn) manualBtn.classList.remove("hidden");
    if (cancelBtn) cancelBtn.classList.remove("hidden");
    status.textContent = statusText;
    status.classList.remove("is-warning");
    controls.classList.remove("hidden");
    if (confirmControls) confirmControls.classList.add("hidden");
    applyLocalizedYesNoLabels();
    if (progFill) progFill.style.width = "0%";
    hideSingleFieldBox();
    showRecognizedPreview("");
    renderConfirmedChips(null);
    updateAuthFormVisibility({ active: false, mode: state.authMode, step: "idle", subState: "idle" });
  }

  function initVoiceAuthController() {
    if (authVoiceController || !window.DihadiVoiceAuth) return authVoiceController;
    authVoiceController = window.DihadiVoiceAuth.createVoiceAuthController({
      speak: (text, forcedLang) => speak(text, forcedLang),
      listen: (opts) => listenOnce(opts),
      abortListen: () => abortActiveListening(),
      stopSpeak: () => {
        if ("speechSynthesis" in window) {
          window.speechSynthesis.cancel();
        }
      },
      detectYesNo: (transcript) =>
        window.DIHADI_YES_NO ? window.DIHADI_YES_NO.detect(transcript) : null,
      getLang: () => getLangObj(),
      friendlyError: (err) => friendlyVoiceError(err),
      onRecognizedPreview: ({ displayValue, confirmed }) => {
        showRecognizedPreview(displayValue);
        renderConfirmedChips(confirmed);
      },
      onStepChange: ({ active, mode, step, subState, stepIndex, totalSteps, confirmed, failedAttempts }) => {
        const panel = $("auth-voice-panel");
        const badge = $("auth-voice-step-badge");
        const startBtn = $("auth-voice-start-btn");
        const manualBtn = $("auth-type-instead-btn");
        const cancelBtn = $("auth-voice-cancel-btn");
        const controls = $("auth-voice-controls");
        const confirmControls = $("auth-confirm-controls");
        const progFill = $("auth-progress-fill");
        if (!panel) return;

        panel.classList.toggle("is-active", Boolean(active));
        panel.classList.toggle("is-listening", Boolean(active && (subState === "listening" || subState === "confirming")));

        const pack = window.DihadiVoiceAuth.getAuthPrompts(getLangObj());
        const sl = (pack && pack.prompts && pack.prompts.stepLabels) || {};
        const stepTitle =
          step === "role"
            ? sl.role || "Role"
            : step === "name"
            ? sl.name || "Full Name"
            : step === "phone"
            ? sl.phone || "Mobile Number"
            : step === "pin"
            ? sl.pin || "Secret PIN"
            : step === "pin_confirm"
            ? sl.pin_confirm || "Confirm PIN"
            : step === "summary"
            ? sl.summary || "Summary"
            : step === "manual"
            ? "Manual Entry"
            : "Voice Guide";

        badge.textContent =
          active && stepIndex && totalSteps
            ? `Step ${stepIndex} of ${totalSteps} · ${stepTitle}`
            : stepTitle;

        if (progFill) {
          const pct = active && stepIndex && totalSteps ? Math.round((stepIndex / totalSteps) * 100) : 0;
          progFill.style.width = `${pct}%`;
        }

        renderConfirmedChips(confirmed);
        applyLocalizedYesNoLabels();

        const isConfirming = subState === "confirming";
        if (confirmControls) {
          confirmControls.classList.toggle("hidden", !isConfirming);
        }
        // Strictly separate confirmation controls (YES / NO only) from listening/retry/manual controls
        controls.classList.toggle("hidden", isConfirming);

        if (!isConfirming) {
          const showTryAgainLabel = Boolean(
            (failedAttempts && failedAttempts > 0) || subState === "retry_choice"
          );
          startBtn.textContent = showTryAgainLabel ? "Try Speaking Again" : "Start Speaking";
          startBtn.classList.toggle("hidden", subState === "keypad");

          if (manualBtn) {
            manualBtn.classList.toggle(
              "hidden",
              subState === "manual_field" || subState === "keypad" || step === "summary"
            );
          }
          if (cancelBtn) {
            cancelBtn.classList.remove("hidden");
          }
        }

        if (subState !== "manual_field" && $("auth-single-manual-box")) {
          $("auth-single-manual-box").classList.add("hidden");
          currentManualAuthField = null;
        }
        if (subState === "listening") {
          showRecognizedPreview("");
        }

        updateAuthFormVisibility({ active, mode, step, subState });
      },
      onFieldUpdate: (field, value) => {
        if (field === "role") {
          setRegisterRole(value);
        } else if (field === "name") {
          $("auth-name-input").value = value || "";
        } else if (field === "phone") {
          $("auth-phone-input").value = value || "";
        }
      },
      onStatus: (msg, isWarning) => {
        const status = $("auth-voice-status");
        if (!status) return;
        status.textContent = msg;
        status.classList.toggle("is-warning", Boolean(isWarning));
      },
      onAwaitConfirm: (isAwaiting) => {
        const confirmControls = $("auth-confirm-controls");
        const voiceControls = $("auth-voice-controls");
        applyLocalizedYesNoLabels();
        if (confirmControls) {
          confirmControls.classList.toggle("hidden", !isAwaiting);
        }
        if (voiceControls) {
          voiceControls.classList.toggle("hidden", Boolean(isAwaiting));
        }
      },
      onRetryLimitChoice: () => {
        hideSingleFieldBox();
        const startBtn = $("auth-voice-start-btn");
        if (startBtn) {
          startBtn.textContent = "Try Speaking Again";
          startBtn.classList.remove("hidden");
          startBtn.focus();
        }
        if ($("auth-type-instead-btn")) $("auth-type-instead-btn").classList.remove("hidden");
        if ($("auth-voice-cancel-btn")) $("auth-voice-cancel-btn").classList.remove("hidden");
      },
      onRequestManualField: ({ field, currentValue }) => {
        hideSingleFieldBox();
        currentManualAuthField = field;
        $("auth-single-manual-box").classList.remove("hidden");
        $("auth-single-role-wrap").classList.toggle("hidden", field !== "role");
        $("auth-single-name-wrap").classList.toggle("hidden", field !== "name");
        $("auth-single-phone-wrap").classList.toggle("hidden", field !== "phone");
        $("auth-single-actions").classList.toggle("hidden", field === "role");
        if (field === "name") {
          $("auth-single-name-input").value = currentValue || $("auth-name-input").value || "";
          $("auth-single-name-input").focus();
        } else if (field === "phone") {
          $("auth-single-phone-input").value = currentValue || $("auth-phone-input").value || "";
          $("auth-single-phone-input").focus();
        } else if (field === "role") {
          $("auth-single-role-worker").focus();
        }
      },
      onShowPinKeypad: ({ resetConfirm } = {}) => {
        hideSingleFieldBox();
        if (resetConfirm) {
          $("auth-pin-input").value = "";
          $("auth-pin-confirm-input").value = "";
        }
      },
      onFallbackToManual: (reason) => {
        resetAuthVoiceUI(reason || "Entered manual mode. Fill or review fields below.");
        $("auth-voice-step-badge").textContent = "Manual Entry";
        $("auth-voice-start-btn").textContent = "Start Speaking";
        if (state.authMode === "register" && !$("auth-name-input").value.trim()) {
          $("auth-name-input").focus();
        } else if (!$("auth-phone-input").value.trim()) {
          $("auth-phone-input").focus();
        } else {
          $("auth-pin-input").focus();
        }
      },
      onSubmitLogin: async ({ phone, pin }) => {
        await performAuthSubmit("/api/auth/login", { phone, pin });
      },
      onSubmitRegister: async ({ role, name, phone, pin }) => {
        await performAuthSubmit("/api/auth/register", { role, name, phone, pin });
      },
      onCancel: () => {
        resetAuthVoiceUI("Cancelled. Tap Start Speaking to begin again.");
      },
    });
    return authVoiceController;
  }

  async function submitSingleManualAuthField(forcedRole = null) {
    if (!authVoiceController) return;
    $("auth-single-error").classList.add("hidden");
    const field = currentManualAuthField;
    let val = forcedRole;
    if (field === "name") val = $("auth-single-name-input").value;
    else if (field === "phone") val = $("auth-single-phone-input").value;
    const res = await authVoiceController.submitManualField(val);
    if (res && !res.ok && res.error) {
      $("auth-single-error").textContent = res.error;
      $("auth-single-error").classList.remove("hidden");
    }
  }

  async function openAuthModal({ mode = "login", guestNotice = "" } = {}) {
    setAuthError("");
    $("auth-pin-input").value = "";
    $("auth-pin-confirm-input").value = "";
    initVoiceAuthController();
    if (authVoiceController) authVoiceController.stop();
    resetAuthVoiceUI();
    if (!state.authUser) {
      setAuthMode(mode);
    }
    const noticeEl = $("auth-guest-notice");
    if (guestNotice && !state.authUser) {
      noticeEl.textContent = guestNotice;
      noticeEl.classList.remove("hidden");
    } else {
      noticeEl.textContent = "";
      noticeEl.classList.add("hidden");
    }
    renderLanguageLabel();
    renderAuthState();
    $("auth-modal").classList.remove("hidden");
    if (state.authUser) {
      $("close-auth-signed-in-btn").focus();
      return;
    }

    // Conversational voice-first start when speech recognition is supported in browser
    if (window.DihadiVoiceAuth && authVoiceController) {
      const SR = window.SpeechRecognition || window.webkitSpeechRecognition || null;
      const lang = getLangObj();
      const support = await window.DihadiVoiceAuth.detectRecognitionSupport(
        SR,
        Boolean(window.isSecureContext),
        lang.code
      );
      if (support.available && !$("auth-modal").classList.contains("hidden") && !state.authUser) {
        authVoiceController.start(state.authMode);
        return;
      }
    }

    if (state.authMode === "register") {
      $("auth-name-input").focus();
    } else {
      $("auth-phone-input").focus();
    }
  }

  function closeAuthModal() {
    if (authVoiceController) {
      authVoiceController.stop();
    }
    $("auth-pin-input").value = "";
    $("auth-pin-confirm-input").value = "";
    $("auth-modal").classList.add("hidden");
    $("auth-guest-notice").classList.add("hidden");
    setAuthError("");
  }

  async function performAuthSubmit(endpoint, body) {
    try {
      const res = await apiFetch(endpoint, { method: "POST", body: JSON.stringify(body) });
      if (!res.ok) {
        setAuthError(res.data.error || "Could not sign in.");
        return false;
      }
      state.authUser = res.data.user;
      state.csrfToken = res.data.csrf_token || null;
      if (state.authUser.role === "worker" && state.authUser.name) {
        state.userName = state.authUser.name;
      }
      $("auth-pin-input").value = "";
      $("auth-pin-confirm-input").value = "";
      closeAuthModal();
      enterAuthenticatedMode();
      showToast(`Signed in as ${state.authUser.name} (${state.authUser.role})`);
      return true;
    } catch (err) {
      const { prompts } = getPrompts();
      setAuthError(err.message === "OFFLINE" ? prompts.errOffline : prompts.errServer);
      return false;
    }
  }

  async function submitAuthForm() {
    setAuthError("");
    const vState = authVoiceController ? authVoiceController.getState() : null;

    if (vState && vState.active && vState.subState === "keypad") {
      if (vState.mode === "register" && vState.step === "pin_confirm") {
        const res = await authVoiceController.submitKeypadConfirm($("auth-pin-confirm-input").value.trim());
        if (res && !res.ok && res.error) {
          setAuthError(res.error);
        }
        return;
      }
      if (vState.step === "pin") {
        const res = await authVoiceController.submitKeypadPin($("auth-pin-input").value.trim());
        if (res && !res.ok && res.error) {
          setAuthError(res.error);
        }
        return;
      }
    }

    const phone = $("auth-phone-input").value.trim();
    const pin = $("auth-pin-input").value.trim();
    const pinConfirm = $("auth-pin-confirm-input").value.trim();
    const isReg = state.authMode === "register";

    if (!phone) {
      setAuthError("Enter your 10-digit mobile number.");
      $("auth-phone-input").focus();
      return;
    }
    if (!/^\d{4}$/.test(pin)) {
      setAuthError("PIN must be exactly 4 digits.");
      $("auth-pin-input").focus();
      return;
    }

    if (isReg) {
      const name = $("auth-name-input").value.trim();
      if (!name) {
        setAuthError("Enter your name.");
        $("auth-name-input").focus();
        return;
      }
      if (window.DihadiVoiceAuth) {
        const pinCheck = window.DihadiVoiceAuth.validatePinPair(pin, pinConfirm);
        if (!pinCheck.ok) {
          const msg =
            pinCheck.code === "invalid_confirm"
              ? "Re-enter the 4-digit PIN to confirm."
              : "PINs do not match. Enter the same 4 digits twice.";
          setAuthError(msg);
          $("auth-pin-confirm-input").focus();
          return;
        }
      } else if (pin !== pinConfirm) {
        setAuthError("PINs do not match. Enter the same 4 digits twice.");
        $("auth-pin-confirm-input").focus();
        return;
      }

      if (vState && vState.active && vState.step === "pin" && vState.mode === "register") {
        await authVoiceController.finishRegistrationSummaryAndConfirm(vState.sessionId, {
          role: state.registerRole,
          name,
          phone,
          pin1: pin,
          pin2: pinConfirm,
        });
        return;
      }

      await performAuthSubmit("/api/auth/register", {
        phone,
        pin,
        name,
        role: state.registerRole,
      });
      return;
    }

    if (authVoiceController && authVoiceController.getState().active) {
      authVoiceController.stop();
    }
    await performAuthSubmit("/api/auth/login", { phone, pin });
  }

  async function loginDemoRole(role) {
    setAuthError("");
    try {
      const res = await apiFetch("/api/auth/demo", {
        method: "POST",
        body: JSON.stringify({ role }),
      });
      if (!res.ok) {
        setAuthError(res.data.error || "Demo login is unavailable.");
        return;
      }
      state.authUser = res.data.user;
      state.csrfToken = res.data.csrf_token || null;
      if (state.authUser.role === "worker" && state.authUser.name) {
        state.userName = state.authUser.name;
      }
      closeAuthModal();
      enterAuthenticatedMode();
      showToast(`Demo mode: ${state.authUser.name}`);
    } catch (err) {
      const { prompts } = getPrompts();
      setAuthError(err.message === "OFFLINE" ? prompts.errOffline : prompts.errServer);
    }
  }

  async function logoutUser() {
    try {
      await apiFetch("/api/auth/logout", { method: "POST", body: JSON.stringify({}) });
    } catch (_) {}
    state.authUser = null;
    state.csrfToken = null;
    state.entries = [];
    state.employers = [];
    state.connections = [];
    state.pendingLookupEmployer = null;
    state.selectedEntryEmployerCode = "";
    state.stats = { days_logged: 0, confirmed_count: 0, unpaid_total: 0, score: 0 };
    state.userName = localStorage.getItem(STORAGE_USER_NAME) || "Guest";
    renderAuthState();
    closeAuthModal();
    showWelcomeScreen();
    showToast("Signed out.");
  }

  // Event wiring
  function bindEvents() {
    $("welcome-guest-btn").addEventListener("click", enterGuestMode);
    $("welcome-login-btn").addEventListener("click", () => openAuthModal({ mode: "login" }));
    $("welcome-register-btn").addEventListener("click", () => openAuthModal({ mode: "register" }));
    $("welcome-lang-btn").addEventListener("click", () => openLanguageSheet());

    $("demo-banner-login-btn").addEventListener("click", () => openAuthModal({ mode: "login" }));
    $("demo-banner-exit-btn").addEventListener("click", showWelcomeScreen);
    $("entry-guest-login-btn").addEventListener("click", () => {
      closeEntrySheet();
      openAuthModal({ mode: "login" });
    });

    $("auth-pill-btn").addEventListener("click", () => openAuthModal({ mode: "login" }));
    $("header-id-copy-btn").addEventListener("click", copyHeaderIdentityCode);
    $("close-auth-btn").addEventListener("click", closeAuthModal);
    $("close-auth-signed-in-btn").addEventListener("click", closeAuthModal);
    $("auth-lang-btn").addEventListener("click", () => openLanguageSheet());
    $("auth-voice-start-btn").addEventListener("click", () => {
      initVoiceAuthController();
      if (!authVoiceController) return;
      const vState = authVoiceController.getState();
      if (!vState.active) {
        authVoiceController.start(state.authMode);
      } else if (vState.subState === "confirming") {
        authVoiceController.tryAgain();
      } else {
        authVoiceController.retrySpeakingAfterLimit();
      }
    });
    $("auth-voice-confirm-btn").addEventListener("click", () => {
      if (authVoiceController) authVoiceController.confirmCurrent();
    });
    $("auth-voice-reject-btn").addEventListener("click", () => {
      if (authVoiceController) authVoiceController.rejectCurrent();
    });
    $("auth-type-instead-btn").addEventListener("click", () => {
      initVoiceAuthController();
      if (authVoiceController) authVoiceController.enterManualForCurrentField();
    });
    $("auth-single-role-worker").addEventListener("click", () => submitSingleManualAuthField("worker"));
    $("auth-single-role-employer").addEventListener("click", () => submitSingleManualAuthField("employer"));
    $("auth-single-submit-btn").addEventListener("click", () => submitSingleManualAuthField(null));
    $("auth-single-name-input").addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        submitSingleManualAuthField(null);
      }
    });
    $("auth-single-phone-input").addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        submitSingleManualAuthField(null);
      }
    });
    $("auth-voice-cancel-btn").addEventListener("click", () => {
      if (authVoiceController) authVoiceController.cancel();
    });
    $("auth-mode-login").addEventListener("click", () => setAuthMode("login"));
    $("auth-mode-register").addEventListener("click", () => setAuthMode("register"));
    $("auth-role-worker").addEventListener("click", () => setRegisterRole("worker"));
    $("auth-role-employer").addEventListener("click", () => setRegisterRole("employer"));
    $("auth-form").addEventListener("submit", (e) => {
      e.preventDefault();
      submitAuthForm();
    });
    $("demo-worker-btn").addEventListener("click", () => loginDemoRole("worker"));
    $("demo-employer-btn").addEventListener("click", () => loginDemoRole("employer"));
    $("demo-switch-worker-btn").addEventListener("click", () => loginDemoRole("worker"));
    $("demo-switch-employer-btn").addEventListener("click", () => loginDemoRole("employer"));
    $("auth-logout-btn").addEventListener("click", logoutUser);

    $("tab-worker").addEventListener("click", () => switchTab("worker"));
    $("tab-employer").addEventListener("click", () => switchTab("employer"));

    $("unpaid-card").addEventListener("click", () => {
      const { prompts } = getPrompts();
      speak(prompts.waitingTotal(state.stats.unpaid_total ?? 0));
    });

    $("score-tile").addEventListener("click", () => {
      const { prompts } = getPrompts();
      const score = state.stats.score ?? 0;
      speak(prompts.scoreRead ? prompts.scoreRead(score) : `Your Dihadi score is ${score} out of 100.`);
    });

    $("entry-voice-resume-btn").addEventListener("click", () => {
      state.entrySessionId += 1;
      abortActiveListening();
      runEntryVoiceAssistant(state.entrySessionId, { fromVoice: true });
    });

    $("speak-orb").addEventListener("click", handleSpeakTap);

    $("check-text-btn").addEventListener("click", () => {
      parseAndOpenSheet($("work-text-input").value);
    });

    $("work-text-input").addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        parseAndOpenSheet($("work-text-input").value);
      }
    });

    document.querySelectorAll(".example-chip").forEach((chip) => {
      chip.addEventListener("click", () => {
        const text = chip.getAttribute("data-example") || "";
        $("work-text-input").value = text;
        parseAndOpenSheet(text);
      });
    });

    // Entry sheet events
    ["field-employer", "field-hours", "field-amount", "field-skill", "field-work-desc"].forEach((id) => {
      if (!$(id)) return;
      $(id).addEventListener("pointerdown", () => {
        state.entrySessionId += 1;
        abortActiveListening();
      });
      $(id).addEventListener("input", () => {
        state.entrySessionId += 1;
        abortActiveListening();
        if (id === "field-employer") {
          state.selectedEntryEmployerCode = "";
          if ($("field-employer-code")) $("field-employer-code").value = "";
          $("entry-employer-disambig").classList.add("hidden");
          $("entry-no-employer-offer").classList.add("hidden");
        }
        updateFieldNeededUI();
        refreshFairWageHint();
      });
      $(id).addEventListener("change", () => {
        state.entrySessionId += 1;
        abortActiveListening();
        updateFieldNeededUI();
        refreshFairWageHint();
      });
    });

    if ($("field-employer-code")) {
      $("field-employer-code").addEventListener("change", (e) => {
        state.entrySessionId += 1;
        abortActiveListening();
        const code = e.target.value;
        if (!code) {
          state.selectedEntryEmployerCode = "";
        } else {
          const approved = window.DihadiConnections
            ? window.DihadiConnections.getApprovedEmployers(state.connections)
            : [];
          const picked = approved.find((a) => a.identity_code === code);
          setSelectedEntryEmployer(picked || { identity_code: code, name: $("field-employer").value.trim() });
        }
        updateFieldNeededUI();
      });
    }

    $("entry-employer-disambig").addEventListener("click", (e) => {
      const btn = e.target.closest(".js-disambig-pick");
      if (!btn) return;
      const code = btn.getAttribute("data-code") || "";
      const name = btn.getAttribute("data-name") || "";
      setSelectedEntryEmployer({ identity_code: code, name });
    });

    $("entry-offer-connect-btn").addEventListener("click", () => {
      closeEntrySheet();
      if (isGuestMode()) {
        promptGuestSignIn("Sign in as a worker to connect with employers using an EMP code.");
        return;
      }
      const sec = $("worker-connections-section");
      if (sec && sec.scrollIntoView) sec.scrollIntoView({ behavior: "smooth" });
      $("conn-emp-code-input").focus();
    });

    // Stage 5: Worker-Employer Connection events
    $("conn-lookup-btn").addEventListener("click", () => {
      lookupEmployerByCode($("conn-emp-code-input").value, { speakConfirm: false });
    });
    $("conn-emp-code-input").addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        lookupEmployerByCode($("conn-emp-code-input").value, { speakConfirm: false });
      }
    });
    $("conn-voice-btn").addEventListener("click", startConnectionVoiceFlow);
    $("conn-voice-yes-btn").addEventListener("click", () => {
      if (connVoiceConfirmResolver) connVoiceConfirmResolver("yes");
    });
    $("conn-voice-no-btn").addEventListener("click", () => {
      if (connVoiceConfirmResolver) connVoiceConfirmResolver("no");
    });
    $("conn-voice-cancel-btn").addEventListener("click", () => {
      state.connVoiceSessionId += 1;
      abortActiveListening();
      $("conn-voice-box").classList.add("hidden");
      showToast("Cancelled.");
    });
    $("conn-send-request-btn").addEventListener("click", () => {
      if (state.pendingLookupEmployer) {
        requestConnectionWithConfirm(state.pendingLookupEmployer);
      }
    });
    $("conn-cancel-preview-btn").addEventListener("click", clearLookupPreview);

    $("worker-connections-list").addEventListener("click", (e) => {
      const btn = e.target.closest(".js-conn-disconnect");
      if (!btn) return;
      disconnectConnectionWithConfirm(
        Number(btn.getAttribute("data-id")),
        btn.getAttribute("data-name") || "",
        btn.getAttribute("data-code") || ""
      );
    });

    $("employer-requests-list").addEventListener("click", (e) => {
      const btn = e.target.closest(".js-conn-respond");
      if (!btn) return;
      respondToConnectionWithConfirm(
        Number(btn.getAttribute("data-id")),
        btn.getAttribute("data-decision"),
        btn.getAttribute("data-name") || "",
        btn.getAttribute("data-code") || ""
      );
    });

    $("employer-workers-list").addEventListener("click", (e) => {
      const btn = e.target.closest(".js-conn-disconnect");
      if (!btn) return;
      disconnectConnectionWithConfirm(
        Number(btn.getAttribute("data-id")),
        btn.getAttribute("data-name") || "",
        btn.getAttribute("data-code") || ""
      );
    });

    $("entry-form").addEventListener("submit", (e) => {
      e.preventDefault();
      submitEntryForm(false);
    });

    $("cancel-entry-btn").addEventListener("click", closeEntrySheet);

    // Ledger delegated events (Send again)
    $("ledger-list").addEventListener("click", (e) => {
      const btn = e.target.closest(".js-resend-btn");
      if (btn) {
        const id = Number(btn.getAttribute("data-id"));
        changeEntryStatus(id, "pending");
      }
    });

    // Employer view delegated events
    $("employer-pills").addEventListener("click", (e) => {
      const pill = e.target.closest(".employer-pill");
      if (pill) {
        state.selectedEmployer = pill.getAttribute("data-employer") || "ALL";
        renderEmployerView();
      }
    });

    $("employer-list").addEventListener("click", (e) => {
      const statusBtn = e.target.closest(".js-emp-status");
      if (statusBtn) {
        state.employerVoiceSessionId += 1;
        abortActiveListening();
        const id = Number(statusBtn.getAttribute("data-id"));
        const status = statusBtn.getAttribute("data-status");
        changeEntryStatus(id, status);
        return;
      }
      const voiceBtn = e.target.closest(".js-emp-voice");
      if (voiceBtn) {
        const id = Number(voiceBtn.getAttribute("data-id"));
        const amount = voiceBtn.getAttribute("data-amount") || "0";
        const workerName = voiceBtn.getAttribute("data-worker") || "";
        handleEmployerVoice(id, amount, voiceBtn, workerName);
      }
    });

    // Consent modal events
    $("permission-btn").addEventListener("click", () => {
      if (isGuestMode()) {
        promptGuestSignIn("Demo Mode is read-only. Sign in to save your own records.");
        return;
      }
      openConsentModal({ autoVoice: true });
    });
    $("consent-fix-banner-btn").addEventListener("click", () => openConsentModal({ autoVoice: true }));
    $("entry-fix-consent-btn").addEventListener("click", () => openConsentModal({ autoVoice: true }));

    $("consent-yes-btn").addEventListener("click", () => {
      showToast("Saving turned on.");
      setConsent("yes");
    });

    $("consent-no-btn").addEventListener("click", () => {
      showToast("Saving is turned off.");
      setConsent("no");
    });

    // Worker name modal events (disabled in Guest Mode)
    $("edit-name-btn").addEventListener("click", () => {
      if (isGuestMode()) {
        promptGuestSignIn("Sign in or create an account to use your own name.");
        return;
      }
      openNameModal({ autoVoice: true });
    });
    $("name-speak-btn").addEventListener("click", () => {
      startNameVoicePrompt({ autoStarted: false });
    });
    $("user-name-input").addEventListener("pointerdown", () => {
      state.nameVoiceSessionId += 1;
      abortActiveListening();
    });
    $("user-name-input").addEventListener("input", () => {
      state.nameVoiceSessionId += 1;
      abortActiveListening();
      if ($("user-name-input").value.trim()) {
        $("group-user-name").classList.remove("is-needed");
        $("needed-user-name").classList.add("hidden");
      }
    });
    $("name-form").addEventListener("submit", (e) => {
      e.preventDefault();
      if (!saveUserName($("user-name-input").value)) {
        const { prompts } = getPrompts();
        speak(prompts.askUserName || "What is your name?");
      }
    });

    // Device voice preference: use speech voices installed by the operating system.
    const voiceModeButton = $("voice-mode-btn");
    const renderVoiceMode = () => {
      if (!voiceModeButton) return;
      const device = state.voiceMode === "device";
      voiceModeButton.setAttribute("aria-pressed", String(device));
      $("voice-mode-label").textContent = device ? "Device voice" : "Auto voice";
      voiceModeButton.title = device
        ? "Prefer voices installed on this device"
        : "Allow the browser to use any available voice";
    };
    if (voiceModeButton) {
      renderVoiceMode();
      voiceModeButton.addEventListener("click", () => {
        state.voiceMode = state.voiceMode === "device" ? "auto" : "device";
        localStorage.setItem(STORAGE_VOICE_MODE, state.voiceMode);
        refreshVoices();
        renderVoiceMode();
        showToast(state.voiceMode === "device" ? "Using device voices where available." : "Using automatic voice selection.");
      });
    }

    // Language sheet events
    $("lang-picker-btn").addEventListener("click", () => openLanguageSheet());
    $("close-lang-btn").addEventListener("click", closeLanguageSheet);
    $("lang-search-input").addEventListener("input", (e) => {
      renderLanguageList(e.target.value);
    });
    $("lang-list").addEventListener("click", (e) => {
      const row = e.target.closest(".lang-row");
      if (!row) return;
      const code = row.getAttribute("data-code");
      if (code) {
        state.langCode = code;
        localStorage.setItem(STORAGE_LANG, code);
        renderLanguageLabel();
        closeLanguageSheet();
        showToast(`Language: ${getLangObj(code).name}`);
      }
    });

    // Server-wide deletion is intentionally unavailable in the worker UI.
    // The current prototype has no individual accounts, so a global delete would
    // risk erasing every worker's records. Account-scoped deletion will return
    // when authenticated worker identities are implemented.
    const deleteDataButton = $("delete-data-btn");
    if (deleteDataButton) {
      deleteDataButton.addEventListener("click", () => {
        if (isGuestMode()) {
          promptGuestSignIn("Demo records cannot be deleted. Sign in to manage your own account.");
          return;
        }
        showToast("Personal data deletion will be available with secure worker accounts. Your records have not been deleted.");
      });
    }

    // Confirmation dialog buttons
    $("confirm-dialog-yes").addEventListener("click", () => resolveConfirm(true));
    $("confirm-dialog-no").addEventListener("click", () => resolveConfirm(false));

    // Escape closes sheets/dialogs
    document.addEventListener("keydown", (e) => {
      if (e.key !== "Escape") return;
      if (!$("confirm-dialog").classList.contains("hidden")) {
        resolveConfirm(false);
      } else if (!$("auth-modal").classList.contains("hidden")) {
        closeAuthModal();
      } else if (!$("language-sheet").classList.contains("hidden")) {
        closeLanguageSheet();
      } else if (!$("entry-sheet").classList.contains("hidden")) {
        closeEntrySheet();
      }
    });
  }

  // Initialize
  async function init() {
    renderLanguageLabel();
    renderUserName();
    renderConsentState();
    bindEvents();
    await loadAuthState();
    if (state.authUser) {
      enterAuthenticatedMode();
    } else {
      showWelcomeScreen();
    }
  }

  init();
})();
