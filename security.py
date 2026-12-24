"""Security helpers, input validators, HTTP headers, and rate limiting for Dihadi."""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from functools import wraps
from typing import Any, Callable

from flask import Response, current_app, jsonify, request

MAX_PARSE_TEXT_LENGTH = 1000
MAX_EMPLOYER_LENGTH = 120
MAX_SKILL_LENGTH = 40
MAX_TRANSCRIPT_LENGTH = 2000
MAX_STATUS_LENGTH = 20
DEFAULT_MAX_CONTENT_LENGTH = 64 * 1024  # 64 KB
MIN_ENTRY_YEAR = 2000
MAX_ENTRY_YEAR = 2100

CSP_POLICY = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self' data:; "
    "font-src 'self'; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "frame-ancestors 'none'; "
    "form-action 'self'"
)


def parse_bool_env(value: str | None, default: bool = True) -> bool:
    """Parse boolean environment variables safely."""
    if value is None or not value.strip():
        return default
    return value.strip().lower() not in {"0", "false", "no", "off"}


def apply_security_headers(response: Response) -> Response:
    """Attach cache-control and defensive HTTP security headers."""
    if request.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    else:
        response.headers["Cache-Control"] = "no-cache, must-revalidate"

    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "microphone=(self), geolocation=()")
    response.headers.setdefault("Content-Security-Policy", CSP_POLICY)
    return response


def parse_json_object() -> tuple[dict[str, Any] | None, tuple[Response, int] | None]:
    """Parse the request body and ensure it is a JSON object (dict).

    Empty bodies return ({}, None) so field-level validation reports missing fields.
    Malformed JSON or non-dict JSON payloads (lists, strings, numbers, null) return 400.
    """
    raw_body = request.get_data()
    if not raw_body or not raw_body.strip():
        return {}, None

    payload = request.get_json(silent=True)
    if payload is None or not isinstance(payload, dict):
        return None, (jsonify({"error": "Request body must be a valid JSON object."}), 400)
    return payload, None


def parse_finite_float(raw: Any, field_name: str) -> tuple[float | None, str | None]:
    """Convert raw input to a finite float, rejecting booleans, NaN, and Infinity."""
    if isinstance(raw, bool) or raw is None:
        return None, f"{field_name} must be a valid number."
    if isinstance(raw, str) and not raw.strip():
        return None, f"{field_name} must be a valid number."
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None, f"{field_name} must be a valid number."
    if not math.isfinite(val):
        return None, f"{field_name} must be a finite number."
    return val, None


def contains_control_chars(text: str) -> bool:
    """Return True if text contains disallowed ASCII control characters."""
    return any(ord(ch) < 32 and ch not in ("\n", "\r", "\t") for ch in text)


class RateLimiter:
    """Thread-safe in-memory sliding-window rate limiter with stale-bucket pruning."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._hits: dict[tuple[str, str], deque[float]] = {}
        self._ops = 0

    def is_allowed(
        self,
        bucket: str,
        key: str,
        limit: int,
        window_seconds: int = 60,
    ) -> tuple[bool, int]:
        now = time.monotonic()
        cutoff = now - window_seconds
        composite = (bucket, key)
        with self._lock:
            self._ops += 1
            if self._ops % 256 == 0 or len(self._hits) > 2048:
                stale_keys = [
                    k for k, q in self._hits.items()
                    if not q or q[-1] <= cutoff
                ]
                for k in stale_keys:
                    del self._hits[k]

            dq = self._hits.setdefault(composite, deque())
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if len(dq) >= limit:
                retry_after = max(1, math.ceil(dq[0] + window_seconds - now))
                return False, retry_after
            dq.append(now)
            return True, 0


def check_rate_limit(
    bucket: str,
    key: str,
    config_key: str,
    default_limit: int,
    window_seconds: int = 60,
    error_message: str = "Too many requests. Please try again shortly.",
) -> tuple[Response, int] | None:
    """Enforce a named rate-limit bucket/key; return (429 response, 429) if blocked else None."""
    if not current_app.config.get("RATE_LIMIT_ENABLED", True):
        return None

    limit = int(current_app.config.get(config_key, default_limit))
    if limit <= 0:
        return None

    limiter: RateLimiter | None = current_app.extensions.get("rate_limiter")
    if limiter is None:
        return None

    allowed, retry_after = limiter.is_allowed(
        bucket, key, limit=limit, window_seconds=window_seconds
    )
    if not allowed:
        resp = jsonify({"error": error_message})
        resp.status_code = 429
        resp.headers["Retry-After"] = str(retry_after)
        return resp, 429
    return None


def rate_limit(
    bucket: str,
    config_key: str,
    default_limit: int,
    window_seconds: int = 60,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Decorator enforcing per-IP sliding-window rate limits configurable via app.config."""

    def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
        @wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            client_ip = request.remote_addr or "unknown"
            blocked = check_rate_limit(
                bucket,
                client_ip,
                config_key=config_key,
                default_limit=default_limit,
                window_seconds=window_seconds,
            )
            if blocked is not None:
                return blocked[0]
            return fn(*args, **kwargs)

        return wrapper

    return decorator
