// Worker-Employer connection resolution, voice intent parsing, and formatting (Stage 5).
// Works in browser (window.DihadiConnections) and Node.js CommonJS for automated testing.

((root, factory) => {
  const api = factory(
    typeof window !== "undefined" ? window : globalThis
  );
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  }
  root.DihadiConnections = api;
})(typeof window !== "undefined" ? window : globalThis, (globalRef) => {
  "use strict";

  const MAX_VOICE_ATTEMPTS = 3;

  const INDIC_DIGITS_MAP = {
    "०": "0", "१": "1", "२": "2", "३": "3", "४": "4", "५": "5", "६": "6", "७": "7", "८": "8", "९": "9",
    "০": "0", "১": "1", "২": "2", "৩": "3", "৪": "4", "৫": "5", "৬": "6", "৭": "7", "৮": "8", "৯": "9",
    "௦": "0", "௧": "1", "௨": "2", "௩": "3", "௪": "4", "௫": "5", "௬": "6", "௭": "7", "௮": "8", "௯": "9",
    "౦": "0", "౧": "1", "౨": "2", "౩": "3", "౪": "4", "౫": "5", "౬": "6", "౭": "7", "౮": "8", "౯": "9",
  };

  function translateIndicDigits(str) {
    return String(str || "").replace(/[०-९০-৯௦-௯౦-౯]/g, (ch) => INDIC_DIGITS_MAP[ch] || ch);
  }

  /**
   * Extract and normalize a strict identity code (EMP-XXXXXXXX or WRK-XXXXXXXX)
   * from typed input or noisy speech transcripts such as "add employer EMP A1 B2 C3 D4".
   * Returns null if an 8-character alphanumeric suffix cannot be found.
   */
  function normalizeIdentityCode(input, prefix = "EMP") {
    const cleanPrefix = String(prefix || "EMP").toUpperCase();
    const raw = translateIndicDigits(String(input || ""))
      .toUpperCase()
      .replace(/\bDASH\b|\bHYPHEN\b/g, "-")
      .trim();
    if (!raw) return null;

    // 1. Direct prefixed match at word boundary (so words like "EMPLOYER" never match "EMP")
    const spacedPrefixPattern = cleanPrefix.split("").join("\\s*");
    const prefixedRe = new RegExp(
      `\\b${spacedPrefixPattern}\\b[-\\s]*((?:[A-Z0-9][\\s-]*){8})(?=$|[^A-Z0-9])`,
      "gi"
    );
    let match;
    while ((match = prefixedRe.exec(raw)) !== null) {
      if (match[1]) {
        const suffix = match[1].replace(/[^A-Z0-9]/g, "");
        if (suffix.length === 8) {
          return `${cleanPrefix}-${suffix}`;
        }
      }
    }

    // 2. Fallback: compact 11-char prefixed token without separator (e.g. "EMPA1B2C3D4" with digit) or bare 8-char code
    const compact = raw.replace(/[^A-Z0-9]/g, "");
    const noDashPrefixRe = new RegExp(`^${cleanPrefix}([A-Z0-9]{8})$`);
    const compactPrefixed = compact.match(noDashPrefixRe);
    if (compactPrefixed && compactPrefixed[1] && /[0-9]/.test(compactPrefixed[1])) {
      return `${cleanPrefix}-${compactPrefixed[1]}`;
    }
    if (/^[A-Z0-9]{8}$/.test(compact) && /[0-9]/.test(compact)) {
      return `${cleanPrefix}-${compact}`;
    }

    return null;
  }

  function formatCodeForSpeech(code) {
    const clean = String(code || "").trim().toUpperCase();
    if (!clean) return "";
    const parts = clean.split("-");
    if (parts.length === 2) {
      return `${parts[0].split("").join(" ")}, ${parts[1].split("").join(" ")}`;
    }
    return clean.split("").join(" ");
  }

  /**
   * Detect whether a worker utterance is requesting to add/connect an employer.
   * Deliberately NEVER infers a connection from employer name alone — only extracts an EMP code if spoken.
   */
  function detectConnectionVoiceIntent(transcript) {
    const raw = String(transcript || "").trim();
    if (!raw) return { isConnectionIntent: false, employerCode: null };

    const code = normalizeIdentityCode(raw, "EMP");
    const intentRe =
      /(?:\b(?:add|connect|link|join|new|attach)\s+(?:an?\s+|my\s+|new\s+)?(?:employer|contractor|boss|owner|maalik|malik)\b|\b(?:employer|contractor)\s+(?:code|id)\b|(?:मालिक|ठेकेदार|యజమాని|ముதலாளி|মালিক|मालक).*(?:जोड़|कनेक्ट|जोड|కనెక్ట్|యాడ్|சேர்|যুক্ত|जोडा)|(?:कनेक्ट|जोड़|యాడ్|కనెక్ట్).*(?:मालिक|యజమాని))/iu;

    if (intentRe.test(raw)) {
      return { isConnectionIntent: true, employerCode: code };
    }

    // Also treat standalone spoken/typed "EMP-XXXXXXXX" as a connection lookup intent
    if (code && raw.replace(/\s+/g, "").toUpperCase().includes(code.replace("-", ""))) {
      const stripped = raw
        .toUpperCase()
        .replace(/E\s*M\s*P[\s-]*(?:[A-Z0-9][\s-]*){8}/i, "")
        .trim();
      if (!stripped) {
        return { isConnectionIntent: true, employerCode: code };
      }
    }

    return { isConnectionIntent: false, employerCode: code };
  }

  function getConnPrompts(langObj, catalog = globalRef.DIHADI_CONN_PROMPTS) {
    const src = catalog || {};
    const base = langObj && langObj.base ? langObj.base : "en";
    if (langObj && langObj.hasPrompts && src[base]) {
      return { prompts: src[base], speakLang: langObj.code || "en-IN" };
    }
    return { prompts: src.en || {}, speakLang: "en-IN" };
  }

  function getApprovedEmployers(connections) {
    if (!Array.isArray(connections)) return [];
    const seen = new Set();
    const out = [];
    for (const conn of connections) {
      if (!conn || conn.status !== "approved" || !conn.employer_code) continue;
      const code = String(conn.employer_code).toUpperCase();
      if (seen.has(code)) continue;
      seen.add(code);
      out.push({
        connection_id: conn.id,
        identity_code: code,
        name: conn.employer_name || conn.name || code,
        verification_status: conn.employer_verification_status || "registered",
      });
    }
    return out;
  }

  /**
   * Parse an ordinal/number or EMP code selection from a spoken choice across multiple matches.
   */
  function pickMatchFromChoice(transcript, matches) {
    if (!Array.isArray(matches) || !matches.length) return null;
    const raw = translateIndicDigits(String(transcript || "")).trim().toLowerCase();
    if (!raw) return null;

    const spokenCode = normalizeIdentityCode(raw, "EMP");
    if (spokenCode) {
      const byCode = matches.find(
        (m) => String(m.identity_code || "").toUpperCase() === spokenCode
      );
      if (byCode) return byCode;
    }

    const indexMap = [
      { idx: 0, re: /\b(?:1|first|one|ek|pehla|pahla|modati|okati|முதல்|पहला|एक|మొదటి)\b/i },
      { idx: 1, re: /\b(?:2|second|two|do|dusra|doosra|rendava|rendu|இரண்டாவது|दूसरा|दो|రెండవ)\b/i },
      { idx: 2, re: /\b(?:3|third|three|teen|teesra|mudava|moodu|மூன்றாவது|तीसरा|तीन|మూడవ)\b/i },
      { idx: 3, re: /\b(?:4|fourth|four|chaar|chautha|nalugava|naalugu|चौथा|चार|నాల్గవ)\b/i },
    ];
    for (const item of indexMap) {
      if (item.idx < matches.length && item.re.test(raw)) {
        return matches[item.idx];
      }
    }
    return null;
  }

  function formatStatusLabel(status, langObj) {
    const { prompts } = getConnPrompts(langObj);
    const map = (prompts && prompts.statuses) || {};
    return map[status] || String(status || "unknown");
  }

  /**
   * Bounded voice disambiguation helper for multiple employer matches (max 3 attempts; silence never selects).
   */
  async function promptVoiceEmployerChoice({
    matches,
    query,
    speak,
    listen,
    getLang,
    isStillActive,
    onStatus,
  }) {
    if (!Array.isArray(matches) || matches.length === 0) return { status: "none" };
    if (matches.length === 1) return { status: "selected", match: matches[0] };

    const langObj = typeof getLang === "function" ? getLang() : { base: "en", code: "en-IN", hasPrompts: true };
    const { prompts, speakLang } = getConnPrompts(langObj);
    const question =
      typeof prompts.resolveMultipleAsk === "function"
        ? prompts.resolveMultipleAsk(query, matches.length)
        : `Found ${matches.length} employers matching ${query}. Tap one or say first, second, or their code.`;

    const optionSpeech = matches
      .slice(0, 4)
      .map((m, idx) => `${idx + 1}: ${m.name}, ${formatCodeForSpeech(m.identity_code)}`)
      .join(". ");
    const fullPrompt = `${question} ${optionSpeech}`;

    if (typeof onStatus === "function") onStatus(fullPrompt, false);
    await speak(fullPrompt, speakLang);

    for (let attempt = 1; attempt <= MAX_VOICE_ATTEMPTS; attempt += 1) {
      if (typeof isStillActive === "function" && !isStillActive()) {
        return { status: "aborted" };
      }
      let reply = "";
      try {
        reply = await listen({
          onInterim: (partial) => {
            if (typeof onStatus === "function") onStatus(`${question} — "${partial}"`, false);
          },
        });
      } catch (err) {
        if (err && err.code === "aborted") return { status: "aborted" };
        if (err && err.code === "no-speech") {
          if (attempt >= MAX_VOICE_ATTEMPTS) return { status: "max_retries" };
          await speak(question, speakLang);
          continue;
        }
        return { status: "error", err };
      }

      if (typeof isStillActive === "function" && !isStillActive()) {
        return { status: "aborted" };
      }

      const trimmed = String(reply || "").trim().toLowerCase();
      if (/^(?:cancel|stop|ruko|band karo|ఆపు|వద్దు|रद्द|रद्द करा)$/i.test(trimmed)) {
        return { status: "cancel" };
      }

      const picked = pickMatchFromChoice(reply, matches);
      if (picked) {
        return { status: "selected", match: picked };
      }

      if (attempt >= MAX_VOICE_ATTEMPTS) {
        return { status: "max_retries" };
      }
      await speak(question, speakLang);
    }

    return { status: "max_retries" };
  }

  /**
   * Determine dashboard header identity badge display strictly from the authenticated user.
   * Never generates codes client-side, never exposes codes in Guest/demo mode, and strictly
   * enforces role-prefix separation (WRK-XXXXXXXX for workers, EMP-XXXXXXXX for employers).
   */
  function resolveIdentityDisplay(user) {
    if (!user || user.is_demo) {
      return { visible: false, code: "", roleLabel: "" };
    }
    const role = String(user.role || "").trim().toLowerCase();
    const code = String(user.identity_code || "").trim().toUpperCase();
    if (!code) {
      return { visible: false, code: "", roleLabel: "" };
    }
    if (role === "employer" && /^EMP-[A-Z0-9]{8}$/.test(code)) {
      return { visible: true, code, roleLabel: "EMPLOYER ID" };
    }
    if (role === "worker" && /^WRK-[A-Z0-9]{8}$/.test(code)) {
      return { visible: true, code, roleLabel: "WORKER ID" };
    }
    return { visible: false, code: "", roleLabel: "" };
  }

  return {
    MAX_VOICE_ATTEMPTS,
    translateIndicDigits,
    normalizeIdentityCode,
    formatCodeForSpeech,
    detectConnectionVoiceIntent,
    getConnPrompts,
    getApprovedEmployers,
    pickMatchFromChoice,
    formatStatusLabel,
    promptVoiceEmployerChoice,
    resolveIdentityDisplay,
  };
});
