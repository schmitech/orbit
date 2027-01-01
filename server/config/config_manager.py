"""
Configuration management for the chat application
"""

import os
import copy
import re
import yaml
import logging
import threading
from typing import Any, Optional

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
)
logger = logging.getLogger(__name__)

_config: Optional[dict[str, Any]] = None
_config_lock = threading.Lock()
_reload_lock = threading.Lock()
_resolved_presets: dict[str, str] = {}
# Keyed by (real path, is adapter file): a file reached both as an adapter file and
# otherwise is filtered differently, so the two results are cached apart.
_import_cache: dict[tuple[str, bool], tuple[int, dict[str, Any]]] = {}
_ENV_VAR_RE = re.compile(r'\$\{([^}]+)\}')

# Cached secrets backend (AWS Secrets Manager / Azure Key Vault / GCP Secret
# Manager). Persists across config reloads to avoid re-authenticating to the
# cloud provider on every admin-triggered adapter reload; only cleared by
# clear_config_cache() for a full reset (e.g. in tests).
_secrets_backend: Any = None
_secrets_backend_initialized = False


def load_config(config_path: Optional[str] = None) -> Optional[dict[str, Any]]:
    """Load configuration from shared config.yaml file"""
    global _config
    with _config_lock:
        if _config is None:
            config = _load_config_from_disk(config_path)
            # Not in _load_config_from_disk: budgets are only read at startup, so
            # an unfinished rule must not block adapter and MCP reloads.
            _validate_cost_alerts_config(config or {})
            _config = config
        return _config


def clear_config_cache() -> None:
    """Clear the module-level loaded config singleton."""
    global _config, _secrets_backend, _secrets_backend_initialized
    with _config_lock:
        _config = None
        _resolved_presets.clear()
        # Also drop parsed imports. A parent import (e.g. adapters.yaml) caches its
        # fully-merged subtree keyed by its own mtime, so editing a nested import
        # (e.g. adapters/multimodal.yaml) would otherwise be masked by the unchanged
        # parent's cache entry.
        _import_cache.clear()
        _secrets_backend = None
        _secrets_backend_initialized = False


def _load_config_from_disk(config_path: Optional[str] = None) -> Optional[dict[str, Any]]:
    """Load and validate configuration from disk without using cached state."""
    config_paths = [
        config_path, 
        '../config/config.yaml',
        '../../config/config.yaml',
        'config.yaml',
    ]
    
    # Filter out None values
    config_paths = [p for p in config_paths if p is not None]
    
    for path in config_paths:
        try:
            with open(path, 'r', encoding='utf-8') as file:
                config = _load_yaml(file.read())
                logger.info(f"Successfully loaded configuration from {os.path.abspath(path)}")

                # Process imports (like adapters.yaml)
                config = _process_imports(config, os.path.dirname(path))

                # Resolve just secrets_management.* from plain os.environ, then
                # build the secrets backend it describes (if any), before
                # resolving the rest of the config's ${VAR} placeholders.
                config = _resolve_secrets_subtree(config)
                secrets_backend = _get_secrets_backend(config)

                # Process environment variables
                config = _process_env_vars(config, secrets_backend)

                # Fail fast if required secrets are absent
                _validate_required_config(config)

                # Resolve preset references (must be after imports and env vars)
                config = _resolve_ollama_presets(config)
                config = _resolve_llama_cpp_presets(config)
                config = _resolve_azure_presets(config)
                return config
        except FileNotFoundError:
            logger.debug(f"Config file not found at {os.path.abspath(path)}")
            continue
        except Exception as e:
            logger.error(f"Error loading config from {os.path.abspath(path)}: {e!s}")
            raise


def _load_yaml(text: str) -> Any:
    """yaml.safe_load, but remember repeated names under `notifications`.

    YAML silently keeps the last of two equal keys, so alerts could go to another
    webhook than the one intended. The names are only recorded here: an error would
    be logged and the whole import skipped, and it would block adapter reloads.
    """
    config = yaml.safe_load(text)
    section = config.get('notifications') if isinstance(config, dict) else None
    if isinstance(section, dict):
        from services.notification_transports import DUPLICATE_KEYS
        root = yaml.compose(text, Loader=yaml.SafeLoader)
        sections = [value for key, value in root.value if key.value == 'notifications']
        duplicates = [name for node in sections for name in _duplicate_keys(node)]
        if len(sections) > 1:
            duplicates.append('notifications')
        if duplicates:
            section[DUPLICATE_KEYS] = duplicates
    return config


def _duplicate_keys(node: yaml.Node) -> list[str]:
    """Names that occur more than once in a mapping, or in a mapping inside it."""
    if not isinstance(node, yaml.MappingNode):
        return []
    names = [str(key.value) for key, _ in node.value]
    nested = [name for _, value in node.value for name in _duplicate_keys(value)]
    return sorted({name for name in names if names.count(name) > 1}) + nested


def _mask_url(url: str) -> str:
    """Mask sensitive parts of URLs like credentials and token query params."""
    if not url:
        return url

    try:
        if '@' in url and '//' in url:
            protocol, rest = url.split('//', 1)
            if '@' in rest:
                _, host_part = rest.split('@', 1)
                return f"{protocol}//[REDACTED]@{host_part}"

        sensitive_keys = ('key=', 'token=', 'api_key=', 'apikey=', 'password=')
        if '?' in url and any(key in url.lower() for key in sensitive_keys):
            base_url, query = url.split('?', 1)
            masked_params = []

            for param in query.split('&'):
                param_lower = param.lower()
                if any(key in param_lower for key in sensitive_keys):
                    param_name = param.split('=')[0]
                    masked_params.append(f"{param_name}=[REDACTED]")
                else:
                    masked_params.append(param)

            return f"{base_url}?{'&'.join(masked_params)}"

        return url
    except Exception:  # noqa: BLE001 - defensive URL-masking fallback for diagnostics; must never raise while sanitizing a log message
        return url.split('//')[0] + '//[HOST_REDACTED]' if '//' in url else '[URL_REDACTED]'


def _process_imports(
    config: dict[str, Any], config_dir: str, adapters_dir: str | None = None
) -> dict[str, Any]:
    """Process import statements in config (e.g., import: adapters.yaml)

    `adapters_dir` is the resolved `<main config dir>/adapters`, where the admin API
    writes adapter files. The top-level call works it out; nested calls pass it on.
    """
    if not isinstance(config, dict):
        return config
    if adapters_dir is None:
        adapters_dir = os.path.realpath(os.path.join(config_dir, 'adapters'))
    
    # Collect all import statements (handle multiple import keys)
    import_files = []
    keys_to_remove = []
    
    for key, value in config.items():
        if key == 'import':
            if isinstance(value, str):
                import_files.append(value)
            elif isinstance(value, list):
                import_files.extend(value)
            keys_to_remove.append(key)
    
    logger.debug(f"Found import files: {import_files}")
    
    # Remove all import keys from config
    for key in keys_to_remove:
        del config[key]
    
    # Load and merge each imported file
    real_config_dir = os.path.realpath(config_dir)
    for import_file in import_files:
        import_path = os.path.join(config_dir, import_file)
        real_import_path = os.path.realpath(import_path)
        if not os.path.commonpath([real_import_path, real_config_dir]) == real_config_dir:
            logger.warning(f"Skipping import '{import_file}': path escapes config directory")
            continue
        try:
            imported_config = _load_imported_config(import_path, adapters_dir)
            config = _merge_configs(config, imported_config)
                
        except FileNotFoundError:
            logger.warning(f"Import file not found: {os.path.abspath(import_path)}")
        except Exception as e:  # noqa: BLE001 - imported config file content is arbitrary/untrusted YAML; must not abort config loading
            logger.warning(f"Error loading import file {os.path.abspath(import_path)}: {e!s}")
    
    # Recursively process nested dictionaries
    for key, value in config.items():
        if isinstance(value, dict):
            config[key] = _process_imports(value, config_dir, adapters_dir)
        elif isinstance(value, list):
            config[key] = [
                _process_imports(item, config_dir, adapters_dir) if isinstance(item, dict) else item
                for item in value
            ]
    
    return config


def _is_adapter_file(import_path: str, real_import_path: str, adapters_dir: str) -> bool:
    """Whether an imported file is an adapter file, which only contributes `adapters:`.

    True when its real directory is the resolved `<main config dir>/adapters` (the
    files the admin API writes, even when that directory is a symlink to another
    name), or when the path as imported or as resolved runs through a directory
    named `adapters`.
    """
    real_dir = os.path.dirname(real_import_path)
    return (
        real_dir == adapters_dir
        or os.path.basename(real_dir) == 'adapters'
        or os.path.basename(os.path.dirname(os.path.normpath(import_path))) == 'adapters'
    )


def _keep_only_adapters(imported_config: Any, real_import_path: str) -> Any:
    """An adapter file contributes only its `adapters:` list.

    Non-admin roles can write these files, and every other top-level key would be
    merged into the main config, e.g. `mcp_clients:` with a stdio command
    (GHSA-95j5-cvrx-mpcq). This holds however the file was written.
    """
    if not isinstance(imported_config, dict):
        return imported_config
    ignored = sorted(str(key) for key in imported_config if key != 'adapters')
    if ignored:
        logger.warning(
            f"Ignoring top-level keys {ignored} in adapter file {real_import_path}: "
            "only 'adapters:' is allowed there"
        )
    return {'adapters': imported_config['adapters']} if 'adapters' in imported_config else {}


def _load_imported_config(import_path: str, adapters_dir: str) -> dict[str, Any]:
    """Load an imported YAML file, reusing unchanged parsed imports by mtime."""
    real_import_path = os.path.realpath(import_path)
    is_adapter_file = _is_adapter_file(import_path, real_import_path, adapters_dir)
    cache_key = (real_import_path, is_adapter_file)
    mtime = os.stat(real_import_path).st_mtime_ns
    cached = _import_cache.get(cache_key)

    if cached and cached[0] == mtime:
        logger.debug(f"Using cached imported configuration from {os.path.abspath(import_path)}")
        return copy.deepcopy(cached[1])

    with open(import_path, 'r', encoding='utf-8') as file:
        imported_config = _load_yaml(file.read())
        logger.debug(f"Successfully imported configuration from {os.path.abspath(import_path)}")

    if is_adapter_file:
        imported_config = _keep_only_adapters(imported_config, real_import_path)

    imported_config = _process_imports(imported_config, os.path.dirname(real_import_path), adapters_dir)
    _import_cache[cache_key] = (mtime, copy.deepcopy(imported_config))
    return imported_config


def _merge_configs(main_config: dict[str, Any], imported_config: dict[str, Any]) -> dict[str, Any]:
    """Merge imported config into main config, with main config taking precedence"""
    result = main_config.copy()
    
    for key, value in imported_config.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            # Recursively merge nested dictionaries
            result[key] = _merge_configs(result[key], value)
        elif key in result and isinstance(result[key], list) and isinstance(value, list):
            # Concatenate lists (useful for merging adapters from multiple files)
            result[key] = result[key] + value
        elif key not in result:
            # Add new keys from imported config
            result[key] = value
        # If key exists in both and types don't match, main config takes precedence (already handled by copy())
    
    return result


# Config paths that must be non-empty after env-var substitution.
# Tuple of keys forming the dot-path into the config dict.
_REQUIRED_CONFIG_PATHS = [
    ('auth', 'default_admin_password'),
]


def _validate_required_config(config: dict[str, Any]) -> None:
    """Raise RuntimeError if any required config value resolved to an empty string."""
    required_paths = list(_REQUIRED_CONFIG_PATHS)
    internal_services = config.get('internal_services', {})
    backend_type = internal_services.get('backend', {}).get('type')
    audit_backend = internal_services.get('audit', {}).get('storage_backend')

    if backend_type == 'mongodb' or audit_backend == 'mongodb':
        required_paths.extend([
            ('internal_services', 'mongodb', 'host'),
            ('internal_services', 'mongodb', 'username'),
            ('internal_services', 'mongodb', 'password'),
            ('internal_services', 'mongodb', 'database'),
        ])

    if backend_type == 'postgres' or audit_backend == 'postgres':
        # password is intentionally not required - trust/peer-auth and local
        # Postgres setups commonly use an empty password (PostgresService
        # already accepts one).
        required_paths.extend([
            ('internal_services', 'backend', 'postgres', 'host'),
            ('internal_services', 'backend', 'postgres', 'port'),
            ('internal_services', 'backend', 'postgres', 'username'),
            ('internal_services', 'backend', 'postgres', 'database'),
        ])

    elasticsearch_config = internal_services.get('elasticsearch', {})
    if elasticsearch_config.get('enabled') or audit_backend == 'elasticsearch':
        required_paths.extend([
            ('internal_services', 'elasticsearch', 'node'),
            ('internal_services', 'elasticsearch', 'username'),
            ('internal_services', 'elasticsearch', 'password'),
        ])

    redis_config = internal_services.get('redis', {})
    if redis_config.get('enabled'):
        required_paths.extend([
            ('internal_services', 'redis', 'host'),
            ('internal_services', 'redis', 'port'),
            ('internal_services', 'redis', 'password'),
        ])

    for path in required_paths:
        value = config
        for key in path:
            value = value.get(key, '') if isinstance(value, dict) else ''
        if not value:
            dotted = '.'.join(path)
            raise RuntimeError(
                f"Required configuration value '{dotted}' is missing or empty. "
                f"Set the corresponding environment variable before starting the server."
            )

    _validate_cors_config(config)
    _normalize_security_flags(config)


# On/off settings where a typo must not silently turn a protection off (or on).
_SECURITY_FLAGS = (
    'auth.admin_ip_allowlist.enabled',
    'security.rate_limiting.enabled',
    'security.admin_rate_limiting.enabled',
    'security.throttling.enabled',
    'internal_services.audit.enabled',
    'internal_services.audit.admin_events.enabled',
    'internal_services.elasticsearch.verify_certs',
    'internal_services.redis.use_ssl',
    'internal_services.redis.verify_certs',
)
_TRUE_VALUES = ('true', 'yes', 'y', '1', 'on')
_FALSE_VALUES = ('false', 'no', 'n', '0', 'off')


def _normalize_security_flags(config: dict[str, Any]) -> None:
    """Replace each security flag with a real boolean, or fail if its value isn't recognized.

    Done once here so that every reader of a flag agrees on its value. A
    missing or null flag is left out, so the readers' own defaults apply.
    """
    for setting in _SECURITY_FLAGS:
        *path, key = setting.split('.')
        section: Any = config
        for name in path:
            section = section.get(name) if isinstance(section, dict) else None
        if not isinstance(section, dict) or key not in section:
            continue

        value = section[key]
        text = str(value).strip().lower()
        if value is None:
            del section[key]
        elif text in _TRUE_VALUES:
            section[key] = True
        elif text in _FALSE_VALUES:
            section[key] = False
        else:
            raise RuntimeError(
                f"{setting}: unrecognized value {value!r}. Use true or false. "
                "If it comes from an environment variable, check that the variable is set."
            )


def _validate_cost_alerts_config(config: dict[str, Any]) -> None:
    """Refuse invalid cost budgets at startup instead of when they are first read."""
    from services.cost_alert_service import parse_cost_budgets
    try:
        parse_cost_budgets(config)
    except ValueError as e:
        raise RuntimeError(str(e)) from e


def _validate_cors_config(config: dict[str, Any]) -> None:
    """Validate CORS combinations that Starlette rejects at request time."""
    cors = config.get('security', {}).get('cors', {})
    if cors.get('allow_credentials') and '*' in cors.get('allowed_origins', []):
        raise RuntimeError(
            "security.cors: allow_credentials cannot be true when allowed_origins contains '*'. "
            "Specify explicit origins or disable allow_credentials."
        )


def _resolve_secrets_subtree(config: dict[str, Any]) -> dict[str, Any]:
    """Resolve config['secrets_management'] from plain os.environ only.

    This is a bootstrap pass: the connection settings that describe how to
    reach a cloud secrets backend (region, vault URL, project) can never
    themselves come from that backend, since it doesn't exist yet.
    """
    secrets_management = config.get('secrets_management')
    if not isinstance(secrets_management, dict):
        return config

    def plain_env_sub(value):
        if not isinstance(value, str) or '${' not in value:
            return value

        def _sub(match):
            inner = match.group(1)
            if ':-' in inner:
                env_var_name, default_value = inner.split(':-', 1)
                env_value = os.environ.get(env_var_name)
                return env_value if env_value else default_value
            return os.environ.get(inner, "")

        return _ENV_VAR_RE.sub(_sub, value)

    def walk(d):
        return {k: (walk(v) if isinstance(v, dict) else plain_env_sub(v)) for k, v in d.items()}

    config['secrets_management'] = walk(secrets_management)
    return config


def _get_secrets_backend(config: dict[str, Any]):
    """Instantiate (or reuse) the configured secrets backend.

    Never raises: any construction failure (missing SDK, bad credentials,
    unreachable service) is logged as a warning and treated as "no backend",
    falling back to os.environ-only resolution exactly as before this
    feature existed.
    """
    global _secrets_backend, _secrets_backend_initialized
    if _secrets_backend_initialized:
        return _secrets_backend

    try:
        from services.secrets import create_secrets_backend
        _secrets_backend = create_secrets_backend(config)
    except Exception as e:  # noqa: BLE001 - pluggable secrets backend initialization must fall back to environment variables, not crash startup
        logger.warning(f"Failed to initialize secrets backend, falling back to environment variables only: {e}")
        _secrets_backend = None

    _secrets_backend_initialized = True
    return _secrets_backend


def _process_env_vars(config: dict[str, Any], secrets_backend: Any = None) -> dict[str, Any]:
    """Process environment variables in config values

    Supports two formats:
    - ${ENV_VAR_NAME} - Required variable, logs warning if not found
    - ${ENV_VAR_NAME:-default} - Optional variable with default value

    If a secrets_backend is provided, each name is looked up there first;
    only names it doesn't have fall through to os.environ, then to the
    default value (if any).
    """
    def replace_env_vars(value):
        if not isinstance(value, str):
            return value

        def _sub(match):
            inner = match.group(1)
            has_default = ':-' in inner
            if has_default:
                env_var_name, default_value = inner.split(':-', 1)
            else:
                env_var_name, default_value = inner, None

            if secrets_backend is not None:
                try:
                    secret_value = secrets_backend.get_secret(env_var_name)
                except Exception as e:  # noqa: BLE001 - pluggable secrets backend lookup must fall back to environment variable resolution
                    logger.warning(f"Secrets backend lookup failed for '{env_var_name}', falling back to environment: {e}")
                    secret_value = None
                if secret_value:
                    return secret_value

            if has_default:
                env_value = os.environ.get(env_var_name)
                if env_value is not None and env_value != "":
                    return env_value
                return default_value

            env_value = os.environ.get(env_var_name)
            if env_value is not None:
                return env_value

            logger.warning(f"Environment variable {env_var_name} not found")
            return ""

        if '${' in value:
            return _ENV_VAR_RE.sub(_sub, value)
        return value

    # Recursively process the config
    def process_dict(d):
        result = {}
        for k, v in d.items():
            if isinstance(v, dict):
                result[k] = process_dict(v)
            elif isinstance(v, list):
                result[k] = [process_dict(item) if isinstance(item, dict) else replace_env_vars(item) for item in v]
            else:
                result[k] = replace_env_vars(v)
        return result

    return process_dict(config)


def reload_adapters_config(config_path: str) -> dict[str, Any]:
    """
    Reload the FULL configuration including adapters and all dependencies.

    This function is used by the adapter hot-reload functionality to get
    fresh configurations. It reloads the entire config.yaml (which includes
    all imports like adapters.yaml, inference.yaml, embeddings.yaml, etc.)
    to ensure that adapter changes can reference updated provider configurations.

    CRITICAL: This must reload the full config so that inference/embedding/vision
    provider configurations are available when adapters are reloaded. Otherwise,
    adapters using different providers (e.g., ollama vs ollama_cloud) will fail
    because the provider endpoint configurations won't be present.

    Args:
        config_path: Path to the main config.yaml file

    Returns:
        The fully reloaded configuration dictionary with all sections

    Raises:
        FileNotFoundError: If config file not found
        Exception: If there are errors loading or processing the config
    """
    with _reload_lock:
        try:
            config = reload_config(config_path)

            logger.info(f"Re-parsed configuration from {os.path.abspath(config_path)} (all files re-read from disk; only the caller's targeted section is applied to running services)")

            return config

        except FileNotFoundError:
            logger.error(f"Configuration file not found: {os.path.abspath(config_path)}")
            raise
        except Exception as e:
            logger.error(f"Error loading configuration: {e!s}")
            raise


def reload_config(config_path: str) -> Optional[dict[str, Any]]:
    """Reload the singleton config from disk atomically."""
    global _config
    with _config_lock:
        _resolved_presets.clear()
        # A reload must reflect on-disk changes, including edits to nested imports
        # whose parent import file's mtime did not change. Drop the import cache so
        # every imported file is re-read and re-merged from disk.
        _import_cache.clear()
        _config = _load_config_from_disk(config_path)
        return _config


def _resolve_inference_preset(
    config: dict[str, Any], provider_key: str, presets_key: str
) -> dict[str, Any]:
    """
    Resolve a use_preset reference for an inference provider.

    Looks up config['inference'][provider_key]['use_preset'] in
    config[presets_key], replaces the provider block with the preset values,
    and preserves the 'enabled' flag. Preset metadata is tracked separately
    to avoid leaking loader internals into the public config dict.
    """
    inference_config = config.get('inference', {})
    provider_config = inference_config.get(provider_key, {})
    presets = config.get(presets_key, {})

    preset_name = provider_config.get('use_preset')
    if not preset_name:
        return config

    if preset_name not in presets:
        logger.error(
            f"Preset '{preset_name}' not found in {presets_key}. "
            f"Available presets: {list(presets.keys())}"
        )
        return config

    preset = presets[preset_name]
    if not isinstance(preset, dict):
        logger.error(f"Preset '{preset_name}' in {presets_key} is not a valid configuration dictionary")
        return config

    resolved = preset.copy()
    resolved['enabled'] = provider_config.get('enabled', True)
    resolved.pop('use_preset', None)

    config['inference'][provider_key] = resolved
    _resolved_presets[provider_key] = preset_name
    logger.info(f"Resolved {provider_key} configuration from preset '{preset_name}' (model={preset.get('model')})")
    return config


def was_resolved_from_preset(provider_key: str) -> Optional[str]:
    """Return the preset name used to resolve an inference provider, if any."""
    return _resolved_presets.get(provider_key)


def _resolve_ollama_presets(config: dict[str, Any]) -> dict[str, Any]:
    try:
        return _resolve_inference_preset(config, 'ollama', 'ollama_presets')
    except (AttributeError, TypeError, KeyError) as e:
        logger.warning(f"Error resolving Ollama presets: {e!s}")
        return config


def _resolve_llama_cpp_presets(config: dict[str, Any]) -> dict[str, Any]:
    try:
        return _resolve_inference_preset(config, 'llama_cpp', 'llama_cpp_presets')
    except (AttributeError, TypeError, KeyError) as e:
        logger.warning(f"Error resolving llama.cpp presets: {e!s}")
        return config


def _resolve_azure_presets(config: dict[str, Any]) -> dict[str, Any]:
    try:
        return _resolve_inference_preset(config, 'azure', 'azure_presets')
    except (AttributeError, TypeError, KeyError) as e:
        logger.warning(f"Error resolving Azure presets: {e!s}")
        return config
