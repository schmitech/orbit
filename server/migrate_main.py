"""
ORBIT offline migrations
========================

Runs a migration directly against the configured database, without serving HTTP.

    session-owners   Backfill chat-session owner records (ORBIT v2.3). Stop every
                     ORBIT server and worker first; keep pre-v2.3 servers out of
                     service afterwards. See docs/roadmap/complete/session-ownership-keyless-lanes.md.

Usage (prefer the CLI):
    ./bin/orbit.sh migrate session-owners [--config CONFIG_PATH] [--dry-run] [--yes]
    python server/migrate_main.py session-owners [--config CONFIG_PATH] [--dry-run] [--yes]
"""

import argparse
import asyncio
import os
import sys

from config.config_manager import load_config
from main import load_environment
from services.database_service import DatabaseError, create_database_service
from services.session_owner_migration import (
    ChatHistorySchemaOutdatedError,
    MigrationIncompleteError,
    migrate_session_owners,
)

_DEFAULT_CONFIGS = ('../config/config.yaml', 'config/config.yaml', 'config.yaml')

_WARNING = (
    "This backfills owner records for chat sessions written before ORBIT v2.3.\n"
    "Every ORBIT server and worker using this database must be stopped first, and\n"
    "pre-v2.3 servers must stay out of service afterwards."
)


def _resolve_config(path):
    if path:
        return path
    for candidate in _DEFAULT_CONFIGS:
        if os.path.exists(candidate):
            return os.path.abspath(candidate)
    return None


def _print_report(report) -> None:
    if report["already_migrated"]:
        print("Already migrated: the completion marker exists. Nothing changed.")
        if report.get("unstamped_rows"):
            print(
                f"{report['unstamped_rows']} row(s) have no owner stamp: they are invisible to every "
                "caller. Rows written after the cutover mean a pre-v2.3 worker is still running."
            )
        return
    sessions = report["sessions"]
    prefix = "Would backfill" if report["dry_run"] else "Backfilled"
    print(
        f"{prefix} {sum(sessions.values())} session(s): {sessions['key']} keyed, "
        f"{sessions['legacy']} legacy (masked key), {sessions['keyless']} keyless, "
        f"{sessions['denied']} denied (mixed ownership)."
    )
    if report["resumed_sessions"]:
        print(f"Resumed {report['resumed_sessions']} session(s) from an interrupted run.")
    if not report["dry_run"]:
        print(f"Stamped {report['rows_stamped']} row(s).")
    if report["rows_without_session"]:
        print(f"{report['rows_without_session']} row(s) have no session id and were left as is.")
    if report["skipped_sessions"]:
        print(
            f"Left {len(report['skipped_sessions'])} session(s) alone (owned by a v2.3 server, "
            "but holding rows written by an older one; those rows stay invisible):"
        )
        for session_id in report["skipped_sessions"][:20]:
            print(f"  {session_id}")
    if report["marker_written"]:
        print("Completion marker written: upgraded servers will now serve chat history.")
    if sessions["denied"] and not report["dry_run"]:
        print("Denied sessions are refused to every caller until resolved by an administrator.")


async def _session_owners(config_path, dry_run: bool) -> int:
    config = load_config(config_path)
    if not config:
        print("Could not load the configuration.", file=sys.stderr)
        return 1
    collection = config.get('chat_history', {}).get('collection_name', 'chat_history')
    backend = config.get('internal_services', {}).get('backend', {}).get('type', 'mongodb')
    if dry_run and backend != 'mongodb':
        # Opening a SQL database creates its tables and indexes (and a missing
        # SQLite file), so there is no read-only dry run there. SQL databases are
        # not migrated in place anyway: a pre-v2.3 one must be recreated.
        print(
            f"--dry-run is supported on MongoDB only (backend: {backend}). SQLite and Postgres "
            "databases created before v2.3 are not migrated in place: recreate them.",
            file=sys.stderr,
        )
        return 1
    db = create_database_service(config)
    await db.initialize()
    try:
        report = await migrate_session_owners(db, collection=collection, dry_run=dry_run)
    except ChatHistorySchemaOutdatedError as e:
        print(str(e), file=sys.stderr)
        return 1
    except (MigrationIncompleteError, DatabaseError) as e:
        print(
            f"Migration incomplete: {e} The completion marker was not written; "
            "fix the database problem and run the command again (it resumes).",
            file=sys.stderr,
        )
        return 1
    finally:
        db.close()
    _print_report(report)
    return 0


def parse_arguments(argv=None):
    parser = argparse.ArgumentParser(description='ORBIT offline migrations')
    sub = parser.add_subparsers(dest='migration', required=True)
    owners = sub.add_parser('session-owners', help='Backfill chat-session owner records (v2.3)')
    owners.add_argument('--config', type=str, help='Path to configuration file')
    owners.add_argument('--dry-run', action='store_true', help='Report what would be backfilled; change nothing')
    owners.add_argument('--yes', action='store_true', help='Do not ask for confirmation')
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_arguments(argv)
    load_environment()
    if not args.dry_run and not args.yes:
        print(_WARNING)
        if not sys.stdin.isatty():
            print("Refusing to run non-interactively without --yes.", file=sys.stderr)
            return 1
        if input("Continue? [y/N] ").strip().lower() not in ("y", "yes"):
            print("Aborted. Nothing changed.")
            return 1
    return asyncio.run(_session_owners(_resolve_config(args.config), args.dry_run))


if __name__ == "__main__":
    sys.exit(main())
