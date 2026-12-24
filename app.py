"""Flask application factory and centralized security/error wiring for Dihadi."""

from __future__ import annotations

import os
from typing import Any

from flask import Flask, jsonify, request
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix

import auth
import db
import speech
from routes import api_bp, auth_bp, connections_bp, web_bp
from security import (
    DEFAULT_MAX_CONTENT_LENGTH,
    RateLimiter,
    apply_security_headers,
    parse_bool_env,
)


def _int_env(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _register_error_handlers(app: Flask) -> None:
    """Return consistent JSON errors without leaking internal details."""

    @app.errorhandler(413)
    def handle_payload_too_large(_err: Any) -> Any:
        return jsonify({"error": "Request payload is too large."}), 413

    @app.errorhandler(404)
    def handle_not_found(_err: Any) -> Any:
        if request.path.startswith("/api/"):
            return jsonify({"error": "Endpoint not found."}), 404
        return jsonify({"error": "Not found."}), 404

    @app.errorhandler(405)
    def handle_method_not_allowed(_err: Any) -> Any:
        return jsonify({"error": "Method not allowed."}), 405

    @app.errorhandler(HTTPException)
    def handle_http_exception(err: HTTPException) -> Any:
        code = err.code or 500
        return jsonify({"error": err.description or "Request error."}), code

    @app.errorhandler(Exception)
    def handle_unexpected_exception(_err: Exception) -> Any:
        app.logger.exception("Unhandled server error on %s %s", request.method, request.path)
        return jsonify({"error": "Internal server error."}), 500


def create_app(db_path: str | None = None) -> Flask:
    """Create and configure the Flask application."""
    static_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
    app = Flask(__name__, static_folder=static_dir, static_url_path="/static")

    resolved_db = db_path or db.get_default_db_path()
    app.config["DB_PATH"] = resolved_db
    # Destructive, server-wide reset is disabled unless an operator configures a secret.
    app.config["ADMIN_DELETE_TOKEN"] = os.environ.get("ADMIN_DELETE_TOKEN", "").strip()
    app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0
    app.config["MAX_CONTENT_LENGTH"] = _int_env("MAX_CONTENT_LENGTH", DEFAULT_MAX_CONTENT_LENGTH)
    app.config["RATE_LIMIT_ENABLED"] = parse_bool_env(os.environ.get("RATE_LIMIT_ENABLED"), True)
    app.config["RATE_LIMIT_PARSE_PER_MIN"] = _int_env("RATE_LIMIT_PARSE_PER_MIN", 60)
    app.config["RATE_LIMIT_WRITE_PER_MIN"] = _int_env("RATE_LIMIT_WRITE_PER_MIN", 60)
    app.config["RATE_LIMIT_READ_PER_MIN"] = _int_env("RATE_LIMIT_READ_PER_MIN", 120)
    app.config["RATE_LIMIT_ADMIN_PER_MIN"] = _int_env("RATE_LIMIT_ADMIN_PER_MIN", 10)
    app.config["RATE_LIMIT_AUTH_PER_MIN"] = _int_env("RATE_LIMIT_AUTH_PER_MIN", 15)
    app.config["RATE_LIMIT_AUTH_PHONE_PER_MIN"] = _int_env("RATE_LIMIT_AUTH_PHONE_PER_MIN", 10)
    app.config["RATE_LIMIT_REGISTER_PER_MIN"] = _int_env("RATE_LIMIT_REGISTER_PER_MIN", 10)
    app.config["RATE_LIMIT_LOOKUP_PER_MIN"] = _int_env("RATE_LIMIT_LOOKUP_PER_MIN", 30)
    app.config["TRUST_PROXY"] = parse_bool_env(os.environ.get("TRUST_PROXY"), True)
    app.config["DEMO_LOGIN_ENABLED"] = parse_bool_env(os.environ.get("DEMO_LOGIN_ENABLED"), False)
    app.config["SESSION_TTL_SECONDS"] = _int_env("SESSION_TTL_SECONDS", auth.DEFAULT_SESSION_TTL_SECONDS)
    app.config["SESSION_COOKIE_SECURE"] = os.environ.get("SESSION_COOKIE_SECURE", "auto").strip() or "auto"
    app.config["MAX_PIN_ATTEMPTS"] = _int_env("MAX_PIN_ATTEMPTS", auth.DEFAULT_MAX_PIN_ATTEMPTS)
    app.config["PIN_LOCKOUT_SECONDS"] = _int_env("PIN_LOCKOUT_SECONDS", auth.DEFAULT_PIN_LOCKOUT_SECONDS)
    app.config["MAX_SPEECH_UPLOAD_BYTES"] = _int_env(
        "MAX_SPEECH_UPLOAD_BYTES", speech.DEFAULT_MAX_SPEECH_BYTES
    )
    app.config["MAX_SPEECH_DURATION_SECONDS"] = float(
        os.environ.get("MAX_SPEECH_DURATION_SECONDS", str(speech.MAX_SPEECH_DURATION_SECONDS))
    )
    app.config["RATE_LIMIT_SPEECH_PER_MIN"] = _int_env("RATE_LIMIT_SPEECH_PER_MIN", 30)
    app.config["SARVAM_TIMEOUT_SECONDS"] = float(
        os.environ.get("SARVAM_TIMEOUT_SECONDS", str(speech.DEFAULT_SARVAM_TIMEOUT_SECONDS))
    )

    if app.config["TRUST_PROXY"]:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_port=1)  # type: ignore[method-assign]

    app.extensions["rate_limiter"] = RateLimiter()
    db.init_db(resolved_db)

    app.register_blueprint(web_bp)
    app.register_blueprint(api_bp)
    app.register_blueprint(auth_bp)
    app.register_blueprint(connections_bp)

    @app.before_request
    def _set_speech_upload_limit() -> None:
        if request.path == "/api/speech/transcribe":
            request.max_content_length = int(
                app.config.get("MAX_SPEECH_UPLOAD_BYTES", speech.DEFAULT_MAX_SPEECH_BYTES)
            )

    app.before_request(auth.load_current_session)
    app.before_request(auth.enforce_csrf_protection)
    app.after_request(apply_security_headers)
    _register_error_handlers(app)

    return app


app = create_app()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "3000"))
    app.run(host="0.0.0.0", port=port)
