"""Keep adapters away from ORBIT's own files (GHSA-v8m8-2f8v-rcqg)."""

import os
import re
from pathlib import Path
from typing import Any

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_TEMPLATE_PATH_KEYS = ("template_library_path", "domain_config_path")


def _same_file(a: str, b: str) -> bool:
    if os.path.realpath(a) == os.path.realpath(b):
        return True
    try:
        return os.path.samefile(a, b)  # hard links, case-insensitive filesystems
    except OSError:
        return False


def refuse_internal_database(database: Any, config: dict[str, Any]) -> None:
    """Raise ValueError if a SQLite/DuckDB `database` is ORBIT's own database or cache file.

    Applies whichever backend is active, as a file left by an earlier SQLite
    setup still holds conversations and password hashes.
    """
    path = str(database)
    if path.lower().startswith("file:"):
        # Some SQLite builds open these as URIs, whose escapes could hide the real path.
        raise ValueError("A datasource database must be a plain path, not a file: URI")
    # DuckDB accepts a type prefix, e.g. "sqlite:orbit.db". Two letters minimum, to keep "C:".
    candidates = {path, re.sub(r"^(?:[A-Za-z_]{2,}:)+", "", path)}
    internal = config.get("internal_services") or {}
    backend = (internal.get("backend") or {}).get("sqlite") or {}
    cache = internal.get("sqlite_cache") or {}
    protected = (backend.get("database_path", "orbit.db"), cache.get("database_path", "orbit_cache.db"))
    if any(_same_file(c, str(p)) for c in candidates for p in protected):
        raise ValueError("A datasource cannot use ORBIT's own database or cache file")


def refuse_uploaded_templates(adapter_config: Any, config: dict[str, Any]) -> None:
    """Raise ValueError if an adapter loads its templates or domain from the upload directory.

    Template SQL is trusted, so an uploaded file must never become a template library.
    """
    storage_root = config.get("storage_root") or (config.get("files") or {}).get("storage_root", "./uploads")
    root = Path(storage_root).resolve()
    stack = [adapter_config]
    while stack:
        node = stack.pop()
        if isinstance(node, list):
            stack.extend(node)
        elif isinstance(node, dict):
            for key, value in node.items():
                if key not in _TEMPLATE_PATH_KEYS:
                    stack.append(value)
                    continue
                for path in value if isinstance(value, list) else [value]:
                    # Adapters resolve relative paths from the project root.
                    if path and (_PROJECT_ROOT / str(path)).resolve().is_relative_to(root):
                        raise ValueError(f"'{key}' cannot point into the upload directory")
