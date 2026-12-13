"""
Chat session ownership commands.

    orbit sessions release-ownership (--session ID | --all-keyed)
                                     (--with-history | --without-history) [--yes]
    orbit sessions resolve-denied --session ID --owner key:<hash>|keyless
                                  (--with-history | --without-history) [--yes]

Both change who may use a conversation, and with it what that owner can read,
so the history choice is mandatory (no default). Each command first previews
what becomes visible to whom, then asks for confirmation; runs without a
terminal must pass --yes. The server records both in the admin audit log.
"""

import argparse
import sys
from typing import Any

from rich.console import Console
from rich.prompt import Confirm
from rich.table import Table

from bin.orbit.commands import BaseCommand
from bin.orbit.services.api_service import ApiService
from bin.orbit.utils.output import OutputFormatter

console = Console()


def _add_history_choice(parser: argparse.ArgumentParser) -> None:
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        '--with-history', dest='history', action='store_const', const='with',
        help="The new owner sees the session's earlier messages",
    )
    group.add_argument(
        '--without-history', dest='history', action='store_const', const='without',
        help='Earlier messages stay stored but are hidden from everyone',
    )
    parser.add_argument('--yes', action='store_true', help='Do not ask for confirmation')


class _OwnershipCommand(BaseCommand):
    def __init__(self, api_service: ApiService, formatter: OutputFormatter):
        self.api_service = api_service
        self.formatter = formatter

    def _preview(self, args: argparse.Namespace) -> dict[str, Any]:
        raise NotImplementedError

    def _apply(self, preview_token: str) -> dict[str, Any]:
        raise NotImplementedError

    def _show_preview(self, preview: dict[str, Any]) -> None:
        sessions = preview["sessions"]
        table = Table(title="Ownership change preview")
        for column in ("Session", "Current owner", "New owner", "Messages", "Writers", "Visible to new owner"):
            table.add_column(column)
        # Every target is listed: the admin approves exactly these sessions.
        for s in sessions:
            table.add_row(
                s["session_id"], s["old_owner"], s["new_owner"],
                str(s["messages"]), str(s["writers"]), str(s["visible_to_new_owner"]),
            )
        console.print(table)
        total = sum(s["messages"] for s in sessions)
        if preview["history"] == "with":
            self.formatter.warning(
                f"{total} message(s) in {len(sessions)} session(s) become visible to the new owner"
                + (" (any caller without an API key)." if preview["new_owner"] == "keyless" else ".")
            )
        else:
            self.formatter.warning(
                f"{total} message(s) in {len(sessions)} session(s) stay stored but become invisible to everyone."
            )
        console.print("The former owner can no longer use these sessions.")

    def execute(self, args: argparse.Namespace) -> int:
        preview = self._preview(args)
        if not preview["sessions"]:
            self.formatter.warning("No matching sessions; nothing to change.")
            return 0
        self._show_preview(preview)

        if not args.yes:
            if not sys.stdin.isatty():
                self.formatter.error("Refusing to change ownership non-interactively without --yes.")
                return 1
            if not Confirm.ask("Apply this ownership change?", default=False):
                self.formatter.warning("Aborted; nothing was changed.")
                return 1

        # The server applies exactly the previewed sessions, bound by the preview
        # token: it refuses any whose owner or epoch changed since, and picks up
        # no new ones. The token expires after a few minutes.
        result = self._apply(preview["preview_token"])
        self.formatter.success(f"Changed the owner of {len(result['sessions'])} session(s).")
        return 0


class SessionReleaseOwnershipCommand(_OwnershipCommand):
    """Make keyed chat sessions keyless."""

    @property
    def name(self) -> str:
        return "release-ownership"

    @property
    def description(self) -> str:
        return "Make keyed chat sessions keyless (usable by callers without an API key)"

    def add_arguments(self, parser: argparse.ArgumentParser) -> None:
        target = parser.add_mutually_exclusive_group(required=True)
        target.add_argument('--session', help='Session ID to release')
        target.add_argument('--all-keyed', action='store_true', help='Release every session owned by an API key')
        _add_history_choice(parser)

    def _preview(self, args: argparse.Namespace) -> dict[str, Any]:
        return self.api_service.preview_release_session_ownership(
            history=args.history, session_id=args.session, all_keyed=args.all_keyed
        )

    def _apply(self, preview_token: str) -> dict[str, Any]:
        return self.api_service.release_session_ownership(preview_token)


class SessionResolveDeniedCommand(_OwnershipCommand):
    """Give a denied chat session one owner."""

    @property
    def name(self) -> str:
        return "resolve-denied"

    @property
    def description(self) -> str:
        return "Give a denied chat session (mixed pre-v2.3 ownership) a single owner"

    def add_arguments(self, parser: argparse.ArgumentParser) -> None:
        parser.add_argument('--session', required=True, help='Denied session ID')
        parser.add_argument('--owner', required=True, help='New owner: key:<api_key_hash> or keyless')
        _add_history_choice(parser)

    def _preview(self, args: argparse.Namespace) -> dict[str, Any]:
        return self.api_service.preview_resolve_denied_session(
            session_id=args.session, owner=args.owner, history=args.history
        )

    def _apply(self, preview_token: str) -> dict[str, Any]:
        return self.api_service.resolve_denied_session(preview_token)
