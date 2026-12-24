"""Unit and regression tests for SQLite hardening and versioned migrations."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import glob
import os
import re
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import db


def test_init_db_enables_wal_and_foreign_keys_and_migrations(tmp_path):
    db_file = str(tmp_path / "dihadi.db")
    db.init_db(db_file)

    conn = db.get_connection(db_file)
    try:
        journal = conn.execute("PRAGMA journal_mode").fetchone()[0]
        fk = conn.execute("PRAGMA foreign_keys").fetchone()[0]
        assert str(journal).lower() == "wal"
        assert fk == 1

        versions = [
            r["version"]
            for r in conn.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()
        ]
        assert versions == [1, 2, 3, 4, 5]

        audit_cols = {r["name"] for r in conn.execute("PRAGMA table_info(audit_logs)").fetchall()}
        assert {"id", "actor_user_id", "actor_role", "action", "entity_type", "entity_id", "details_json"} <= audit_cols

        cols = {r["name"] for r in conn.execute("PRAGMA table_info(entries)").fetchall()}
        assert {
            "id", "employer", "hours", "amount", "skill", "transcript", "status", "day",
            "created_at", "updated_at", "worker_id", "employer_id", "connection_id",
            "employer_code", "worker_name", "work_description", "payment_amount", "is_demo",
        } <= cols

        user_cols = {r["name"] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
        assert {
            "id", "phone", "role", "name", "pin_hash", "identity_code",
            "verification_status", "is_demo", "failed_attempts", "locked_until",
        } <= user_cols

        conn_cols = {r["name"] for r in conn.execute("PRAGMA table_info(connections)").fetchall()}
        assert {
            "id", "worker_id", "employer_id", "status", "requested_by",
            "reviewed_by", "disconnected_by", "created_at", "reviewed_at", "disconnected_at",
        } <= conn_cols

        session_cols = {r["name"] for r in conn.execute("PRAGMA table_info(sessions)").fetchall()}
        assert {"token_hash", "user_id", "csrf_token", "expires_at", "revoked_at"} <= session_cols
    finally:
        conn.close()

    assert db.get_schema_version(db_file) == len(db.MIGRATIONS)
    health = db.check_db_health(db_file)
    assert health == {"ok": True, "schema_version": len(db.MIGRATIONS)}


def test_migrations_are_idempotent_and_upgrade_legacy_db(tmp_path):
    db_file = str(tmp_path / "legacy.db")

    # Simulate an older prototype DB before schema_migrations existed
    raw = sqlite3.connect(db_file)
    try:
        raw.execute(
            """
            CREATE TABLE entries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                employer TEXT NOT NULL,
                hours REAL NOT NULL,
                amount REAL NOT NULL,
                skill TEXT NOT NULL DEFAULT '',
                transcript TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending',
                day TEXT NOT NULL
            )
            """
        )
        raw.execute("CREATE TABLE app_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        raw.execute(
            "INSERT INTO entries (employer, hours, amount, skill, transcript, status, day) "
            "VALUES ('Patel', 8, 750, 'mason', 'Legacy entry', 'confirmed', '2026-10-01')"
        )
        raw.execute("INSERT INTO app_meta (key, value) VALUES ('seeded', '1')")
        raw.commit()
    finally:
        raw.close()

    db.init_db(db_file)
    db.init_db(db_file)  # Second run must be a no-op

    entries = db.list_entries(db_file)
    assert len(entries) == 1
    assert entries[0]["employer"] == "Patel"
    assert entries[0]["amount"] == 750
    assert db.get_schema_version(db_file) == len(db.MIGRATIONS)


def test_create_entry_if_not_duplicate_atomic(tmp_path):
    db_file = str(tmp_path / "atomic.db")
    db.init_db(db_file)

    entry, is_dup = db.create_entry_if_not_duplicate(
        db_file, employer="Rao", hours=8, amount=700, day="2026-12-01", force=False
    )
    assert is_dup is False
    assert entry is not None
    assert entry["employer"] == "Rao"

    entry_dup, is_dup_2 = db.create_entry_if_not_duplicate(
        db_file, employer="rao", hours=4, amount=350, day="2026-12-01", force=False
    )
    assert is_dup_2 is True
    assert entry_dup is None

    entry_forced, is_dup_3 = db.create_entry_if_not_duplicate(
        db_file, employer="Rao", hours=4, amount=350, day="2026-12-01", force=True
    )
    assert is_dup_3 is False
    assert entry_forced is not None


def test_user_creation_demo_isolation_and_concurrent_failed_attempts(tmp_path):
    db_file = str(tmp_path / "auth.db")
    db.init_db(db_file)

    # Synthetic demo accounts are seeded and isolated from real phone lookups
    demo_worker = db.get_demo_user_by_role(db_file, "worker")
    demo_emp = db.get_demo_user_by_role(db_file, "employer")
    assert demo_worker is not None and demo_worker["is_demo"] is True
    assert demo_emp is not None and demo_emp["is_demo"] is True
    assert db.get_auth_user_by_phone(db_file, demo_worker["phone"]) is None

    user, dup = db.create_user(db_file, "9876543210", "worker", "Kiran", "hash-1")
    assert dup is False
    assert user is not None

    dup_user, dup2 = db.create_user(db_file, "9876543210", "employer", "Other", "hash-2")
    assert dup2 is True
    assert dup_user is None

    # Concurrent failed attempts must increment atomically and lock at threshold=5
    t0 = datetime(2026, 12, 13, 12, 0, 0, tzinfo=timezone.utc)
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(
            pool.map(
                lambda _: db.record_failed_pin_attempt(
                    db_file, user["id"], max_attempts=5, lockout_seconds=300, now_dt=t0
                ),
                range(6),
            )
        )

    assert any(locked for locked, _ in results)
    auth_row = db.get_auth_user_by_phone(db_file, "9876543210")
    assert auth_row is not None
    assert auth_row["failed_attempts"] == 5
    assert db.get_active_lockout_seconds(auth_row["locked_until"], now_dt=t0) > 0

    # After lockout expires, a new attempt resets the window cleanly (no permanent DoS)
    t_after = t0 + timedelta(seconds=301)
    assert db.get_active_lockout_seconds(auth_row["locked_until"], now_dt=t_after) == 0
    locked_again, _ = db.record_failed_pin_attempt(
        db_file, user["id"], max_attempts=5, lockout_seconds=300, now_dt=t_after
    )
    assert locked_again is False
    refreshed = db.get_auth_user_by_phone(db_file, "9876543210")
    assert refreshed is not None
    assert refreshed["failed_attempts"] == 1
    assert refreshed["locked_until"] is None


def test_session_rotation_and_expiration(tmp_path):
    db_file = str(tmp_path / "sessions.db")
    db.init_db(db_file)

    user, _ = db.create_user(db_file, "9123456789", "employer", "Mehta", "hash-1")
    assert user is not None

    now = datetime(2026, 12, 13, 12, 0, 0, tzinfo=timezone.utc)
    exp_future = (now + timedelta(hours=1)).isoformat()
    db.create_session_for_user(db_file, user["id"], "tok-hash-1", "csrf-1", exp_future)
    assert db.get_active_session(db_file, "tok-hash-1", now_dt=now) is not None

    # Rotating revokes tok-hash-1 and activates tok-hash-2
    db.create_session_for_user(
        db_file,
        user["id"],
        "tok-hash-2",
        "csrf-2",
        exp_future,
        previous_token_hash="tok-hash-1",
        reset_failures=True,
    )
    assert db.get_active_session(db_file, "tok-hash-1", now_dt=now) is None
    active = db.get_active_session(db_file, "tok-hash-2", now_dt=now)
    assert active is not None
    assert active["session"]["csrf_token"] == "csrf-2"

    # Past expiration invalidates session
    assert db.get_active_session(db_file, "tok-hash-2", now_dt=now + timedelta(hours=2)) is None


def test_pre_migration_backup_preserves_seeded_demo_and_upgrades_v3_db(tmp_path):
    db_file = str(tmp_path / "v3_prod.db")

    # Build a realistic v3 database containing seeded demo rows, a custom unowned entry, and v3 users
    raw = sqlite3.connect(db_file)
    raw.row_factory = sqlite3.Row
    try:
        db._migration_001_initial_tables(raw)
        db._migration_002_indexes_and_timestamps(raw)
        db._migration_003_auth_users_and_sessions(raw)
        raw.execute(
            """
            CREATE TABLE schema_migrations (
                version INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                applied_at TEXT NOT NULL
            )
            """
        )
        for v, name in [(1, "initial_tables"), (2, "indexes_and_timestamps"), (3, "auth_users_and_sessions")]:
            raw.execute(
                "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, '2026-12-01T00:00:00+00:00')",
                (v, name),
            )
        raw.execute("INSERT INTO app_meta (key, value) VALUES ('seeded', '1')")
        raw.execute("INSERT INTO app_meta (key, value) VALUES ('auth_demo_seeded', '1')")
        raw.execute(
            "INSERT INTO entries (employer, hours, amount, skill, transcript, status, day) "
            "VALUES ('Gupta', 8, 700, 'painter', 'Worked 8 hours for Gupta as a painter, 700 rupees', 'pending', '2026-12-10')"
        )
        raw.execute(
            "INSERT INTO entries (employer, hours, amount, skill, transcript, status, day) "
            "VALUES ('CustomOld', 5, 450, 'mason', 'Old pre-ownership record', 'confirmed', '2026-12-09')"
        )
        raw.execute(
            "INSERT INTO users (phone, role, name, pin_hash, is_demo) VALUES ('9876500001', 'worker', 'OldWorker', 'scrypt:abc', 0)"
        )
        raw.execute(
            "INSERT INTO users (phone, role, name, pin_hash, is_demo) VALUES ('9876500002', 'employer', 'OldEmployer', 'scrypt:def', 0)"
        )
        raw.commit()
    finally:
        raw.close()

    db.init_db(db_file)

    # Backup file must have been created before applying Migration 4
    backups = glob.glob(f"{db_file}.bak-v3-*.db")
    assert len(backups) == 1
    bak_conn = sqlite3.connect(backups[0])
    try:
        bak_versions = [r[0] for r in bak_conn.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()]
        assert bak_versions == [1, 2, 3]
    finally:
        bak_conn.close()

    # Re-running init_db must be idempotent and NOT create duplicate backups
    db.init_db(db_file)
    assert len(glob.glob(f"{db_file}.bak-v*.db")) == 1

    # Verify seeded demo row kept original values & is_demo=1, while CustomOld was NOT deleted or reassigned
    with db._open_db(db_file) as conn:
        gupta = conn.execute("SELECT * FROM entries WHERE employer = 'Gupta'").fetchone()
        custom = conn.execute("SELECT * FROM entries WHERE employer = 'CustomOld'").fetchone()
        assert gupta["hours"] == 8 and gupta["amount"] == 700 and gupta["is_demo"] == 1
        assert custom["hours"] == 5 and custom["amount"] == 450
        assert custom["is_demo"] == 0 and custom["worker_id"] is None and custom["employer_id"] is None

        w = conn.execute("SELECT identity_code, verification_status FROM users WHERE phone = '9876500001'").fetchone()
        e = conn.execute("SELECT identity_code, verification_status FROM users WHERE phone = '9876500002'").fetchone()
        assert re.fullmatch(r"WRK-[A-Z0-9]{8}", w["identity_code"])
        assert re.fullmatch(r"EMP-[A-Z0-9]{8}", e["identity_code"])
        assert w["verification_status"] == "registered"
        assert e["verification_status"] == "registered"

    # Guest scoped reads must see ONLY Gupta (is_demo=1), never CustomOld
    guest_entries = db.list_entries_scoped(db_file, user=None)
    assert [e["employer"] for e in guest_entries] == ["Gupta"]


def test_identity_code_format_and_uniqueness_constraint(tmp_path):
    db_file = str(tmp_path / "codes.db")
    db.init_db(db_file)

    w1, _ = db.create_user(db_file, "9800000011", "worker", "W1", "h1")
    w2, _ = db.create_user(db_file, "9800000012", "worker", "W2", "h2")
    e1, _ = db.create_user(db_file, "9800000013", "employer", "E1", "h3")
    assert w1 and w2 and e1

    assert re.fullmatch(r"WRK-[23456789ABCDEFGHJKLMNPQRSTUVWXYZ]{8}", w1["identity_code"])
    assert re.fullmatch(r"WRK-[23456789ABCDEFGHJKLMNPQRSTUVWXYZ]{8}", w2["identity_code"])
    assert re.fullmatch(r"EMP-[23456789ABCDEFGHJKLMNPQRSTUVWXYZ]{8}", e1["identity_code"])
    assert w1["identity_code"] != w2["identity_code"]
    assert w1["verification_status"] == "registered"

    # Database uniqueness constraint prevents duplicate identity codes
    with db._open_db(db_file) as conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO users (phone, role, name, pin_hash, identity_code, verification_status)
                VALUES ('9800000099', 'worker', 'DupCode', 'h', ?, 'registered')
                """,
                (w1["identity_code"],),
            )


def test_connections_disconnection_historical_policy_and_scoped_rbac(tmp_path):
    db_file = str(tmp_path / "rbac.db")
    db.init_db(db_file)

    w1, _ = db.create_user(db_file, "9810000001", "worker", "Raju", "h1")
    w2, _ = db.create_user(db_file, "9810000002", "worker", "Sita", "h2")
    arun1, _ = db.create_user(db_file, "9810000003", "employer", "Arun", "h3")
    arun2, _ = db.create_user(db_file, "9810000004", "employer", "Arun", "h4")
    assert w1 and w2 and arun1 and arun2

    # Unlinked employer resolution returns none
    assert db.resolve_approved_employers(db_file, w1["id"], "Arun")["status"] == "none"

    # Worker cannot create entry before connection is approved
    no_link_entry, err = db.create_scoped_entry(
        db_file, w1, arun1["identity_code"], hours=8, amount=700, day="2026-12-10"
    )
    assert no_link_entry is None and err == "not_linked"

    # Request and approve connection with Arun #1
    c1, cerr = db.create_connection_request(db_file, w1["id"], arun1["identity_code"])
    assert cerr is None and c1 is not None and c1["status"] == "pending"

    # Duplicate pending request blocked
    c1_dup, cerr_dup = db.create_connection_request(db_file, w1["id"], arun1["identity_code"])
    assert c1_dup is None and cerr_dup == "already_exists"

    # Unrelated employer cannot respond to c1
    _, resp_err = db.respond_to_connection(db_file, c1["id"], arun2["id"], "approved")
    assert resp_err == "forbidden"

    c1_approved, resp_err_ok = db.respond_to_connection(db_file, c1["id"], arun1["id"], "approved")
    assert resp_err_ok is None and c1_approved["status"] == "approved"

    # Single Arun resolved -> 'single'
    res_one = db.resolve_approved_employers(db_file, w1["id"], "Arun")
    assert res_one["status"] == "single"
    assert res_one["matches"][0]["identity_code"] == arun1["identity_code"]

    # Link second employer also named "Arun" -> resolution returns 'multiple' with distinct codes
    c2, _ = db.create_connection_request(db_file, w1["id"], arun2["identity_code"])
    db.respond_to_connection(db_file, c2["id"], arun2["id"], "approved")
    res_multi = db.resolve_approved_employers(db_file, w1["id"], "Arun")
    assert res_multi["status"] == "multiple"
    assert {m["identity_code"] for m in res_multi["matches"]} == {arun1["identity_code"], arun2["identity_code"]}

    # Worker logs entry for Arun #1
    e1, e_err = db.create_scoped_entry(
        db_file,
        w1,
        arun1["identity_code"],
        hours=8,
        amount=800,
        skill="painter",
        work_description="Wall painting",
        day="2026-12-11",
    )
    assert e_err is None and e1 is not None
    assert e1["employer_code"] == arun1["identity_code"]
    assert e1["worker_name"] == "Raju"

    # Worker cannot confirm own entry; other worker cannot update it; unrelated employer arun2 cannot see/confirm it
    _, msg_self, code_self = db.update_scoped_entry_status(db_file, e1["id"], w1, "confirmed")
    assert code_self == 403 and "cannot confirm" in msg_self.lower()

    _, _, code_other_w = db.update_scoped_entry_status(db_file, e1["id"], w2, "pending")
    assert code_other_w == 403

    assert db.list_entries_scoped(db_file, arun2) == []
    _, _, code_other_emp = db.update_scoped_entry_status(db_file, e1["id"], arun2, "confirmed")
    assert code_other_emp == 403

    # Arun #1 confirms and marks paid
    e1_conf, _, code_conf = db.update_scoped_entry_status(db_file, e1["id"], arun1, "confirmed")
    assert code_conf == 200 and e1_conf["status"] == "confirmed"

    # Worker disconnects c1 (Historical Access Policy verification)
    c1_disc, disc_err = db.disconnect_connection(db_file, c1["id"], w1["id"])
    assert disc_err is None and c1_disc["status"] == "disconnected"

    # Preserved historical connection and historical entry remain intact
    hist_conns = db.list_connections_for_user(db_file, w1["id"], "worker")
    assert any(c["id"] == c1["id"] and c["status"] == "disconnected" for c in hist_conns)
    assert len(db.list_entries_scoped(db_file, w1)) == 1  # Worker retains own historical record

    # Disconnected employer loses active access to entries and cannot mutate past entries
    assert db.list_entries_scoped(db_file, arun1) == []
    _, _, code_after_disc = db.update_scoped_entry_status(db_file, e1["id"], arun1, "paid", payment_amount=800)
    assert code_after_disc == 403

    # Worker cannot log new entries for disconnected employer
    new_after_disc, new_err = db.create_scoped_entry(
        db_file, w1, arun1["identity_code"], hours=8, amount=800, day="2026-12-12"
    )
    assert new_after_disc is None and new_err == "not_linked"

    # Reconnecting creates a new connection row while preserving the disconnected historical row
    c1_re, re_err = db.create_connection_request(db_file, w1["id"], arun1["identity_code"])
    assert re_err is None and c1_re["id"] != c1["id"]
    assert len(db.list_connections_for_user(db_file, w1["id"], "worker")) == 3


