"""Flask Blueprints for Dihadi web shell, health check, authentication, connections, and REST API."""

from __future__ import annotations

import hmac
from datetime import date
from typing import Any

from flask import Blueprint, current_app, g, jsonify, make_response, request, send_from_directory

import auth
import db
import speech
from parser import calculate_fair_wage, parse_work_text
from security import (
    MAX_EMPLOYER_LENGTH,
    MAX_ENTRY_YEAR,
    MAX_PARSE_TEXT_LENGTH,
    MAX_SKILL_LENGTH,
    MAX_STATUS_LENGTH,
    MAX_TRANSCRIPT_LENGTH,
    MIN_ENTRY_YEAR,
    check_rate_limit,
    contains_control_chars,
    parse_finite_float,
    parse_json_object,
    rate_limit,
)

MAX_WORK_DESCRIPTION_LENGTH = 300

web_bp = Blueprint("web", __name__)
api_bp = Blueprint("api", __name__, url_prefix="/api")
auth_bp = Blueprint("auth", __name__, url_prefix="/api/auth")
connections_bp = Blueprint("connections", __name__, url_prefix="/api/connections")


@web_bp.get("/")
def index() -> Any:
    return send_from_directory(current_app.static_folder, "index.html")


@web_bp.get("/healthz")
def healthz() -> Any:
    try:
        info = db.check_db_health(current_app.config["DB_PATH"])
        return (
            jsonify(
                {
                    "status": "ok",
                    "db": "ok",
                    "schema_version": info["schema_version"],
                }
            ),
            200,
        )
    except Exception:
        return jsonify({"status": "error", "db": "unavailable"}), 503


@api_bp.post("/parse")
@rate_limit("parse", "RATE_LIMIT_PARSE_PER_MIN", 60)
def api_parse() -> Any:
    payload, err_resp = parse_json_object()
    if err_resp is not None:
        return err_resp

    text = payload.get("text", "")
    if not isinstance(text, str):
        return jsonify({"error": "Text must be a string."}), 400
    if len(text) > MAX_PARSE_TEXT_LENGTH:
        return jsonify({"error": f"Text must be at most {MAX_PARSE_TEXT_LENGTH} characters."}), 400

    parsed = parse_work_text(text)
    return jsonify(parsed), 200


@api_bp.get("/fair")
@rate_limit("read", "RATE_LIMIT_READ_PER_MIN", 120)
def api_fair() -> Any:
    skill = request.args.get("skill", "")
    if len(skill) > MAX_SKILL_LENGTH:
        return jsonify({"error": "Skill is too long."}), 400

    hours, err_hours = parse_finite_float(request.args.get("hours", "0"), "Hours")
    if err_hours:
        return jsonify({"error": "Hours and amount must be finite numbers."}), 400

    amount, err_amount = parse_finite_float(request.args.get("amount", "0"), "Amount")
    if err_amount:
        return jsonify({"error": "Hours and amount must be finite numbers."}), 400

    return jsonify(calculate_fair_wage(skill, hours, amount)), 200


@api_bp.get("/speech/config")
@rate_limit("read", "RATE_LIMIT_READ_PER_MIN", 120)
def api_speech_config() -> Any:
    """Expose non-secret speech provider capability flags (never any API key)."""
    configured = bool(speech.get_sarvam_api_key())
    return (
        jsonify(
            {
                "sarvam_configured": configured,
                "provider": "sarvam" if configured else "browser-fallback",
                "model": speech.SARVAM_MODEL,
                "supports_auto_detect": configured,
                "max_audio_bytes": int(
                    current_app.config.get("MAX_SPEECH_UPLOAD_BYTES", speech.DEFAULT_MAX_SPEECH_BYTES)
                ),
                "max_duration_seconds": float(
                    current_app.config.get("MAX_SPEECH_DURATION_SECONDS", speech.MAX_SPEECH_DURATION_SECONDS)
                ),
            }
        ),
        200,
    )


@api_bp.post("/speech/transcribe")
@rate_limit("speech_transcribe", "RATE_LIMIT_SPEECH_PER_MIN", 30)
def api_speech_transcribe() -> Any:
    """Transcribe short audio via Sarvam AI Saaras v4 without persistent storage.

    Allowed for both pre-session login/registration flows and authenticated real accounts.
    """
    lang_code, lang_err = speech.normalize_language_code(request.form.get("language_code"))
    if lang_err:
        return jsonify({"error": lang_err}), 400

    mode, mode_err = speech.normalize_stt_mode(request.form.get("mode"))
    if mode_err:
        return jsonify({"error": mode_err}), 400

    max_bytes = int(current_app.config.get("MAX_SPEECH_UPLOAD_BYTES", speech.DEFAULT_MAX_SPEECH_BYTES))
    max_duration = float(
        current_app.config.get("MAX_SPEECH_DURATION_SECONDS", speech.MAX_SPEECH_DURATION_SECONDS)
    )
    validated, upload_err = speech.validate_audio_upload(
        request.files.get("file"),
        max_bytes=max_bytes,
        duration_ms_raw=request.form.get("duration_ms"),
        max_duration_seconds=max_duration,
    )
    if upload_err or validated is None:
        msg, code = upload_err or ("Invalid audio upload.", 400)
        return jsonify({"error": msg}), code

    audio_bytes, filename, mime_type = validated
    timeout = float(current_app.config.get("SARVAM_TIMEOUT_SECONDS", speech.DEFAULT_SARVAM_TIMEOUT_SECONDS))

    try:
        result = speech.transcribe_audio_with_sarvam(
            audio_bytes,
            filename,
            mime_type,
            language_code=lang_code,
            mode=mode,
            timeout=timeout,
        )
    except speech.SarvamServiceError as exc:
        return (
            jsonify(
                {
                    "error": exc.message,
                    "provider": "none",
                    "fallback_available": True,
                    "code": exc.code,
                }
            ),
            exc.status_code,
        )

    return jsonify(result), 200


@api_bp.get("/entries")
@rate_limit("read", "RATE_LIMIT_READ_PER_MIN", 120)
def api_list_entries() -> Any:
    employer = request.args.get("employer")
    if employer is not None and len(employer) > MAX_EMPLOYER_LENGTH:
        return jsonify({"error": "Employer filter is too long."}), 400
    user = getattr(g, "current_user", None)
    entries = db.list_entries_scoped(current_app.config["DB_PATH"], user=user, employer_filter=employer)
    return jsonify({"entries": entries}), 200


@api_bp.post("/entries")
@rate_limit("write", "RATE_LIMIT_WRITE_PER_MIN", 60)
def api_create_entry() -> Any:
    worker_user, err_resp = auth.require_role("worker")
    if err_resp is not None or worker_user is None:
        return err_resp

    payload, json_err = parse_json_object()
    if json_err is not None:
        return json_err

    employer_code, err_code = auth.validate_identity_code(payload.get("employer_code"), prefix="EMP")
    if err_code or not employer_code:
        return jsonify({"error": err_code or "Approved employer code (EMP-XXXXXXXX) is required."}), 400

    hours_raw = payload.get("hours")
    amount_raw = payload.get("amount")
    skill = payload.get("skill", "")
    transcript = payload.get("transcript", "")
    work_description = payload.get("work_description", "")
    day_raw = payload.get("day")
    force = bool(payload.get("force", False))

    hours, err_hours = parse_finite_float(hours_raw, "Hours")
    if err_hours or hours is None:
        return jsonify({"error": err_hours or "Hours must be a valid number."}), 400

    amount, err_amount = parse_finite_float(amount_raw, "Amount")
    if err_amount or amount is None:
        return jsonify({"error": err_amount or "Amount must be a valid number."}), 400

    if hours <= 0 or hours > 24:
        return jsonify({"error": "Hours must be greater than 0 and at most 24."}), 400
    if amount <= 0 or amount > 100000:
        return jsonify({"error": "Amount must be greater than 0 and at most 100000."}), 400

    if skill is not None:
        if not isinstance(skill, str):
            return jsonify({"error": "Skill must be a string."}), 400
        if len(skill.strip()) > MAX_SKILL_LENGTH or contains_control_chars(skill):
            return jsonify({"error": "Skill is invalid or too long."}), 400

    if transcript is not None:
        if not isinstance(transcript, str):
            return jsonify({"error": "Transcript must be a string."}), 400
        if len(transcript) > MAX_TRANSCRIPT_LENGTH:
            return jsonify({"error": f"Transcript must be at most {MAX_TRANSCRIPT_LENGTH} characters."}), 400

    if work_description is not None:
        if not isinstance(work_description, str):
            return jsonify({"error": "Work description must be a string."}), 400
        if len(work_description.strip()) > MAX_WORK_DESCRIPTION_LENGTH or contains_control_chars(work_description):
            return jsonify({"error": f"Work description must be at most {MAX_WORK_DESCRIPTION_LENGTH} characters."}), 400

    if day_raw is not None:
        if not isinstance(day_raw, str):
            return jsonify({"error": "Day must be an ISO date string (YYYY-MM-DD)."}), 400
        try:
            parsed_day = date.fromisoformat(day_raw.strip())
        except ValueError:
            return jsonify({"error": "Day must be a valid YYYY-MM-DD date."}), 400
        if parsed_day.year < MIN_ENTRY_YEAR or parsed_day.year > MAX_ENTRY_YEAR:
            return jsonify({"error": f"Day year must be between {MIN_ENTRY_YEAR} and {MAX_ENTRY_YEAR}."}), 400
        day_str = parsed_day.isoformat()
    else:
        day_str = date.today().isoformat()

    entry, create_err = db.create_scoped_entry(
        current_app.config["DB_PATH"],
        worker_user=worker_user,
        employer_code=employer_code,
        hours=hours,
        amount=amount,
        skill=skill or "",
        transcript=transcript or "",
        work_description=work_description or "",
        day=day_str,
        force=force,
    )
    if create_err == "not_linked":
        return jsonify({"error": "You can only log work for an approved connected employer."}), 403
    if create_err == "duplicate":
        return (
            jsonify(
                {
                    "error": "An entry for this employer already exists today.",
                    "duplicate": True,
                }
            ),
            409,
        )

    return jsonify({"entry": entry}), 201


@api_bp.post("/entries/<int:entry_id>/status")
@rate_limit("write", "RATE_LIMIT_WRITE_PER_MIN", 60)
def api_update_status(entry_id: int) -> Any:
    actor_user, err_resp = auth.require_auth()
    if err_resp is not None or actor_user is None:
        return err_resp

    payload, json_err = parse_json_object()
    if json_err is not None:
        return json_err

    new_status = payload.get("status", "")
    if not isinstance(new_status, str) or not new_status.strip():
        return jsonify({"error": "Status is required."}), 400
    if len(new_status.strip()) > MAX_STATUS_LENGTH:
        return jsonify({"error": "Status is too long."}), 400

    payment_amount: float | None = None
    if payload.get("payment_amount") is not None:
        payment_amount, pay_err = parse_finite_float(payload.get("payment_amount"), "Payment amount")
        if pay_err or payment_amount is None or payment_amount <= 0 or payment_amount > 100000:
            return jsonify({"error": "Payment amount must be greater than 0 and at most 100000."}), 400

    work_description: str | None = None
    if payload.get("work_description") is not None:
        raw_desc = payload.get("work_description")
        if not isinstance(raw_desc, str) or len(raw_desc.strip()) > MAX_WORK_DESCRIPTION_LENGTH or contains_control_chars(raw_desc):
            return jsonify({"error": f"Work description must be at most {MAX_WORK_DESCRIPTION_LENGTH} characters."}), 400
        work_description = raw_desc

    updated, err, status_code = db.update_scoped_entry_status(
        current_app.config["DB_PATH"],
        entry_id,
        actor_user,
        new_status,
        payment_amount=payment_amount,
        work_description=work_description,
    )
    if err:
        return jsonify({"error": err}), status_code
    return jsonify({"entry": updated}), 200


@api_bp.get("/employers")
@rate_limit("read", "RATE_LIMIT_READ_PER_MIN", 120)
def api_employers() -> Any:
    user = getattr(g, "current_user", None)
    employers = db.list_employers_scoped(current_app.config["DB_PATH"], user=user)
    return jsonify({"employers": employers}), 200


@api_bp.post("/employers/resolve")
@rate_limit("read", "RATE_LIMIT_READ_PER_MIN", 120)
def api_resolve_employers() -> Any:
    worker_user, err_resp = auth.require_role("worker")
    if err_resp is not None or worker_user is None:
        return err_resp

    payload, json_err = parse_json_object()
    if json_err is not None:
        return json_err

    query = payload.get("query", "")
    if not isinstance(query, str) or not query.strip():
        return jsonify({"error": "Employer name or code is required."}), 400
    if len(query.strip()) > MAX_EMPLOYER_LENGTH or contains_control_chars(query):
        return jsonify({"error": "Employer search query is invalid."}), 400

    result = db.resolve_approved_employers(
        current_app.config["DB_PATH"],
        worker_user["id"],
        query,
        is_demo=bool(worker_user.get("is_demo")),
    )
    return jsonify(result), 200


@api_bp.get("/stats")
@rate_limit("read", "RATE_LIMIT_READ_PER_MIN", 120)
def api_stats() -> Any:
    user = getattr(g, "current_user", None)
    stats = db.get_stats_scoped(current_app.config["DB_PATH"], user=user)
    return jsonify(stats), 200


@api_bp.get("/audit")
@rate_limit("read", "RATE_LIMIT_READ_PER_MIN", 120)
def api_audit_logs() -> Any:
    user, err_resp = auth.require_auth()
    if err_resp is not None or user is None:
        return err_resp
    logs = db.list_audit_logs_scoped(current_app.config["DB_PATH"], user)
    return jsonify({"audit_logs": logs}), 200


@api_bp.delete("/data")
@rate_limit("admin_delete", "RATE_LIMIT_ADMIN_PER_MIN", 10)
def api_delete_data() -> Any:
    """Operator-only demo reset; never expose a global delete to ordinary workers."""
    configured_token = current_app.config.get("ADMIN_DELETE_TOKEN", "")
    if not configured_token:
        return (
            jsonify(
                {
                    "error": "Server-wide deletion is disabled. Individual account deletion is not available yet."
                }
            ),
            503,
        )

    supplied_token = request.headers.get("Authorization", "")
    expected_header = f"Bearer {configured_token}"
    if not hmac.compare_digest(supplied_token, expected_header):
        return jsonify({"error": "Admin authorization required."}), 403

    db.delete_all_data(current_app.config["DB_PATH"])
    return jsonify({"deleted": True}), 200


@auth_bp.post("/register")
@rate_limit("auth_register", "RATE_LIMIT_REGISTER_PER_MIN", 10)
def api_auth_register() -> Any:
    payload, err_resp = parse_json_object()
    if err_resp is not None:
        return err_resp

    phone, err_phone = auth.normalize_phone(payload.get("phone"))
    if err_phone or not phone:
        return jsonify({"error": err_phone or "Invalid phone number."}), 400

    pin, err_pin = auth.validate_pin(payload.get("pin"))
    if err_pin or not pin:
        return jsonify({"error": err_pin or "Invalid PIN."}), 400

    name, err_name = auth.validate_name(payload.get("name"))
    if err_name or not name:
        return jsonify({"error": err_name or "Invalid name."}), 400

    role, err_role = auth.validate_role(payload.get("role"))
    if err_role or not role:
        return jsonify({"error": err_role or "Invalid role."}), 400

    pin_hash = auth.hash_pin(pin)
    user, is_dup = db.create_user(
        current_app.config["DB_PATH"],
        phone=phone,
        role=role,
        name=name,
        pin_hash=pin_hash,
        is_demo=False,
    )
    if is_dup or user is None:
        return jsonify({"error": "An account with this phone number already exists."}), 409

    resp = make_response()
    csrf_token = auth.issue_session_for_user(user, resp, reset_failures=True)
    resp.set_data(jsonify({"user": user, "csrf_token": csrf_token}).get_data())
    resp.mimetype = "application/json"
    resp.status_code = 201
    return resp


@auth_bp.post("/login")
def api_auth_login() -> Any:
    payload, err_resp = parse_json_object()
    if err_resp is not None:
        return err_resp

    phone, err_phone = auth.normalize_phone(payload.get("phone"))
    if err_phone or not phone:
        return jsonify({"error": err_phone or "Invalid phone number."}), 400

    pin, err_pin = auth.validate_pin(payload.get("pin"))
    if err_pin or not pin:
        return jsonify({"error": err_pin or "Invalid PIN."}), 400

    requested_role: str | None = None
    if payload.get("role") is not None:
        requested_role, err_role = auth.validate_role(payload.get("role"))
        if err_role:
            return jsonify({"error": err_role}), 400

    client_ip = request.remote_addr or "unknown"
    generic_throttle_msg = "Too many login attempts. Please wait and try again."

    ip_blocked = check_rate_limit(
        "auth_login_ip",
        client_ip,
        config_key="RATE_LIMIT_AUTH_PER_MIN",
        default_limit=15,
        error_message=generic_throttle_msg,
    )
    if ip_blocked is not None:
        return ip_blocked[0]

    phone_blocked = check_rate_limit(
        "auth_login_phone",
        phone,
        config_key="RATE_LIMIT_AUTH_PHONE_PER_MIN",
        default_limit=10,
        error_message=generic_throttle_msg,
    )
    if phone_blocked is not None:
        return phone_blocked[0]

    db_path = current_app.config["DB_PATH"]
    user_record = db.get_auth_user_by_phone(db_path, phone)
    if user_record is None:
        auth.run_dummy_pin_check(pin)
        return jsonify({"error": "Invalid phone number or PIN."}), 401

    lock_remaining = db.get_active_lockout_seconds(user_record.get("locked_until"))
    if lock_remaining > 0:
        resp = jsonify({"error": generic_throttle_msg})
        resp.status_code = 429
        resp.headers["Retry-After"] = str(lock_remaining)
        return resp

    if not auth.verify_pin(user_record["pin_hash"], pin):
        max_attempts = int(
            current_app.config.get("MAX_PIN_ATTEMPTS", auth.DEFAULT_MAX_PIN_ATTEMPTS)
        )
        lockout_seconds = int(
            current_app.config.get("PIN_LOCKOUT_SECONDS", auth.DEFAULT_PIN_LOCKOUT_SECONDS)
        )
        locked, retry_after = db.record_failed_pin_attempt(
            db_path,
            user_record["id"],
            max_attempts=max_attempts,
            lockout_seconds=lockout_seconds,
        )
        if locked:
            resp = jsonify({"error": generic_throttle_msg})
            resp.status_code = 429
            resp.headers["Retry-After"] = str(retry_after)
            return resp
        return jsonify({"error": "Invalid phone number or PIN."}), 401

    if requested_role and user_record["role"] != requested_role:
        return jsonify({"error": "This account is registered with a different role."}), 403

    public_user = {
        "id": user_record["id"],
        "phone": user_record["phone"],
        "role": user_record["role"],
        "name": user_record["name"],
        "identity_code": user_record.get("identity_code", ""),
        "verification_status": user_record.get("verification_status", "registered"),
        "is_demo": False,
        "created_at": user_record["created_at"],
    }
    resp = make_response()
    csrf_token = auth.issue_session_for_user(public_user, resp, reset_failures=True)
    resp.set_data(jsonify({"user": public_user, "csrf_token": csrf_token}).get_data())
    resp.mimetype = "application/json"
    resp.status_code = 200
    return resp


@auth_bp.post("/demo")
@rate_limit("auth_demo", "RATE_LIMIT_AUTH_PER_MIN", 15)
def api_auth_demo() -> Any:
    if not current_app.config.get("DEMO_LOGIN_ENABLED", False):
        return jsonify({"error": "Demo login is disabled."}), 403

    payload, err_resp = parse_json_object()
    if err_resp is not None:
        return err_resp

    role, err_role = auth.validate_role(payload.get("role"))
    if err_role or not role:
        return jsonify({"error": err_role or "Invalid role."}), 400

    demo_user = db.get_demo_user_by_role(current_app.config["DB_PATH"], role)
    if demo_user is None or not demo_user.get("is_demo"):
        return jsonify({"error": "Demo account unavailable."}), 503

    resp = make_response()
    csrf_token = auth.issue_session_for_user(demo_user, resp, reset_failures=False)
    resp.set_data(jsonify({"user": demo_user, "csrf_token": csrf_token}).get_data())
    resp.mimetype = "application/json"
    resp.status_code = 200
    return resp


@auth_bp.post("/logout")
def api_auth_logout() -> Any:
    raw_token = request.cookies.get(auth.SESSION_COOKIE_NAME, "").strip()
    if raw_token:
        db.revoke_session(current_app.config["DB_PATH"], auth.hash_session_token(raw_token))

    resp = make_response(jsonify({"logged_out": True}), 200)
    auth.clear_session_cookie(resp)
    return resp


@auth_bp.get("/me")
def api_auth_me() -> Any:
    demo_enabled = bool(current_app.config.get("DEMO_LOGIN_ENABLED", False))
    user = getattr(g, "current_user", None)
    session_info = getattr(g, "current_session", None)

    if user is not None and session_info is not None:
        return (
            jsonify(
                {
                    "authenticated": True,
                    "user": user,
                    "csrf_token": session_info["csrf_token"],
                    "demo_enabled": demo_enabled,
                }
            ),
            200,
        )

    resp = make_response(
        jsonify(
            {
                "authenticated": False,
                "user": None,
                "csrf_token": None,
                "demo_enabled": demo_enabled,
            }
        ),
        200,
    )
    if getattr(g, "stale_session_cookie", False):
        auth.clear_session_cookie(resp)
    return resp


@connections_bp.get("/lookup")
@rate_limit("conn_lookup", "RATE_LIMIT_LOOKUP_PER_MIN", 30)
def api_lookup_employer() -> Any:
    worker_user, err_resp = auth.require_role("worker")
    if err_resp is not None or worker_user is None:
        return err_resp

    code, err_code = auth.validate_identity_code(request.args.get("code"), prefix="EMP")
    if err_code or not code:
        return jsonify({"error": err_code or "Employer code (EMP-XXXXXXXX) is required."}), 400

    employer = db.lookup_employer_by_code(
        current_app.config["DB_PATH"],
        code,
        is_demo=bool(worker_user.get("is_demo")),
    )
    if employer is None:
        return jsonify({"error": "No employer found with that code."}), 404
    return jsonify({"employer": employer}), 200


@connections_bp.get("")
@rate_limit("read", "RATE_LIMIT_READ_PER_MIN", 120)
def api_list_connections() -> Any:
    user, err_resp = auth.require_auth()
    if err_resp is not None or user is None:
        return err_resp
    items = db.list_connections_for_user(
        current_app.config["DB_PATH"], user["id"], user["role"]
    )
    return jsonify({"connections": items}), 200


@connections_bp.post("/request")
@rate_limit("write", "RATE_LIMIT_WRITE_PER_MIN", 60)
def api_request_connection() -> Any:
    worker_user, err_resp = auth.require_role("worker")
    if err_resp is not None or worker_user is None:
        return err_resp

    payload, json_err = parse_json_object()
    if json_err is not None:
        return json_err

    code, err_code = auth.validate_identity_code(payload.get("employer_code"), prefix="EMP")
    if err_code or not code:
        return jsonify({"error": err_code or "Employer code (EMP-XXXXXXXX) is required."}), 400

    conn_obj, create_err = db.create_connection_request(
        current_app.config["DB_PATH"],
        worker_user["id"],
        code,
        is_demo=bool(worker_user.get("is_demo")),
    )
    if create_err == "not_found":
        return jsonify({"error": "No employer found with that code."}), 404
    if create_err == "already_exists":
        return jsonify({"error": "A pending or approved connection with this employer already exists."}), 409
    return jsonify({"connection": conn_obj}), 201


@connections_bp.post("/<int:conn_id>/respond")
@rate_limit("write", "RATE_LIMIT_WRITE_PER_MIN", 60)
def api_respond_connection(conn_id: int) -> Any:
    emp_user, err_resp = auth.require_role("employer")
    if err_resp is not None or emp_user is None:
        return err_resp

    payload, json_err = parse_json_object()
    if json_err is not None:
        return json_err

    raw_decision = payload.get("decision", "")
    if not isinstance(raw_decision, str) or not raw_decision.strip():
        return jsonify({"error": "Decision ('approved' or 'rejected') is required."}), 400

    decision_map = {
        "approve": "approved",
        "approved": "approved",
        "reject": "rejected",
        "rejected": "rejected",
    }
    decision = decision_map.get(raw_decision.strip().lower(), "")
    if not decision:
        return jsonify({"error": "Decision must be 'approved' or 'rejected'."}), 400

    conn_obj, resp_err = db.respond_to_connection(
        current_app.config["DB_PATH"],
        conn_id,
        emp_user["id"],
        decision,
    )
    if resp_err == "not_found":
        return jsonify({"error": "Connection request not found."}), 404
    if resp_err == "forbidden":
        return jsonify({"error": "You can only respond to your own connection requests."}), 403
    if resp_err == "invalid_state":
        return jsonify({"error": "Connection request has already been processed."}), 409
    if resp_err:
        return jsonify({"error": "Invalid decision."}), 400
    return jsonify({"connection": conn_obj}), 200


@connections_bp.post("/<int:conn_id>/disconnect")
@rate_limit("write", "RATE_LIMIT_WRITE_PER_MIN", 60)
def api_disconnect_connection(conn_id: int) -> Any:
    user, err_resp = auth.require_auth()
    if err_resp is not None or user is None:
        return err_resp

    conn_obj, disc_err = db.disconnect_connection(
        current_app.config["DB_PATH"],
        conn_id,
        user["id"],
    )
    if disc_err == "not_found":
        return jsonify({"error": "Connection not found."}), 404
    if disc_err == "forbidden":
        return jsonify({"error": "You can only disconnect your own connections."}), 403
    if disc_err == "invalid_state":
        return jsonify({"error": "Connection is already closed."}), 409
    return jsonify({"connection": conn_obj}), 200
