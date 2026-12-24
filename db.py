"""SQLite storage, seeding, and entry operations for Dihadi."""

from __future__ import annotations

import contextlib
import json
import math
import os
import secrets
import sqlite3
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable

ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    "pending": {"confirmed", "disputed"},
    "disputed": {"pending"},
    "confirmed": {"paid"},
    "paid": set(),
}

VALID_STATUSES = {"pending", "confirmed", "disputed", "paid"}
VALID_ROLES = {"worker", "employer"}
VALID_CONNECTION_STATUSES = {"pending", "approved", "rejected", "disconnected"}
VALID_VERIFICATION_STATUSES = {"registered", "phone_verified", "identity_verified"}

_IDENTITY_CODE_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
_IDENTITY_CODE_LEN = 8


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def get_default_db_path() -> str:
    """Return the configured DB_PATH or a local SQLite path."""
    env_path = os.environ.get("DB_PATH", "").strip()
    if env_path:
        return env_path
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "dihadi.db")


def get_connection(db_path: str) -> sqlite3.Connection:
    """Open a SQLite connection with WAL mode, foreign keys, and row factory enabled."""
    if db_path != ":memory:":
        parent = os.path.dirname(os.path.abspath(db_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    if db_path != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
    return conn


def _migration_001_initial_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS entries (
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
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS app_meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
        """
    )


def _migration_002_indexes_and_timestamps(conn: sqlite3.Connection) -> None:
    existing_cols = {
        row["name"]
        for row in conn.execute("PRAGMA table_info(entries)").fetchall()
    }
    if "created_at" not in existing_cols:
        conn.execute("ALTER TABLE entries ADD COLUMN created_at TEXT NOT NULL DEFAULT ''")
    if "updated_at" not in existing_cols:
        conn.execute("ALTER TABLE entries ADD COLUMN updated_at TEXT NOT NULL DEFAULT ''")

    conn.execute("CREATE INDEX IF NOT EXISTS idx_entries_day_id ON entries (day DESC, id DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_entries_employer_day ON entries (LOWER(employer), day)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_entries_status ON entries (status)")


_SEEDED_DEMO_SIGNATURES = (
    ("Gupta", "Worked 8 hours for Gupta as a painter, 700 rupees"),
    ("Sharma", "Worked 8 hours for Sharma as a painter, 600 rupees"),
    ("Verma", "Worked 6 hours for Verma as a labourer, 500 rupees"),
)


def _generate_candidate_code(role: str) -> str:
    prefix = "WRK" if role == "worker" else "EMP"
    suffix = "".join(secrets.choice(_IDENTITY_CODE_ALPHABET) for _ in range(_IDENTITY_CODE_LEN))
    return f"{prefix}-{suffix}"


def generate_unique_identity_code(conn: sqlite3.Connection, role: str) -> str:
    """Generate a server-side unique WRK-XXXXXXXX or EMP-XXXXXXXX code."""
    clean_role = (role or "").strip().lower()
    if clean_role not in VALID_ROLES:
        raise ValueError(f"Invalid role '{role}'.")
    for _ in range(32):
        candidate = _generate_candidate_code(clean_role)
        exists = conn.execute(
            "SELECT 1 FROM users WHERE identity_code = ? LIMIT 1",
            (candidate,),
        ).fetchone()
        if exists is None:
            return candidate
    raise RuntimeError("Could not allocate a unique identity code.")


def _migration_003_auth_users_and_sessions(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            phone TEXT NOT NULL UNIQUE,
            role TEXT NOT NULL CHECK (role IN ('worker', 'employer')),
            name TEXT NOT NULL,
            pin_hash TEXT NOT NULL,
            is_demo INTEGER NOT NULL DEFAULT 0 CHECK (is_demo IN (0, 1)),
            failed_attempts INTEGER NOT NULL DEFAULT 0,
            locked_until TEXT,
            created_at TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT ''
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_users_role_demo ON users (role, is_demo)")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sessions (
            token_hash TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            csrf_token TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            revoked_at TEXT,
            created_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_sessions_user_id ON sessions (user_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_sessions_expires_at ON sessions (expires_at)")


def _migration_004_identity_codes_connections_ownership(conn: sqlite3.Connection) -> None:
    user_cols = {
        row["name"]
        for row in conn.execute("PRAGMA table_info(users)").fetchall()
    }
    if "identity_code" not in user_cols:
        conn.execute("ALTER TABLE users ADD COLUMN identity_code TEXT")
    if "verification_status" not in user_cols:
        conn.execute(
            "ALTER TABLE users ADD COLUMN verification_status TEXT NOT NULL DEFAULT 'registered'"
        )

    rows_needing_code = conn.execute(
        "SELECT id, role FROM users WHERE identity_code IS NULL OR identity_code = ''"
    ).fetchall()
    for row in rows_needing_code:
        code = generate_unique_identity_code(conn, row["role"])
        conn.execute(
            "UPDATE users SET identity_code = ? WHERE id = ?",
            (code, row["id"]),
        )
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_users_identity_code ON users (identity_code)"
    )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS connections (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            worker_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            employer_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'approved', 'rejected', 'disconnected')),
            requested_by INTEGER NOT NULL REFERENCES users(id),
            reviewed_by INTEGER REFERENCES users(id),
            disconnected_by INTEGER REFERENCES users(id),
            created_at TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT '',
            reviewed_at TEXT,
            disconnected_at TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS idx_connections_active_pair
        ON connections (worker_id, employer_id)
        WHERE status IN ('pending', 'approved')
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_connections_worker_status ON connections (worker_id, status)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_connections_employer_status ON connections (employer_id, status)"
    )

    entry_cols = {
        row["name"]
        for row in conn.execute("PRAGMA table_info(entries)").fetchall()
    }
    if "worker_id" not in entry_cols:
        conn.execute("ALTER TABLE entries ADD COLUMN worker_id INTEGER REFERENCES users(id) ON DELETE SET NULL")
    if "employer_id" not in entry_cols:
        conn.execute("ALTER TABLE entries ADD COLUMN employer_id INTEGER REFERENCES users(id) ON DELETE SET NULL")
    if "connection_id" not in entry_cols:
        conn.execute("ALTER TABLE entries ADD COLUMN connection_id INTEGER REFERENCES connections(id) ON DELETE SET NULL")
    if "employer_code" not in entry_cols:
        conn.execute("ALTER TABLE entries ADD COLUMN employer_code TEXT NOT NULL DEFAULT ''")
    if "worker_name" not in entry_cols:
        conn.execute("ALTER TABLE entries ADD COLUMN worker_name TEXT NOT NULL DEFAULT ''")
    if "work_description" not in entry_cols:
        conn.execute("ALTER TABLE entries ADD COLUMN work_description TEXT NOT NULL DEFAULT ''")
    if "payment_amount" not in entry_cols:
        conn.execute("ALTER TABLE entries ADD COLUMN payment_amount REAL")
    if "is_demo" not in entry_cols:
        conn.execute("ALTER TABLE entries ADD COLUMN is_demo INTEGER NOT NULL DEFAULT 0")

    # Tag only the explicitly seeded demo entries without altering their original values
    # or silently reassigning any other pre-existing rows.
    for emp_name, demo_transcript in _SEEDED_DEMO_SIGNATURES:
        conn.execute(
            """
            UPDATE entries
            SET is_demo = 1
            WHERE employer = ? AND transcript = ? AND worker_id IS NULL AND employer_id IS NULL
            """,
            (emp_name, demo_transcript),
        )

    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_entries_worker_day ON entries (worker_id, day DESC, id DESC)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_entries_employer_status ON entries (employer_id, status)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_entries_demo_day ON entries (is_demo, day DESC, id DESC)"
    )


def _migration_005_audit_logs(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS audit_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            actor_user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
            actor_role TEXT NOT NULL,
            actor_code TEXT NOT NULL DEFAULT '',
            action TEXT NOT NULL,
            entity_type TEXT NOT NULL CHECK (entity_type IN ('entry', 'connection')),
            entity_id INTEGER NOT NULL,
            details_json TEXT NOT NULL DEFAULT '{}',
            is_demo INTEGER NOT NULL DEFAULT 0 CHECK (is_demo IN (0, 1)),
            created_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_audit_entity ON audit_logs (entity_type, entity_id, id DESC)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_audit_actor ON audit_logs (actor_user_id, id DESC)"
    )


MIGRATIONS: list[tuple[int, str, Callable[[sqlite3.Connection], None]]] = [
    (1, "initial_tables", _migration_001_initial_tables),
    (2, "indexes_and_timestamps", _migration_002_indexes_and_timestamps),
    (3, "auth_users_and_sessions", _migration_003_auth_users_and_sessions),
    (4, "identity_codes_connections_ownership", _migration_004_identity_codes_connections_ownership),
    (5, "audit_logs", _migration_005_audit_logs),
]


def run_migrations(conn: sqlite3.Connection) -> int:
    """Apply any pending versioned migrations inside a transaction and return latest version."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            applied_at TEXT NOT NULL
        )
        """
    )
    applied_rows = conn.execute("SELECT version FROM schema_migrations").fetchall()
    applied = {int(row["version"]) for row in applied_rows}

    for version, name, migrate_fn in MIGRATIONS:
        if version in applied:
            continue
        migrate_fn(conn)
        conn.execute(
            "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
            (version, name, _utc_now_iso()),
        )

    row = conn.execute("SELECT COALESCE(MAX(version), 0) AS version FROM schema_migrations").fetchone()
    return int(row["version"])


def _open_db(db_path: str):
    """Context manager that opens, commits/rolls back, and closes a SQLite connection."""
    return contextlib.closing(get_connection(db_path))


def get_schema_version(db_path: str) -> int:
    """Return the highest applied schema migration version."""
    with _open_db(db_path) as conn:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_migrations'"
        ).fetchone()
        if not exists:
            return 0
        row = conn.execute("SELECT COALESCE(MAX(version), 0) AS version FROM schema_migrations").fetchone()
        return int(row["version"])


def check_db_health(db_path: str) -> dict[str, Any]:
    """Verify database readability and report applied migration version."""
    with _open_db(db_path) as conn:
        conn.execute("SELECT 1").fetchone()
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_migrations'"
        ).fetchone()
        version = 0
        if exists:
            row = conn.execute("SELECT COALESCE(MAX(version), 0) AS version FROM schema_migrations").fetchone()
            version = int(row["version"])
    return {"ok": True, "schema_version": version}


def _has_pending_migrations(db_path: str) -> tuple[bool, int]:
    """Return (has_pending, current_version) for an existing file database."""
    conn = sqlite3.connect(db_path, timeout=10.0)
    conn.row_factory = sqlite3.Row
    try:
        tables = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        if not tables:
            return False, 0
        if "schema_migrations" not in tables:
            return True, 0
        applied = {
            int(row["version"])
            for row in conn.execute("SELECT version FROM schema_migrations").fetchall()
        }
        current = max(applied) if applied else 0
        target_versions = {v for v, _, _ in MIGRATIONS}
        return bool(target_versions - applied), current
    finally:
        conn.close()


def backup_database_before_migration(db_path: str) -> str | None:
    """Create a consistent SQLite backup copy before applying pending migrations."""
    if db_path == ":memory:" or not os.path.exists(db_path) or os.path.getsize(db_path) == 0:
        return None
    has_pending, current_version = _has_pending_migrations(db_path)
    if not has_pending:
        return None

    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup_path = f"{db_path}.bak-v{current_version}-{ts}.db"
    if os.path.exists(backup_path):
        backup_path = f"{db_path}.bak-v{current_version}-{ts}-{secrets.token_hex(2)}.db"

    src = sqlite3.connect(db_path, timeout=10.0)
    dst = sqlite3.connect(backup_path, timeout=10.0)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return backup_path


def init_db(db_path: str) -> None:
    """Back up existing DB if migrating, run migrations, and seed demo data on first launch."""
    backup_database_before_migration(db_path)
    with _open_db(db_path) as conn:
        run_migrations(conn)

        seeded = conn.execute(
            "SELECT value FROM app_meta WHERE key = 'seeded'"
        ).fetchone()
        if not seeded:
            today = date.today()
            now_iso = _utc_now_iso()
            demo_rows = [
                (
                    "Gupta",
                    8,
                    700,
                    "painter",
                    "Worked 8 hours for Gupta as a painter, 700 rupees",
                    "pending",
                    today.isoformat(),
                    1,
                    now_iso,
                    now_iso,
                ),
                (
                    "Sharma",
                    8,
                    600,
                    "painter",
                    "Worked 8 hours for Sharma as a painter, 600 rupees",
                    "confirmed",
                    (today - timedelta(days=1)).isoformat(),
                    1,
                    now_iso,
                    now_iso,
                ),
                (
                    "Verma",
                    6,
                    500,
                    "labourer",
                    "Worked 6 hours for Verma as a labourer, 500 rupees",
                    "paid",
                    (today - timedelta(days=2)).isoformat(),
                    1,
                    now_iso,
                    now_iso,
                ),
            ]
            conn.executemany(
                """
                INSERT INTO entries (employer, hours, amount, skill, transcript, status, day, is_demo, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                demo_rows,
            )
            conn.execute(
                "INSERT INTO app_meta (key, value) VALUES ('seeded', '1')"
            )

        demo_seeded = conn.execute(
            "SELECT value FROM app_meta WHERE key = 'auth_demo_seeded'"
        ).fetchone()
        if not demo_seeded:
            now_iso = _utc_now_iso()
            demo_users = [
                (
                    "demo-worker-01",
                    "worker",
                    "Ramesh (Demo)",
                    f"!demo-disabled!{secrets.token_hex(16)}",
                    generate_unique_identity_code(conn, "worker"),
                    "registered",
                    1,
                    now_iso,
                    now_iso,
                ),
                (
                    "demo-employer-01",
                    "employer",
                    "Sharma (Demo)",
                    f"!demo-disabled!{secrets.token_hex(16)}",
                    generate_unique_identity_code(conn, "employer"),
                    "registered",
                    1,
                    now_iso,
                    now_iso,
                ),
            ]
            conn.executemany(
                """
                INSERT OR IGNORE INTO users (
                    phone, role, name, pin_hash, identity_code, verification_status, is_demo, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                demo_users,
            )
            conn.execute(
                "INSERT INTO app_meta (key, value) VALUES ('auth_demo_seeded', '1')"
            )
        conn.commit()


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    keys = set(row.keys())
    data: dict[str, Any] = {
        "id": row["id"],
        "employer": row["employer"],
        "hours": int(row["hours"]) if float(row["hours"]).is_integer() else round(float(row["hours"]), 2),
        "amount": int(row["amount"]) if float(row["amount"]).is_integer() else round(float(row["amount"]), 2),
        "skill": row["skill"],
        "transcript": row["transcript"],
        "status": row["status"],
        "day": row["day"],
    }
    if "employer_code" in keys:
        data["employer_code"] = row["employer_code"] or ""
    if "worker_name" in keys:
        data["worker_name"] = row["worker_name"] or ""
    if "work_description" in keys:
        data["work_description"] = row["work_description"] or ""
    if "payment_amount" in keys and row["payment_amount"] is not None:
        pay = float(row["payment_amount"])
        data["payment_amount"] = int(pay) if pay.is_integer() else round(pay, 2)
    elif "payment_amount" in keys:
        data["payment_amount"] = None
    if "is_demo" in keys:
        data["is_demo"] = bool(row["is_demo"])
    return data


def list_entries(db_path: str, employer: str | None = None) -> list[dict[str, Any]]:
    """Return entries ordered newest first, optionally filtered by employer."""
    with _open_db(db_path) as conn:
        if employer and employer.strip():
            rows = conn.execute(
                """
                SELECT id, employer, hours, amount, skill, transcript, status, day
                FROM entries
                WHERE LOWER(employer) = LOWER(?)
                ORDER BY day DESC, id DESC
                """,
                (employer.strip(),),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT id, employer, hours, amount, skill, transcript, status, day
                FROM entries
                ORDER BY day DESC, id DESC
                """
            ).fetchall()
    return [_row_to_dict(r) for r in rows]


def has_duplicate_entry(db_path: str, employer: str, day: str) -> bool:
    """Check whether an entry already exists for the same employer on the same day."""
    with _open_db(db_path) as conn:
        row = conn.execute(
            """
            SELECT 1 FROM entries
            WHERE LOWER(employer) = LOWER(?) AND day = ?
            LIMIT 1
            """,
            (employer.strip(), day),
        ).fetchone()
    return row is not None


def create_entry(
    db_path: str,
    employer: str,
    hours: float,
    amount: float,
    skill: str = "",
    transcript: str = "",
    day: str | None = None,
) -> dict[str, Any]:
    """Insert a new pending work entry and return it."""
    entry_day = day or date.today().isoformat()
    clean_transcript = (transcript or "")[:500]
    clean_skill = (skill or "").strip().lower()
    now_iso = _utc_now_iso()
    with _open_db(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO entries (employer, hours, amount, skill, transcript, status, day, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, 'pending', ?, ?, ?)
            """,
            (employer.strip(), hours, amount, clean_skill, clean_transcript, entry_day, now_iso, now_iso),
        )
        entry_id = int(cur.lastrowid)
        _record_audit_in_tx(
            conn,
            actor_user_id=int(worker_user["id"]),
            actor_role="worker",
            actor_code=worker_user.get("identity_code", ""),
            action="entry_created",
            entity_type="entry",
            entity_id=entry_id,
            details={
                "employer_code": resolved_code,
                "hours": hours,
                "amount": amount,
                "day": entry_day,
            },
            is_demo=is_demo_val,
            created_at=now_iso,
        )
        conn.commit()
        row = conn.execute(
            """
            SELECT id, employer, hours, amount, skill, transcript, status, day
            FROM entries WHERE id = ?
            """,
            (entry_id,),
        ).fetchone()
    return _row_to_dict(row)


def create_entry_if_not_duplicate(
    db_path: str,
    employer: str,
    hours: float,
    amount: float,
    skill: str = "",
    transcript: str = "",
    day: str | None = None,
    force: bool = False,
) -> tuple[dict[str, Any] | None, bool]:
    """Atomically check for a same-day duplicate and insert a pending entry.

    Returns (entry_dict, is_duplicate).
    """
    entry_day = day or date.today().isoformat()
    clean_employer = employer.strip()
    clean_transcript = (transcript or "")[:500]
    clean_skill = (skill or "").strip().lower()
    now_iso = _utc_now_iso()

    conn = get_connection(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        if not force:
            dup = conn.execute(
                """
                SELECT 1 FROM entries
                WHERE LOWER(employer) = LOWER(?) AND day = ?
                LIMIT 1
                """,
                (clean_employer, entry_day),
            ).fetchone()
            if dup is not None:
                conn.rollback()
                return None, True

        cur = conn.execute(
            """
            INSERT INTO entries (employer, hours, amount, skill, transcript, status, day, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, 'pending', ?, ?, ?)
            """,
            (clean_employer, hours, amount, clean_skill, clean_transcript, entry_day, now_iso, now_iso),
        )
        entry_id = cur.lastrowid
        conn.commit()
        row = conn.execute(
            """
            SELECT id, employer, hours, amount, skill, transcript, status, day
            FROM entries WHERE id = ?
            """,
            (entry_id,),
        ).fetchone()
        return _row_to_dict(row), False
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def update_entry_status(db_path: str, entry_id: int, new_status: str) -> tuple[dict[str, Any] | None, str | None]:
    """Transition an entry status following section 7 rules.

    Returns (updated_entry, error_message). If entry does not exist, returns (None, None).
    """
    target = (new_status or "").strip().lower()
    if target not in VALID_STATUSES:
        return None, f"Invalid status '{new_status}'."

    with _open_db(db_path) as conn:
        row = conn.execute(
            "SELECT id, employer, hours, amount, skill, transcript, status, day FROM entries WHERE id = ?",
            (entry_id,),
        ).fetchone()
        if not row:
            return None, None

        current = row["status"]
        allowed = ALLOWED_TRANSITIONS.get(current, set())
        if target not in allowed:
            return (
                _row_to_dict(row),
                f"Cannot change status from '{current}' to '{target}'.",
            )

        conn.execute(
            "UPDATE entries SET status = ?, updated_at = ? WHERE id = ?",
            (target, _utc_now_iso(), entry_id),
        )
        conn.commit()
        updated = conn.execute(
            "SELECT id, employer, hours, amount, skill, transcript, status, day FROM entries WHERE id = ?",
            (entry_id,),
        ).fetchone()
    return _row_to_dict(updated), None


def list_employers(db_path: str) -> list[dict[str, Any]]:
    """List employers who currently have pending or confirmed entries."""
    with _open_db(db_path) as conn:
        rows = conn.execute(
            """
            SELECT
                MIN(employer) AS employer,
                SUM(CASE WHEN status = 'pending' THEN 1 ELSE 0 END) AS pending_count,
                SUM(CASE WHEN status = 'confirmed' THEN 1 ELSE 0 END) AS confirmed_count
            FROM entries
            WHERE status IN ('pending', 'confirmed')
            GROUP BY LOWER(employer)
            ORDER BY pending_count DESC, employer ASC
            """
        ).fetchall()
    return [
        {
            "employer": r["employer"],
            "pending_count": int(r["pending_count"]),
            "confirmed_count": int(r["confirmed_count"]),
        }
        for r in rows
    ]


def get_stats(db_path: str) -> dict[str, Any]:
    """Compute days_logged, confirmed_count, unpaid_total, and Dihadi score."""
    with _open_db(db_path) as conn:
        row = conn.execute(
            """
            SELECT
                COUNT(DISTINCT day) AS days_logged,
                SUM(CASE WHEN status IN ('confirmed', 'paid') THEN 1 ELSE 0 END) AS confirmed_count,
                COALESCE(SUM(CASE WHEN status = 'confirmed' THEN amount ELSE 0 END), 0) AS unpaid_total
            FROM entries
            """
        ).fetchone()
    days_logged = int(row["days_logged"] or 0)
    confirmed_count = int(row["confirmed_count"] or 0)
    unpaid_raw = float(row["unpaid_total"] or 0)
    unpaid_total = int(unpaid_raw) if unpaid_raw.is_integer() else round(unpaid_raw, 2)
    score = min(100, days_logged * 2 + confirmed_count * 8)
    return {
        "days_logged": days_logged,
        "confirmed_count": confirmed_count,
        "unpaid_total": unpaid_total,
        "score": score,
    }


def delete_all_data(db_path: str) -> None:
    """Erase all work entries from the database."""
    with _open_db(db_path) as conn:
        conn.execute("DELETE FROM entries")
        conn.commit()


def _user_row_to_public_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "phone": row["phone"],
        "role": row["role"],
        "name": row["name"],
        "identity_code": row["identity_code"] or "",
        "verification_status": row["verification_status"] or "registered",
        "is_demo": bool(row["is_demo"]),
        "created_at": row["created_at"],
    }


def create_user(
    db_path: str,
    phone: str,
    role: str,
    name: str,
    pin_hash: str,
    is_demo: bool = False,
) -> tuple[dict[str, Any] | None, bool]:
    """Create a user atomically with a unique WRK-/EMP- code. Returns (public_user_dict, is_duplicate)."""
    clean_role = (role or "").strip().lower()
    if clean_role not in VALID_ROLES:
        raise ValueError(f"Invalid role '{role}'.")
    now_iso = _utc_now_iso()
    conn = get_connection(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            "SELECT 1 FROM users WHERE phone = ? LIMIT 1",
            (phone,),
        ).fetchone()
        if existing is not None:
            conn.rollback()
            return None, True

        identity_code = generate_unique_identity_code(conn, clean_role)
        cur = conn.execute(
            """
            INSERT INTO users (
                phone, role, name, pin_hash, identity_code, verification_status,
                is_demo, failed_attempts, locked_until, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, 'registered', ?, 0, NULL, ?, ?)
            """,
            (phone, clean_role, name.strip(), pin_hash, identity_code, 1 if is_demo else 0, now_iso, now_iso),
        )
        user_id = cur.lastrowid
        conn.commit()
        row = conn.execute(
            """
            SELECT id, phone, role, name, identity_code, verification_status, is_demo, created_at
            FROM users WHERE id = ?
            """,
            (user_id,),
        ).fetchone()
        return _user_row_to_public_dict(row), False
    except sqlite3.IntegrityError:
        conn.rollback()
        return None, True
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def get_auth_user_by_phone(db_path: str, phone: str) -> dict[str, Any] | None:
    """Return full auth user record for a non-demo account by normalized phone."""
    with _open_db(db_path) as conn:
        row = conn.execute(
            """
            SELECT
                id, phone, role, name, pin_hash, identity_code, verification_status,
                is_demo, failed_attempts, locked_until, created_at
            FROM users
            WHERE phone = ? AND is_demo = 0
            LIMIT 1
            """,
            (phone,),
        ).fetchone()
    if not row:
        return None
    return {
        "id": int(row["id"]),
        "phone": row["phone"],
        "role": row["role"],
        "name": row["name"],
        "pin_hash": row["pin_hash"],
        "identity_code": row["identity_code"] or "",
        "verification_status": row["verification_status"] or "registered",
        "is_demo": bool(row["is_demo"]),
        "failed_attempts": int(row["failed_attempts"] or 0),
        "locked_until": row["locked_until"],
        "created_at": row["created_at"],
    }


def get_demo_user_by_role(db_path: str, role: str) -> dict[str, Any] | None:
    """Return synthetic demo account for the given role (never real accounts)."""
    clean_role = (role or "").strip().lower()
    if clean_role not in VALID_ROLES:
        return None
    with _open_db(db_path) as conn:
        row = conn.execute(
            """
            SELECT id, phone, role, name, identity_code, verification_status, is_demo, created_at
            FROM users
            WHERE role = ? AND is_demo = 1
            ORDER BY id ASC
            LIMIT 1
            """,
            (clean_role,),
        ).fetchone()
    return _user_row_to_public_dict(row) if row else None


def get_active_lockout_seconds(locked_until: str | None, now_dt: datetime | None = None) -> int:
    """Return remaining lockout seconds if locked_until is in the future, else 0."""
    if not locked_until:
        return 0
    current = now_dt or datetime.now(timezone.utc)
    try:
        locked_dt = datetime.fromisoformat(locked_until)
        if locked_dt.tzinfo is None:
            locked_dt = locked_dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return 0
    remaining = (locked_dt - current).total_seconds()
    if remaining <= 0:
        return 0
    return max(1, math.ceil(remaining))


def record_failed_pin_attempt(
    db_path: str,
    user_id: int,
    max_attempts: int,
    lockout_seconds: int,
    now_dt: datetime | None = None,
) -> tuple[bool, int]:
    """Atomically increment failed PIN attempts and apply a bounded lockout if threshold reached.

    Expired prior lockouts reset automatically so lockouts cannot cause permanent DoS.
    Returns (is_locked, retry_after_seconds).
    """
    current = (now_dt or datetime.now(timezone.utc)).replace(microsecond=0)
    now_iso = current.isoformat()

    conn = get_connection(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT failed_attempts, locked_until FROM users WHERE id = ? AND is_demo = 0",
            (user_id,),
        ).fetchone()
        if not row:
            conn.rollback()
            return False, 0

        remaining = get_active_lockout_seconds(row["locked_until"], now_dt=current)
        if remaining > 0:
            conn.rollback()
            return True, remaining

        # If a prior lockout expired, start a clean window rather than locking forever.
        base_attempts = 0 if row["locked_until"] else int(row["failed_attempts"] or 0)
        new_attempts = base_attempts + 1

        if new_attempts >= max_attempts:
            locked_until = (current + timedelta(seconds=lockout_seconds)).isoformat()
            conn.execute(
                """
                UPDATE users
                SET failed_attempts = ?, locked_until = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_attempts, locked_until, now_iso, user_id),
            )
            conn.commit()
            return True, lockout_seconds

        conn.execute(
            """
            UPDATE users
            SET failed_attempts = ?, locked_until = NULL, updated_at = ?
            WHERE id = ?
            """,
            (new_attempts, now_iso, user_id),
        )
        conn.commit()
        return False, 0
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def create_session_for_user(
    db_path: str,
    user_id: int,
    token_hash: str,
    csrf_token: str,
    expires_at: str,
    previous_token_hash: str | None = None,
    reset_failures: bool = False,
) -> None:
    """Atomically revoke any previous session, reset failure counters if needed, and store a new session."""
    now_iso = _utc_now_iso()
    conn = get_connection(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        if previous_token_hash:
            conn.execute(
                """
                UPDATE sessions
                SET revoked_at = ?
                WHERE token_hash = ? AND revoked_at IS NULL
                """,
                (now_iso, previous_token_hash),
            )
        if reset_failures:
            conn.execute(
                """
                UPDATE users
                SET failed_attempts = 0, locked_until = NULL, updated_at = ?
                WHERE id = ?
                """,
                (now_iso, user_id),
            )
        conn.execute(
            """
            INSERT INTO sessions (token_hash, user_id, csrf_token, expires_at, revoked_at, created_at, last_seen_at)
            VALUES (?, ?, ?, ?, NULL, ?, ?)
            """,
            (token_hash, user_id, csrf_token, expires_at, now_iso, now_iso),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def get_active_session(
    db_path: str,
    token_hash: str,
    now_dt: datetime | None = None,
) -> dict[str, Any] | None:
    """Return active non-revoked, non-expired session and public user info, else None."""
    current = (now_dt or datetime.now(timezone.utc)).replace(microsecond=0)
    with _open_db(db_path) as conn:
        row = conn.execute(
            """
            SELECT
                s.token_hash, s.csrf_token, s.expires_at, s.revoked_at, s.created_at AS session_created_at,
                u.id AS user_id, u.phone, u.role, u.name, u.identity_code, u.verification_status,
                u.is_demo, u.created_at AS user_created_at
            FROM sessions s
            JOIN users u ON u.id = s.user_id
            WHERE s.token_hash = ?
            LIMIT 1
            """,
            (token_hash,),
        ).fetchone()
    if not row or row["revoked_at"] is not None:
        return None
    try:
        exp_dt = datetime.fromisoformat(row["expires_at"])
        if exp_dt.tzinfo is None:
            exp_dt = exp_dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    if exp_dt <= current:
        return None
    return {
        "session": {
            "token_hash": row["token_hash"],
            "csrf_token": row["csrf_token"],
            "expires_at": row["expires_at"],
            "created_at": row["session_created_at"],
        },
        "user": {
            "id": int(row["user_id"]),
            "phone": row["phone"],
            "role": row["role"],
            "name": row["name"],
            "identity_code": row["identity_code"] or "",
            "verification_status": row["verification_status"] or "registered",
            "is_demo": bool(row["is_demo"]),
            "created_at": row["user_created_at"],
        },
    }


def revoke_session(db_path: str, token_hash: str) -> bool:
    """Revoke a session by token_hash. Returns True if an active session was revoked."""
    now_iso = _utc_now_iso()
    with _open_db(db_path) as conn:
        cur = conn.execute(
            """
            UPDATE sessions
            SET revoked_at = ?
            WHERE token_hash = ? AND revoked_at IS NULL
            """,
            (now_iso, token_hash),
        )
        conn.commit()
        return cur.rowcount > 0


# ---------------------------------------------------------------------------
# Connections & Historical Access Policy (Stage 1 / Module 3)
# ---------------------------------------------------------------------------
# Historical Access Policy:
# 1. Both connection rows and work entry rows are preserved permanently in SQLite
#    when a relationship is rejected or disconnected (never deleted or reassigned).
# 2. Workers always retain read access to their own historical work entries
#    (worker_id == user.id), even after disconnection, but cannot log new entries
#    against a disconnected employer unless a new connection is approved.
# 3. Employers can view and mutate (confirm/dispute/pay) entries ONLY for workers
#    with whom they currently hold an active 'approved' connection
#    (connections.status == 'approved'). Once disconnected, the employer loses
#    access to new submissions and unrelated/disconnected worker entries.
# ---------------------------------------------------------------------------


def lookup_employer_by_code(
    db_path: str,
    code: str,
    *,
    is_demo: bool = False,
) -> dict[str, Any] | None:
    """Look up an employer by public EMP-XXXXXXXX code (no phone/PIN/ID exposure)."""
    clean_code = (code or "").strip().upper()
    if not clean_code:
        return None
    with _open_db(db_path) as conn:
        row = conn.execute(
            """
            SELECT identity_code, name, verification_status, is_demo
            FROM users
            WHERE UPPER(identity_code) = ? AND role = 'employer' AND is_demo = ?
            LIMIT 1
            """,
            (clean_code, 1 if is_demo else 0),
        ).fetchone()
    if not row:
        return None
    return {
        "identity_code": row["identity_code"],
        "name": row["name"],
        "verification_status": row["verification_status"] or "registered",
        "is_demo": bool(row["is_demo"]),
    }


def _connection_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "status": row["status"],
        "worker_name": row["worker_name"],
        "worker_code": row["worker_code"],
        "worker_verification_status": row["worker_verification_status"] or "registered",
        "employer_name": row["employer_name"],
        "employer_code": row["employer_code"],
        "employer_verification_status": row["employer_verification_status"] or "registered",
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "reviewed_at": row["reviewed_at"],
        "disconnected_at": row["disconnected_at"],
    }


def _fetch_connection_by_id(conn: sqlite3.Connection, conn_id: int) -> sqlite3.Row | None:
    return conn.execute(
        """
        SELECT
            c.id, c.worker_id, c.employer_id, c.status, c.requested_by,
            c.reviewed_by, c.disconnected_by, c.created_at, c.updated_at,
            c.reviewed_at, c.disconnected_at,
            w.name AS worker_name, w.identity_code AS worker_code,
            w.verification_status AS worker_verification_status,
            e.name AS employer_name, e.identity_code AS employer_code,
            e.verification_status AS employer_verification_status
        FROM connections c
        JOIN users w ON w.id = c.worker_id
        JOIN users e ON e.id = c.employer_id
        WHERE c.id = ?
        LIMIT 1
        """,
        (conn_id,),
    ).fetchone()


def _record_audit_in_tx(
    conn: sqlite3.Connection,
    *,
    actor_user_id: int | None,
    actor_role: str,
    actor_code: str,
    action: str,
    entity_type: str,
    entity_id: int,
    details: dict[str, Any],
    is_demo: int,
    created_at: str,
) -> None:
    """Append an immutable audit log entry inside the active transaction."""
    conn.execute(
        """
        INSERT INTO audit_logs (
            actor_user_id, actor_role, actor_code, action, entity_type, entity_id,
            details_json, is_demo, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            actor_user_id,
            actor_role,
            actor_code,
            action,
            entity_type,
            entity_id,
            json.dumps(details, separators=(",", ":"), sort_keys=True),
            is_demo,
            created_at,
        ),
    )


def create_connection_request(
    db_path: str,
    worker_id: int,
    employer_code: str,
    *,
    is_demo: bool = False,
) -> tuple[dict[str, Any] | None, str | None]:
    """Worker requests a connection to an employer via EMP-XXXXXXXX code.

    Returns (connection_dict, error_code) where error_code is None | 'not_found' | 'already_exists'.
    """
    clean_code = (employer_code or "").strip().upper()
    if not clean_code:
        return None, "not_found"

    now_iso = _utc_now_iso()
    is_demo_val = 1 if is_demo else 0
    conn = get_connection(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        worker_row = conn.execute(
            "SELECT identity_code FROM users WHERE id = ? LIMIT 1",
            (worker_id,),
        ).fetchone()
        worker_code = worker_row["identity_code"] if worker_row else ""

        emp_row = conn.execute(
            """
            SELECT id, role, is_demo, identity_code
            FROM users
            WHERE UPPER(identity_code) = ? AND role = 'employer' AND is_demo = ?
            LIMIT 1
            """,
            (clean_code, is_demo_val),
        ).fetchone()
        if emp_row is None:
            conn.rollback()
            return None, "not_found"

        employer_id = int(emp_row["id"])
        active = conn.execute(
            """
            SELECT id, status FROM connections
            WHERE worker_id = ? AND employer_id = ? AND status IN ('pending', 'approved')
            LIMIT 1
            """,
            (worker_id, employer_id),
        ).fetchone()
        if active is not None:
            conn.rollback()
            return None, "already_exists"

        cur = conn.execute(
            """
            INSERT INTO connections (
                worker_id, employer_id, status, requested_by, created_at, updated_at
            )
            VALUES (?, ?, 'pending', ?, ?, ?)
            """,
            (worker_id, employer_id, worker_id, now_iso, now_iso),
        )
        conn_id = int(cur.lastrowid)
        _record_audit_in_tx(
            conn,
            actor_user_id=worker_id,
            actor_role="worker",
            actor_code=worker_code or "",
            action="connection_requested",
            entity_type="connection",
            entity_id=conn_id,
            details={"employer_code": emp_row["identity_code"], "status": "pending"},
            is_demo=is_demo_val,
            created_at=now_iso,
        )
        conn.commit()
        full_row = _fetch_connection_by_id(conn, conn_id)
        return (_connection_row_to_dict(full_row) if full_row else None), None
    except sqlite3.IntegrityError:
        conn.rollback()
        return None, "already_exists"
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def list_connections_for_user(db_path: str, user_id: int, role: str) -> list[dict[str, Any]]:
    """List all historical and active connections for a worker or employer."""
    column = "c.worker_id" if role == "worker" else "c.employer_id"
    with _open_db(db_path) as conn:
        rows = conn.execute(
            f"""
            SELECT
                c.id, c.status, c.created_at, c.updated_at, c.reviewed_at, c.disconnected_at,
                w.name AS worker_name, w.identity_code AS worker_code,
                w.verification_status AS worker_verification_status,
                e.name AS employer_name, e.identity_code AS employer_code,
                e.verification_status AS employer_verification_status
            FROM connections c
            JOIN users w ON w.id = c.worker_id
            JOIN users e ON e.id = c.employer_id
            WHERE {column} = ?
            ORDER BY
                CASE c.status
                    WHEN 'pending' THEN 0
                    WHEN 'approved' THEN 1
                    WHEN 'disconnected' THEN 2
                    ELSE 3
                END,
                c.id DESC
            """,
            (user_id,),
        ).fetchall()
    return [_connection_row_to_dict(r) for r in rows]


def respond_to_connection(
    db_path: str,
    conn_id: int,
    employer_id: int,
    decision: str,
) -> tuple[dict[str, Any] | None, str | None]:
    """Employer approves or rejects a pending connection request.

    Returns (connection_dict, error_code) where error_code is
    None | 'not_found' | 'forbidden' | 'invalid_state' | 'invalid_decision'.
    """
    clean_decision = (decision or "").strip().lower()
    if clean_decision not in {"approved", "rejected"}:
        return None, "invalid_decision"

    now_iso = _utc_now_iso()
    conn = get_connection(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            """
            SELECT c.id, c.employer_id, c.status, e.identity_code AS employer_code, e.is_demo
            FROM connections c
            JOIN users e ON e.id = c.employer_id
            WHERE c.id = ?
            LIMIT 1
            """,
            (conn_id,),
        ).fetchone()
        if row is None:
            conn.rollback()
            return None, "not_found"
        if int(row["employer_id"]) != employer_id:
            conn.rollback()
            return None, "forbidden"
        if row["status"] != "pending":
            conn.rollback()
            return None, "invalid_state"

        conn.execute(
            """
            UPDATE connections
            SET status = ?, reviewed_by = ?, reviewed_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (clean_decision, employer_id, now_iso, now_iso, conn_id),
        )
        _record_audit_in_tx(
            conn,
            actor_user_id=employer_id,
            actor_role="employer",
            actor_code=row["employer_code"] or "",
            action=f"connection_{clean_decision}",
            entity_type="connection",
            entity_id=conn_id,
            details={"from": "pending", "to": clean_decision},
            is_demo=int(row["is_demo"] or 0),
            created_at=now_iso,
        )
        conn.commit()
        full_row = _fetch_connection_by_id(conn, conn_id)
        return (_connection_row_to_dict(full_row) if full_row else None), None
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def disconnect_connection(
    db_path: str,
    conn_id: int,
    actor_user_id: int,
) -> tuple[dict[str, Any] | None, str | None]:
    """Either the linked worker or employer disconnects an approved (or pending) connection.

    Preserves the connection row and all historical work entries intact.
    Returns (connection_dict, error_code): None | 'not_found' | 'forbidden' | 'invalid_state'.
    """
    now_iso = _utc_now_iso()
    conn = get_connection(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT id, worker_id, employer_id, status FROM connections WHERE id = ? LIMIT 1",
            (conn_id,),
        ).fetchone()
        if row is None:
            conn.rollback()
            return None, "not_found"
        if actor_user_id not in (int(row["worker_id"]), int(row["employer_id"])):
            conn.rollback()
            return None, "forbidden"
        if row["status"] not in {"approved", "pending"}:
            conn.rollback()
            return None, "invalid_state"

        actor_row = conn.execute(
            "SELECT role, identity_code, is_demo FROM users WHERE id = ? LIMIT 1",
            (actor_user_id,),
        ).fetchone()
        prev_status = row["status"]

        conn.execute(
            """
            UPDATE connections
            SET status = 'disconnected', disconnected_by = ?, disconnected_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (actor_user_id, now_iso, now_iso, conn_id),
        )
        _record_audit_in_tx(
            conn,
            actor_user_id=actor_user_id,
            actor_role=actor_row["role"] if actor_row else "unknown",
            actor_code=(actor_row["identity_code"] or "") if actor_row else "",
            action="connection_disconnected",
            entity_type="connection",
            entity_id=conn_id,
            details={"from": prev_status, "to": "disconnected"},
            is_demo=int(actor_row["is_demo"] or 0) if actor_row else 0,
            created_at=now_iso,
        )
        conn.commit()
        full_row = _fetch_connection_by_id(conn, conn_id)
        return (_connection_row_to_dict(full_row) if full_row else None), None
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def resolve_approved_employers(
    db_path: str,
    worker_id: int,
    query: str,
    *,
    is_demo: bool = False,
) -> dict[str, Any]:
    """Resolve an employer name/code against ONLY this worker's approved connections."""
    clean = (query or "").strip()
    if not clean:
        return {"status": "none", "matches": []}

    with _open_db(db_path) as conn:
        rows = conn.execute(
            """
            SELECT
                c.id AS connection_id,
                e.id AS employer_id,
                e.name,
                e.identity_code,
                e.verification_status
            FROM connections c
            JOIN users e ON e.id = c.employer_id
            WHERE c.worker_id = ? AND c.status = 'approved' AND e.is_demo = ?
            ORDER BY e.name ASC, e.identity_code ASC
            """,
            (worker_id, 1 if is_demo else 0),
        ).fetchall()

    q_low = clean.lower()
    exact_matches = [
        r
        for r in rows
        if r["name"].strip().lower() == q_low or r["identity_code"].strip().lower() == q_low
    ]
    matched_rows = exact_matches
    if not matched_rows:
        matched_rows = [
            r
            for r in rows
            if q_low in r["name"].strip().lower() or q_low in r["identity_code"].strip().lower()
        ]

    matches = [
        {
            "identity_code": r["identity_code"],
            "name": r["name"],
            "verification_status": r["verification_status"] or "registered",
            "connection_id": int(r["connection_id"]),
        }
        for r in matched_rows
    ]
    if not matches:
        status = "none"
    elif len(matches) == 1:
        status = "single"
    else:
        status = "multiple"
    return {"status": status, "matches": matches}


_ENTRY_SELECT_COLS = """
    e.id, e.employer, e.hours, e.amount, e.skill, e.transcript, e.status, e.day,
    e.employer_code, e.worker_name, e.work_description, e.payment_amount, e.is_demo
"""


def list_entries_scoped(
    db_path: str,
    user: dict[str, Any] | None = None,
    employer_filter: str | None = None,
) -> list[dict[str, Any]]:
    """Return entries strictly scoped to guest (demo-only), worker, or approved-employer."""
    emp_clause = ""
    params: list[Any] = []
    if employer_filter and employer_filter.strip():
        emp_clause = " AND (LOWER(e.employer) = LOWER(?) OR LOWER(e.employer_code) = LOWER(?))"
        clean_filter = employer_filter.strip()
        params.extend([clean_filter, clean_filter])

    with _open_db(db_path) as conn:
        if user is None:
            rows = conn.execute(
                f"""
                SELECT {_ENTRY_SELECT_COLS}
                FROM entries e
                WHERE e.is_demo = 1{emp_clause}
                ORDER BY e.day DESC, e.id DESC
                """,
                params,
            ).fetchall()
        elif user["role"] == "worker":
            rows = conn.execute(
                f"""
                SELECT {_ENTRY_SELECT_COLS}
                FROM entries e
                WHERE e.worker_id = ? AND e.is_demo = ?{emp_clause}
                ORDER BY e.day DESC, e.id DESC
                """,
                [user["id"], 1 if user.get("is_demo") else 0, *params],
            ).fetchall()
        else:
            # Employer sees ONLY entries from workers with an ACTIVE approved connection.
            rows = conn.execute(
                f"""
                SELECT {_ENTRY_SELECT_COLS}
                FROM entries e
                JOIN connections c
                    ON c.worker_id = e.worker_id
                   AND c.employer_id = e.employer_id
                   AND c.status = 'approved'
                WHERE e.employer_id = ? AND e.is_demo = ?{emp_clause}
                ORDER BY e.day DESC, e.id DESC
                """,
                [user["id"], 1 if user.get("is_demo") else 0, *params],
            ).fetchall()
    return [_row_to_dict(r) for r in rows]


def list_employers_scoped(
    db_path: str,
    user: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """List employers relevant to guest (demo-only), worker, or employer."""
    with _open_db(db_path) as conn:
        if user is None:
            rows = conn.execute(
                """
                SELECT
                    MIN(employer) AS employer,
                    MIN(employer_code) AS employer_code,
                    SUM(CASE WHEN status = 'pending' THEN 1 ELSE 0 END) AS pending_count,
                    SUM(CASE WHEN status = 'confirmed' THEN 1 ELSE 0 END) AS confirmed_count
                FROM entries
                WHERE is_demo = 1 AND status IN ('pending', 'confirmed')
                GROUP BY LOWER(employer)
                ORDER BY pending_count DESC, employer ASC
                """
            ).fetchall()
        elif user["role"] == "worker":
            rows = conn.execute(
                """
                SELECT
                    u.name AS employer,
                    u.identity_code AS employer_code,
                    SUM(CASE WHEN e.status = 'pending' THEN 1 ELSE 0 END) AS pending_count,
                    SUM(CASE WHEN e.status = 'confirmed' THEN 1 ELSE 0 END) AS confirmed_count
                FROM connections c
                JOIN users u ON u.id = c.employer_id
                LEFT JOIN entries e
                    ON e.worker_id = c.worker_id
                   AND e.employer_id = c.employer_id
                   AND e.status IN ('pending', 'confirmed')
                WHERE c.worker_id = ? AND c.status = 'approved'
                GROUP BY c.employer_id, u.name, u.identity_code
                ORDER BY pending_count DESC, u.name ASC
                """,
                (user["id"],),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT
                    MIN(e.employer) AS employer,
                    MIN(e.employer_code) AS employer_code,
                    SUM(CASE WHEN e.status = 'pending' THEN 1 ELSE 0 END) AS pending_count,
                    SUM(CASE WHEN e.status = 'confirmed' THEN 1 ELSE 0 END) AS confirmed_count
                FROM entries e
                JOIN connections c
                    ON c.worker_id = e.worker_id
                   AND c.employer_id = e.employer_id
                   AND c.status = 'approved'
                WHERE e.employer_id = ? AND e.is_demo = ? AND e.status IN ('pending', 'confirmed')
                GROUP BY e.employer_id
                """,
                (user["id"], 1 if user.get("is_demo") else 0),
            ).fetchall()

    return [
        {
            "employer": r["employer"],
            "employer_code": r["employer_code"] or "",
            "pending_count": int(r["pending_count"] or 0),
            "confirmed_count": int(r["confirmed_count"] or 0),
        }
        for r in rows
    ]


def get_stats_scoped(db_path: str, user: dict[str, Any] | None = None) -> dict[str, Any]:
    """Compute scoped days_logged, confirmed_count, unpaid_total, and Dihadi score."""
    with _open_db(db_path) as conn:
        if user is None:
            row = conn.execute(
                """
                SELECT
                    COUNT(DISTINCT day) AS days_logged,
                    SUM(CASE WHEN status IN ('confirmed', 'paid') THEN 1 ELSE 0 END) AS confirmed_count,
                    COALESCE(SUM(CASE WHEN status = 'confirmed' THEN amount ELSE 0 END), 0) AS unpaid_total
                FROM entries
                WHERE is_demo = 1
                """
            ).fetchone()
        elif user["role"] == "worker":
            row = conn.execute(
                """
                SELECT
                    COUNT(DISTINCT day) AS days_logged,
                    SUM(CASE WHEN status IN ('confirmed', 'paid') THEN 1 ELSE 0 END) AS confirmed_count,
                    COALESCE(SUM(CASE WHEN status = 'confirmed' THEN amount ELSE 0 END), 0) AS unpaid_total
                FROM entries
                WHERE worker_id = ? AND is_demo = ?
                """,
                (user["id"], 1 if user.get("is_demo") else 0),
            ).fetchone()
        else:
            row = conn.execute(
                """
                SELECT
                    COUNT(DISTINCT e.day) AS days_logged,
                    SUM(CASE WHEN e.status IN ('confirmed', 'paid') THEN 1 ELSE 0 END) AS confirmed_count,
                    COALESCE(SUM(CASE WHEN e.status = 'confirmed' THEN e.amount ELSE 0 END), 0) AS unpaid_total
                FROM entries e
                JOIN connections c
                    ON c.worker_id = e.worker_id
                   AND c.employer_id = e.employer_id
                   AND c.status = 'approved'
                WHERE e.employer_id = ? AND e.is_demo = ?
                """,
                (user["id"], 1 if user.get("is_demo") else 0),
            ).fetchone()

    days_logged = int(row["days_logged"] or 0)
    confirmed_count = int(row["confirmed_count"] or 0)
    unpaid_raw = float(row["unpaid_total"] or 0)
    unpaid_total = int(unpaid_raw) if unpaid_raw.is_integer() else round(unpaid_raw, 2)
    score = min(100, days_logged * 2 + confirmed_count * 8)
    return {
        "days_logged": days_logged,
        "confirmed_count": confirmed_count,
        "unpaid_total": unpaid_total,
        "score": score,
    }


def create_scoped_entry(
    db_path: str,
    worker_user: dict[str, Any],
    employer_code: str,
    hours: float,
    amount: float,
    skill: str = "",
    transcript: str = "",
    work_description: str = "",
    day: str | None = None,
    force: bool = False,
) -> tuple[dict[str, Any] | None, str | None]:
    """Create a work entry owned by worker_user and linked to an approved employer.

    Returns (entry_dict, error_code) where error_code is None | 'not_linked' | 'duplicate'.
    """
    clean_code = (employer_code or "").strip().upper()
    if not clean_code:
        return None, "not_linked"

    entry_day = day or date.today().isoformat()
    clean_transcript = (transcript or "")[:500]
    clean_skill = (skill or "").strip().lower()
    clean_desc = (work_description or "").strip()[:300]
    is_demo_val = 1 if worker_user.get("is_demo") else 0
    now_iso = _utc_now_iso()

    conn = get_connection(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        link = conn.execute(
            """
            SELECT
                c.id AS connection_id,
                e.id AS employer_id,
                e.name AS employer_name,
                e.identity_code AS employer_code
            FROM connections c
            JOIN users e ON e.id = c.employer_id
            WHERE c.worker_id = ?
              AND UPPER(e.identity_code) = ?
              AND c.status = 'approved'
              AND e.role = 'employer'
              AND e.is_demo = ?
            LIMIT 1
            """,
            (worker_user["id"], clean_code, is_demo_val),
        ).fetchone()
        if link is None:
            conn.rollback()
            return None, "not_linked"

        employer_id = int(link["employer_id"])
        connection_id = int(link["connection_id"])
        employer_name = link["employer_name"]
        resolved_code = link["employer_code"]

        if not force:
            dup = conn.execute(
                """
                SELECT 1 FROM entries
                WHERE worker_id = ? AND employer_id = ? AND day = ?
                LIMIT 1
                """,
                (worker_user["id"], employer_id, entry_day),
            ).fetchone()
            if dup is not None:
                conn.rollback()
                return None, "duplicate"

        cur = conn.execute(
            """
            INSERT INTO entries (
                employer, hours, amount, skill, transcript, status, day,
                worker_id, employer_id, connection_id, employer_code,
                worker_name, work_description, is_demo, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                employer_name,
                hours,
                amount,
                clean_skill,
                clean_transcript,
                entry_day,
                worker_user["id"],
                employer_id,
                connection_id,
                resolved_code,
                worker_user["name"],
                clean_desc,
                is_demo_val,
                now_iso,
                now_iso,
            ),
        )
        entry_id = int(cur.lastrowid)
        _record_audit_in_tx(
            conn,
            actor_user_id=int(worker_user["id"]),
            actor_role="worker",
            actor_code=worker_user.get("identity_code", ""),
            action="entry_created",
            entity_type="entry",
            entity_id=entry_id,
            details={
                "employer_code": resolved_code,
                "hours": hours,
                "amount": amount,
                "day": entry_day,
            },
            is_demo=is_demo_val,
            created_at=now_iso,
        )
        conn.commit()
        row = conn.execute(
            f"SELECT {_ENTRY_SELECT_COLS} FROM entries e WHERE e.id = ?",
            (entry_id,),
        ).fetchone()
        return _row_to_dict(row), None
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def update_scoped_entry_status(
    db_path: str,
    entry_id: int,
    actor_user: dict[str, Any],
    new_status: str,
    *,
    payment_amount: float | None = None,
    work_description: str | None = None,
) -> tuple[dict[str, Any] | None, str | None, int]:
    """Enforce server-side ownership, connection approval, role permissions, and status transitions.

    Returns (entry_dict_or_None, error_message_or_None, http_status_code).
    """
    target = (new_status or "").strip().lower()
    if target not in VALID_STATUSES:
        return None, f"Invalid status '{new_status}'.", 400

    actor_role = actor_user["role"]
    actor_id = int(actor_user["id"])
    actor_demo = 1 if actor_user.get("is_demo") else 0

    conn = get_connection(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            f"SELECT {_ENTRY_SELECT_COLS}, e.worker_id, e.employer_id FROM entries e WHERE e.id = ?",
            (entry_id,),
        ).fetchone()
        if row is None:
            conn.rollback()
            return None, "Entry not found.", 404

        if int(row["is_demo"]) != actor_demo:
            conn.rollback()
            return None, "You do not have permission to access this entry.", 403

        if actor_role == "worker":
            if row["worker_id"] != actor_id:
                conn.rollback()
                return None, "You can only update your own work entries.", 403
            if target != "pending":
                conn.rollback()
                return None, "Workers cannot confirm, dispute, or mark their own work paid.", 403
        elif actor_role == "employer":
            if row["employer_id"] != actor_id:
                conn.rollback()
                return None, "You can only review entries for your linked workers.", 403
            if target not in {"confirmed", "disputed", "paid"}:
                conn.rollback()
                return None, "Employers can only confirm, dispute, or mark entries paid.", 403
            approved = conn.execute(
                """
                SELECT 1 FROM connections
                WHERE worker_id = ? AND employer_id = ? AND status = 'approved'
                LIMIT 1
                """,
                (row["worker_id"], actor_id),
            ).fetchone()
            if approved is None:
                conn.rollback()
                return None, "No active approved connection exists with this worker.", 403
        else:
            conn.rollback()
            return None, "Forbidden.", 403

        current = row["status"]
        allowed = ALLOWED_TRANSITIONS.get(current, set())
        if target not in allowed:
            conn.rollback()
            return _row_to_dict(row), f"Cannot change status from '{current}' to '{target}'.", 400

        now_iso = _utc_now_iso()
        new_pay = row["payment_amount"]
        if target == "paid":
            new_pay = float(payment_amount) if payment_amount is not None else float(row["amount"])

        new_desc = row["work_description"]
        if actor_role == "worker" and work_description is not None:
            new_desc = work_description.strip()[:300]

        conn.execute(
            """
            UPDATE entries
            SET status = ?, payment_amount = ?, work_description = ?, updated_at = ?
            WHERE id = ?
            """,
            (target, new_pay, new_desc, now_iso, entry_id),
        )
        action_map = {
            "confirmed": "entry_confirmed",
            "disputed": "entry_disputed",
            "paid": "entry_paid",
            "pending": "entry_resent",
        }
        details: dict[str, Any] = {"from": current, "to": target}
        if target == "paid":
            details["payment_amount"] = new_pay
        _record_audit_in_tx(
            conn,
            actor_user_id=actor_id,
            actor_role=actor_role,
            actor_code=actor_user.get("identity_code", ""),
            action=action_map[target],
            entity_type="entry",
            entity_id=entry_id,
            details=details,
            is_demo=actor_demo,
            created_at=now_iso,
        )
        conn.commit()
        updated = conn.execute(
            f"SELECT {_ENTRY_SELECT_COLS} FROM entries e WHERE e.id = ?",
            (entry_id,),
        ).fetchone()
        return _row_to_dict(updated), None, 200
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def list_audit_logs_scoped(db_path: str, user: dict[str, Any], limit: int = 50) -> list[dict[str, Any]]:
    """Return audit events visible to the authenticated worker or employer."""
    uid = int(user["id"])
    is_demo_val = 1 if user.get("is_demo") else 0
    safe_limit = max(1, min(100, int(limit)))
    with _open_db(db_path) as conn:
        if user["role"] == "worker":
            rows = conn.execute(
                """
                SELECT a.id, a.actor_role, a.actor_code, a.action, a.entity_type, a.entity_id, a.details_json, a.created_at
                FROM audit_logs a
                WHERE a.is_demo = ?
                  AND (
                    a.actor_user_id = ?
                    OR (a.entity_type = 'entry' AND EXISTS (
                        SELECT 1 FROM entries e WHERE e.id = a.entity_id AND e.worker_id = ?
                    ))
                    OR (a.entity_type = 'connection' AND EXISTS (
                        SELECT 1 FROM connections c WHERE c.id = a.entity_id AND c.worker_id = ?
                    ))
                  )
                ORDER BY a.id DESC
                LIMIT ?
                """,
                (is_demo_val, uid, uid, uid, safe_limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT a.id, a.actor_role, a.actor_code, a.action, a.entity_type, a.entity_id, a.details_json, a.created_at
                FROM audit_logs a
                WHERE a.is_demo = ?
                  AND (
                    a.actor_user_id = ?
                    OR (a.entity_type = 'connection' AND EXISTS (
                        SELECT 1 FROM connections c WHERE c.id = a.entity_id AND c.employer_id = ?
                    ))
                    OR (a.entity_type = 'entry' AND EXISTS (
                        SELECT 1 FROM entries e
                        JOIN connections c
                          ON c.worker_id = e.worker_id
                         AND c.employer_id = e.employer_id
                         AND c.status = 'approved'
                        WHERE e.id = a.entity_id AND e.employer_id = ?
                    ))
                  )
                ORDER BY a.id DESC
                LIMIT ?
                """,
                (is_demo_val, uid, uid, uid, safe_limit),
            ).fetchall()
    result = []
    for r in rows:
        try:
            details = json.loads(r["details_json"] or "{}")
        except ValueError:
            details = {}
        result.append(
            {
                "id": int(r["id"]),
                "actor_role": r["actor_role"],
                "actor_code": r["actor_code"],
                "action": r["action"],
                "entity_type": r["entity_type"],
                "entity_id": int(r["entity_id"]),
                "details": details,
                "created_at": r["created_at"],
            }
        )
    return result
