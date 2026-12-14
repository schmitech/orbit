#!/usr/bin/env python3
"""Sync api_keys and system_prompts between auth backends.

Copies the `api_keys` and `system_prompts` collections between the Orbit
SQLite backend (default: orbit.db) and the MongoDB or PostgreSQL `orbit`
database, or between two SQLite database files, so backends stay in sync when
switching `internal_services.backend.type` or rebuilding a fresh SQLite
database after schema changes.

Matching is done on natural unique keys:
  - system_prompts.name
  - api_keys.api_key_hash

Cross-references (api_keys.system_prompt_id -> system_prompts._id) are
re-resolved through the prompt name on the destination side so the link
remains valid regardless of ID format (UUID vs ObjectId).

Environment
-----------
Loads `.env` from the project root for MongoDB credentials:
  INTERNAL_SERVICES_MONGODB_HOST
  INTERNAL_SERVICES_MONGODB_PORT
  INTERNAL_SERVICES_MONGODB_USERNAME
  INTERNAL_SERVICES_MONGODB_PASSWORD
  INTERNAL_SERVICES_MONGODB_DB   (default: orbit)

Loads `.env` from the project root for PostgreSQL credentials:
  INTERNAL_SERVICES_POSTGRES_HOST
  INTERNAL_SERVICES_POSTGRES_PORT
  INTERNAL_SERVICES_POSTGRES_USERNAME
  INTERNAL_SERVICES_POSTGRES_PASSWORD
  INTERNAL_SERVICES_POSTGRES_DB       (default: orbit)
  INTERNAL_SERVICES_POSTGRES_SSLMODE  (default: prefer)

Usage
-----
Run with the project venv activated.

  # Copy SQLite -> MongoDB (upsert into MongoDB)
  python sync_auth_backends.py --direction sqlite-to-mongo

  # Copy SQLite -> PostgreSQL (upsert into PostgreSQL)
  python sync_auth_backends.py --direction sqlite-to-postgres

  # Copy MongoDB -> SQLite (upsert into SQLite)
  python sync_auth_backends.py --direction mongo-to-sqlite

  # Copy PostgreSQL -> SQLite (upsert into SQLite)
  python sync_auth_backends.py --direction postgres-to-sqlite

  # Copy SQLite -> SQLite (upsert into destination SQLite)
  python sync_auth_backends.py --direction sqlite-to-sqlite \
      --source-db ./orbit.db.bak --dest-db ./orbit.db

  # Dry run (show what would change, do not write)
  python sync_auth_backends.py --direction sqlite-to-postgres --dry-run

  # Custom SQLite path / backend database
  python sync_auth_backends.py --direction sqlite-to-postgres \
      --db /path/to/orbit.db --postgres-db orbit

Only upserts are performed. Records present in the destination but absent
from the source are left untouched; pass --delete-missing to remove them.

API key pepper
--------------
Only api_key_hash (HMAC-SHA256 of the raw key with the server's pepper) is
stored, so copied keys validate only on a server running with the *same*
effective pepper as the server that created them: ORBIT_API_KEY_PEPPER, else
api_keys.hash_pepper in config, else an insecure built-in default (see
docs/security/api-key-pepper-setup.md#how-it-works). The pepper is never stored
in the database and is not copied. Each server records a fingerprint of its
pepper in `system_state` at startup; this script compares the source and
destination fingerprints and warns when they differ or when one is the insecure
built-in default (meaning that server had neither setting).
"""
import argparse
import hashlib
import json
import os
import sqlite3
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from dotenv import load_dotenv
from pymongo import MongoClient
from bson import ObjectId


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DB = PROJECT_ROOT / "orbit.db"

API_KEY_FIELDS = [
    "api_key_hash", "key_suffix", "client_name", "notes", "active", "created_at",
    "adapter_name", "system_prompt_id",
    "quota_daily_limit", "quota_monthly_limit",
    "quota_throttle_enabled", "quota_throttle_priority",
    "allowed_user_ids", "allowed_emails",
    "expires_at", "expiration_policy", "expiration_justification",
]
# Stored as JSON text in SQLite/PostgreSQL, as arrays in MongoDB.
API_KEY_LIST_FIELDS = ("allowed_user_ids", "allowed_emails")
PROMPT_FIELDS = ["name", "prompt", "version", "created_at", "updated_at"]

def key_identifier(doc: Dict[str, Any]) -> Optional[str]:
    """Stable identity for an api_keys row: its HMAC hash. The raw key is
    never stored, so this is always just api_key_hash."""
    return doc.get("api_key_hash")


def key_display(doc: Dict[str, Any]) -> str:
    return (doc.get("api_key_hash") or "")[:8]


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def build_mongo_uri() -> Tuple[str, str]:
    host = os.getenv("INTERNAL_SERVICES_MONGODB_HOST", "localhost")
    port = os.getenv("INTERNAL_SERVICES_MONGODB_PORT", "27017")
    user = os.getenv("INTERNAL_SERVICES_MONGODB_USERNAME", "")
    pw = os.getenv("INTERNAL_SERVICES_MONGODB_PASSWORD", "")
    db = os.getenv("INTERNAL_SERVICES_MONGODB_DB", "orbit")

    if "mongodb.net" in host and user and pw:
        uri = f"mongodb+srv://{user}:{pw}@{host}/{db}?retryWrites=true&w=majority"
    elif user and pw:
        uri = f"mongodb://{user}:{pw}@{host}:{port}/{db}"
    else:
        uri = f"mongodb://{host}:{port}/{db}"
    return uri, db


def build_postgres_config(postgres_db: Optional[str] = None) -> Dict[str, Any]:
    return {
        "host": os.getenv("INTERNAL_SERVICES_POSTGRES_HOST", "localhost"),
        "port": int(os.getenv("INTERNAL_SERVICES_POSTGRES_PORT", "5432")),
        "dbname": postgres_db or os.getenv("INTERNAL_SERVICES_POSTGRES_DB", "orbit"),
        "user": os.getenv("INTERNAL_SERVICES_POSTGRES_USERNAME", "postgres"),
        "password": os.getenv("INTERNAL_SERVICES_POSTGRES_PASSWORD", ""),
        "sslmode": os.getenv("INTERNAL_SERVICES_POSTGRES_SSLMODE", "prefer"),
    }


def to_sqlite_value(v: Any) -> Any:
    """Normalize a value for SQLite/PostgreSQL TEXT binding
    (datetimes -> ISO string, lists -> JSON string)."""
    if isinstance(v, datetime):
        return v.isoformat()
    if isinstance(v, list):
        return json.dumps(v)
    return v


def to_mongo_datetime(v: Any) -> Any:
    """Parse an ISO timestamp string into a UTC-aware datetime so MongoDB
    stores a BSON date, as the server does; other values pass through."""
    if isinstance(v, str):
        try:
            v = datetime.fromisoformat(v)
        except ValueError:
            return v
    if isinstance(v, datetime):
        return v.replace(tzinfo=timezone.utc) if v.tzinfo is None else v.astimezone(timezone.utc)
    return v


def normalize_key_field(field: str, v: Any) -> Any:
    """Decode a JSON-text allowlist column into a list so values from SQL and
    MongoDB backends compare equal."""
    if field in API_KEY_LIST_FIELDS and isinstance(v, str):
        try:
            v = json.loads(v)
        except json.JSONDecodeError:
            return None
    if field in API_KEY_LIST_FIELDS and not v:
        return None
    return v


def _as_datetime(v: Any) -> Optional[datetime]:
    """Parse a value into a naive UTC datetime if possible, else None.

    Aware values are converted to UTC before the offset is dropped, so
    12:00+01:00 and 12:00+00:00 stay an hour apart. Naive values are taken as
    UTC, as the server does (and as pymongo returns BSON dates)."""
    if isinstance(v, str):
        try:
            v = datetime.fromisoformat(v)
        except ValueError:
            return None
    if isinstance(v, datetime):
        return v.astimezone(timezone.utc).replace(tzinfo=None) if v.tzinfo else v
    return None


def values_equal(a: Any, b: Any) -> bool:
    """Compare two values, treating ms-truncated datetimes as equal to their
    µs-precision counterparts (BSON stores datetimes at ms resolution, so a
    sqlite -> mongo -> sqlite round-trip loses sub-millisecond digits)."""
    if a == b:
        return True
    da, db = _as_datetime(a), _as_datetime(b)
    if da is not None and db is not None:
        return da.replace(microsecond=(da.microsecond // 1000) * 1000) == \
               db.replace(microsecond=(db.microsecond // 1000) * 1000)
    return False


def to_bool(v: Any) -> Optional[bool]:
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, int):
        return bool(v)
    if isinstance(v, str):
        return v.lower() in ("1", "true", "yes")
    return bool(v)


def sqlite_row_to_prompt(row: sqlite3.Row) -> Dict[str, Any]:
    return {f: row[f] for f in ["id", *PROMPT_FIELDS] if f in row.keys()}


def sqlite_row_to_api_key(row: sqlite3.Row) -> Dict[str, Any]:
    doc = {f: normalize_key_field(f, row[f]) for f in ["id", *API_KEY_FIELDS] if f in row.keys()}
    # Normalize booleans for cross-backend comparison
    if doc.get("active") is not None:
        doc["active"] = bool(doc["active"])
    if doc.get("quota_throttle_enabled") is not None:
        doc["quota_throttle_enabled"] = bool(doc["quota_throttle_enabled"])
    return doc


def open_sqlite(path: Path) -> sqlite3.Connection:
    if not path.is_file():
        raise SystemExit(f"SQLite database not found: {path}")
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def get_sqlite_table_columns(conn: sqlite3.Connection, table: str) -> List[str]:
    cur = conn.execute(f"PRAGMA table_info({table})")
    return [row["name"] for row in cur.fetchall()]


def require_current_sqlite_destination(conn: sqlite3.Connection, path: Path) -> None:
    """Refuse to write into a SQLite database whose api_keys table predates
    columns this script copies: the upsert would silently drop them (e.g. an
    allowlist or expiry), broadening access. The server has no startup
    migration for SQLite (docs/sqlite-schema.md), so the fix is to recreate."""
    missing = [f for f in API_KEY_FIELDS if f not in set(get_sqlite_table_columns(conn, "api_keys"))]
    if missing:
        raise SystemExit(
            f"Destination SQLite database {path} has an outdated api_keys table "
            f"(missing columns: {', '.join(missing)}).\n"
            "Recreate it: move it aside, start the server once to create a fresh database, then copy\n"
            "keys and prompts into it with:\n"
            "  python sync_auth_backends.py --direction sqlite-to-sqlite --source-db <old.db> --dest-db <new.db>"
        )


def read_sqlite_prompts(conn: sqlite3.Connection) -> List[Dict[str, Any]]:
    desired_cols = ["id", *PROMPT_FIELDS]
    available_cols = set(get_sqlite_table_columns(conn, "system_prompts"))
    cols = [col for col in desired_cols if col in available_cols]
    cur = conn.execute("SELECT " + ", ".join(cols) + " FROM system_prompts")
    return [sqlite_row_to_prompt(r) for r in cur.fetchall()]


def read_sqlite_api_keys(conn: sqlite3.Connection) -> List[Dict[str, Any]]:
    desired_cols = ["id", *API_KEY_FIELDS]
    available_cols = set(get_sqlite_table_columns(conn, "api_keys"))
    cols = [col for col in desired_cols if col in available_cols]
    cur = conn.execute("SELECT " + ", ".join(cols) + " FROM api_keys")
    return [sqlite_row_to_api_key(r) for r in cur.fetchall()]


def mongo_id_str(v: Any) -> Optional[str]:
    if v is None:
        return None
    if isinstance(v, ObjectId):
        return str(v)
    return str(v)


def postgres_row_to_prompt(row: Dict[str, Any]) -> Dict[str, Any]:
    return {f: row.get(f) for f in ["id", *PROMPT_FIELDS] if f in row}


def postgres_row_to_api_key(row: Dict[str, Any]) -> Dict[str, Any]:
    doc = {f: normalize_key_field(f, row.get(f)) for f in ["id", *API_KEY_FIELDS] if f in row}
    if doc.get("active") is not None:
        doc["active"] = bool(doc["active"])
    if doc.get("quota_throttle_enabled") is not None:
        doc["quota_throttle_enabled"] = bool(doc["quota_throttle_enabled"])
    return doc


# --- SQLite -> MongoDB -------------------------------------------------------

def sync_sqlite_to_mongo(conn: sqlite3.Connection, mdb, dry_run: bool, delete_missing: bool) -> None:
    print("== Syncing system_prompts: SQLite -> MongoDB ==")
    prompts_coll = mdb["system_prompts"]
    sqlite_prompts = read_sqlite_prompts(conn)
    mongo_prompts = list(prompts_coll.find({}))
    mongo_by_name = {p["name"]: p for p in mongo_prompts}
    existing_prompt_ids = {mongo_id_str(p["_id"]) for p in mongo_prompts}

    # Map SQLite prompt id -> MongoDB _id (string) for cross-ref resolution
    prompt_id_map: Dict[str, str] = {}
    inserted = updated = unchanged = 0

    for p in sqlite_prompts:
        name = p["name"]
        existing = mongo_by_name.get(name)
        doc = {f: p.get(f) for f in PROMPT_FIELDS}
        if existing:
            prompt_id_map[p["id"]] = mongo_id_str(existing["_id"])
            changes = {k: v for k, v in doc.items() if not values_equal(existing.get(k), v)}
            if not changes:
                unchanged += 1
                continue
            print(f"  UPDATE prompt '{name}': {list(changes.keys())}")
            if not dry_run:
                prompts_coll.update_one({"_id": existing["_id"]}, {"$set": changes})
            updated += 1
        else:
            new_id = resolve_new_id(p["id"], existing_prompt_ids)
            doc["_id"] = new_id
            prompt_id_map[p["id"]] = new_id
            print(f"  INSERT prompt '{name}' (_id={new_id})")
            if not dry_run:
                prompts_coll.insert_one(doc)
            inserted += 1

    if delete_missing:
        sqlite_names = {p["name"] for p in sqlite_prompts}
        for m in mongo_prompts:
            if m["name"] not in sqlite_names:
                print(f"  DELETE prompt '{m['name']}' (not in SQLite)")
                if not dry_run:
                    prompts_coll.delete_one({"_id": m["_id"]})
    print(f"  prompts: inserted={inserted} updated={updated} unchanged={unchanged}")

    print("== Syncing api_keys: SQLite -> MongoDB ==")
    keys_coll = mdb["api_keys"]
    sqlite_keys = read_sqlite_api_keys(conn)
    mongo_keys = list(keys_coll.find({}))
    mongo_by_id = {key_identifier(k): k for k in mongo_keys if key_identifier(k)}
    existing_key_ids = {mongo_id_str(k["_id"]) for k in mongo_keys}

    inserted = updated = unchanged = 0
    for k in sqlite_keys:
        key_id = key_identifier(k)
        if not key_id:
            continue
        # Only fields the source has: a column missing from an older SQLite
        # source must not overwrite (clear) the destination's value.
        doc = {f: k[f] for f in API_KEY_FIELDS if f in k}
        if "expires_at" in doc:
            doc["expires_at"] = to_mongo_datetime(doc["expires_at"])
        # Re-resolve system_prompt_id through the prompt id map
        if k.get("system_prompt_id"):
            mapped = prompt_id_map.get(k["system_prompt_id"])
            if mapped:
                doc["system_prompt_id"] = mapped
            else:
                print(f"  WARN api_key {key_display(k)}... references unknown system_prompt_id {k['system_prompt_id']}")
                doc["system_prompt_id"] = None

        existing = mongo_by_id.get(key_id)
        if existing:
            changes = {
                kk: vv for kk, vv in doc.items()
                if not values_equal(existing.get(kk), vv)
                # An equivalent ISO string stored by an older sync is still rewritten
                # as a BSON date, which renew_api_key() expects.
                or (kk == "expires_at" and isinstance(vv, datetime) and not isinstance(existing.get(kk), datetime))
            }
            if not changes:
                unchanged += 1
                continue
            print(f"  UPDATE api_key {key_display(k)}...: {list(changes.keys())}")
            if not dry_run:
                keys_coll.update_one({"_id": existing["_id"]}, {"$set": changes})
            updated += 1
        else:
            new_id = resolve_new_id(k["id"], existing_key_ids)
            doc["_id"] = new_id
            print(f"  INSERT api_key {key_display(k)}... (_id={new_id})")
            if not dry_run:
                keys_coll.insert_one(doc)
            inserted += 1

    if delete_missing:
        sqlite_ids = {key_identifier(k) for k in sqlite_keys if key_identifier(k)}
        for m in mongo_keys:
            if key_identifier(m) not in sqlite_ids:
                print(f"  DELETE api_key {key_display(m)}... (not in SQLite)")
                if not dry_run:
                    keys_coll.delete_one({"_id": m["_id"]})
    print(f"  api_keys: inserted={inserted} updated={updated} unchanged={unchanged}")


# --- MongoDB -> SQLite -------------------------------------------------------

def upsert_sqlite_prompt(conn: sqlite3.Connection, existing: Optional[sqlite3.Row], doc: Dict[str, Any], dry_run: bool) -> str:
    """Upsert a system_prompts row. Returns the row's id."""
    available_cols = set(get_sqlite_table_columns(conn, "system_prompts"))
    if existing:
        fields = [f for f in PROMPT_FIELDS if f in available_cols and f in doc and doc.get(f) is not None]
        set_clause = ", ".join(f"{f} = ?" for f in fields)
        params = [to_sqlite_value(doc[f]) for f in fields] + [existing["id"]]
        if not dry_run and fields:
            conn.execute(f"UPDATE system_prompts SET {set_clause} WHERE id = ?", params)
        return existing["id"]
    new_id = doc.get("_sqlite_id") or str(uuid.uuid4())
    insert_values = {
        "name": doc.get("name"),
        "prompt": doc.get("prompt"),
        "version": doc.get("version") or "1.0",
        "created_at": to_sqlite_value(doc.get("created_at")) or now_iso(),
        "updated_at": to_sqlite_value(doc.get("updated_at")) or now_iso(),
    }
    cols = [col for col in PROMPT_FIELDS if col in available_cols and col in insert_values]
    if not dry_run:
        conn.execute(
            "INSERT INTO system_prompts (id, " + ", ".join(cols) + ") VALUES (?" + ", ?" * len(cols) + ")",
            [new_id, *[insert_values[col] for col in cols]],
        )
    return new_id


def upsert_sqlite_api_key(conn: sqlite3.Connection, existing: Optional[sqlite3.Row], doc: Dict[str, Any], dry_run: bool) -> None:
    desired_cols = API_KEY_FIELDS
    available_cols = set(get_sqlite_table_columns(conn, "api_keys"))
    cols = [col for col in desired_cols if col in available_cols and col in doc]
    vals = []
    for c in cols:
        v = doc.get(c)
        if c in ("active", "quota_throttle_enabled") and v is not None:
            v = 1 if v else 0
        vals.append(to_sqlite_value(v))

    if existing:
        set_clause = ", ".join(f"{c} = ?" for c in cols)
        if not dry_run:
            conn.execute(f"UPDATE api_keys SET {set_clause} WHERE id = ?", [*vals, existing["id"]])
        return
    new_id = doc.get("_sqlite_id") or str(uuid.uuid4())
    if not dry_run:
        conn.execute(
            "INSERT INTO api_keys (id, " + ", ".join(cols) + ") VALUES (?" + ", ?" * len(cols) + ")",
            [new_id, *vals],
        )


def sync_mongo_to_sqlite(conn: sqlite3.Connection, mdb, dry_run: bool, delete_missing: bool) -> None:
    print("== Syncing system_prompts: MongoDB -> SQLite ==")
    mongo_prompts = list(mdb["system_prompts"].find({}))
    sqlite_prompts = {r["name"]: r for r in conn.execute("SELECT * FROM system_prompts").fetchall()}
    existing_prompt_ids = {r["id"] for r in sqlite_prompts.values()}

    # Map MongoDB prompt _id -> SQLite id (for api_keys.system_prompt_id rewrite)
    prompt_id_map: Dict[str, str] = {}
    inserted = updated = unchanged = 0

    for p in mongo_prompts:
        name = p.get("name")
        if not name:
            continue
        existing = sqlite_prompts.get(name)
        # Carry the Mongo _id forward as the SQLite id when inserting new rows
        # (uses string form; if it's an ObjectId we'd rather mint a UUID for portability),
        # unless that id is already taken by an unrelated row in the destination.
        mongo_id = mongo_id_str(p.get("_id"))
        sqlite_new_id = resolve_new_id(mongo_id, existing_prompt_ids)

        if existing:
            prompt_id_map[mongo_id] = existing["id"]
            changed = any(
                not values_equal(existing[f], p.get(f))
                for f in PROMPT_FIELDS if f in existing.keys()
            )
            if not changed:
                unchanged += 1
                continue
            print(f"  UPDATE prompt '{name}'")
            upsert_sqlite_prompt(conn, existing, p, dry_run)
            updated += 1
        else:
            print(f"  INSERT prompt '{name}' (id={sqlite_new_id})")
            doc = dict(p)
            doc["_sqlite_id"] = sqlite_new_id
            upsert_sqlite_prompt(conn, None, doc, dry_run)
            prompt_id_map[mongo_id] = sqlite_new_id
            inserted += 1

    if delete_missing:
        mongo_names = {p.get("name") for p in mongo_prompts}
        for name, row in sqlite_prompts.items():
            if name not in mongo_names:
                print(f"  DELETE prompt '{name}' (not in MongoDB)")
                if not dry_run:
                    conn.execute("DELETE FROM system_prompts WHERE id = ?", (row["id"],))
    print(f"  prompts: inserted={inserted} updated={updated} unchanged={unchanged}")
    if not dry_run:
        # Commit prompts now so a later api_keys failure doesn't roll back this progress too.
        conn.commit()

    print("== Syncing api_keys: MongoDB -> SQLite ==")
    mongo_keys = list(mdb["api_keys"].find({}))
    sqlite_rows = conn.execute("SELECT * FROM api_keys").fetchall()
    sqlite_keys = {key_identifier(dict(r)): r for r in sqlite_rows if key_identifier(dict(r))}
    existing_key_ids = {r["id"] for r in sqlite_rows}

    inserted = updated = unchanged = 0
    for k in mongo_keys:
        key_id = key_identifier(k)
        if not key_id:
            continue
        # Translate system_prompt_id through the prompt id map (if known).
        # If the Mongo doc's system_prompt_id isn't in the map, we fall back to
        # looking up the prompt name via MongoDB and resolving in SQLite.
        src_prompt_id = mongo_id_str(k.get("system_prompt_id"))
        translated = prompt_id_map.get(src_prompt_id) if src_prompt_id else None
        if src_prompt_id and translated is None:
            # Try to find the source prompt in Mongo and match by name in SQLite.
            mongo_prompt = mdb["system_prompts"].find_one({"_id": k.get("system_prompt_id")})
            if mongo_prompt and mongo_prompt.get("name"):
                sqlite_match = sqlite_prompts.get(mongo_prompt["name"])
                if sqlite_match:
                    translated = sqlite_match["id"]
            if not translated:
                print(f"  WARN api_key {key_display(k)}... references unknown system_prompt_id {src_prompt_id}")

        doc = dict(k)
        doc["system_prompt_id"] = translated if src_prompt_id else None

        existing = sqlite_keys.get(key_id)
        mongo_id = mongo_id_str(k.get("_id"))
        doc["_sqlite_id"] = resolve_new_id(mongo_id, existing_key_ids)

        if existing:
            # Compare normalized values
            changed = False
            for f in API_KEY_FIELDS:
                # Fields absent from the Mongo doc are preserved by the upsert, so skip them here too.
                if f not in doc or f not in existing.keys():
                    continue
                sv = normalize_key_field(f, existing[f])
                dv = normalize_key_field(f, doc[f])
                if f in ("active", "quota_throttle_enabled"):
                    sv_b = bool(sv) if sv is not None else None
                    dv_b = to_bool(dv)
                    if sv_b != dv_b:
                        changed = True
                        break
                elif not values_equal(sv, dv):
                    changed = True
                    break
            if not changed:
                unchanged += 1
                continue
            print(f"  UPDATE api_key {key_display(k)}...")
            upsert_sqlite_api_key(conn, existing, doc, dry_run)
            updated += 1
        else:
            print(f"  INSERT api_key {key_display(k)}... (id={doc['_sqlite_id']})")
            upsert_sqlite_api_key(conn, None, doc, dry_run)
            inserted += 1

    if delete_missing:
        mongo_ids = {key_identifier(k) for k in mongo_keys if key_identifier(k)}
        for key_id, row in sqlite_keys.items():
            if key_id not in mongo_ids:
                print(f"  DELETE api_key {key_display(dict(row))}... (not in MongoDB)")
                if not dry_run:
                    conn.execute("DELETE FROM api_keys WHERE id = ?", (row["id"],))
    print(f"  api_keys: inserted={inserted} updated={updated} unchanged={unchanged}")


# --- SQLite -> PostgreSQL ----------------------------------------------------

def ensure_postgres_auth_schema(pg_conn) -> None:
    pg_conn.execute("""
        CREATE TABLE IF NOT EXISTS system_prompts (
            id TEXT PRIMARY KEY,
            name TEXT UNIQUE NOT NULL,
            prompt TEXT NOT NULL,
            version TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)
    pg_conn.execute("""
        CREATE TABLE IF NOT EXISTS api_keys (
            id TEXT PRIMARY KEY,
            api_key_hash TEXT NOT NULL,
            key_suffix TEXT,
            client_name TEXT NOT NULL,
            notes TEXT,
            active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            adapter_name TEXT,
            system_prompt_id TEXT,
            quota_daily_limit INTEGER,
            quota_monthly_limit INTEGER,
            quota_throttle_enabled INTEGER,
            quota_throttle_priority INTEGER,
            allowed_user_ids TEXT,
            allowed_emails TEXT,
            expires_at TEXT,
            expiration_policy TEXT,
            expiration_justification TEXT
        )
    """)
    if not postgres_index_exists(pg_conn, "idx_system_prompts_name"):
        pg_conn.execute("CREATE INDEX IF NOT EXISTS idx_system_prompts_name ON system_prompts(name)")
    # Bring a pre-existing api_keys table up to the current column set.
    migrate_postgres_api_keys_columns(pg_conn)


def postgres_table_exists(pg_conn, table: str) -> bool:
    row = pg_conn.execute("SELECT to_regclass(%s) AS table_name", (table,)).fetchone()
    return bool(row and row.get("table_name"))


def postgres_index_exists(pg_conn, index: str) -> bool:
    row = pg_conn.execute(
        "SELECT 1 AS found FROM pg_indexes WHERE schemaname = current_schema() AND indexname = %s", (index,)
    ).fetchone()
    return row is not None


def migrate_postgres_api_keys_columns(pg_conn) -> None:
    """Add columns newer than the original api_keys schema to a pre-existing
    table without creating the table if it's absent (used when PostgreSQL is
    only a read source, so we don't want to conjure tables in it)."""
    if not postgres_table_exists(pg_conn, "api_keys"):
        return
    # Check first: ALTER TABLE takes an ACCESS EXCLUSIVE lock (and CREATE INDEX a
    # SHARE lock) even when nothing changes, which would block live key lookups
    # until this transaction ends.
    present = {
        row["column_name"] for row in pg_conn.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = 'api_keys'"
        ).fetchall()
    }
    for col in ("api_key_hash", "key_suffix", "allowed_user_ids", "allowed_emails",
                "expires_at", "expiration_policy", "expiration_justification"):
        if col not in present:
            pg_conn.execute(f"ALTER TABLE api_keys ADD COLUMN IF NOT EXISTS {col} TEXT")
    if not postgres_index_exists(pg_conn, "idx_api_keys_api_key_hash"):
        pg_conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_api_keys_api_key_hash ON api_keys(api_key_hash)")


def read_postgres_prompts(pg_conn) -> List[Dict[str, Any]]:
    if not postgres_table_exists(pg_conn, "system_prompts"):
        return []
    rows = pg_conn.execute(
        "SELECT id, name, prompt, version, created_at, updated_at FROM system_prompts"
    ).fetchall()
    return [postgres_row_to_prompt(row) for row in rows]


def read_postgres_api_keys(pg_conn) -> List[Dict[str, Any]]:
    if not postgres_table_exists(pg_conn, "api_keys"):
        return []
    rows = pg_conn.execute(
        """
        SELECT id, api_key_hash, key_suffix, client_name, notes, active, created_at,
               adapter_name, system_prompt_id, quota_daily_limit, quota_monthly_limit,
               quota_throttle_enabled, quota_throttle_priority,
               allowed_user_ids, allowed_emails, expires_at,
               expiration_policy, expiration_justification
        FROM api_keys
        """
    ).fetchall()
    return [postgres_row_to_api_key(row) for row in rows]


def upsert_postgres_prompt(pg_conn, existing: Optional[Dict[str, Any]], doc: Dict[str, Any], dry_run: bool) -> str:
    if existing:
        fields = [f for f in PROMPT_FIELDS if f in doc and doc.get(f) is not None]
        if fields and not dry_run:
            set_clause = ", ".join(f'"{f}" = %s' for f in fields)
            pg_conn.execute(
                f"UPDATE system_prompts SET {set_clause} WHERE id = %s",
                [*[doc[f] for f in fields], existing["id"]],
            )
        return existing["id"]

    new_id = doc.get("_postgres_id") or str(uuid.uuid4())
    values = {
        "name": doc.get("name"),
        "prompt": doc.get("prompt"),
        "version": doc.get("version") or "1.0",
        "created_at": doc.get("created_at") or now_iso(),
        "updated_at": doc.get("updated_at") or now_iso(),
    }
    if not dry_run:
        pg_conn.execute(
            """
            INSERT INTO system_prompts (id, name, prompt, version, created_at, updated_at)
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            [
                new_id,
                values["name"],
                values["prompt"],
                values["version"],
                values["created_at"],
                values["updated_at"],
            ],
        )
    return new_id


def upsert_postgres_api_key(pg_conn, existing: Optional[Dict[str, Any]], doc: Dict[str, Any], dry_run: bool) -> str:
    desired_cols = API_KEY_FIELDS
    values = dict(doc)
    for key in ("active", "quota_throttle_enabled"):
        if values.get(key) is not None:
            values[key] = 1 if to_bool(values[key]) else 0
    for key in ("allowed_user_ids", "allowed_emails", "expires_at"):
        if key in values:  # absent = source lacks the column: keep the destination's value
            values[key] = to_sqlite_value(values[key])

    if existing:
        fields = [f for f in desired_cols if f in values]
        if fields and not dry_run:
            set_clause = ", ".join(f'"{f}" = %s' for f in fields)
            pg_conn.execute(
                f"UPDATE api_keys SET {set_clause} WHERE id = %s",
                [*[values.get(f) for f in fields], existing["id"]],
            )
        return existing["id"]

    new_id = values.get("_postgres_id") or str(uuid.uuid4())
    insert_values = {
        "api_key_hash": values.get("api_key_hash"),
        "key_suffix": values.get("key_suffix"),
        "client_name": values.get("client_name"),
        "notes": values.get("notes"),
        "active": values.get("active") if values.get("active") is not None else 1,
        "created_at": values.get("created_at") or now_iso(),
        "adapter_name": values.get("adapter_name"),
        "system_prompt_id": values.get("system_prompt_id"),
        "quota_daily_limit": values.get("quota_daily_limit"),
        "quota_monthly_limit": values.get("quota_monthly_limit"),
        "quota_throttle_enabled": values.get("quota_throttle_enabled"),
        "quota_throttle_priority": values.get("quota_throttle_priority"),
        "allowed_user_ids": values.get("allowed_user_ids"),
        "allowed_emails": values.get("allowed_emails"),
        "expires_at": values.get("expires_at"),
        "expiration_policy": values.get("expiration_policy"),
        "expiration_justification": values.get("expiration_justification"),
    }
    if not dry_run:
        pg_conn.execute(
            """
            INSERT INTO api_keys (
                id, api_key_hash, key_suffix, client_name, notes, active, created_at,
                adapter_name, system_prompt_id, quota_daily_limit,
                quota_monthly_limit, quota_throttle_enabled, quota_throttle_priority,
                allowed_user_ids, allowed_emails, expires_at,
                expiration_policy, expiration_justification
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            [
                new_id,
                insert_values["api_key_hash"],
                insert_values["key_suffix"],
                insert_values["client_name"],
                insert_values["notes"],
                insert_values["active"],
                insert_values["created_at"],
                insert_values["adapter_name"],
                insert_values["system_prompt_id"],
                insert_values["quota_daily_limit"],
                insert_values["quota_monthly_limit"],
                insert_values["quota_throttle_enabled"],
                insert_values["quota_throttle_priority"],
                insert_values["allowed_user_ids"],
                insert_values["allowed_emails"],
                insert_values["expires_at"],
                insert_values["expiration_policy"],
                insert_values["expiration_justification"],
            ],
        )
    return new_id


def sync_sqlite_to_postgres(
    sqlite_conn: sqlite3.Connection,
    pg_conn,
    dry_run: bool,
    delete_missing: bool,
) -> None:
    # Always ensure/migrate the schema, even on a dry run: reading api_key_hash/
    # key_suffix below requires the columns to exist, and main() rolls back the
    # transaction for a dry run anyway so nothing is actually persisted.
    ensure_postgres_auth_schema(pg_conn)

    print("== Syncing system_prompts: SQLite -> PostgreSQL ==")
    sqlite_prompts = read_sqlite_prompts(sqlite_conn)
    postgres_prompts = read_postgres_prompts(pg_conn)
    postgres_by_name = {p["name"]: p for p in postgres_prompts if p.get("name")}
    existing_prompt_ids = {p["id"] for p in postgres_prompts if p.get("id")}

    prompt_id_map: Dict[str, str] = {}
    inserted = updated = unchanged = 0

    for p in sqlite_prompts:
        name = p.get("name")
        if not name:
            continue
        existing = postgres_by_name.get(name)
        source_id = p.get("id")

        if existing:
            if source_id:
                prompt_id_map[source_id] = existing["id"]
            changed = any(
                f in p and not values_equal(existing.get(f), p.get(f))
                for f in PROMPT_FIELDS
            )
            if not changed:
                unchanged += 1
                continue
            print(f"  UPDATE prompt '{name}'")
            upsert_postgres_prompt(pg_conn, existing, p, dry_run)
            updated += 1
        else:
            new_id = resolve_new_id(source_id, existing_prompt_ids)
            print(f"  INSERT prompt '{name}' (id={new_id})")
            doc = dict(p)
            doc["_postgres_id"] = new_id
            upsert_postgres_prompt(pg_conn, None, doc, dry_run)
            if source_id:
                prompt_id_map[source_id] = new_id
            inserted += 1

    if delete_missing:
        sqlite_names = {p.get("name") for p in sqlite_prompts}
        for p in postgres_prompts:
            if p.get("name") not in sqlite_names:
                print(f"  DELETE prompt '{p['name']}' (not in SQLite)")
                if not dry_run:
                    pg_conn.execute("DELETE FROM system_prompts WHERE id = %s", (p["id"],))
    print(f"  prompts: inserted={inserted} updated={updated} unchanged={unchanged}")
    if not dry_run:
        # Commit prompts now so a later api_keys failure doesn't roll back this progress too.
        pg_conn.commit()

    print("== Syncing api_keys: SQLite -> PostgreSQL ==")
    sqlite_keys = read_sqlite_api_keys(sqlite_conn)
    postgres_keys = read_postgres_api_keys(pg_conn)
    postgres_by_id = {key_identifier(k): k for k in postgres_keys if key_identifier(k)}
    existing_key_ids = {k["id"] for k in postgres_keys if k.get("id")}

    inserted = updated = unchanged = 0
    for k in sqlite_keys:
        key_id = key_identifier(k)
        if not key_id:
            continue

        doc = dict(k)
        source_prompt_id = k.get("system_prompt_id")
        if source_prompt_id:
            translated = prompt_id_map.get(source_prompt_id)
            if translated:
                doc["system_prompt_id"] = translated
            else:
                print(f"  WARN api_key {key_display(k)}... references unknown system_prompt_id {source_prompt_id}")
                doc["system_prompt_id"] = None

        existing = postgres_by_id.get(key_id)
        source_id = k.get("id")
        doc["_postgres_id"] = resolve_new_id(source_id, existing_key_ids)

        if existing:
            changed = False
            for f in API_KEY_FIELDS:
                if f not in doc:
                    continue
                sv = existing.get(f)
                dv = doc.get(f)
                if f in ("active", "quota_throttle_enabled"):
                    if (bool(sv) if sv is not None else None) != to_bool(dv):
                        changed = True
                        break
                elif not values_equal(sv, dv):
                    changed = True
                    break
            if not changed:
                unchanged += 1
                continue
            print(f"  UPDATE api_key {key_display(k)}...")
            upsert_postgres_api_key(pg_conn, existing, doc, dry_run)
            updated += 1
        else:
            print(f"  INSERT api_key {key_display(k)}... (id={doc['_postgres_id']})")
            upsert_postgres_api_key(pg_conn, None, doc, dry_run)
            inserted += 1

    if delete_missing:
        sqlite_ids = {key_identifier(k) for k in sqlite_keys if key_identifier(k)}
        for k in postgres_keys:
            if key_identifier(k) not in sqlite_ids:
                print(f"  DELETE api_key {key_display(k)}... (not in SQLite)")
                if not dry_run:
                    pg_conn.execute("DELETE FROM api_keys WHERE id = %s", (k["id"],))
    print(f"  api_keys: inserted={inserted} updated={updated} unchanged={unchanged}")


# --- PostgreSQL -> SQLite ----------------------------------------------------

def sync_postgres_to_sqlite(pg_conn, sqlite_conn: sqlite3.Connection, dry_run: bool, delete_missing: bool) -> None:
    # Migrate a pre-existing api_keys table missing api_key_hash/key_suffix so
    # the SELECT below doesn't raise UndefinedColumn.
    migrate_postgres_api_keys_columns(pg_conn)

    print("== Syncing system_prompts: PostgreSQL -> SQLite ==")
    postgres_prompts = read_postgres_prompts(pg_conn)
    sqlite_prompts = {
        r["name"]: r
        for r in sqlite_conn.execute("SELECT * FROM system_prompts").fetchall()
        if r["name"]
    }
    existing_prompt_ids = {r["id"] for r in sqlite_prompts.values()}

    # Map PostgreSQL prompt id -> SQLite prompt id for api_keys.system_prompt_id rewrite.
    prompt_id_map: Dict[str, str] = {}
    inserted = updated = unchanged = 0

    for p in postgres_prompts:
        name = p.get("name")
        if not name:
            continue
        existing = sqlite_prompts.get(name)
        source_id = p.get("id")
        if existing:
            if source_id:
                prompt_id_map[source_id] = existing["id"]
            changed = any(
                f in p and not values_equal(existing[f], p.get(f))
                for f in PROMPT_FIELDS if f in existing.keys()
            )
            if not changed:
                unchanged += 1
                continue
            print(f"  UPDATE prompt '{name}'")
            upsert_sqlite_prompt(sqlite_conn, existing, p, dry_run)
            updated += 1
        else:
            new_id = resolve_new_id(source_id, existing_prompt_ids)
            print(f"  INSERT prompt '{name}' (id={new_id})")
            doc = dict(p)
            doc["_sqlite_id"] = new_id
            upsert_sqlite_prompt(sqlite_conn, None, doc, dry_run)
            if source_id:
                prompt_id_map[source_id] = new_id
            inserted += 1

    if delete_missing:
        postgres_names = {p.get("name") for p in postgres_prompts}
        for name, row in sqlite_prompts.items():
            if name not in postgres_names:
                print(f"  DELETE prompt '{name}' (not in PostgreSQL)")
                if not dry_run:
                    sqlite_conn.execute("DELETE FROM system_prompts WHERE id = ?", (row["id"],))
    print(f"  prompts: inserted={inserted} updated={updated} unchanged={unchanged}")
    if not dry_run:
        # Commit prompts now so a later api_keys failure doesn't roll back this progress too.
        sqlite_conn.commit()

    print("== Syncing api_keys: PostgreSQL -> SQLite ==")
    postgres_keys = read_postgres_api_keys(pg_conn)
    sqlite_rows = sqlite_conn.execute("SELECT * FROM api_keys").fetchall()
    sqlite_keys = {key_identifier(dict(r)): r for r in sqlite_rows if key_identifier(dict(r))}
    existing_key_ids = {r["id"] for r in sqlite_rows}

    inserted = updated = unchanged = 0
    for k in postgres_keys:
        key_id = key_identifier(k)
        if not key_id:
            continue

        doc = dict(k)
        source_prompt_id = k.get("system_prompt_id")
        if source_prompt_id:
            translated = prompt_id_map.get(source_prompt_id)
            if translated:
                doc["system_prompt_id"] = translated
            else:
                print(f"  WARN api_key {key_display(k)}... references unknown system_prompt_id {source_prompt_id}")
                doc["system_prompt_id"] = None

        existing = sqlite_keys.get(key_id)
        source_id = k.get("id")
        doc["_sqlite_id"] = resolve_new_id(source_id, existing_key_ids)

        if existing:
            changed = False
            for f in API_KEY_FIELDS:
                if f not in doc or f not in existing.keys():
                    continue
                sv = normalize_key_field(f, existing[f])
                dv = doc.get(f)
                if f in ("active", "quota_throttle_enabled"):
                    if (bool(sv) if sv is not None else None) != to_bool(dv):
                        changed = True
                        break
                elif not values_equal(sv, dv):
                    changed = True
                    break
            if not changed:
                unchanged += 1
                continue
            print(f"  UPDATE api_key {key_display(k)}...")
            upsert_sqlite_api_key(sqlite_conn, existing, doc, dry_run)
            updated += 1
        else:
            print(f"  INSERT api_key {key_display(k)}... (id={doc['_sqlite_id']})")
            upsert_sqlite_api_key(sqlite_conn, None, doc, dry_run)
            inserted += 1

    if delete_missing:
        postgres_ids = {key_identifier(k) for k in postgres_keys if key_identifier(k)}
        for key_id, row in sqlite_keys.items():
            if key_id not in postgres_ids:
                print(f"  DELETE api_key {key_display(dict(row))}... (not in PostgreSQL)")
                if not dry_run:
                    sqlite_conn.execute("DELETE FROM api_keys WHERE id = ?", (row["id"],))
    print(f"  api_keys: inserted={inserted} updated={updated} unchanged={unchanged}")


# --- SQLite -> SQLite --------------------------------------------------------

def sync_sqlite_to_sqlite(
    source_conn: sqlite3.Connection,
    dest_conn: sqlite3.Connection,
    dry_run: bool,
    delete_missing: bool,
) -> None:
    print("== Syncing system_prompts: SQLite -> SQLite ==")
    source_prompts = read_sqlite_prompts(source_conn)
    dest_prompts = {
        r["name"]: r
        for r in dest_conn.execute("SELECT * FROM system_prompts").fetchall()
        if r["name"]
    }
    existing_prompt_ids = {r["id"] for r in dest_prompts.values()}

    # Map source prompt id -> destination prompt id for api_keys.system_prompt_id.
    prompt_id_map: Dict[str, str] = {}
    inserted = updated = unchanged = 0

    for p in source_prompts:
        name = p.get("name")
        if not name:
            continue
        existing = dest_prompts.get(name)
        source_id = p.get("id")
        if existing:
            if source_id:
                prompt_id_map[source_id] = existing["id"]
            changed = any(
                f in p and not values_equal(existing[f], p.get(f))
                for f in PROMPT_FIELDS if f in existing.keys()
            )
            if not changed:
                unchanged += 1
                continue
            print(f"  UPDATE prompt '{name}'")
            upsert_sqlite_prompt(dest_conn, existing, p, dry_run)
            updated += 1
        else:
            new_id = resolve_new_id(source_id, existing_prompt_ids)
            print(f"  INSERT prompt '{name}' (id={new_id})")
            doc = dict(p)
            doc["_sqlite_id"] = new_id
            upsert_sqlite_prompt(dest_conn, None, doc, dry_run)
            if source_id:
                prompt_id_map[source_id] = new_id
            inserted += 1

    if delete_missing:
        source_names = {p.get("name") for p in source_prompts}
        for name, row in dest_prompts.items():
            if name not in source_names:
                print(f"  DELETE prompt '{name}' (not in source SQLite)")
                if not dry_run:
                    dest_conn.execute("DELETE FROM system_prompts WHERE id = ?", (row["id"],))
    print(f"  prompts: inserted={inserted} updated={updated} unchanged={unchanged}")
    if not dry_run:
        # Commit prompts now so a later api_keys failure doesn't roll back this progress too.
        dest_conn.commit()

    print("== Syncing api_keys: SQLite -> SQLite ==")
    source_keys = read_sqlite_api_keys(source_conn)
    dest_rows = dest_conn.execute("SELECT * FROM api_keys").fetchall()
    dest_keys = {key_identifier(dict(r)): r for r in dest_rows if key_identifier(dict(r))}
    existing_key_ids = {r["id"] for r in dest_rows}

    inserted = updated = unchanged = 0
    for k in source_keys:
        key_id = key_identifier(k)
        if not key_id:
            continue

        doc = dict(k)
        source_prompt_id = k.get("system_prompt_id")
        if source_prompt_id:
            translated = prompt_id_map.get(source_prompt_id)
            if translated:
                doc["system_prompt_id"] = translated
            else:
                print(f"  WARN api_key {key_display(k)}... references unknown system_prompt_id {source_prompt_id}")
                doc["system_prompt_id"] = None

        existing = dest_keys.get(key_id)
        source_id = k.get("id")
        doc["_sqlite_id"] = resolve_new_id(source_id, existing_key_ids)

        if existing:
            changed = False
            for f in API_KEY_FIELDS:
                if f not in doc or f not in existing.keys():
                    continue
                sv = normalize_key_field(f, existing[f])
                dv = doc.get(f)
                if f in ("active", "quota_throttle_enabled"):
                    if (bool(sv) if sv is not None else None) != to_bool(dv):
                        changed = True
                        break
                elif not values_equal(sv, dv):
                    changed = True
                    break
            if not changed:
                unchanged += 1
                continue
            print(f"  UPDATE api_key {key_display(k)}...")
            upsert_sqlite_api_key(dest_conn, existing, doc, dry_run)
            updated += 1
        else:
            print(f"  INSERT api_key {key_display(k)}... (id={doc['_sqlite_id']})")
            upsert_sqlite_api_key(dest_conn, None, doc, dry_run)
            inserted += 1

    if delete_missing:
        source_ids = {key_identifier(k) for k in source_keys if key_identifier(k)}
        for key_id, row in dest_keys.items():
            if key_id not in source_ids:
                print(f"  DELETE api_key {key_display(dict(row))}... (not in source SQLite)")
                if not dry_run:
                    dest_conn.execute("DELETE FROM api_keys WHERE id = ?", (row["id"],))
    print(f"  api_keys: inserted={inserted} updated={updated} unchanged={unchanged}")


# --- Pepper fingerprint check ------------------------------------------------

# Mirrors server/services/api_key_service.py (_pepper_fingerprint and the
# system_state document id written by _check_pepper_rotation).
PEPPER_STATE_ID = "api_key_pepper_fingerprint:api_keys"
DEFAULT_PEPPER_FINGERPRINT = hashlib.sha256(
    b"orbit-insecure-default-pepper-set-ORBIT_API_KEY_PEPPER"
).hexdigest()[:16]


def _fingerprint_from_state(doc: Optional[Dict[str, Any]]) -> Optional[str]:
    if not doc:
        return None
    return doc.get("value_text") or (doc.get("value") if isinstance(doc.get("value"), str) else None)


# The lookups below are advisory: a missing table or a role without access to
# system_state yields None ("unknown") rather than aborting the sync.

def sqlite_pepper_fingerprint(conn: sqlite3.Connection) -> Optional[str]:
    try:
        row = conn.execute("SELECT * FROM system_state WHERE id = ?", (PEPPER_STATE_ID,)).fetchone()
    except sqlite3.DatabaseError:
        return None
    return _fingerprint_from_state(dict(row) if row else None)


def postgres_pepper_fingerprint(pg_conn) -> Optional[str]:
    import psycopg
    try:
        # Savepoint (or its own transaction when idle), so a failed lookup
        # doesn't leave the sync's transaction aborted.
        with pg_conn.transaction():
            if not postgres_table_exists(pg_conn, "system_state"):
                return None
            row = pg_conn.execute("SELECT * FROM system_state WHERE id = %s", (PEPPER_STATE_ID,)).fetchone()
    except psycopg.Error:
        return None
    return _fingerprint_from_state(row)


def mongo_pepper_fingerprint(mdb) -> Optional[str]:
    from pymongo.errors import PyMongoError
    try:
        return _fingerprint_from_state(mdb["system_state"].find_one({"_id": PEPPER_STATE_ID}))
    except PyMongoError:
        return None


def report_pepper_fingerprints(source_label: str, source_fp: Optional[str],
                               dest_label: str, dest_fp: Optional[str]) -> None:
    """Warn when copied keys are unlikely to validate on the destination server.

    Fingerprints reflect the pepper each server used at its *last* startup, so
    they can be stale (or absent if a server never ran against that backend).
    """
    def describe(fp: Optional[str]) -> str:
        if fp is None:
            return "unknown (not recorded, or system_state not readable)"
        if fp == DEFAULT_PEPPER_FINGERPRINT:
            return f"{fp} (insecure built-in default: neither ORBIT_API_KEY_PEPPER nor api_keys.hash_pepper was set)"
        return fp

    print(f"Pepper fingerprint ({source_label}): {describe(source_fp)}")
    print(f"Pepper fingerprint ({dest_label}): {describe(dest_fp)}")
    if source_fp and dest_fp and source_fp != dest_fp:
        print(
            "WARNING: source and destination servers last ran with DIFFERENT API key peppers.\n"
            "         Copied keys will be rejected as invalid unless the destination server runs with the\n"
            "         same effective pepper as the source server (ORBIT_API_KEY_PEPPER, else api_keys.hash_pepper;\n"
            "         see docs/security/api-key-pepper-setup.md#how-it-works). Set it there and restart.",
            file=sys.stderr,
        )
    elif DEFAULT_PEPPER_FINGERPRINT in (source_fp, dest_fp):
        print("WARNING: a server ran with the insecure built-in pepper; set ORBIT_API_KEY_PEPPER "
              "(or api_keys.hash_pepper) to the same value on both servers.", file=sys.stderr)
    print()


def _looks_like_uuid(value: str) -> bool:
    try:
        uuid.UUID(str(value))
        return True
    except (ValueError, AttributeError, TypeError):
        return False


def resolve_new_id(source_id: Optional[str], existing_ids: set) -> str:
    """Pick an id for a brand-new row in the destination.

    Reuses the source row's id when it's a UUID and not already taken by some
    *other* row in the destination (two databases seeded from the same
    orbit.db.default template can carry the same example-prompt/API-key UUID
    under different natural keys, which would otherwise collide on insert).
    Mutates existing_ids with the chosen id so later rows in the same sync
    pass don't collide with each other either.
    """
    new_id = source_id if (source_id and _looks_like_uuid(source_id) and source_id not in existing_ids) else str(uuid.uuid4())
    existing_ids.add(new_id)
    return new_id


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync api_keys and system_prompts between auth backends.")
    parser.add_argument("--direction", required=True,
                        choices=["sqlite-to-mongo", "mongo-to-sqlite", "sqlite-to-sqlite",
                                 "sqlite-to-postgres", "postgres-to-sqlite"],
                        help="Copy direction. Destination is upserted from source.")
    parser.add_argument("-d", "--db", default=str(DEFAULT_DB),
                        help=(
                            "Path to SQLite database for MongoDB/PostgreSQL directions; "
                            f"destination SQLite database for sqlite-to-sqlite if --dest-db is omitted (default: {DEFAULT_DB})"
                        ))
    parser.add_argument("--source-db", default=None,
                        help="Source SQLite database path for sqlite-to-sqlite")
    parser.add_argument("--dest-db", default=None,
                        help="Destination SQLite database path for sqlite-to-sqlite")
    parser.add_argument("--mongo-db", default=None,
                        help="MongoDB database name (defaults to INTERNAL_SERVICES_MONGODB_DB or 'orbit')")
    parser.add_argument("--postgres-db", default=None,
                        help="PostgreSQL database name (defaults to INTERNAL_SERVICES_POSTGRES_DB or 'orbit')")
    parser.add_argument("--dry-run", action="store_true",
                        help="Show planned changes without writing to the destination")
    parser.add_argument("--delete-missing", action="store_true",
                        help="Delete rows in destination that are not present in source")
    args = parser.parse_args()

    load_dotenv(PROJECT_ROOT / ".env")

    db_path = Path(args.db).expanduser().resolve()
    if args.direction == "sqlite-to-sqlite":
        if not args.source_db:
            print("ERROR: --source-db is required for sqlite-to-sqlite", file=sys.stderr)
            return 2
        source_path = Path(args.source_db).expanduser().resolve()
        dest_path = Path(args.dest_db).expanduser().resolve() if args.dest_db else db_path
        if source_path == dest_path:
            print("ERROR: source and destination SQLite databases must be different files", file=sys.stderr)
            return 2

        print(f"Source SQLite:      {source_path}")
        print(f"Destination SQLite: {dest_path}")
        print(f"Direction: {args.direction}{' (DRY RUN)' if args.dry_run else ''}")
        print()

        source_conn = open_sqlite(source_path)
        dest_conn = open_sqlite(dest_path)
        require_current_sqlite_destination(dest_conn, dest_path)
        report_pepper_fingerprints("source SQLite", sqlite_pepper_fingerprint(source_conn),
                                   "destination SQLite", sqlite_pepper_fingerprint(dest_conn))
        try:
            sync_sqlite_to_sqlite(source_conn, dest_conn, args.dry_run, args.delete_missing)
            if not args.dry_run:
                dest_conn.commit()
        finally:
            source_conn.close()
            dest_conn.close()
    elif args.direction == "sqlite-to-postgres":
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as e:
            print(f"ERROR importing psycopg: {e}", file=sys.stderr)
            return 2

        pg_config = build_postgres_config(args.postgres_db)
        safe_host = f"{pg_config['host']}:{pg_config['port']}/{pg_config['dbname']}"

        print(f"SQLite:    {db_path}")
        print(f"PostgreSQL: {safe_host}")
        print(f"Direction: {args.direction}{' (DRY RUN)' if args.dry_run else ''}")
        print()

        conn = open_sqlite(db_path)
        try:
            pg_conn = psycopg.connect(**pg_config, row_factory=dict_row)
        except Exception as e:
            print(f"ERROR connecting to PostgreSQL: {e}", file=sys.stderr)
            conn.close()
            return 2

        try:
            report_pepper_fingerprints("SQLite", sqlite_pepper_fingerprint(conn),
                                       "PostgreSQL", postgres_pepper_fingerprint(pg_conn))
            sync_sqlite_to_postgres(conn, pg_conn, args.dry_run, args.delete_missing)
            if not args.dry_run:
                pg_conn.commit()
            else:
                pg_conn.rollback()
        except Exception:
            pg_conn.rollback()
            raise
        finally:
            conn.close()
            pg_conn.close()
    elif args.direction == "postgres-to-sqlite":
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as e:
            print(f"ERROR importing psycopg: {e}", file=sys.stderr)
            return 2

        pg_config = build_postgres_config(args.postgres_db)
        safe_host = f"{pg_config['host']}:{pg_config['port']}/{pg_config['dbname']}"

        print(f"PostgreSQL: {safe_host}")
        print(f"SQLite:     {db_path}")
        print(f"Direction: {args.direction}{' (DRY RUN)' if args.dry_run else ''}")
        print()

        try:
            pg_conn = psycopg.connect(**pg_config, row_factory=dict_row)
        except Exception as e:
            print(f"ERROR connecting to PostgreSQL: {e}", file=sys.stderr)
            return 2

        conn = open_sqlite(db_path)
        require_current_sqlite_destination(conn, db_path)
        try:
            report_pepper_fingerprints("PostgreSQL", postgres_pepper_fingerprint(pg_conn),
                                       "SQLite", sqlite_pepper_fingerprint(conn))
            sync_postgres_to_sqlite(pg_conn, conn, args.dry_run, args.delete_missing)
            if not args.dry_run:
                conn.commit()
                pg_conn.commit()
            else:
                pg_conn.rollback()
        except Exception:
            pg_conn.rollback()
            raise
        finally:
            conn.close()
            pg_conn.close()
    else:
        mongo_uri, default_db = build_mongo_uri()
        mongo_db_name = args.mongo_db or default_db

        print(f"SQLite:  {db_path}")
        print(f"MongoDB: {mongo_uri.split('@')[-1]} (db={mongo_db_name})")
        print(f"Direction: {args.direction}{' (DRY RUN)' if args.dry_run else ''}")
        print()

        conn = open_sqlite(db_path)
        if args.direction == "mongo-to-sqlite":
            require_current_sqlite_destination(conn, db_path)
        client = MongoClient(mongo_uri, serverSelectionTimeoutMS=5000)
        try:
            client.admin.command("ping")
        except Exception as e:
            print(f"ERROR connecting to MongoDB: {e}", file=sys.stderr)
            conn.close()
            client.close()
            return 2

        mdb = client[mongo_db_name]
        if args.direction == "sqlite-to-mongo":
            report_pepper_fingerprints("SQLite", sqlite_pepper_fingerprint(conn),
                                       "MongoDB", mongo_pepper_fingerprint(mdb))
        else:
            report_pepper_fingerprints("MongoDB", mongo_pepper_fingerprint(mdb),
                                       "SQLite", sqlite_pepper_fingerprint(conn))

        try:
            if args.direction == "sqlite-to-mongo":
                sync_sqlite_to_mongo(conn, mdb, args.dry_run, args.delete_missing)
            else:
                sync_mongo_to_sqlite(conn, mdb, args.dry_run, args.delete_missing)
                if not args.dry_run:
                    conn.commit()
        finally:
            conn.close()
            client.close()

    print("\nDone.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
