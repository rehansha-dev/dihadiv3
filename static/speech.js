// Frontend speech recording (MediaRecorder -> /api/speech/transcribe Sarvam AI Saaras v4)
// with honest browser Web Speech fallback and clean separation from TTS output.

((root, factory) => {
  const api = factory(typeof window !== "undefined" ? window : globalThis);
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  }
  root.DihadiSpeech = api;
})(typeof window !== "undefined" ? window : globalThis, (globalRef) => {
  "use strict";

  const DEFAULT_MAX_DURATION_MS = 7500;
  const DEFAULT_SILENCE_STOP_MS = 1500;
  const MIN_SPEECH_RMS = 0.012;

  let cachedConfig = null;

  function canRecordAudio(win = globalRef) {
    return Boolean(
      win &&
        win.isSecureContext &&
        win.navigator &&
        win.navigator.mediaDevices &&
        typeof win.navigator.mediaDevices.getUserMedia === "function" &&
        typeof win.MediaRecorder === "function"
    );
  }

  function hasBrowserSpeechRecognition(win = globalRef) {
    return Boolean(
      win &&
        win.isSecureContext &&
        (win.SpeechRecognition || win.webkitSpeechRecognition)
    );
  }

  function pickRecorderMimeType(MediaRecorderCtor = globalRef.MediaRecorder) {
    if (!MediaRecorderCtor || typeof MediaRecorderCtor.isTypeSupported !== "function") {
      return { mimeType: "audio/webm", filename: "audio.webm" };
    }
    const candidates = [
      { mimeType: "audio/webm;codecs=opus", filename: "audio.webm" },
      { mimeType: "audio/webm", filename: "audio.webm" },
      { mimeType: "audio/ogg;codecs=opus", filename: "audio.ogg" },
      { mimeType: "audio/ogg", filename: "audio.ogg" },
      { mimeType: "audio/mp4", filename: "audio.m4a" },
    ];
    for (const item of candidates) {
      if (MediaRecorderCtor.isTypeSupported(item.mimeType)) {
        return item;
      }
    }
    return { mimeType: "", filename: "audio.webm" };
  }

  async function fetchSpeechConfig({ fetchFn = globalRef.fetch, forceRefresh = false } = {}) {
    if (cachedConfig && !forceRefresh) return cachedConfig;
    if (typeof fetchFn !== "function") {
      return { sarvam_configured: false, provider: "browser-fallback", supports_auto_detect: false };
    }
    try {
      const res = await fetchFn("/api/speech/config", { cache: "no-store", credentials: "same-origin" });
      if (!res.ok) throw new Error("CONFIG_FAILED");
      cachedConfig = await res.json();
      return cachedConfig;
    } catch (_) {
      return { sarvam_configured: false, provider: "browser-fallback", supports_auto_detect: false };
    }
  }

  function resetCachedConfig() {
    cachedConfig = null;
  }

  /**
   * Build FormData for POST /api/speech/transcribe cleanly without sending API keys client-side.
   */
  function buildTranscribeFormData({ blob, filename = "audio.webm", durationMs = 0, languageCode = "unknown", autoDetect = true, mode = "transcribe" }) {
    const FormDataCtor = globalRef.FormData;
    const fd = new FormDataCtor();
    fd.append("file", blob, filename);
    fd.append("language_code", autoDetect ? "unknown" : (languageCode || "en-IN"));
    fd.append("mode", mode || "transcribe");
    if (durationMs > 0) {
      fd.append("duration_ms", String(Math.round(durationMs)));
    }
    return fd;
  }

  async function transcribeBlob({
    blob,
    filename = "audio.webm",
    durationMs = 0,
    languageCode = "unknown",
    autoDetect = true,
    mode = "transcribe",
    csrfToken = null,
    fetchFn = globalRef.fetch,
  }) {
    const fd = buildTranscribeFormData({
      blob,
      filename,
      durationMs,
      languageCode,
      autoDetect,
      mode,
    });
    const headers = {};
    if (csrfToken) {
      headers["X-CSRF-Token"] = csrfToken;
    }
    const res = await fetchFn("/api/speech/transcribe", {
      method: "POST",
      cache: "no-store",
      credentials: "same-origin",
      headers,
      body: fd,
    });
    const data = await res.json().catch(() => ({}));
    if (res.status === 429) {
      throw { code: "rate-limited", message: data.error || "Too many speech requests." };
    }
    if (!res.ok) {
      const fallbackCodes = new Set(["sarvam_unconfigured", "sarvam_unavailable", "sarvam_timeout", "sarvam_auth_error", "sarvam_rate_limited", "sarvam_upstream_error", "sarvam_bad_response"]);
      if (res.status >= 500 || fallbackCodes.has(data.code)) {
        throw { code: "sarvam_fallback", serverCode: data.code || "unavailable", message: data.error || "Sarvam unavailable." };
      }
      throw { code: "upload-error", status: res.status, message: data.error || "Audio upload rejected." };
    }

    const transcript = String(data.transcript || "").trim();
    if (!transcript) {
      throw { code: "no-speech", message: "No speech recognized." };
    }

    return {
      transcript,
      languageCode: data.language_code || (autoDetect ? "unknown" : languageCode),
      languageProbability: data.language_probability ?? null,
      provider: data.provider || "sarvam",
      model: data.model || "saaras:v4",
    };
  }

  /**
   * Record a short microphone clip via MediaRecorder with optional RMS silence auto-stop.
   * Rejects { code: "no-speech" } if no voice activity or empty recording was captured.
   */
  async function recordAudioClip({
    maxDurationMs = DEFAULT_MAX_DURATION_MS,
    silenceStopMs = DEFAULT_SILENCE_STOP_MS,
    onInterim = null,
    registerAbort = null,
  } = {}) {
    if (!globalRef.isSecureContext) {
      throw { code: "insecure", message: "Microphone requires HTTPS or localhost." };
    }
    if (!canRecordAudio(globalRef)) {
      throw { code: "unsupported", message: "MediaRecorder is not supported in this browser." };
    }

    let stream;
    try {
      stream = await globalRef.navigator.mediaDevices.getUserMedia({ audio: true });
    } catch (err) {
      const name = err && err.name;
      if (name === "NotAllowedError" || name === "SecurityError") {
        throw { code: "permission", message: "Microphone permission was denied." };
      }
      if (name === "NotFoundError" || name === "DevicesNotFoundError") {
        throw { code: "no-mic", message: "No microphone detected." };
      }
      throw { code: "aborted", message: "Could not access microphone." };
    }

    const { mimeType, filename } = pickRecorderMimeType(globalRef.MediaRecorder);
    const recorderOpts = mimeType ? { mimeType } : undefined;
    let recorder;
    try {
      recorder = recorderOpts
        ? new globalRef.MediaRecorder(stream, recorderOpts)
        : new globalRef.MediaRecorder(stream);
    } catch (_) {
      stream.getTracks().forEach((t) => t.stop());
      throw { code: "unsupported", message: "Could not start audio recorder." };
    }

    const chunks = [];
    const startedAt = Date.now();
    let abortedByCaller = false;
    let speechHeard = false;
    let lastVoiceAt = Date.now();
    let audioCtx = null;
    let monitorTimer = null;
    let maxTimer = null;

    const cleanupStream = () => {
      clearInterval(monitorTimer);
      clearTimeout(maxTimer);
      if (audioCtx && typeof audioCtx.close === "function") {
        try {
          audioCtx.close();
        } catch (_) {}
      }
      try {
        stream.getTracks().forEach((t) => t.stop());
      } catch (_) {}
      if (typeof registerAbort === "function") {
        registerAbort(null);
      }
    };

    // Lightweight in-memory RMS silence check (auto-stops 1.5s after user stops speaking)
    const AudioCtx = globalRef.AudioContext || globalRef.webkitAudioContext;
    if (typeof AudioCtx === "function") {
      try {
        audioCtx = new AudioCtx();
        const source = audioCtx.createMediaStreamSource(stream);
        const analyser = audioCtx.createAnalyser();
        analyser.fftSize = 512;
        source.connect(analyser);
        const samples = new Float32Array(analyser.fftSize);

        monitorTimer = setInterval(() => {
          analyser.getFloatTimeDomainData(samples);
          let sumSq = 0;
          for (let i = 0; i < samples.length; i += 1) {
            sumSq += samples[i] * samples[i];
          }
          const rms = Math.sqrt(sumSq / samples.length);
          const now = Date.now();
          if (rms >= MIN_SPEECH_RMS) {
            speechHeard = true;
            lastVoiceAt = now;
            if (typeof onInterim === "function") {
              onInterim("Recording voice...");
            }
          } else if (speechHeard && now - lastVoiceAt >= silenceStopMs && recorder.state === "recording") {
            recorder.stop();
          }
        }, 120);
      } catch (_) {
        // Ignore AudioContext setup failures; fall back to maxDurationMs cap cleanly
        speechHeard = true;
      }
    } else {
      speechHeard = true;
    }

    return await new Promise((resolve, reject) => {
      recorder.ondataavailable = (ev) => {
        if (ev && ev.data && ev.data.size > 0) {
          chunks.push(ev.data);
        }
      };

      recorder.onerror = () => {
        cleanupStream();
        reject({ code: "aborted", message: "Audio recording failed." });
      };

      recorder.onstop = () => {
        const durationMs = Date.now() - startedAt;
        cleanupStream();
        if (abortedByCaller) {
          reject({ code: "aborted", message: "Recording cancelled." });
          return;
        }
        const type = recorder.mimeType || mimeType || "audio/webm";
        const blob = new globalRef.Blob(chunks, { type });
        if (!blob.size || blob.size < 256 || !speechHeard) {
          reject({ code: "no-speech", message: "No speech heard." });
          return;
        }
        resolve({ blob, filename, durationMs, mimeType: type });
      };

      if (typeof registerAbort === "function") {
        registerAbort((reason) => {
          if (reason === "finish") {
            if (recorder.state === "recording") {
              speechHeard = true;
              recorder.stop();
            }
            return;
          }
          abortedByCaller = true;
          if (recorder.state === "recording") {
            recorder.stop();
          } else {
            cleanupStream();
            reject({ code: "aborted", message: "Recording aborted." });
          }
        });
      }

      maxTimer = setTimeout(() => {
        if (recorder.state === "recording") {
          recorder.stop();
        }
      }, maxDurationMs);

      recorder.start(250);
    });
  }

  return {
    DEFAULT_MAX_DURATION_MS,
    DEFAULT_SILENCE_STOP_MS,
    canRecordAudio,
    hasBrowserSpeechRecognition,
    pickRecorderMimeType,
    fetchSpeechConfig,
    resetCachedConfig,
    buildTranscribeFormData,
    transcribeBlob,
    recordAudioClip,
  };
});
