"""Authentication helpers: phone/PIN validation, scrypt PIN hashing, server-side sessions, and CSRF."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

from flask import Response, current_app, g, jsonify, request
from werkzeug.security import check_password_hash, generate_password_hash

import db
from security import contains_control_chars

SESSION_COOKIE_NAME = "dihadi_session"
MAX_USER_NAME_LENGTH = 80
DEFAULT_SESSION_TTL_SECONDS = 86400  # 24 hours
DEFAULT_MAX_PIN_ATTEMPTS = 5
DEFAULT_PIN_LOCKOUT_SECONDS = 300  # 5 minutes

_PHONE_PATTERN = re.compile(r"^[6-9]\d{9}$")
_PIN_PATTERN = re.compile(r"^\d{4}$")
_IDENTITY_CODE_PATTERN = re.compile(r"^(WRK|EMP)-[A-Z0-9]{8}$")

_CSRF_EXEMPT_WHEN_REAUTH = {
    "/api/auth/login",
    "/api/auth/register",
    "/api/auth/demo",
}


def hash_pin(pin: str) -> str:
    """Hash a 4-digit PIN using scrypt (or pbkdf2:sha256 fallback)."""
    try:
        return generate_password_hash(pin, method="scrypt")
    except (ValueError, AttributeError):
        return generate_password_hash(pin, method="pbkdf2:sha256:600000")


def verify_pin(pin_hash: str, candidate_pin: str) -> bool:
    """Verify a candidate PIN against its stored hash."""
    if not pin_hash or pin_hash.startswith("!demo-"):
        return False
    return check_password_hash(pin_hash, candidate_pin)


_DUMMY_PIN_HASH = hash_pin("0000")


def run_dummy_pin_check(candidate_pin: str) -> None:
    """Spend comparable verification time when an account is not found."""
    check_password_hash(_DUMMY_PIN_HASH, candidate_pin)


def normalize_phone(raw_phone: Any) -> tuple[str | None, str | None]:
    """Normalize an Indian mobile number to canonical 10-digit form."""
    if not isinstance(raw_phone, str):
        return None, "Phone number is required."
    cleaned = re.sub(r"[\s\-().]+", "", raw_phone.strip())
    if cleaned.startswith("+91") and len(cleaned) == 13:
        cleaned = cleaned[3:]
    elif cleaned.startswith("91") and len(cleaned) == 12:
        cleaned = cleaned[2:]
    elif cleaned.startswith("0") and len(cleaned) == 11:
        cleaned = cleaned[1:]

    if not _PHONE_PATTERN.fullmatch(cleaned):
        return None, "Enter a valid 10-digit Indian mobile number."
    return cleaned, None


def validate_pin(raw_pin: Any) -> tuple[str | None, str | None]:
    """Validate that PIN is a 4-digit string (preserving leading zeros)."""
    if not isinstance(raw_pin, str):
        return None, "PIN must be a 4-digit string."
    cleaned = raw_pin.strip()
    if not _PIN_PATTERN.fullmatch(cleaned):
        return None, "PIN must be exactly 4 digits."
    return cleaned, None


def validate_name(raw_name: Any) -> tuple[str | None, str | None]:
    """Validate user display name."""
    if not isinstance(raw_name, str) or not raw_name.strip():
        return None, "Name is required."
    cleaned = raw_name.strip()
    if len(cleaned) > MAX_USER_NAME_LENGTH or contains_control_chars(cleaned):
        return None, f"Name must be at most {MAX_USER_NAME_LENGTH} characters."
    return cleaned, None


def validate_role(raw_role: Any) -> tuple[str | None, str | None]:
    """Validate user role ('worker' or 'employer')."""
    if not isinstance(raw_role, str):
        return None, "Role must be 'worker' or 'employer'."
    cleaned = raw_role.strip().lower()
    if cleaned not in db.VALID_ROLES:
        return None, "Role must be 'worker' or 'employer'."
    return cleaned, None


def validate_identity_code(raw_code: Any, prefix: str | None = None) -> tuple[str | None, str | None]:
    """Validate WRK-XXXXXXXX or EMP-XXXXXXXX public identity code format."""
    if not isinstance(raw_code, str) or not raw_code.strip():
        return None, "Identity code is required."
    cleaned = raw_code.strip().upper()
    if not _IDENTITY_CODE_PATTERN.fullmatch(cleaned):
        return None, "Code must match WRK-XXXXXXXX or EMP-XXXXXXXX format."
    if prefix and not cleaned.startswith(f"{prefix.upper()}-"):
        return None, f"Code must start with {prefix.upper()}-."
    return cleaned, None


def require_auth() -> tuple[dict[str, Any] | None, tuple[Response, int] | None]:
    """Require an authenticated server-side session (blocks guest access)."""
    user = getattr(g, "current_user", None)
    if user is None:
        return (
            None,
            (
                jsonify(
                    {
                        "error": "Sign in required. Guest mode is read-only.",
                        "auth_required": True,
                    }
                ),
                401,
            ),
        )
    return user, None


def require_role(*allowed_roles: str) -> tuple[dict[str, Any] | None, tuple[Response, int] | None]:
    """Require an authenticated user holding one of allowed_roles."""
    user, err_resp = require_auth()
    if err_resp is not None or user is None:
        return None, err_resp
    if user.get("role") not in allowed_roles:
        return (
            None,
            (jsonify({"error": "You do not have permission to perform this action."}), 403),
        )
    return user, None


def hash_session_token(raw_token: str) -> str:
    """Compute SHA-256 hex digest of an opaque session token for DB storage."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def should_use_secure_cookie() -> bool:
    """Determine whether cookies should carry the Secure attribute."""
    setting = str(current_app.config.get("SESSION_COOKIE_SECURE", "auto")).strip().lower()
    if setting in {"1", "true", "yes", "on"}:
        return True
    if setting in {"0", "false", "no", "off"}:
        return False
    return bool(request.is_secure)


def clear_session_cookie(response: Response) -> Response:
    """Expire the session cookie on the client."""
    response.delete_cookie(
        SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="Lax",
        secure=should_use_secure_cookie(),
    )
    return response


def issue_session_for_user(
    user: dict[str, Any],
    response: Response,
    *,
    reset_failures: bool = False,
) -> str:
    """Rotate any prior browser session, persist a new server-side session, and set the cookie."""
    prev_raw = request.cookies.get(SESSION_COOKIE_NAME, "").strip()
    prev_hash = hash_session_token(prev_raw) if prev_raw else None

    raw_token = secrets.token_urlsafe(32)
    token_hash = hash_session_token(raw_token)
    csrf_token = secrets.token_urlsafe(32)

    ttl_seconds = int(current_app.config.get("SESSION_TTL_SECONDS", DEFAULT_SESSION_TTL_SECONDS))
    expires_at = (
        datetime.now(timezone.utc).replace(microsecond=0) + timedelta(seconds=ttl_seconds)
    ).isoformat()

    db.create_session_for_user(
        current_app.config["DB_PATH"],
        user_id=user["id"],
        token_hash=token_hash,
        csrf_token=csrf_token,
        expires_at=expires_at,
        previous_token_hash=prev_hash,
        reset_failures=reset_failures,
    )

    response.set_cookie(
        SESSION_COOKIE_NAME,
        raw_token,
        max_age=ttl_seconds,
        httponly=True,
        samesite="Lax",
        secure=should_use_secure_cookie(),
        path="/",
    )
    return csrf_token


def load_current_session() -> None:
    """Load authenticated user and session from the request cookie into flask.g."""
    g.current_user = None
    g.current_session = None
    g.stale_session_cookie = False

    raw_token = request.cookies.get(SESSION_COOKIE_NAME, "").strip()
    if not raw_token:
        return

    token_hash = hash_session_token(raw_token)
    loaded = db.get_active_session(current_app.config["DB_PATH"], token_hash)
    if loaded is None:
        g.stale_session_cookie = True
        return

    g.current_session = loaded["session"]
    g.current_user = loaded["user"]


def enforce_csrf_protection() -> Any:
    """Require X-CSRF-Token for cookie-authenticated state-changing requests."""
    if request.method not in {"POST", "PUT", "PATCH", "DELETE"}:
        return None
    if not request.path.startswith("/api/"):
        return None
    if request.path in _CSRF_EXEMPT_WHEN_REAUTH:
        return None

    has_cookie = bool(request.cookies.get(SESSION_COOKIE_NAME, "").strip())
    if not has_cookie:
        return None

    session_info = getattr(g, "current_session", None)
    if session_info is None:
        resp = jsonify({"error": "Session expired or invalid. Please sign in again."})
        resp.status_code = 401
        clear_session_cookie(resp)
        return resp

    supplied_csrf = request.headers.get("X-CSRF-Token", "").strip()
    expected_csrf = session_info.get("csrf_token", "")
    if not supplied_csrf or not expected_csrf or not hmac.compare_digest(supplied_csrf, expected_csrf):
        return jsonify({"error": "CSRF token missing or invalid."}), 403

    return None
