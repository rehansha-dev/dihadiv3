"""Sarvam AI Saaras v4 Speech-to-Text REST client and audio upload validation."""

from __future__ import annotations

import json
import os
import re
import socket
import urllib.error
import urllib.request
import uuid
from typing import Any

from werkzeug.datastructures import FileStorage

from security import parse_finite_float

SARVAM_STT_URL = "https://api.sarvam.ai/speech-to-text"
SARVAM_MODEL = "saaras:v4"
DEFAULT_MAX_SPEECH_BYTES = 2 * 1024 * 1024  # 2 MB for short <=30s voice clips
MAX_SPEECH_DURATION_SECONDS = 30.0
DEFAULT_SARVAM_TIMEOUT_SECONDS = 12.0

ALLOWED_AUDIO_MIME_TYPES = frozenset(
    {
        "audio/webm",
        "audio/ogg",
        "audio/opus",
        "audio/wav",
        "audio/x-wav",
        "audio/wave",
        "audio/mpeg",
        "audio/mp3",
        "audio/mp4",
        "audio/x-m4a",
        "audio/aac",
        "audio/flac",
        "audio/amr",
    }
)

ALLOWED_AUDIO_EXTENSIONS = frozenset(
    {
        ".webm",
        ".ogg",
        ".opus",
        ".wav",
        ".mp3",
        ".mp4",
        ".m4a",
        ".aac",
        ".flac",
        ".amr",
    }
)

ALLOWED_STT_MODES = frozenset({"transcribe", "codemix", "translate", "verbatim", "translit"})

_SHORT_LANG_TO_BCP47 = {
    "en": "en-IN",
    "hi": "hi-IN",
    "te": "te-IN",
    "ta": "ta-IN",
    "bn": "bn-IN",
    "mr": "mr-IN",
    "gu": "gu-IN",
    "kn": "kn-IN",
    "ml": "ml-IN",
    "pa": "pa-IN",
    "or": "or-IN",
    "ur": "ur-IN",
}

_BCP47_RE = re.compile(r"^[a-z]{2,3}(?:-[A-Za-z0-9]{2,4})?$")


class SarvamServiceError(Exception):
    """Safe domain error raised when Sarvam transcription cannot complete."""

    def __init__(self, message: str, status_code: int = 502, code: str = "sarvam_unavailable") -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code


def get_sarvam_api_key() -> str:
    """Read the server-side Sarvam API key from environment without caching secrets."""
    return os.environ.get("SARVAM_API_KEY", "").strip()


def normalize_language_code(raw: str | None) -> tuple[str, str | None]:
    """Validate and normalize requested STT language_code ('unknown' enables auto-detect)."""
    if raw is None:
        return "unknown", None
    cleaned = raw.strip()
    if not cleaned or cleaned.lower() in {"auto", "unknown"}:
        return "unknown", None

    low = cleaned.lower()
    if low in _SHORT_LANG_TO_BCP47:
        return _SHORT_LANG_TO_BCP47[low], None

    if len(cleaned) <= 16 and _BCP47_RE.match(cleaned):
        parts = cleaned.split("-")
        if len(parts) == 2:
            return f"{parts[0].lower()}-{parts[1].upper()}", None
        return parts[0].lower(), None

    return "", "Unsupported language code."


def normalize_stt_mode(raw: str | None) -> tuple[str, str | None]:
    """Validate optional Sarvam Saaras v4 mode parameter."""
    if raw is None or not raw.strip():
        return "transcribe", None
    cleaned = raw.strip().lower()
    if cleaned not in ALLOWED_STT_MODES:
        return "", "Unsupported transcription mode."
    return cleaned, None


def validate_audio_upload(
    file_storage: FileStorage | None,
    *,
    max_bytes: int,
    duration_ms_raw: str | None = None,
    max_duration_seconds: float = MAX_SPEECH_DURATION_SECONDS,
) -> tuple[tuple[bytes, str, str] | None, tuple[str, int] | None]:
    """Validate uploaded audio format, size, and duration cleanly in memory."""
    if file_storage is None:
        return None, ("Audio file is required.", 400)

    raw_filename = (file_storage.filename or "").strip()
    if not raw_filename:
        return None, ("Audio filename is required.", 400)

    safe_filename = re.sub(r"[^A-Za-z0-9._-]", "_", os.path.basename(raw_filename))[:80] or "audio.webm"
    _, ext = os.path.splitext(safe_filename.lower())
    if ext not in ALLOWED_AUDIO_EXTENSIONS:
        return None, ("Unsupported audio file extension.", 415)

    raw_mime = (file_storage.mimetype or file_storage.content_type or "").split(";")[0].strip().lower()
    if raw_mime not in ALLOWED_AUDIO_MIME_TYPES:
        return None, ("Unsupported audio MIME type.", 415)

    if duration_ms_raw is not None and duration_ms_raw.strip() != "":
        dur_ms, dur_err = parse_finite_float(duration_ms_raw, "Duration")
        if dur_err or dur_ms is None:
            return None, ("Duration must be a finite positive number.", 400)
        if dur_ms <= 0:
            return None, ("Recording duration must be greater than zero.", 400)
        if dur_ms > max_duration_seconds * 1000.0:
            return None, (f"Audio duration must be at most {int(max_duration_seconds)} seconds.", 400)

    audio_bytes = file_storage.stream.read(max_bytes + 1)
    if not audio_bytes:
        return None, ("Recorded audio is empty.", 400)
    if len(audio_bytes) > max_bytes:
        return None, ("Audio upload exceeds the maximum allowed size.", 413)

    return (audio_bytes, safe_filename, raw_mime), None


def _build_multipart_body(
    fields: dict[str, str],
    *,
    field_name: str,
    filename: str,
    file_bytes: bytes,
    mime_type: str,
) -> tuple[bytes, str]:
    boundary = f"----DihadiSarvamBoundary{uuid.uuid4().hex}"
    parts: list[bytes] = []

    for key, value in fields.items():
        parts.append(f"--{boundary}\r\n".encode("ascii"))
        parts.append(f'Content-Disposition: form-data; name="{key}"\r\n\r\n'.encode("utf-8"))
        parts.append(value.encode("utf-8"))
        parts.append(b"\r\n")

    safe_name = filename.replace('"', "").replace("\r", "").replace("\n", "")
    safe_mime = mime_type.replace("\r", "").replace("\n", "")
    parts.append(f"--{boundary}\r\n".encode("ascii"))
    parts.append(
        f'Content-Disposition: form-data; name="{field_name}"; filename="{safe_name}"\r\n'.encode("utf-8")
    )
    parts.append(f"Content-Type: {safe_mime}\r\n\r\n".encode("ascii"))
    parts.append(file_bytes)
    parts.append(f"\r\n--{boundary}--\r\n".encode("ascii"))

    return b"".join(parts), boundary


def transcribe_audio_with_sarvam(
    audio_bytes: bytes,
    filename: str,
    mime_type: str,
    *,
    language_code: str = "unknown",
    mode: str = "transcribe",
    api_key: str | None = None,
    timeout: float = DEFAULT_SARVAM_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Forward short in-memory audio to Sarvam AI Saaras v4 REST endpoint."""
    key = (api_key if api_key is not None else get_sarvam_api_key()).strip()
    if not key:
        raise SarvamServiceError(
            "Sarvam speech service is not configured.",
            status_code=503,
            code="sarvam_unconfigured",
        )

    fields = {
        "model": SARVAM_MODEL,
        "language_code": language_code or "unknown",
        "mode": mode or "transcribe",
    }
    body, boundary = _build_multipart_body(
        fields,
        field_name="file",
        filename=filename,
        file_bytes=audio_bytes,
        mime_type=mime_type,
    )

    req = urllib.request.Request(
        SARVAM_STT_URL,
        data=body,
        method="POST",
        headers={
            "api-subscription-key": key,
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Accept": "application/json",
        },
    )

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw_json = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise SarvamServiceError(
                "Speech service authentication failed.",
                status_code=502,
                code="sarvam_auth_error",
            ) from exc
        if exc.code == 429:
            raise SarvamServiceError(
                "Speech service is busy. Please try again or type manually.",
                status_code=503,
                code="sarvam_rate_limited",
            ) from exc
        raise SarvamServiceError(
            "Speech recognition service returned an error.",
            status_code=502,
            code="sarvam_upstream_error",
        ) from exc
    except (TimeoutError, socket.timeout) as exc:
        raise SarvamServiceError(
            "Speech recognition timed out. Please try again or enter manually.",
            status_code=504,
            code="sarvam_timeout",
        ) from exc
    except urllib.error.URLError as exc:
        if isinstance(getattr(exc, "reason", None), (TimeoutError, socket.timeout)):
            raise SarvamServiceError(
                "Speech recognition timed out. Please try again or enter manually.",
                status_code=504,
                code="sarvam_timeout",
            ) from exc
        raise SarvamServiceError(
            "Unable to reach speech recognition service.",
            status_code=502,
            code="sarvam_unavailable",
        ) from exc

    try:
        parsed = json.loads(raw_json)
    except ValueError as exc:
        raise SarvamServiceError(
            "Invalid response from speech service.",
            status_code=502,
            code="sarvam_bad_response",
        ) from exc

    if not isinstance(parsed, dict):
        raise SarvamServiceError(
            "Unexpected response format from speech service.",
            status_code=502,
            code="sarvam_bad_response",
        )

    transcript = parsed.get("transcript")
    if transcript is None or not isinstance(transcript, str):
        transcript = ""

    return {
        "transcript": transcript.strip(),
        "language_code": parsed.get("language_code") or language_code,
        "language_probability": parsed.get("language_probability"),
        "provider": "sarvam",
        "model": SARVAM_MODEL,
    }
