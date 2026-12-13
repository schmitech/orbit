"""
Offline migration commands.

Unlike most CLI commands these do not talk to a running server: they run
server/migrate_main.py directly against the configured database, with the
servers stopped.
"""

import argparse
import subprocess
import sys
from pathlib import Path

from bin.orbit.commands import BaseCommand
from bin.orbit.utils.output import OutputFormatter


class MigrateSessionOwnersCommand(BaseCommand):
    """Backfill chat-session owner records for pre-v2.3 history."""

    def __init__(self, formatter: OutputFormatter, project_root: Path | None = None):
        self.formatter = formatter
        # __file__ is bin/orbit/commands/migrate.py -> up 4 = project root
        self.project_root = project_root or Path(__file__).resolve().parent.parent.parent.parent

    @property
    def name(self) -> str:
        return "session-owners"

    @property
    def description(self) -> str:
        return "Backfill chat-session owner records (v2.3; stop all servers and workers first)"

    def add_arguments(self, parser: argparse.ArgumentParser) -> None:
        parser.add_argument('--config', type=str, help='Path to configuration file')
        parser.add_argument('--dry-run', action='store_true', help='Report what would be backfilled; change nothing')
        parser.add_argument('--yes', action='store_true', help='Do not ask for confirmation')

    def build_cmd(self, args: argparse.Namespace) -> list[str]:
        cmd = [sys.executable, "server/migrate_main.py", "session-owners"]
        if args.config:
            cmd.extend(["--config", str(Path(args.config).resolve())])
        if args.dry_run:
            cmd.append("--dry-run")
        if args.yes:
            cmd.append("--yes")
        return cmd

    def execute(self, args: argparse.Namespace) -> int:
        return subprocess.run(self.build_cmd(args), cwd=str(self.project_root)).returncode
