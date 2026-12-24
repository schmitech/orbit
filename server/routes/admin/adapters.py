"""
Adapter capabilities, config file CRUD, creation via the adapter SDK, and hot reload.
"""

import asyncio
import logging
import textwrap
import yaml
from datetime import datetime
from pathlib import Path
from typing import Any, Optional
from fastapi import APIRouter, Request, Depends, HTTPException, Query, Body

from models.schema import (
    AdapterReloadResponse,
    TemplateReloadResponse, TemplateTestRequest, TemplateFeedbackRequest,
)
from adapters.capabilities import supports_template_reload, supports_test_query
from config.config_manager import reload_adapters_config
from services.config.adapter_config_manager import find_references
from services.mcp_auth_policy import apply_mcp_auth_policy

# Adapter SDK — generates new adapter configs from spec + answers
from jinja2 import UndefinedError
from adapter_sdk import writer as adapter_writer
from adapter_sdk.detector import detect_editable_spec
from adapter_sdk.renderer import render_adapter
from adapter_sdk.specs import get_spec, serialize_registry
from adapter_sdk.validator import (
    safe_load_bounded, validate_answers, validate_providers, validate_top_level_keys, validate_yaml_text,
)

from auth.rbac import has_permission
from routes.admin._shared import (
    adapters_auth,
)
from routes.admin.jobs import run_admin_job_async
from routes.admin._yaml_config import (
    _find_adapter_block, _find_adapter_file, _get_adapters_dir,
    _locate_adapter_block_or_404, _scan_adapter_dir, _validate_adapter_filename, _write_adapter_config,
)

logger = logging.getLogger(__name__)

router = APIRouter()


def _validate_adapter_file_content(content: str) -> None:
    """Raise 422 unless `content` is valid YAML whose root is a mapping holding only an `adapters:` list."""
    try:
        parsed = safe_load_bounded(content)
    except yaml.YAMLError as exc:
        raise HTTPException(status_code=422, detail=f"Invalid YAML: {exc}")
    errors = validate_top_level_keys(parsed)
    if errors:
        raise HTTPException(status_code=422, detail="; ".join(errors))
    # Anything else would hide its entries from the secret guard, which only walks the list.
    if not isinstance(parsed, dict) or not isinstance(parsed.get("adapters"), list):
        raise HTTPException(status_code=422, detail="An adapter file must be a mapping with 'adapters:' as a list")


# On reload, adapter values are expanded from the secrets backend and the server
# environment (config_manager._process_env_vars, ${VAR}), and the HTTP intent
# retriever sends os.getenv(auth.*_env) — HTTP_API_KEY etc. when the auth block
# names no variable — to the adapter's base_url. So a non-admin may not add or
# change such a value, nor change a destination of an adapter that has one
# (GHSA-xv37-8qqc-j674).
_ADAPTER_DESTINATION_KEY_PARTS = ("url", "uri", "host", "endpoint")
# A file-backed datasource opens whatever file `database` names, so choosing it is
# admin-only too (GHSA-v8m8-2f8v-rcqg).
_ADAPTER_DATABASE_KEYS = ("database", "database_path", "db_path")
_MISSING = object()


# Shipped adapters peak around 460 nodes and depth 5. YAML aliases can turn a
# small document into a cycle or an exponentially large tree, so the walk is
# iterative and bounded, and anything past the bounds is rejected.
_ADAPTER_MAX_NODES = 50_000
_ADAPTER_MAX_DEPTH = 64


def _adapter_leaves(value: Any, budget: list[int]) -> dict[tuple, Any]:
    """Map each leaf path of `value` to its value. `budget` holds the nodes
    left for the whole document, shared across its entries."""
    leaves: dict[tuple, Any] = {}
    stack = [(value, (), frozenset())]
    while stack:
        node, path, ancestors = stack.pop()
        budget[0] -= 1
        if budget[0] < 0 or len(path) > _ADAPTER_MAX_DEPTH:
            raise HTTPException(
                status_code=422, detail="Adapter YAML is too large or too deeply nested once aliases are expanded"
            )
        if isinstance(node, (dict, list)):
            if id(node) in ancestors:
                raise HTTPException(status_code=422, detail="Adapter YAML must not contain recursive aliases")
            inside = ancestors | {id(node)}
            items = node.items() if isinstance(node, dict) else enumerate(node)
            stack.extend((child, (*path, key), inside) for key, child in items)
        else:
            leaves[path] = node
    return leaves


def _is_secret_leaf(path: tuple, value: Any) -> bool:
    if isinstance(value, str) and "${" in value:
        return True
    return any(isinstance(key, str) and (key in ("auth", "import") or key.endswith("_env")) for key in path)


def _is_destination_leaf(path: tuple, value: Any) -> bool:
    if not isinstance(value, str):
        return False
    key = next((k for k in reversed(path) if isinstance(k, str)), "").lower()
    return "://" in value or any(part in key for part in _ADAPTER_DESTINATION_KEY_PARTS)


def _is_database_leaf(path: tuple) -> bool:
    return any(key in _ADAPTER_DATABASE_KEYS for key in path)


def _adapter_entries_by_name(content: str | None, *, require_list: bool = False) -> tuple[dict[Any, Any], set[str]]:
    """Index adapters by name, keeping the first of a repeated name (as
    AdapterReloader.reload_single_adapter does), and return the repeated names."""
    try:
        parsed = safe_load_bounded(content) if content else None
    except yaml.YAMLError as exc:
        raise HTTPException(status_code=422, detail=f"Invalid YAML: {exc}")
    entries = parsed.get("adapters") if isinstance(parsed, dict) else None
    if require_list and not isinstance(entries, list):
        # A non-list would be indexed as no entries, so nothing in it would be checked.
        raise HTTPException(status_code=422, detail="An adapter file must be a mapping with 'adapters:' as a list")
    by_name: dict[Any, Any] = {}
    duplicates: set[str] = set()
    for index, entry in enumerate(entries if isinstance(entries, list) else []):
        named = isinstance(entry, dict) and isinstance(entry.get("name"), str)
        key = entry["name"] if named else ("#", index)
        if key in by_name:
            duplicates.add(key)
        else:
            by_name[key] = entry
    return by_name, duplicates


def _auth_block_removed(path: tuple, new_paths: set[tuple]) -> bool:
    """True if `path` lies under an auth block the new entry no longer has at
    all; `auth: {}` counts as removed, `auth: null` does not."""
    if "auth" not in path:
        return False
    prefix = path[: path.index("auth") + 1]
    return not any(p[: len(prefix)] == prefix for p in new_paths)


def _require_admin_for_adapter_secrets(
    current_user: dict[str, Any], new_content: str, old_content: str | None = None
) -> None:
    """Compare each adapter in `new_content` with the same-named one in
    `old_content` (parsed values, so YAML escapes can't hide a "${")."""
    new_entries, duplicates = _adapter_entries_by_name(new_content, require_list=True)
    if duplicates:
        # The guard and the reloader must see the same entry for each name.
        raise HTTPException(
            status_code=422, detail=f"Duplicate adapter name(s) in file: {', '.join(sorted(duplicates))}"
        )
    old_entries, _ = _adapter_entries_by_name(old_content)
    new_budget, old_budget = [_ADAPTER_MAX_NODES], [_ADAPTER_MAX_NODES]
    for name, entry in new_entries.items():
        old_leaves = _adapter_leaves(old_entries.get(name, {}), old_budget)
        new_leaves = _adapter_leaves(entry, new_budget)
        changed = [(p, v) for p, v in new_leaves.items() if old_leaves.get(p, _MISSING) != v]
        # Deleting part of a credential can switch it to another one (an auth
        # block without api_key_env reads HTTP_API_KEY); only dropping the whole
        # auth block, which leaves the adapter with none, is open to non-admins.
        removed = [
            p for p, v in old_leaves.items()
            if p not in new_leaves and _is_secret_leaf(p, v) and not _auth_block_removed(p, set(new_leaves))
        ]
        if removed or any(_is_secret_leaf(p, v) for p, v in changed):
            detail = f"Admin access required to add, change or remove a '${{...}}' value, '*_env' key or auth " \
                     f"field in adapter '{name}'"
        # Removing it switches the adapter to the datasource's own database.
        elif any(_is_database_leaf(p) for p, _ in changed) or any(
            _is_database_leaf(p) for p in old_leaves if p not in new_leaves
        ):
            detail = f"Admin access required to add, change or remove the database of adapter '{name}'"
        elif any(_is_secret_leaf(p, v) for p, v in old_leaves.items()) and any(
            _is_destination_leaf(p, v) for p, v in changed
        ):
            detail = f"Admin access required to change a url, host or endpoint of adapter '{name}', which has credentials"
        else:
            continue
        if not has_permission(current_user, "*"):
            raise HTTPException(status_code=403, detail=detail)


def _validate_line_edit(new_content: str, expected: list) -> None:
    """Raise 422 unless a toggle or delete left exactly the `expected` adapters.

    Rewriting or removing a line can end a multi-line quoted value and turn its
    contents into live config: top-level keys (GHSA-95j5-cvrx-mpcq) or an auth
    block and url (GHSA-3qg7-3r6w-vhq2). This applies to admins too, who would
    otherwise activate what a non-admin hid in the file.
    """
    _validate_adapter_file_content(new_content)
    entries = safe_load_bounded(new_content)["adapters"]
    _adapter_leaves(entries, [_ADAPTER_MAX_NODES])  # rejects alias cycles and bombs, so `!=` below is bounded
    if entries != expected:
        raise HTTPException(
            status_code=422,
            detail="This edit would change more than the requested adapter setting; edit the file directly",
        )


@router.get("/adapters/capabilities", dependencies=[adapters_auth])
async def get_adapter_capabilities(
    request: Request,
):
    """Return adapter capability metadata relevant to admin operations."""
    adapter_manager = getattr(request.app.state, 'adapter_manager', None)
    if not adapter_manager:
        raise HTTPException(status_code=503, detail="Adapter manager is not available")

    try:
        available_names = adapter_manager.get_available_adapters() if hasattr(adapter_manager, 'get_available_adapters') else []
        base_manager = getattr(adapter_manager, 'base_adapter_manager', adapter_manager)
        adapter_cache = getattr(base_manager, 'adapter_cache', None)

        capabilities = []
        for adapter_name in available_names:
            adapter_config = adapter_manager.get_adapter_config(adapter_name) if hasattr(adapter_manager, 'get_adapter_config') else {}
            adapter_instance = adapter_cache.get(adapter_name) if adapter_cache and adapter_cache.contains(adapter_name) else None
            capabilities.append({
                "name": adapter_name,
                "adapter_type": (adapter_config or {}).get("adapter"),
                "cached": bool(adapter_instance),
                "supports_template_reload": supports_template_reload(adapter_instance, adapter_config),
                "supports_test_query": supports_test_query(adapter_instance, adapter_config),
            })

        return {"adapters": capabilities}
    except Exception as e:  # noqa: BLE001 - route handler must degrade to a 500, not crash
        logger.error(f"Failed to get adapter capabilities: {e!s}")
        raise HTTPException(status_code=500, detail="Failed to get adapter capabilities")


# ---------------------------------------------------------------------------
# Adapter config file management
# ---------------------------------------------------------------------------


@router.get("/adapters/config", dependencies=[adapters_auth])
async def list_adapter_configs(
    request: Request,
):
    """List all adapter config files with a summary of each adapter entry."""
    adapters_dir = _get_adapters_dir(request)
    if not adapters_dir.is_dir():
        return {"files": [], "imports": [], "adapters_yaml": ""}

    # Read adapters.yaml to get current imports
    adapters_yaml_path = adapters_dir.parent / "adapters.yaml"
    adapters_yaml_content = ""
    current_imports = []
    if adapters_yaml_path.is_file():
        adapters_yaml_content = adapters_yaml_path.read_text(encoding="utf-8")
        try:
            parsed = yaml.safe_load(adapters_yaml_content) or {}
            raw_imports = parsed.get("import", [])
            if isinstance(raw_imports, str):
                raw_imports = [raw_imports]
            current_imports = [str(i) for i in (raw_imports or [])]
        except yaml.YAMLError:
            pass

    files = []
    for yaml_file in sorted(adapters_dir.glob("*.yaml")):
        entry = {
            "filename": yaml_file.name,
            "path": f"adapters/{yaml_file.name}",
            "imported": f"adapters/{yaml_file.name}" in current_imports,
            "adapters": [],
        }
        try:
            parsed = yaml.safe_load(yaml_file.read_text(encoding="utf-8")) or {}
            for adapter in parsed.get("adapters", []):
                if isinstance(adapter, dict):
                    entry["adapters"].append({
                        "name": adapter.get("name", ""),
                        "enabled": adapter.get("enabled", True),
                        "type": adapter.get("type", ""),
                        "adapter": adapter.get("adapter", ""),
                        "datasource": adapter.get("datasource", ""),
                        "inference_provider": adapter.get("inference_provider", ""),
                        "model": adapter.get("model", ""),
                        "embedding_provider": adapter.get("embedding_provider", ""),
                        "allowed_models": adapter.get("allowed_models") or [],
                        "allowed_image_models": adapter.get("allowed_image_models") or [],
                        "allowed_video_models": adapter.get("allowed_video_models") or [],
                        "allowed_audio_models": adapter.get("allowed_audio_models") or [],
                        "allowed_search_providers": adapter.get("allowed_search_providers") or [],
                    })
        except (yaml.YAMLError, AttributeError, TypeError):
            pass  # File might have invalid YAML — show it anyway with empty adapters
        files.append(entry)

    return {"files": files, "imports": current_imports, "adapters_yaml": adapters_yaml_content}


@router.get("/adapters/config/entry/{adapter_name}", dependencies=[adapters_auth])
async def get_adapter_entry(
    adapter_name: str,
    request: Request,
):
    """Return just the YAML block for a single adapter (preserves comments)."""
    adapters_dir = _get_adapters_dir(request)
    file_path, lines, start, end = _locate_adapter_block_or_404(adapters_dir, adapter_name)

    block = "\n".join(lines[start:end])
    return {"content": block, "filename": file_path.name, "adapter_name": adapter_name}


@router.put("/adapters/config/entry/{adapter_name}", dependencies=[adapters_auth])
async def save_adapter_entry(
    adapter_name: str,
    request: Request,
    body: dict = Body(...),
    current_user: dict = adapters_auth,
):
    """Replace a single adapter's YAML block in its source file."""
    new_block = body.get("content")
    if new_block is None:
        raise HTTPException(status_code=422, detail="Missing 'content' field")

    try:
        safe_load_bounded(new_block)
    except yaml.YAMLError as exc:
        raise HTTPException(status_code=422, detail=f"Invalid YAML: {exc}")

    adapters_dir = _get_adapters_dir(request)
    file_path, lines, start, end = _locate_adapter_block_or_404(adapters_dir, adapter_name)

    new_lines = lines[:start] + new_block.split("\n") + lines[end:]
    new_content = "\n".join(new_lines)
    # Check the whole file: an unindented line in the block would become a top-level key.
    _validate_adapter_file_content(new_content)
    _require_admin_for_adapter_secrets(current_user, new_content, "\n".join(lines))
    _write_adapter_config(file_path, new_content)
    return {
        "message": f"Adapter '{adapter_name}' saved. Use 'Reload Adapter' to apply changes.",
    }


@router.patch("/adapters/config/entry/{adapter_name}/toggle", dependencies=[adapters_auth])
async def toggle_adapter_enabled(
    adapter_name: str,
    request: Request,
    body: dict = Body(...)
):
    """Toggle the enabled field of a single adapter in its YAML file."""
    enabled = body.get("enabled")
    if enabled is None:
        raise HTTPException(status_code=422, detail="Missing 'enabled' field")

    adapters_dir = _get_adapters_dir(request)
    file_path, lines, start, end = _locate_adapter_block_or_404(adapters_dir, adapter_name)

    expected = yaml.safe_load("\n".join(lines))["adapters"]
    index = next(i for i, a in enumerate(expected) if isinstance(a, dict) and a.get("name") == adapter_name)
    expected[index] = {**expected[index], "enabled": bool(enabled)}

    enabled_str = "true" if enabled else "false"
    found_enabled = False
    for i in range(start, end):
        stripped = lines[i].lstrip()
        if stripped.startswith("enabled:"):
            indent = lines[i][:len(lines[i]) - len(stripped)]
            lines[i] = f"{indent}enabled: {enabled_str}"
            found_enabled = True
            break

    if not found_enabled:
        name_line = lines[start]
        indent = " " * (len(name_line) - len(name_line.lstrip()) + 2)
        lines.insert(start + 1, f"{indent}enabled: {enabled_str}")

    new_content = "\n".join(lines)
    _validate_line_edit(new_content, expected)
    _write_adapter_config(file_path, new_content)

    state = "enabled" if enabled else "disabled"

    # Apply the change to the running adapter manager so the toggle takes
    # effect immediately (disabled adapters are evicted from cache and
    # removed from config_manager; enabled adapters are preloaded).
    adapter_manager = getattr(request.app.state, "adapter_manager", None)
    config_path = getattr(request.app.state, "config_path", None)
    reload_summary = None
    reload_error = None

    if adapter_manager and config_path:
        try:
            new_config = reload_adapters_config(config_path)
            reload_summary = await adapter_manager.reload_adapter_configs(new_config, adapter_name)
            apply_mcp_auth_policy(request.app.state, new_config)
            request.app.state.config = new_config
        except Exception as e:
            logger.error(
                f"Adapter '{adapter_name}' YAML was {state} but runtime reload failed: {e}",
                exc_info=True,
            )
            reload_error = str(e)
    else:
        reload_error = "adapter_manager or config_path not available in app state"
        logger.warning(
            f"Adapter '{adapter_name}' YAML was {state} but runtime reload skipped: {reload_error}"
        )

    if reload_error:
        message = (
            f"Adapter '{adapter_name}' {state} in config, but runtime reload failed "
            f"({reload_error}). Use 'Reload Adapter' to apply."
        )
    else:
        message = f"Adapter '{adapter_name}' {state} and applied."

    return {
        "message": message,
        "enabled": enabled,
        "reload_summary": reload_summary,
        "reload_error": reload_error,
    }


@router.get("/adapters/config/{filename}", dependencies=[adapters_auth])
async def get_adapter_config_file(
    filename: str,
    request: Request,
):
    """Read the raw YAML content of a specific adapter config file."""
    adapters_dir = _get_adapters_dir(request)
    _validate_adapter_filename(filename, adapters_dir)
    file_path = adapters_dir / filename
    if not file_path.is_file():
        raise HTTPException(status_code=404, detail=f"Adapter file not found: {filename}")
    content = file_path.read_text(encoding="utf-8")
    return {"content": content, "filename": filename}


@router.put("/adapters/config/{filename}", dependencies=[adapters_auth])
async def save_adapter_config_file(
    filename: str,
    request: Request,
    body: dict = Body(...),
    current_user: dict = adapters_auth,
):
    """Validate and write an adapter config file."""
    adapters_dir = _get_adapters_dir(request)
    _validate_adapter_filename(filename, adapters_dir)

    content = body.get("content")
    if content is None:
        raise HTTPException(status_code=422, detail="Missing 'content' field")

    _validate_adapter_file_content(content)

    file_path = adapters_dir / filename
    if not file_path.is_file():
        raise HTTPException(status_code=404, detail=f"Adapter file not found: {filename}")
    _require_admin_for_adapter_secrets(current_user, content, file_path.read_text(encoding="utf-8"))

    _write_adapter_config(file_path, content)
    return {
        "message": f"Adapter config '{filename}' saved. Use 'Reload Adapter' to apply changes.",
    }


# ---------------------------------------------------------------------------
# Adapter creation (adapter SDK)
# ---------------------------------------------------------------------------

def _adapter_sdk_paths(request: Request) -> tuple[Path, Path]:
    """Adapters dir + adapters.yaml for the *running* config.

    The SDK writer's module constants are repo-root relative; the server may run
    with --config elsewhere, so both paths are always passed explicitly.
    """
    adapters_dir = _get_adapters_dir(request)
    return adapters_dir, adapters_dir.parent / "adapters.yaml"


def _render_from_spec(spec_key: str, answers: dict[str, Any]) -> str:
    """Render a spec + answers to YAML, mapping SDK errors onto HTTP codes."""
    try:
        spec = get_spec(spec_key)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))

    try:
        return render_adapter(spec, answers)
    except ValueError as exc:
        # Bad/missing variant — the message already lists the valid values.
        raise HTTPException(status_code=422, detail=str(exc))
    except UndefinedError as exc:
        raise HTTPException(status_code=422, detail=f"Missing answer: {exc}")


def _enabled_inference_providers(config: dict[str, Any]) -> Optional[set]:
    """The set of provider names enabled under `inference:`, for `validate_providers`.

    Mirrors `ai_services.registry._is_enabled`'s bool/str-flag semantics (a
    provider with no `enabled` key defaults to enabled) without importing that
    module's startup-registration side effects. Returns None (skip the check)
    when the running config has no `inference` section at all — an empty dict
    would instead mean "every provider is disabled," which is never the intent
    of a missing section.
    """
    inference_cfg = config.get("inference")
    if not isinstance(inference_cfg, dict):
        return None

    def is_enabled(value: Any) -> bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return value.lower() != "false"
        return True

    return {
        name for name, settings in inference_cfg.items()
        if isinstance(settings, dict) and is_enabled(settings.get("enabled", True))
    }


def _enabled_config_section_names(config: dict[str, Any], key: str, default_enabled: bool = True) -> Optional[set]:
    """Names enabled under a top-level `key` section (e.g. `datasources`, `vector_stores`).

    `default_enabled` is the enabled-ness of an entry that omits `enabled` — True
    for `_enabled_inference_providers`'s semantics, but vector stores must pass
    False here: `store_manager.py` only registers a store when `enabled` is
    truthy (`.get('enabled', False)`), so an omitted flag there means disabled,
    not enabled. A missing section returns None (skip/omit).
    """
    section_cfg = config.get(key)
    if not isinstance(section_cfg, dict):
        return None

    def is_enabled(value: Any) -> bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return value.lower() != "false"
        return default_enabled

    return {
        name for name, settings in section_cfg.items()
        if isinstance(settings, dict) and is_enabled(settings.get("enabled", default_enabled))
    }


async def _propagate_reload_generation(request: Request, kind: str, action: str) -> None:
    """Bump the cross-worker generation counter for `kind`, if running under a
    multi-worker supervisor. The adapter create/import/delete/reload and
    template-reload endpoints each apply their change to the worker that served
    the request only — under `performance.workers > 1`, sibling workers only
    pick it up once this counter changes (see
    server/services/adapter_reload_state.py). `kind` is the generation key
    (e.g. "adapter_config", "templates"); `action` is just for the warning log
    line (e.g. "creation", "import", "deletion", "reload")."""
    import os
    if not os.environ.get("ORBIT_SUPERVISOR_PID"):
        return
    from services import adapter_reload_state
    new_generation = await adapter_reload_state.bump_generation(request.app.state, kind)
    if new_generation is None:
        logger.warning(f"Failed to propagate {kind} {action} to other workers")
        return
    last_seen = getattr(request.app.state, "_adapter_reload_last_seen", None)
    if last_seen is not None:
        last_seen[kind] = new_generation


async def _propagate_adapter_generation(request: Request, action: str) -> None:
    """Bump the cross-worker adapter-config generation counter. See
    `_propagate_reload_generation` — this is the `adapter_config` case used by
    create/import/delete."""
    await _propagate_reload_generation(request, "adapter_config", action)


def _find_skill_name_owner(
    adapters_dir: Path, skill_name: str, exclude_name: Optional[str] = None, scanned: Optional[list] = None
) -> Optional[str]:
    """The adapter name already using `skill_name`, if any (other than `exclude_name`).

    Skill routing is ambiguous once two adapters share a `capabilities.skill_name`
    — clients invoke it as `skill=<name>` and auto-routing keys off it — so this
    is checked before a new/edited adapter can claim one. Pass `scanned` (from
    `_scan_adapter_dir`) to reuse an already-done directory scan.
    """
    for _yaml_file, _content, parsed in (scanned if scanned is not None else _scan_adapter_dir(adapters_dir)):
        for entry in parsed.get("adapters", []):
            if not isinstance(entry, dict):
                continue
            entry_name = entry.get("name")
            if entry_name == exclude_name:
                continue
            if (entry.get("capabilities") or {}).get("skill_name") == skill_name:
                return entry_name
    return None


def _available_skill_options(config: dict) -> list[dict[str, Any]]:
    """Skills a create-form picker may offer: enabled adapters with a declared `skill_name`.

    Mirrors the enabled/skill_name filtering `AdapterConfigManager.get_all_skills()`
    applies at runtime, so the picker never lists a skill the runtime registry
    wouldn't actually recognize.
    """
    options: list[dict[str, Any]] = []
    for entry in config.get("adapters", []) or []:
        if not isinstance(entry, dict):
            continue
        if not entry.get("enabled", True):
            continue
        caps = entry.get("capabilities") or {}
        if not caps.get("expose_as_skill"):
            continue
        skill_name = caps.get("skill_name")
        if not skill_name:
            continue
        options.append({"value": skill_name, "label": skill_name, "description": caps.get("skill_description", "")})
    options.sort(key=lambda o: o["value"])
    return options


def _available_mcp_server_options(config: dict) -> list[dict[str, Any]]:
    """MCP servers a create-form opportunistic-tools picker may offer.

    Mirrors the gates that determine whether `MCPClientManager` will actually
    surface a server's tools via the opportunistic path
    (`get_all_tools(..., opportunistic_only=True)`): MCP must be globally
    enabled, the server itself must be enabled, and the server's effective
    `allow_opportunistic` (per-server override, else the `mcp_clients`-level
    default) must resolve true.
    """
    mcp_clients = config.get("mcp_clients") or {}
    if not mcp_clients.get("enabled"):
        return []
    global_allow_opportunistic = mcp_clients.get("allow_opportunistic", False)
    options: list[dict[str, Any]] = []
    for server in mcp_clients.get("servers", []) or []:
        if not isinstance(server, dict):
            continue
        if not server.get("enabled", True):
            continue
        if not server.get("allow_opportunistic", global_allow_opportunistic):
            continue
        name = server.get("name")
        if not name:
            continue
        options.append({"value": name, "label": name, "description": ""})
    options.sort(key=lambda o: o["value"])
    return options


def _available_mcp_server_options_unfiltered(config: dict) -> list[dict[str, Any]]:
    """MCP servers mcp-agent may allowlist — its own `mcp_servers` is always
    active (no `mcp_tools`-style toggle), and per `mcp_client_service.py`'s
    `_OVERRIDABLE["allow_opportunistic"]` comment, mcp-agent isn't gated by
    `allow_opportunistic` the way opportunistic tool calling is. So this only
    applies the global/per-server `enabled` gates, not the opportunistic one.
    """
    mcp_clients = config.get("mcp_clients") or {}
    if not mcp_clients.get("enabled"):
        return []
    options: list[dict[str, Any]] = []
    for server in mcp_clients.get("servers", []) or []:
        if not isinstance(server, dict):
            continue
        if not server.get("enabled", True):
            continue
        name = server.get("name")
        if not name:
            continue
        options.append({"value": name, "label": name, "description": ""})
    options.sort(key=lambda o: o["value"])
    return options


@router.get("/adapters/specs", dependencies=[adapters_auth])
async def list_adapter_specs():
    """List the adapter families the SDK can generate, with their form questions."""
    return {"specs": serialize_registry()}


@router.get("/adapters/answer-options", dependencies=[adapters_auth])
async def adapter_answer_options(request: Request):
    """Enumerable answer values for create-form questions with an `options_source`.

    Sourced from the already-loaded `app.state.config`, not a fresh disk read —
    matches what `validate_providers` checks against at create time.
    """
    config = request.app.state.config
    return {
        "inference_providers": sorted(_enabled_inference_providers(config) or []),
        "vector_stores": sorted(_enabled_config_section_names(config, "vector_stores", default_enabled=False) or []),
        "datasources": sorted(_enabled_config_section_names(config, "datasources") or []),
        "skills": _available_skill_options(config),
        "mcp_servers": _available_mcp_server_options(config),
        "mcp_servers_all": _available_mcp_server_options_unfiltered(config),
    }


@router.post("/adapters/preview", dependencies=[adapters_auth])
async def preview_adapter(
    request: Request,
    body: dict = Body(...),
):
    """Render a spec + answers to YAML without writing it.

    Validation problems come back in `errors` (still HTTP 200) so the UI can show
    them alongside the preview rather than replacing it with an error.
    """
    spec_key = body.get("spec")
    answers = body.get("answers") or {}
    yaml_text = _render_from_spec(spec_key, answers)
    # Over-long answers are ordinary form mistakes, so they are listed alongside the
    # preview rather than replacing it with an error.
    errors = validate_answers(get_spec(spec_key), answers) + validate_yaml_text(yaml_text)
    return {"yaml": yaml_text, "errors": errors}


@router.get("/adapters/{adapter_name}/export", dependencies=[adapters_auth])
async def export_adapter(
    adapter_name: str,
    request: Request,
):
    """Export a single adapter as a standalone YAML document, for moving it to
    another environment. Thin wrapper over the same block lookup used by
    GET /adapters/config/entry/{name}, just wrapped in its own `adapters:` root
    and served with a download filename instead of as a JSON field."""
    adapters_dir = _get_adapters_dir(request)
    file_path, content = _find_adapter_file(adapters_dir, adapter_name)
    if not file_path:
        raise HTTPException(status_code=404, detail=f"Adapter '{adapter_name}' not found in any config file")

    lines = content.split("\n")
    start, end = _find_adapter_block(lines, adapter_name)
    if start < 0:
        raise HTTPException(status_code=404, detail=f"Adapter block '{adapter_name}' not found")

    block = "\n".join(lines[start:end])
    yaml_text = f"adapters:\n{block}\n"
    from fastapi.responses import Response
    return Response(
        content=yaml_text,
        media_type="application/x-yaml",
        headers={"Content-Disposition": f'attachment; filename="{adapter_name}.yaml"'},
    )


@router.get("/adapters/{adapter_name}/edit-form", dependencies=[adapters_auth])
async def get_adapter_edit_form(
    adapter_name: str,
    request: Request,
):
    """Whether an existing adapter can be edited through the create form, and if
    so, the (spec, variant, answers) that reproduce it.

    Detection matches the adapter's fixed type/datasource/adapter/implementation
    tuple against the SDK spec registry, then confirms the round trip is
    lossless by re-rendering the recovered answers and comparing them to the
    entry on disk. Anything not produced by a known spec, or hand-edited beyond
    what the form can represent, comes back `editable: false` with a reason —
    the caller should fall back to the raw YAML editor rather than guess."""
    adapters_dir = _get_adapters_dir(request)
    file_path, content = _find_adapter_file(adapters_dir, adapter_name)
    if not file_path:
        raise HTTPException(status_code=404, detail=f"Adapter '{adapter_name}' not found in any config file")

    lines = content.split("\n")
    start, end = _find_adapter_block(lines, adapter_name)
    if start < 0:
        raise HTTPException(status_code=404, detail=f"Adapter block '{adapter_name}' not found")

    block_text = "adapters:\n" + "\n".join(lines[start:end]) + "\n"
    try:
        parsed = yaml.safe_load(block_text) or {}
    except yaml.YAMLError as exc:
        raise HTTPException(status_code=500, detail=f"Could not parse adapter block: {exc}")

    entries = parsed.get("adapters") or []
    if len(entries) != 1 or not isinstance(entries[0], dict):
        raise HTTPException(status_code=500, detail="Could not parse a single adapter entry from its block")

    return detect_editable_spec(entries[0])


def _clean_pasted_yaml(content: str) -> str:
    """Undo the whitespace damage clipboards and editors routinely do to a pasted
    YAML snippet, before it ever reaches the parser:
      - CRLF/CR line endings (Windows clipboards, some terminals) → LF.
      - Tabs (invalid as YAML indentation — PyYAML rejects them outright) → spaces.
      - A shared leading indent (copying one adapter block out of a nested,
        multi-adapter file keeps that file's 2/4/6-space base indent) → stripped,
        so a snippet copied at any nesting depth still parses as a fresh document.
    """
    normalized = content.replace("\r\n", "\n").replace("\r", "\n")
    if "\t" in normalized:
        normalized = normalized.expandtabs(2)
    return textwrap.dedent(normalized)


def _normalize_import_document(content: str) -> str:
    """Coerce an imported single adapter into a full `adapters:` document.

    Accepts three shapes, since an operator hand-copying one adapter out of a
    multi-adapter file naturally strips the wrapper:
      - a full document: `adapters:\n  - name: ...`  (what /export produces).
      - a bare list entry: `- name: ...\n  type: ...` — re-indented under `adapters:`.
      - a bare mapping: `name: ...\n type: ...` (no leading `- `) — re-serialized under
        `adapters:` (comments/formatting are not preserved for this shape).
    `content` is cleaned of clipboard/editor whitespace damage (see `_clean_pasted_yaml`)
    before parsing. Raises HTTPException(422) if it still doesn't parse as YAML, or
    matches none of the three shapes.
    """
    cleaned = _clean_pasted_yaml(content)
    try:
        parsed = safe_load_bounded(cleaned)
    except yaml.YAMLError as exc:
        raise HTTPException(status_code=422, detail=f"invalid YAML: {exc}")

    if isinstance(parsed, dict) and isinstance(parsed.get("adapters"), list):
        return cleaned

    if isinstance(parsed, list):
        # Already list-item-shaped (starts with "- "); just nest it under `adapters:`.
        reindented = "\n".join("  " + line if line.strip() else line for line in cleaned.splitlines())
        return f"adapters:\n{reindented}\n"

    if isinstance(parsed, dict) and parsed.get("name"):
        # A bare mapping, no list marker — re-serialize rather than guess indentation.
        return yaml.safe_dump({"adapters": [parsed]}, sort_keys=False)

    raise HTTPException(
        status_code=422,
        detail="Content must be a single adapter: either a full 'adapters:' document "
               "(as produced by Export), a bare '- name: ...' list entry, or a mapping "
               "starting with 'name: ...'."
    )


@router.post("/adapters/import/format", dependencies=[adapters_auth])
async def format_import_adapter(
    request: Request,
    body: dict = Body(...),
):
    """Normalize pasted/uploaded adapter YAML into the canonical `adapters:` document
    shape, without writing anything. Lets the import panel offer a 'Format' action that
    reuses the same PyYAML-based normalization import itself applies, instead of
    duplicating a YAML formatter in the browser."""
    content = body.get("content")
    if not content:
        raise HTTPException(status_code=422, detail="Missing 'content' field")
    normalized = _normalize_import_document(content)
    errors = validate_yaml_text(normalized)
    return {"yaml": normalized, "errors": errors}


@router.post("/adapters/import", dependencies=[adapters_auth])
async def import_adapter(
    request: Request,
    body: dict = Body(...),
    current_user: dict = adapters_auth,
):
    """Import a single-adapter YAML document exported from another environment
    (or hand-written to the same shape). Applies the same collision rules as
    create: a same-named file is waivable with `overwrite`, but a name already
    owned by a *different* file never is — otherwise import would be a way to
    create the duplicate-name situation that guard exists to prevent."""
    raw_content = body.get("content")
    if not raw_content:
        raise HTTPException(status_code=422, detail="Missing 'content' field")
    register = body.get("register", True)
    overwrite = bool(body.get("overwrite"))

    content = _normalize_import_document(raw_content)

    errors = validate_yaml_text(content)
    if errors:
        raise HTTPException(status_code=422, detail="; ".join(errors))

    parsed = safe_load_bounded(content) or {}
    entries = parsed.get("adapters") or []
    if len(entries) != 1:
        raise HTTPException(
            status_code=422,
            detail="Import accepts exactly one adapter per file — the writer is "
                   "one-file-per-adapter. Split the bundle and import each adapter separately."
        )
    entry = entries[0]

    name = entry.get("name")
    try:
        adapter_writer.validate_adapter_name(name)
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    provider_errors = validate_providers(entry, _enabled_inference_providers(request.app.state.config))
    if provider_errors:
        raise HTTPException(status_code=422, detail="; ".join(provider_errors))

    adapters_dir, adapters_yaml = _adapter_sdk_paths(request)
    if not adapters_dir.is_dir():
        raise HTTPException(status_code=500, detail=f"Adapters directory not found: {adapters_dir}")

    filename = f"{name}.yaml"
    if (adapters_dir / filename).exists() and not overwrite:
        raise HTTPException(status_code=409, detail=f"Adapter file '{filename}' already exists")
    # Checked as a new adapter even when overwriting, so re-importing references needs admin.
    _require_admin_for_adapter_secrets(current_user, content)

    scanned = await asyncio.to_thread(_scan_adapter_dir, adapters_dir)

    existing_file, _ = _find_adapter_file(adapters_dir, name, scanned=scanned)
    if existing_file and existing_file.name != filename:
        raise HTTPException(
            status_code=409,
            detail=f"Adapter '{name}' already exists in {existing_file.name}"
        )

    skill_name = (entry.get("capabilities") or {}).get("skill_name")
    if skill_name:
        owner = _find_skill_name_owner(adapters_dir, skill_name, exclude_name=name, scanned=scanned)
        if owner:
            raise HTTPException(
                status_code=409,
                detail=f"Skill name '{skill_name}' is already used by adapter '{owner}'; "
                       "skill routing would be ambiguous between the two."
            )

    try:
        path = adapter_writer.write_adapter(
            name, content,
            register=register,
            overwrite=overwrite,
            adapters_dir=adapters_dir,
            adapters_yaml=adapters_yaml,
        )
    except FileExistsError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Adapter file was written to {adapters_dir / filename} but could not be "
                   f"registered: {exc}"
        )

    from config.config_manager import clear_config_cache
    clear_config_cache()

    adapter_manager = getattr(request.app.state, "adapter_manager", None)
    config_path = getattr(request.app.state, "config_path", None)
    reload_summary = None
    reload_error = None

    if adapter_manager and config_path:
        try:
            new_config = reload_adapters_config(config_path)
            reload_summary = await adapter_manager.reload_adapter_configs(new_config, name)
            apply_mcp_auth_policy(request.app.state, new_config)
            request.app.state.config = new_config
        except Exception as e:
            logger.error(f"Adapter '{name}' was imported but runtime reload failed: {e}", exc_info=True)
            reload_error = str(e)
    else:
        reload_error = "adapter_manager or config_path not available in app state"

    await _propagate_adapter_generation(request, "import")

    if reload_error:
        message = (
            f"Adapter '{name}' imported, but runtime reload failed ({reload_error}). "
            "Use 'Reload Adapters' to apply."
        )
    else:
        message = f"Adapter '{name}' imported and applied."

    return {
        "message": message,
        "name": name,
        "filename": filename,
        "path": str(path),
        "registered": bool(register),
        "reload_summary": reload_summary,
        "reload_error": reload_error,
    }


@router.post("/adapters", dependencies=[adapters_auth])
async def create_adapter(
    request: Request,
    body: dict = Body(...),
    current_user: dict = adapters_auth,
):
    """Generate an adapter from a spec, write + register it, and apply it live."""
    answers = body.get("answers") or {}
    register = body.get("register", True)
    overwrite = bool(body.get("overwrite"))

    spec_key = body.get("spec")
    yaml_text = _render_from_spec(spec_key, answers)
    # The form enforces the same bounds, but this endpoint is reachable without it.
    errors = validate_answers(get_spec(spec_key), answers) + validate_yaml_text(yaml_text)
    if errors:
        # Report before parsing again: the rendered text may not be loadable at all.
        raise HTTPException(status_code=422, detail="; ".join(errors))
    rendered_entry = (safe_load_bounded(yaml_text) or {}).get("adapters", [{}])[0]
    errors += validate_providers(rendered_entry, _enabled_inference_providers(request.app.state.config))
    if errors:
        raise HTTPException(status_code=422, detail="; ".join(errors))
    # No spec renders a reference or auth itself, so any in the output came from the answers.
    _require_admin_for_adapter_secrets(current_user, yaml_text)

    name = answers.get("name")
    if not name:
        raise HTTPException(status_code=422, detail="Missing 'name' in answers")
    try:
        adapter_writer.validate_adapter_name(name)
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    adapters_dir, adapters_yaml = _adapter_sdk_paths(request)
    if not adapters_dir.is_dir():
        raise HTTPException(status_code=500, detail=f"Adapters directory not found: {adapters_dir}")

    filename = f"{name}.yaml"
    if (adapters_dir / filename).exists() and not overwrite:
        raise HTTPException(status_code=409, detail=f"Adapter file '{filename}' already exists")

    # The writer only guards the filename; an adapter of the same name living in a
    # different file would silently shadow this one at load time. `overwrite` waives
    # the target-file check above, never this one — otherwise it would be a way to
    # create exactly the duplicate definition this guard exists to prevent.
    scanned = await asyncio.to_thread(_scan_adapter_dir, adapters_dir)

    existing_file, _ = _find_adapter_file(adapters_dir, name, scanned=scanned)
    if existing_file and existing_file.name != filename:
        raise HTTPException(
            status_code=409,
            detail=f"Adapter '{name}' already exists in {existing_file.name}"
        )

    skill_name = (rendered_entry.get("capabilities") or {}).get("skill_name")
    if skill_name:
        owner = _find_skill_name_owner(adapters_dir, skill_name, exclude_name=name, scanned=scanned)
        if owner:
            raise HTTPException(
                status_code=409,
                detail=f"Skill name '{skill_name}' is already used by adapter '{owner}'; "
                       "skill routing would be ambiguous between the two."
            )

    try:
        path = adapter_writer.write_adapter(
            name, yaml_text,
            register=register,
            overwrite=overwrite,
            adapters_dir=adapters_dir,
            adapters_yaml=adapters_yaml,
        )
    except FileExistsError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except ValueError as exc:
        # register_import found no import list — the file itself is already written.
        raise HTTPException(
            status_code=500,
            detail=f"Adapter file was written to {adapters_dir / filename} but could not be "
                   f"registered: {exc}"
        )

    from config.config_manager import clear_config_cache
    clear_config_cache()

    # Apply immediately, same contract as the enable/disable toggle.
    adapter_manager = getattr(request.app.state, "adapter_manager", None)
    config_path = getattr(request.app.state, "config_path", None)
    reload_summary = None
    reload_error = None

    if adapter_manager and config_path:
        try:
            new_config = reload_adapters_config(config_path)
            reload_summary = await adapter_manager.reload_adapter_configs(new_config, name)
            apply_mcp_auth_policy(request.app.state, new_config)
            request.app.state.config = new_config
        except Exception as e:
            logger.error(f"Adapter '{name}' was created but runtime reload failed: {e}", exc_info=True)
            reload_error = str(e)
    else:
        reload_error = "adapter_manager or config_path not available in app state"

    await _propagate_adapter_generation(request, "creation")

    if reload_error:
        message = (
            f"Adapter '{name}' created, but runtime reload failed ({reload_error}). "
            "Use 'Reload Adapters' to apply."
        )
    else:
        message = f"Adapter '{name}' created and applied."

    return {
        "message": message,
        "name": name,
        "filename": filename,
        "path": str(path),
        "registered": bool(register),
        "yaml": yaml_text,
        "reload_summary": reload_summary,
        "reload_error": reload_error,
    }


async def _find_adapter_referrers(
    request: Request, adapters_dir: Path, name: str, scanned: Optional[list] = None
) -> list[str]:
    """Things that would break if `name` disappeared: API keys bound to it, and other
    adapters that name it — as a skill or as a runtime dependency. Pass `scanned`
    (from `_scan_adapter_dir`) to reuse an already-done directory scan."""
    referrers: list[str] = []

    api_key_service = getattr(request.app.state, "api_key_service", None)
    if api_key_service is not None:
        try:
            if not api_key_service._initialized:
                await api_key_service.initialize()
            keys = await api_key_service.database.find_many(
                api_key_service.collection_name, {"adapter_name": name}
            )
            for key in keys or []:
                label = key.get("client_name") or key.get("name") or str(key.get("_id"))
                referrers.append(f"API key '{label}'")
        except Exception as exc:
            # A referrer check that cannot run must not silently report "no referrers".
            logger.error(f"Referrer check for adapter '{name}' failed: {exc}", exc_info=True)
            raise HTTPException(
                status_code=503,
                detail=f"Could not check whether adapter '{name}' is still referenced: {exc}"
            )

    for _yaml_file, _content, parsed in (scanned if scanned is not None else _scan_adapter_dir(adapters_dir)):
        for ref_name, kind in find_references(parsed.get("adapters", []) or [], name):
            referrers.append(f"adapter '{ref_name}' ({kind})")

    return referrers


@router.delete("/adapters/{adapter_name}", dependencies=[adapters_auth])
async def delete_adapter(
    request: Request,
    adapter_name: str,
    force: bool = Query(False, description="Delete even if the adapter is still referenced"),
):
    """Remove an adapter's definition, drop its import line, and evict it from the server."""
    try:
        adapter_writer.validate_adapter_name(adapter_name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    adapters_dir, adapters_yaml = _adapter_sdk_paths(request)
    if not adapters_dir.is_dir():
        raise HTTPException(status_code=500, detail=f"Adapters directory not found: {adapters_dir}")

    scanned = await asyncio.to_thread(_scan_adapter_dir, adapters_dir)

    file_path, content = _find_adapter_file(adapters_dir, adapter_name, scanned=scanned)
    if not file_path:
        raise HTTPException(status_code=404, detail=f"Adapter '{adapter_name}' not found")

    if not force:
        referrers = await _find_adapter_referrers(request, adapters_dir, adapter_name, scanned=scanned)
        if referrers:
            raise HTTPException(
                status_code=409,
                detail=f"Adapter '{adapter_name}' is still referenced by: "
                       + ", ".join(referrers)
                       + ". Delete it anyway with force=true (referrers are not updated)."
            )

    parsed = yaml.safe_load(content) or {}
    siblings = [
        a for a in (parsed.get("adapters") or [])
        if isinstance(a, dict) and a.get("name") != adapter_name
    ]

    file_removed = False
    unregistered = False
    if siblings:
        # The file owns other adapters, so splice out just this block and keep both the
        # file and its import line — same line-splicing discipline as the PUT route.
        lines = content.split("\n")
        start, end = _find_adapter_block(lines, adapter_name)
        if start == -1:
            raise HTTPException(
                status_code=500,
                detail=f"Adapter '{adapter_name}' is defined in {file_path.name} but its block "
                       "could not be located; edit the file directly."
            )
        new_content = "\n".join(lines[:start] + lines[end:])
        expected = list(parsed["adapters"])
        del expected[next(i for i, a in enumerate(expected) if isinstance(a, dict) and a.get("name") == adapter_name)]
        _validate_line_edit(new_content, expected)
        _write_adapter_config(file_path, new_content)
    else:
        try:
            unregistered = adapter_writer.delete_adapter(
                file_path.stem,
                adapters_dir=adapters_dir,
                adapters_yaml=adapters_yaml,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        file_removed = True

    from config.config_manager import clear_config_cache
    clear_config_cache()

    # The removal branch lives in reload_all_adapters only — the scoped path raises
    # because the name is (correctly) gone from the config file.
    adapter_manager = getattr(request.app.state, "adapter_manager", None)
    config_path = getattr(request.app.state, "config_path", None)
    reload_summary = None
    reload_error = None

    if adapter_manager and config_path:
        try:
            new_config = reload_adapters_config(config_path)
            reload_summary = await adapter_manager.reload_adapter_configs(new_config)
            apply_mcp_auth_policy(request.app.state, new_config)
            request.app.state.config = new_config
        except Exception as e:  # noqa: BLE001 - runtime reload must not crash the delete flow; surfaced to the caller as reload_error
            logger.error(f"Adapter '{adapter_name}' was deleted but runtime reload failed: {e}", exc_info=True)
            reload_error = str(e)
    else:
        reload_error = "adapter_manager or config_path not available in app state"

    # reload_all_adapters' removal branch does not touch the capability registry, so a
    # deleted adapter would keep showing up in GET /adapters/capabilities.
    try:
        from adapters.capabilities import get_capability_registry
        get_capability_registry().unregister(adapter_name)
    except Exception as exc:  # noqa: BLE001 - best-effort cleanup; must not fail the delete flow
        logger.warning(f"Could not unregister capabilities for '{adapter_name}': {exc}")

    await _propagate_adapter_generation(request, "deletion")

    if reload_error:
        message = (
            f"Adapter '{adapter_name}' deleted, but runtime reload failed ({reload_error}). "
            "Use 'Reload Adapters' to apply."
        )
    else:
        message = f"Adapter '{adapter_name}' deleted and removed from the running server."

    return {
        "message": message,
        "name": adapter_name,
        "filename": file_path.name,
        "file_removed": file_removed,
        "unregistered": unregistered,
        "reload_summary": reload_summary,
        "reload_error": reload_error,
    }


# Adapter Hot Reload
@router.post("/reload-adapters", response_model=AdapterReloadResponse, dependencies=[adapters_auth])
async def reload_adapters(
    request: Request,
    adapter_name: Optional[str] = Query(None, description="Optional name of specific adapter to reload"),
):
    """
    Reload adapter configurations from adapters.yaml without server restart.

    This endpoint performs hot-swap of adapters:
    - If adapter_name is None: reloads all adapters
    - If adapter_name is provided: reloads only that specific adapter

    For all adapters:
    - Adds new adapters
    - Removes disabled adapters
    - Updates changed adapter configurations
    - Preserves in-flight requests on old adapters

    For specific adapter:
    - Updates only the named adapter configuration
    - Returns error if adapter not found in config

    Requires admin authentication.

    Query Parameters:
        adapter_name: Optional name of specific adapter to reload

    Returns:
        AdapterReloadResponse with reload summary

    Raises:
        HTTPException: If adapter manager is unavailable, config loading fails,
                      or specific adapter is not found
    """
    # Get adapter manager from app state
    adapter_manager = getattr(request.app.state, 'adapter_manager', None)
    if not adapter_manager:
        raise HTTPException(
            status_code=503,
            detail="Adapter manager is not available"
        )

    # Get config path from app state
    config_path = getattr(request.app.state, 'config_path', None)
    if not config_path:
        raise HTTPException(
            status_code=500,
            detail="Config path is not available in app state"
        )

    try:
        # Reload the configuration from disk
        new_config = reload_adapters_config(config_path)

        # Reload adapters using the adapter manager
        summary = await adapter_manager.reload_adapter_configs(new_config, adapter_name)
        apply_mcp_auth_policy(request.app.state, new_config)
        request.app.state.config = new_config

        # Under performance.workers > 1, this only reloaded the worker that
        # served this request - bump the durable generation counter so
        # sibling workers pick up the change on their next poll tick. No-op in
        # single-process mode.
        await _propagate_reload_generation(request, "adapter_config", "reload")

        # Generate appropriate message
        if adapter_name:
            action = summary.get('action', 'reloaded')
            message = f"Adapter '{adapter_name}' {action} successfully"
        else:
            added = summary.get('added', 0)
            removed = summary.get('removed', 0)
            updated = summary.get('updated', 0)
            total = summary.get('total', 0)
            message = f"Adapters reloaded: {added} added, {removed} removed, {updated} updated, {total} total"

        logger.info(f"Adapter reload completed: {message}")

        return AdapterReloadResponse(
            status="success",
            message=message,
            summary=summary,
            timestamp=datetime.utcnow().isoformat() + "Z"
        )

    except FileNotFoundError as e:
        logger.error(f"Config file not found: {e!s}")
        raise HTTPException(status_code=500, detail="Config file not found")
    except ValueError as e:
        logger.error(f"Adapter reload error: {e!s}")
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        logger.error(f"Unexpected error during adapter reload: {e!s}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to reload adapters")


@router.post("/reload-adapters/async", dependencies=[adapters_auth])
async def reload_adapters_async(
    request: Request,
    adapter_name: Optional[str] = Query(None, description="Optional name of specific adapter to reload"),
):
    """Start adapter reload as a background admin job."""
    job = run_admin_job_async(
        request,
        job_type="reload_adapters",
        target=adapter_name,
        running_message="Reloading adapters",
        handler=lambda: reload_adapters(request=request, adapter_name=adapter_name),
        failure_log_message="Async adapter reload failed",
    )
    return {
      "status": "accepted",
      "job_id": job["job_id"],
      "message": "Adapter reload started in background"
    }


# Template Hot Reload
@router.post("/reload-templates", response_model=TemplateReloadResponse, dependencies=[adapters_auth])
async def reload_templates(
    request: Request,
    adapter_name: Optional[str] = Query(None, description="Optional name of specific adapter to reload templates for"),
):
    """
    Reload intent templates from template library files without server restart.

    This endpoint reloads templates for intent-based adapters:
    - If adapter_name is None: reloads templates for all cached intent adapters
    - If adapter_name is provided: reloads templates only for that adapter

    The adapter must already be loaded (cached). This does not reload adapter
    configuration, only re-reads template YAML files and re-indexes in vector store.

    This is useful for:
    - Updating template definitions without restarting the server
    - Adding new templates to an existing adapter
    - Modifying template NL examples or descriptions
    - Iterating on template development

    Requires admin authentication.

    Query Parameters:
        adapter_name: Optional name of specific adapter to reload templates for

    Returns:
        TemplateReloadResponse with reload summary including:
        - templates_loaded: Number of templates loaded
        - adapters_updated: List of adapters that were updated
        - errors: Any errors encountered during reload

    Raises:
        HTTPException 404: If adapter not found or doesn't support template reloading
        HTTPException 503: If adapter manager is unavailable
        HTTPException 500: If reload fails unexpectedly
    """
    adapter_manager = getattr(request.app.state, 'adapter_manager', None)
    if not adapter_manager:
        raise HTTPException(
            status_code=503,
            detail="Adapter manager is not available"
        )

    try:
        summary = await adapter_manager.reload_templates(adapter_name)

        # Under performance.workers > 1, this only reloaded the worker that
        # served this request - bump the durable generation counter so
        # sibling workers pick up the change on their next poll tick. No-op in
        # single-process mode.
        await _propagate_reload_generation(request, "templates", "reload")

        # Generate appropriate message
        if adapter_name:
            message = f"Templates for adapter '{adapter_name}' reloaded: {summary.get('templates_loaded', 0)} templates"
        else:
            adapters_count = len(summary.get('adapters_updated', []))
            message = f"Templates reloaded for {adapters_count} adapter(s): {summary.get('templates_loaded', 0)} total templates"

        if summary.get('errors'):
            message += f" ({len(summary['errors'])} error(s))"

        logger.info(f"Template reload completed: {message}")

        return TemplateReloadResponse(
            status="success",
            message=message,
            summary=summary,
            timestamp=datetime.utcnow().isoformat() + "Z"
        )

    except ValueError as e:
        logger.error(f"Template reload error: {e!s}")
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        logger.error(f"Unexpected error during template reload: {e!s}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to reload templates")


@router.post("/reload-templates/async", dependencies=[adapters_auth])
async def reload_templates_async(
    request: Request,
    adapter_name: Optional[str] = Query(None, description="Optional name of specific adapter to reload templates for"),
):
    """Start template reload as a background admin job."""
    job = run_admin_job_async(
        request,
        job_type="reload_templates",
        target=adapter_name,
        running_message="Reloading templates",
        handler=lambda: reload_templates(request=request, adapter_name=adapter_name),
        failure_log_message="Async template reload failed",
    )
    return {
      "status": "accepted",
      "job_id": job["job_id"],
      "message": "Template reload started in background"
    }


@router.post("/adapters/{adapter_name}/test-query", dependencies=[adapters_auth])
async def test_adapter_query(
    adapter_name: str,
    body: TemplateTestRequest,
    request: Request,
):
    """
    Test a natural language query against an intent adapter's templates
    without running the full LLM inference pipeline.

    Returns detailed diagnostics: template matching scores, parameter extraction,
    rendered query, and raw datasource results.
    """
    adapter_manager = getattr(request.app.state, 'adapter_manager', None)
    if not adapter_manager:
        raise HTTPException(status_code=503, detail="Adapter manager is not available")

    try:
        adapter = await adapter_manager.get_adapter(adapter_name)
    except Exception as e:  # noqa: BLE001 - route handler; any adapter-load failure reported as 404
        raise HTTPException(status_code=404, detail=f"Adapter '{adapter_name}' not found: {e}")

    if adapter is None:
        raise HTTPException(status_code=404, detail=f"Adapter '{adapter_name}' not found")

    # Verify adapter is an intent or composite retriever
    if not supports_test_query(adapter_instance=adapter):
        raise HTTPException(
            status_code=400,
            detail=f"Adapter '{adapter_name}' is type '{type(adapter).__name__}', not an intent retriever. "
                   f"test-query only works with intent-based adapters."
        )

    from utils.template_diagnostics import diagnose_template_query

    try:
        result = await diagnose_template_query(
            retriever=adapter,
            query=body.query,
            max_templates=body.max_templates,
            execute=body.execute,
            include_all_candidates=body.include_all_candidates,
            verbose=body.verbose,
        )
        return result
    except Exception as e:
        logger.error(f"Template test-query failed for '{adapter_name}': {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Test query failed")


@router.get("/adapters/{adapter_name}/misses", dependencies=[adapters_auth])
async def get_adapter_misses(adapter_name: str, limit: int = 100):
    """
    List queries that failed to match a template (or matched below threshold)
    for this adapter, most recent first. Backed by an in-memory, process-local
    store — see server/services/template_misses.py.
    """
    from services.template_misses import list_misses
    return {"adapter": adapter_name, "misses": list_misses(adapter=adapter_name, limit=limit)}


@router.post("/adapters/{adapter_name}/feedback", dependencies=[adapters_auth])
async def post_adapter_feedback(adapter_name: str, body: TemplateFeedbackRequest):
    """
    Record human feedback on an intent template match or miss. The
    `expected_template_id` field is what lets a reviewed miss grow the
    Phase 1A eval corpus.
    """
    from services.template_misses import record_feedback
    record_feedback(
        adapter=adapter_name,
        verdict=body.verdict,
        request_id=body.request_id,
        template_id=body.template_id,
        expected_template_id=body.expected_template_id,
    )
    return {"status": "recorded"}
