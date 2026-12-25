"""
Authentication Service
=====================

This service handles user authentication, session management, and password hashing
using only Python standard library dependencies. Implements a simple bearer token
system with database-backed sessions (supports both MongoDB and SQLite).
"""

import hashlib
import hmac
import secrets
import base64
import logging
import re
from typing import Any, Optional
from datetime import datetime, timedelta, UTC

from services.database_service import (
    DatabaseService,
    DatabaseConnectionError,
    DatabaseOperationError,
    DatabaseDuplicateKeyError,
    DatabaseTimeoutError
)
from auth.rbac import has_permission, is_valid_role, permissions_for_roles
from services.common_passwords import load_common_passwords
from services.file_storage.encryption import FileEncryptionError

logger = logging.getLogger(__name__)


class AuthService:
    """Service for handling user authentication and session management"""

    USERNAME_MIN_LENGTH = 3
    USERNAME_MAX_LENGTH = 50
    PASSWORD_MIN_LENGTH = 8
    PASSWORD_MAX_LENGTH = 128
    USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9._-]+$")
    _SESSION_LAST_SEEN_THROTTLE_SECONDS = 60

    def __init__(self, config: dict[str, Any], database_service: Optional[DatabaseService] = None):
        """Initialize the authentication service with configuration"""
        self.config = config

        # Use provided database service or create a new one using factory
        if database_service is None:
            from services.database_service import create_database_service
            database_service = create_database_service(config)
        self.database = database_service

        # Collection/table names - read from backend-specific config or use defaults
        backend_type = config.get('internal_services', {}).get('backend', {}).get('type', 'mongodb')

        if backend_type == 'mongodb':
            mongodb_config = config.get('internal_services', {}).get('mongodb', {})
            self.users_collection_name = mongodb_config.get('users_collection', 'users')
            self.sessions_collection_name = mongodb_config.get('sessions_collection', 'sessions')
        else:
            # SQLite or other backends: use default table names
            self.users_collection_name = 'users'
            self.sessions_collection_name = 'sessions'
        
        # Session configuration
        self.session_duration_hours = config.get('auth', {}).get('session_duration_hours', 12)
        
        # Default admin configuration
        self.default_admin_username = config.get('auth', {}).get('default_admin_username', 'admin')
        self.default_admin_password = config.get('auth', {}).get('default_admin_password', 'ChangeMe!2026')
        self.password_policy = config.get('auth', {}).get('password_policy', {}) or {}
        self.account_lockout_policy = self.normalize_account_lockout_policy(
            config.get('auth', {}).get('account_lockout')
        )

        # External identity provider (OIDC) configuration - built in initialize()
        self._oidc = None
        self._oidc_enabled = False
        self._oidc_default_role = 'user'

        # User blacklist service - built in initialize()
        self.blacklist = None

        # External-identity allowlist (pre-clearing) - built in initialize()
        self.allowlist = None

        # Admin IP allowlist (where /admin and admin-scoped /auth routes may
        # be reached from) - built in initialize()
        self.admin_ip_allowlist = None

        # Two-factor authentication (TOTP) - built in initialize()
        self.mfa = None
        self.mfa_pending_collection_name = 'mfa_pending'
        self._MFA_PENDING_TTL_SECONDS = 300

        # Initialize state
        self._initialized = False
        self.users_collection = None
        self.sessions_collection = None
        # Set by _check_authz_schema when a SQL table predates authz_version.
        self._authz_schema_error: Optional[str] = None
        
    async def initialize(self) -> None:
        """Initialize the service and create default admin user if needed"""
        await self.database.initialize()

        # Set up collections
        self.users_collection = self.database.get_collection(self.users_collection_name)
        self.sessions_collection = self.database.get_collection(self.sessions_collection_name)

        # Create indexes
        await self.database.create_index(self.users_collection_name, "username", unique=True)
        await self.database.create_index(self.sessions_collection_name, "token", unique=True)
        await self.database.create_index(self.sessions_collection_name, "expires", ttl_seconds=0)

        logger.info("Created indexes for users and sessions collections")
        
        # Create default admin user if it doesn't exist
        await self._create_default_admin()

        # Backfill `roles` for users created before multi-role support existed
        await self._backfill_roles()

        await self._check_authz_schema()
        await self._backfill_authz_version()

        # Set up external identity providers (Entra ID, Auth0) if enabled
        self._initialize_oidc()

        # Pattern-based identity denial, evaluated on every authentication
        from services.user_blacklist_service import UserBlacklistService
        self.blacklist = UserBlacklistService(self.config, self.database)
        # Compound unique index, so a duplicate rule is rejected by the database
        # on every backend rather than only by add_rule's find_one pre-check,
        # which two concurrent creates can both pass. Declared here rather than
        # in each SQL backend's _indexes map because MongoDB never reads those.
        await self.database.create_index(
            self.blacklist.collection_name,
            [("entry_type", 1), ("pattern", 1)],
            unique=True,
        )

        # Pre-clearing of external identities. Same index rationale as above.
        from services.user_allowlist_service import UserAllowlistService
        self.allowlist = UserAllowlistService(self.config, self.database)
        await self.database.create_index(
            self.allowlist.collection_name,
            [("entry_type", 1), ("pattern", 1)],
            unique=True,
        )
        await self._report_allowlist_posture()

        # Admin IP allowlisting: gates where /admin and admin-scoped /auth
        # routes may be reached from, independent of identity.
        from services.admin_ip_allowlist_service import AdminIpAllowlistService
        self.admin_ip_allowlist = AdminIpAllowlistService(self.config, self.database)
        await self.database.create_index(
            self.admin_ip_allowlist.collection_name, "cidr", unique=True
        )

        # Two-factor authentication (TOTP) for local password accounts.
        from services.mfa_service import MfaService
        self.mfa = MfaService(self.config, self.database)
        await self.database.create_index(self.mfa.collection_name, "user_id", unique=True)
        await self.database.create_index(self.mfa_pending_collection_name, "token", unique=True)

        # Set initialized flag
        self._initialized = True

        logger.info("Authentication Service initialized successfully")

    def _initialize_oidc(self) -> None:
        """Build the external identity provider validator if configured.

        Fails fast (raises) when providers are enabled but misconfigured or the
        PyJWT dependency is missing, since the operator explicitly opted in.
        """
        providers_config = self.config.get('auth', {}).get('providers', {})
        if not providers_config.get('enabled'):
            return

        from services.oidc_validator import OIDCValidator
        validator = OIDCValidator(providers_config)
        if not validator.enabled:
            logger.warning("auth.providers.enabled is true but no provider is enabled")
            return

        self._oidc = validator
        self._oidc_enabled = True
        self._oidc_default_role = providers_config.get('default_role', 'user')

        # A default_role with any permission at all hands every external identity
        # admin-panel access at first login, which is rarely what's intended and
        # is a one-word change away from a wide-open panel. It can be deliberate,
        # so warn rather than refuse.
        from auth.rbac import permissions_for_roles
        if permissions_for_roles([self._oidc_default_role]):
            logger.warning(
                "auth.providers.default_role is %r, which carries admin-panel "
                "permissions: EVERY externally authenticated user will be granted "
                "them at first login. Use a role with no permissions (e.g. 'user') "
                "unless this is intended.",
                self._oidc_default_role,
            )

    async def _report_allowlist_posture(self) -> None:
        """Log what the allowlist mode means for the users already in the database.

        Enabling deny-by-default on a running deployment cuts off every external
        user no rule covers. An operator should learn that from a startup line
        naming the count, not from support tickets.
        """
        if not self._oidc_enabled or not self.allowlist:
            return

        if not self.allowlist.enforcing:
            logger.warning(
                "auth.providers.access_control is 'open': any identity an enabled "
                "provider authenticates is provisioned an ORBIT account. Set it to "
                "'allowlist' to require pre-clearing."
            )
            return

        try:
            external = [
                u for u in await self.database.find_many(
                    self.users_collection_name, {}, limit=10000
                )
                if u.get("provider")
            ]
            denied = [
                u for u in external
                if not await self.allowlist.is_user_cleared(u)
            ]
        except Exception as e:  # noqa: BLE001 - last-resort catch after specific DB/value errors; auth operations must fail safe, not crash
            logger.warning(f"Could not evaluate allowlist coverage at startup: {e!s}")
            return

        if denied:
            logger.warning(
                "Identity allowlist is enforcing: %d of %d existing external users "
                "match no rule and can no longer sign in. Run 'orbit user allowlist "
                "seed-from-existing' to grandfather them, or add rules for the ones "
                "that should keep access.",
                len(denied), len(external),
            )
        else:
            logger.info(
                "Identity allowlist is enforcing (%d existing external users, all cleared)",
                len(external),
            )

    def _hash_password(self, password: str, salt: Optional[bytes] = None) -> tuple[bytes, bytes]:
        """
        Hash a password using PBKDF2-SHA256
        
        Args:
            password: The password to hash
            salt: Optional salt to use (generates random if not provided)
            
        Returns:
            Tuple of (salt, hash)
        """
        if salt is None:
            salt = secrets.token_bytes(16)
        
        # Read iterations from config, falling back to 100000 if not set.
        iterations = self.config.get('auth', {}).get('pbkdf2_iterations', 600000)

        # Use PBKDF2 with SHA256, with the configured number of iterations
        dk = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt, iterations)
        
        return salt, dk

    @classmethod
    def validate_username(cls, username: str) -> Optional[str]:
        """Validate username rules for user creation."""
        if username is None:
            return "Username is required"
        if username != username.strip():
            return "Username cannot start or end with spaces"
        if len(username) < cls.USERNAME_MIN_LENGTH:
            return f"Username must be at least {cls.USERNAME_MIN_LENGTH} characters"
        if len(username) > cls.USERNAME_MAX_LENGTH:
            return f"Username must be at most {cls.USERNAME_MAX_LENGTH} characters"
        if not cls.USERNAME_PATTERN.fullmatch(username):
            return "Username may only contain letters, numbers, periods, underscores, and hyphens"
        return None

    @classmethod
    def normalize_password_policy(
        cls, policy: Optional[dict[str, Any]] = None
    ) -> dict[str, Any]:
        """Return the public, type-normalized form of a password policy."""
        policy = policy or {}
        min_length = policy.get("min_length", cls.PASSWORD_MIN_LENGTH)
        max_length = policy.get("max_length", cls.PASSWORD_MAX_LENGTH)
        try:
            min_length = min(cls.PASSWORD_MAX_LENGTH, max(1, int(min_length)))
            max_length = min(
                cls.PASSWORD_MAX_LENGTH, max(min_length, int(max_length))
            )
        except (TypeError, ValueError):
            min_length = cls.PASSWORD_MIN_LENGTH
            max_length = cls.PASSWORD_MAX_LENGTH

        def enabled(name: str) -> bool:
            value = policy.get(name, False)
            return value is True or str(value).strip().lower() in {"1", "true", "yes", "on"}

        return {
            "min_length": min_length,
            "max_length": max_length,
            "require_uppercase": enabled("require_uppercase"),
            "require_lowercase": enabled("require_lowercase"),
            "require_digit": enabled("require_digit"),
            "require_symbol": enabled("require_symbol"),
            "reject_common_passwords": enabled("reject_common_passwords"),
        }

    @classmethod
    def validate_password(
        cls, password: str, policy: Optional[dict[str, Any]] = None
    ) -> Optional[str]:
        """Validate a password, applying an optional configured complexity policy."""
        if password is None:
            return "Password is required"

        policy = cls.normalize_password_policy(policy)
        min_length = policy["min_length"]
        max_length = policy["max_length"]
        errors = []
        if len(password) < min_length:
            errors.append(f"Password must be at least {min_length} characters")
        if len(password) > max_length:
            errors.append(f"Password must be at most {max_length} characters")
        if any(ch.isspace() for ch in password):
            errors.append("Password cannot contain spaces or other whitespace")

        if policy["require_uppercase"] and not any(ch.isupper() for ch in password):
            errors.append("Password must include an uppercase letter")
        if policy["require_lowercase"] and not any(ch.islower() for ch in password):
            errors.append("Password must include a lowercase letter")
        if policy["require_digit"] and not any(ch.isdigit() for ch in password):
            errors.append("Password must include a digit")
        if policy["require_symbol"] and not any(not ch.isalnum() for ch in password):
            errors.append("Password must include a symbol")
        if policy["reject_common_passwords"] and password.casefold() in load_common_passwords():
            errors.append("Password is too common")

        return "; ".join(errors) if errors else None
    
    def _verify_password(self, password: str, stored_password: str) -> bool:
        """
        Verify a password against a stored hash
        
        Args:
            password: The password to verify
            stored_password: Base64 encoded salt+hash
            
        Returns:
            True if password matches, False otherwise
        """
        try:
            # Decode the stored password
            decoded = base64.b64decode(stored_password)
            
            # Extract salt (first 16 bytes) and hash (remaining bytes)
            salt = decoded[:16]
            stored_hash = decoded[16:]
            
            # Hash the provided password with the same salt
            _, computed_hash = self._hash_password(password, salt)
            
            # Use constant-time comparison
            return hmac.compare_digest(stored_hash, computed_hash)
            
        except (ValueError, TypeError) as e:
            logger.error(f"Error decoding stored password: {e!s}")
            return False
        except Exception as e:  # noqa: BLE001 - last-resort catch after specific DB/value errors; auth operations must fail safe, not crash
            logger.error(f"Unexpected error verifying password: {e!s}")
            return False
    
    def _encode_password(self, salt: bytes, hash_bytes: bytes) -> str:
        """Encode salt and hash as a base64 string for storage."""
        return base64.b64encode(salt + hash_bytes).decode('utf-8')

    def _hash_and_encode(self, password: str) -> str:
        """Hash a password and return the base64-encoded salt+hash string."""
        salt, hash_bytes = self._hash_password(password)
        return self._encode_password(salt, hash_bytes)

    @staticmethod
    def normalize_account_lockout_policy(policy: Optional[dict[str, Any]]) -> dict[str, Any]:
        """Return a safe, type-normalized account-lockout policy.

        Lockout is deliberately disabled when the configuration block is absent,
        preserving the behavior of deployments that have not opted in.
        """
        policy = policy if isinstance(policy, dict) else {}

        def positive_int(name: str, default: int) -> int:
            try:
                return max(1, int(policy.get(name, default)))
            except (TypeError, ValueError):
                return default

        def non_negative_int(name: str, default: int) -> int:
            try:
                return max(0, int(policy.get(name, default)))
            except (TypeError, ValueError):
                return default

        enabled = policy.get("enabled", False)
        return {
            "enabled": enabled is True or str(enabled).strip().lower() in {"1", "true", "yes", "on"},
            "max_failed_attempts": positive_int("max_failed_attempts", 5),
            "lockout_duration_minutes": non_negative_int("lockout_duration_minutes", 15),
            "reset_counter_after_minutes": non_negative_int("reset_counter_after_minutes", 30),
        }

    @staticmethod
    def _as_utc_datetime(value: Any) -> Optional[datetime]:
        """Parse database timestamps from all supported storage backends."""
        if isinstance(value, datetime):
            return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
        if isinstance(value, str):
            try:
                parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
                return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
            except ValueError:
                return None
        return None

    def _is_account_locked(self, user: dict[str, Any], now: datetime) -> bool:
        """Return whether an active durable lockout applies to this local user."""
        if not self.account_lockout_policy["enabled"] or user.get("provider"):
            return False
        locked_until = self._as_utc_datetime(user.get("locked_until"))
        return bool(locked_until and locked_until > now)

    async def _record_failed_login(self, user: dict[str, Any], now: datetime) -> None:
        """Persist a failed local-password attempt and lock the account if needed."""
        if not self.account_lockout_policy["enabled"] or user.get("provider"):
            return

        policy = self.account_lockout_policy
        updated = await self.database.record_failed_login_attempt(
            self.users_collection_name,
            user["_id"],
            now,
            now - timedelta(minutes=policy["reset_counter_after_minutes"]),
            policy["max_failed_attempts"],
            now + timedelta(minutes=policy["lockout_duration_minutes"]),
        )
        if not updated:
            logger.error("Could not record failed login for local user: %s", user["username"])

    async def _reset_failed_logins(self, user: dict[str, Any]) -> None:
        """Clear durable lockout state after a successful local-password login."""
        if not self.account_lockout_policy["enabled"] or user.get("provider"):
            return
        await self.database.update_one(
            self.users_collection_name,
            {"_id": user["_id"]},
            {"$set": {
                "failed_login_attempts": 0,
                "last_failed_login_at": None,
                "locked_until": None,
            }},
        )

    @staticmethod
    def _resolve_roles(user: dict[str, Any]) -> list[str]:
        """Resolve a user's role list, falling back to the legacy single `role` field."""
        roles = user.get("roles")
        if roles:
            return list(roles)
        return [user.get("role", "user")]

    @staticmethod
    def _user_info(user: dict[str, Any]) -> dict[str, Any]:
        """Build the auth-context user dict (no password, no timestamps)."""
        roles = AuthService._resolve_roles(user)
        return {
            "id": str(user["_id"]),
            "username": user["username"],
            "email": user.get("email"),
            "role": user.get("role", "user"),
            "roles": roles,
            "permissions": sorted(permissions_for_roles(roles)),
            "active": user.get("active", True),
            "provider": user.get("provider"),
        }

    @staticmethod
    def _user_record(user: dict[str, Any]) -> dict[str, Any]:
        """Build the full user record dict (no password)."""
        return {
            "id": str(user["_id"]),
            "username": user["username"],
            "role": user.get("role", "user"),
            "roles": AuthService._resolve_roles(user),
            "active": user.get("active", True),
            "created_at": user.get("created_at"),
            "last_login": user.get("last_login"),
            "provider": user.get("provider"),
            "email": user.get("email"),
            "authz_version": user.get("authz_version", 0),
        }
    
    async def _create_default_admin(self) -> None:
        """Create default admin user if it doesn't exist"""
        try:
            # Check if admin user exists
            admin_user = await self.database.find_one(
                self.users_collection_name,
                {"username": self.default_admin_username}
            )

            if not admin_user:
                password_error = self.validate_password(
                    self.default_admin_password, self.password_policy
                )
                if password_error:
                    raise ValueError(
                        "Default admin password does not satisfy auth.password_policy: "
                        f"{password_error}"
                    )

                # Create default admin user
                user_doc = {
                    "username": self.default_admin_username,
                    "password": self._hash_and_encode(self.default_admin_password),
                    "role": "admin",
                    "roles": ["admin"],
                    "active": True,
                    "created_at": datetime.now(UTC),
                    "last_login": None,
                    "authz_version": 0,
                }

                await self.database.insert_one(self.users_collection_name, user_doc)
                logger.info(f"Created default admin user: {self.default_admin_username}")
                logger.warning("Please change the default admin password immediately!")
            else:
                logger.debug(f"Default admin user already exists: {self.default_admin_username}")

        except (DatabaseConnectionError, DatabaseTimeoutError) as e:
            logger.error(f"Database connection error creating default admin user: {e!s}")
            raise
        except (DatabaseOperationError, DatabaseDuplicateKeyError) as e:
            logger.error(f"Database operation error creating default admin user: {e!s}")
            raise
        except Exception as e:
            logger.error(f"Unexpected error creating default admin user: {e!s}")
            raise

    async def _backfill_roles(self) -> None:
        """One-time migration: assign `roles = [role]` to any user created before
        multi-role support existed. Idempotent - only touches users missing `roles`."""
        try:
            users = await self.database.find_many(self.users_collection_name, {}, limit=10_000)
            for user in users:
                if user.get("roles"):
                    continue
                role = user.get("role", "user")
                await self.database.update_one(
                    self.users_collection_name,
                    {"_id": user["_id"]},
                    {"$set": {"roles": [role]}}
                )
                logger.info(f"Backfilled roles for user {user.get('username')}: [{role}]")
        except Exception as e:  # noqa: BLE001 - last-resort catch after specific DB/value errors; auth operations must fail safe, not crash
            logger.error(f"Unexpected error backfilling user roles: {e!s}")

    async def _check_authz_schema(self) -> None:
        """Refuse sessions when a SQL users/sessions table predates authz_version.

        SQLite and Postgres schemas are not upgraded in place, and a missing column
        cannot be detected by querying it (SQLite reads it as a string literal), so
        without this check session versions would silently go unenforced.
        """
        missing = []
        for table in (self.users_collection_name, self.sessions_collection_name):
            columns = await self.database.table_columns(table)
            if columns is not None and "authz_version" not in columns:
                missing.append(table)
        if missing:
            statements = " ".join(
                f"ALTER TABLE {table} ADD COLUMN authz_version INTEGER NOT NULL DEFAULT 0;" for table in missing
            )
            self._authz_schema_error = (
                f"The {', '.join(missing)} table(s) predate ORBIT v2.3.3 and lack the authz_version "
                f"column. Logins and sessions are refused until it is added: {statements}"
            )
            logger.error(self._authz_schema_error)

    async def _backfill_authz_version(self) -> None:
        """Give MongoDB users created before authz_version an explicit 0, so the
        version-conditional updates match them. SQL rows get it from the column default."""
        if self._authz_schema_error:
            return
        try:
            users = await self.database.find_many(self.users_collection_name, {}, limit=10_000)
            for user in users:
                if user.get("authz_version") is None:
                    await self.database.update_one(
                        self.users_collection_name,
                        {"_id": user["_id"], "authz_version": None},
                        {"$set": {"authz_version": 0}}
                    )
        except Exception as e:  # noqa: BLE001 - last-resort catch after specific DB/value errors; auth operations must fail safe, not crash
            logger.error(f"Unexpected error backfilling authz_version: {e!s}")

    async def _is_blacklisted(self, user: dict[str, Any]) -> bool:
        """Return whether a resolved user matches an active blacklist rule.

        Evaluated at every point that turns a credential into an identity, so a
        blocked user cannot authenticate through any surface. Errors inside the
        blacklist service are already swallowed there (falling back to the last
        known rule set); this wrapper only guards the not-yet-initialized case.
        """
        if not self.blacklist or not user:
            return False
        rule = await self.blacklist.match_user(user)
        if rule:
            logger.warning(
                f"Blocked blacklisted user {user.get('username')} "
                f"(rule: {rule.get('entry_type')}={rule.get('pattern')})"
            )
            return True
        return False

    async def _is_cleared(self, user: dict[str, Any]) -> bool:
        """Return whether an external user is pre-cleared by the identity allowlist.

        Local password users carry no ``provider`` and are never gated, so the
        bootstrap admin can always sign in no matter what rules exist. Returns
        True when the allowlist isn't initialized yet, matching the blacklist
        wrapper's handling of that case.
        """
        if not self.allowlist or not user:
            return True
        if await self.allowlist.is_user_cleared(user):
            return True
        logger.warning(
            f"Denied external user {user.get('username')}: not on the identity allowlist"
        )
        return False

    async def verify_credentials(self, username: str, password: str) -> tuple[bool, Optional[dict[str, Any]]]:
        """
        Verify username/password without creating a session token.

        Checks the password only, not 2FA. Use it to re-check the password of
        an already signed-in user; to authenticate a request, use
        ``authenticate_basic``.
        """
        try:
            user = await self.database.find_one(
                self.users_collection_name,
                {"username": username}
            )

            if not user or not user.get("active", True):
                return False, None

            # Password verification surfaces, including WebSocket HTTP Basic
            # authentication, must enforce the same local-account state.
            if user.get("provider"):
                return False, None

            now = datetime.now(UTC)
            if self._is_account_locked(user, now):
                logger.warning(f"Credential check for locked user: {username}")
                return False, None

            if not self._verify_password(password, user["password"]):
                await self._record_failed_login(user, now)
                return False, None

            if await self._is_blacklisted(user):
                return False, None

            await self._reset_failed_logins(user)

            return True, self._user_info(user)
        except (DatabaseConnectionError, DatabaseTimeoutError) as e:
            logger.error(f"Database connection error verifying credentials for {username}: {e!s}")
            return False, None
        except (DatabaseOperationError, DatabaseDuplicateKeyError) as e:
            logger.error(f"Database operation error verifying credentials for {username}: {e!s}")
            return False, None
        except Exception as e:  # noqa: BLE001 - last-resort catch after specific DB/value errors; auth operations must fail safe, not crash
            logger.error(f"Unexpected error verifying credentials for {username}: {e!s}")
            return False, None

    async def authenticate_basic(self, username: str, password: str) -> tuple[bool, Optional[dict[str, Any]]]:
        """
        Authenticate an HTTP Basic request, which has no way to carry a second factor.

        Refuses any account that password login wouldn't sign in on the
        password alone: enrolled in 2FA, or in a role that requires it.
        """
        success, user_info = await self.verify_credentials(username, password)
        if not success or not user_info:
            return False, None

        if self.mfa and self.mfa.enabled:
            try:
                needs_2fa = self.mfa.role_requires_2fa(user_info["roles"]) or await self.mfa.is_enabled(
                    user_info["id"]
                )
            except Exception as e:  # noqa: BLE001 - auth operations must fail safe, not crash
                logger.error(f"Error checking 2FA status for {username}: {e!s}")
                return False, None
            if needs_2fa:
                logger.warning(f"Basic auth refused for {username}: account is subject to 2FA")
                return False, None

        return True, user_info

    async def authenticate_user(
        self,
        username: str,
        password: str,
        failure_context: Optional[dict[str, Any]] = None,
        ip_address: Optional[str] = None,
        user_agent: Optional[str] = None,
        device_token: Optional[str] = None,
    ) -> tuple[bool, Optional[str], Optional[dict[str, Any]]]:
        """
        Authenticate a user and create a session

        Args:
            username: The username
            password: The password
            failure_context: Optional caller-owned metadata populated for an
                audit-capable login surface. It deliberately contains only a
                coarse reason class, never credentials or account existence.
            ip_address: Best-effort source IP for session monitoring.
            user_agent: Best-effort client user agent for session monitoring.
            device_token: Optional "remember this device" token from a prior
                completed 2FA login, letting a recognized device skip the
                second factor.

        Returns:
            Tuple of (success, token, user_info). When the account has 2FA
            enabled (and the device isn't remembered), success is True but
            ``token`` is a short-lived intermediate token - not a session -
            and ``user_info["mfa_required"]`` is True. The caller must then
            complete the second factor via ``complete_2fa_login`` before a
            real session exists.
        """
        try:
            def record_failure(*, locked_out: bool = False) -> None:
                """Classify every service-level denial for the audit caller.

                All ordinary credential failures use the same class so the
                audit trail, like the HTTP response, cannot reveal whether a
                username exists. A currently active durable lockout is the
                sole distinct event because it is a security control action.
                """
                if failure_context is not None:
                    failure_context["reason"] = "invalid_credentials"
                    failure_context["locked_out"] = locked_out

            # Find user
            user = await self.database.find_one(
                self.users_collection_name,
                {"username": username}
            )
            
            if not user:
                logger.warning(f"Login attempt for non-existent user: {username}")
                record_failure()
                return False, None, None
            
            # Check if user is active
            if not user.get("active", True):
                logger.warning(f"Login attempt for inactive user: {username}")
                record_failure()
                return False, None, None

            # External users authenticate only through their identity provider
            if user.get("provider"):
                logger.warning(f"Password login attempt for external user: {username}")
                record_failure()
                return False, None, None

            now = datetime.now(UTC)
            # Check durable lockout before paying the PBKDF2 cost. The route
            # deliberately returns the same generic credential error here.
            if self._is_account_locked(user, now):
                logger.warning(f"Login attempt for locked user: {username}")
                record_failure(locked_out=True)
                return False, None, None

            # Verify password
            if not self._verify_password(password, user["password"]):
                logger.warning(f"Invalid password for user: {username}")
                await self._record_failed_login(user, now)
                record_failure()
                return False, None, None

            if await self._is_blacklisted(user):
                # Keep blacklist denials indistinguishable from invalid
                # credentials in both HTTP responses and audit summaries. A
                # blacklist match is not the documented durable lockout
                # control, and exposing it would reveal protected account
                # state to an unauthenticated caller.
                record_failure()
                return False, None, None

            await self._reset_failed_logins(user)

            if self.mfa and self.mfa.enabled:
                roles = self._resolve_roles(user)
                mfa_enabled_for_user = await self.mfa.is_enabled(user["_id"])

                if not mfa_enabled_for_user and self.mfa.role_requires_2fa(roles):
                    # Blocking is safer and simpler to reason about than
                    # forcing enrollment mid-login: an admin must assist.
                    logger.warning(
                        f"Login blocked for {username}: role requires 2FA enrollment"
                    )
                    if failure_context is not None:
                        failure_context["reason"] = "mfa_enrollment_required"
                    return False, None, None

                if mfa_enabled_for_user:
                    device_remembered = device_token and await self.mfa.is_device_remembered(
                        user["_id"], device_token
                    )
                    if not device_remembered:
                        pending_token = await self._create_mfa_pending(user)
                        logger.debug(f"User {username} passed password check; awaiting 2FA")
                        return True, pending_token, {
                            **self._user_info(user), "mfa_required": True
                        }

            token = await self.create_session(user, ip_address=ip_address, user_agent=user_agent)

            logger.debug(f"User {username} logged in successfully")
            return True, token, self._user_info(user)

        except (DatabaseConnectionError, DatabaseTimeoutError) as e:
            logger.error(f"Database connection error authenticating user {username}: {e!s}")
            if failure_context is not None:
                failure_context["reason"] = "invalid_credentials"
            return False, None, None
        except (DatabaseOperationError, DatabaseDuplicateKeyError) as e:
            logger.error(f"Database operation error authenticating user {username}: {e!s}")
            if failure_context is not None:
                failure_context["reason"] = "invalid_credentials"
            return False, None, None
        except Exception as e:  # noqa: BLE001 - last-resort catch after specific DB/value errors; auth operations must fail safe, not crash
            logger.error(f"Unexpected error authenticating user {username}: {e!s}")
            if failure_context is not None:
                failure_context["reason"] = "invalid_credentials"
            return False, None, None

    @staticmethod
    def _hash_token(token: str) -> str:
        """Hash a session or pending-login token for storage and lookup, so that
        reading the database does not yield a usable token (GHSA-v8m8-2f8v-rcqg).
        The tokens are 256-bit random values, so a plain SHA-256 is enough."""
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    async def create_session(
        self,
        user: dict[str, Any],
        ip_address: Optional[str] = None,
        user_agent: Optional[str] = None,
    ) -> str:
        """Mint a session token for an already-authenticated user.

        Used both by password login and by SSO (where the identity is verified
        by an external provider rather than a local password). ``ip_address``/
        ``user_agent`` are best-effort metadata for session monitoring - a
        caller that has no request context (or an SSO path not yet updated to
        pass one) simply leaves the session unidentified by device.
        """
        if self._authz_schema_error:
            raise RuntimeError(self._authz_schema_error)
        token = secrets.token_hex(32)
        session_doc = {
            "token": self._hash_token(token),
            "user_id": user["_id"],
            # The authorization version this session was granted under; a role
            # change increments the user's, which invalidates the session.
            "authz_version": user.get("authz_version", 0),
            "username": user["username"],
            "expires": datetime.now(UTC) + timedelta(hours=self.session_duration_hours),
            "created_at": datetime.now(UTC),
            "ip_address": ip_address,
            "user_agent": user_agent,
            "last_seen_at": datetime.now(UTC),
        }
        await self.database.insert_one(self.sessions_collection_name, session_doc)
        await self.database.update_one(
            self.users_collection_name,
            {"_id": user["_id"]},
            {"$set": {"last_login": datetime.now(UTC)}}
        )
        return token

    async def _create_mfa_pending(self, user: dict[str, Any]) -> str:
        """Issue a short-lived intermediate token pending second-factor verification.

        Deliberately distinct from a session token - it carries no session
        capabilities and cannot be used to authenticate against any other
        endpoint - so a caller who never completes the second factor never
        ends up with a "logged in but not fully authenticated" session.
        """
        token = secrets.token_hex(32)
        now = datetime.now(UTC)
        await self._purge_expired_mfa_pending(now)
        await self.database.insert_one(self.mfa_pending_collection_name, {
            "token": self._hash_token(token),
            "user_id": user["_id"],
            "created_at": now,
            "expires": now + timedelta(seconds=self._MFA_PENDING_TTL_SECONDS),
        })
        return token

    async def _purge_expired_mfa_pending(self, now: datetime) -> None:
        """Opportunistically sweep a bounded batch of expired pending logins.

        Without this, a user with valid credentials could request unlimited
        pending tokens (each abandoned before completing 2FA) and grow this
        table indefinitely - mirroring the same lazy-cleanup pattern used for
        expired sessions in ``list_sessions``. Best-effort: a failure here
        must never block issuing a new pending token.
        """
        try:
            expired = await self.database.find_many(
                self.mfa_pending_collection_name, {"expires": {"$lte": now}}, limit=100
            )
            for row in expired:
                await self.database.delete_one(
                    self.mfa_pending_collection_name, {"_id": row["_id"]}
                )
        except Exception as e:  # noqa: BLE001 - last-resort catch after specific DB/value errors; auth operations must fail safe, not crash
            logger.warning(f"Failed to purge expired mfa_pending rows: {e!s}")

    async def peek_mfa_pending_user_id(self, pending_token: str) -> Optional[str]:
        """Resolve the user a pending 2FA login belongs to, without consuming it.

        Used to key second-factor rate limiting by account rather than by the
        pending token itself - a fresh token is minted on every successful
        password check, so keying by token alone would hand an attacker who
        already knows the password an unlimited fresh TOTP-guessing budget.
        """
        pending = await self.database.find_one(
            self.mfa_pending_collection_name, {"token": self._hash_token(pending_token)}
        )
        if not pending:
            return None
        expires = self._as_utc_datetime(pending.get("expires"))
        if not expires or expires < datetime.now(UTC):
            return None
        return str(pending["user_id"])

    async def complete_2fa_login(
        self,
        pending_token: str,
        code: str,
        ip_address: Optional[str] = None,
        user_agent: Optional[str] = None,
        remember_device: bool = False,
    ) -> tuple[bool, Optional[str], Optional[dict[str, Any]], Optional[str]]:
        """Verify the second factor for a pending login and mint a real session.

        Returns (success, session_token, user_info, device_token). The
        device_token is only populated when ``remember_device`` was requested
        and the feature is enabled, and should be presented as the
        ``device_token`` argument to a future ``authenticate_user`` call to
        skip the second factor on that device.
        """
        try:
            pending = await self.database.find_one(
                self.mfa_pending_collection_name, {"token": self._hash_token(pending_token)}
            )
            if not pending:
                return False, None, None, None

            expires = self._as_utc_datetime(pending.get("expires"))
            if not expires or expires < datetime.now(UTC):
                await self.database.delete_one(
                    self.mfa_pending_collection_name, {"token": self._hash_token(pending_token)}
                )
                return False, None, None, None

            user = await self.database.find_one(
                self.users_collection_name, {"_id": pending["user_id"]}
            )
            if not user or not user.get("active", True):
                return False, None, None, None

            if not await self.mfa.verify_code_or_recovery(user["_id"], code):
                return False, None, None, None

            # Only the request that deletes the pending row gets a session.
            claimed = await self.database.delete_one(
                self.mfa_pending_collection_name, {"token": self._hash_token(pending_token)}
            )
            if not claimed:
                return False, None, None, None

            token = await self.create_session(user, ip_address=ip_address, user_agent=user_agent)
            await self.database.update_one(
                self.sessions_collection_name,
                {"token": self._hash_token(token)},
                {"$set": {"mfa_verified_until": datetime.now(UTC)}},
            )

            device_token = None
            if remember_device:
                device_token = await self.mfa.remember_device(user["_id"])

            logger.debug(f"User {user['username']} completed 2FA login")
            return True, token, self._user_info(user), device_token
        except FileEncryptionError:
            # A misconfigured/missing ORBIT_MFA_ENCRYPTION_KEY must surface as
            # a distinct server-misconfiguration error, not be swallowed into
            # the generic "invalid code" branch below - that would make a
            # deployment issue indistinguishable from a wrong TOTP guess.
            raise
        except (DatabaseConnectionError, DatabaseTimeoutError, DatabaseOperationError) as e:
            logger.error(f"Database error completing 2FA login: {e!s}")
            return False, None, None, None
        except Exception as e:  # noqa: BLE001 - last-resort catch after specific DB/value errors; auth operations must fail safe, not crash
            logger.error(f"Unexpected error completing 2FA login: {e!s}")
            return False, None, None, None

    async def set_role(self, user_id: str, role: str) -> bool:
        """Set a user's single role. Used to promote allowlisted SSO users to admin."""
        return await self.set_roles(user_id, [role])

    async def set_roles(self, user_id: str, roles: list[str], expected_version: Optional[int] = None) -> bool:
        """Set a user's role list. The first role is also stored as the legacy
        `role` field for display/backward compatibility.

        See _update_roles for session invalidation and ``expected_version``."""
        return await self._update_roles(user_id, roles, expected_version) is not None

    async def _update_roles(
        self, user_id: str, roles: list[str], expected_version: Optional[int] = None
    ) -> Optional[dict[str, Any]]:
        """Set a user's roles and return the updated user document, or None.

        Increments ``authz_version`` in the same write, which invalidates every
        existing session: role-based 2FA is enforced only at login, so a session
        must not carry over into a role that requires it. With ``expected_version``
        the write applies only if the user still has that version, so a decision
        made against the user's earlier roles cannot be applied to its new ones."""
        if not roles or any(not is_valid_role(role) for role in roles):
            logger.warning(f"Rejected set_roles for invalid roles: {roles}")
            return None
        try:
            user_id_converted = await self.database.ensure_id_is_object_id(user_id)
            query: dict[str, Any] = {"_id": user_id_converted}
            if expected_version is not None:
                query["authz_version"] = expected_version
            updated = await self.database.find_one_and_update(
                self.users_collection_name,
                query,
                {"$set": {"role": roles[0], "roles": list(roles)}, "$inc": {"authz_version": 1}}
            )
            if not updated:
                return None
            # Sessions are already rejected by their stale version; this only clears them out.
            try:
                await self.database.delete_many(
                    self.sessions_collection_name,
                    {"user_id": user_id_converted}
                )
            except (DatabaseConnectionError, DatabaseTimeoutError, DatabaseOperationError) as e:
                logger.warning(f"Could not delete stale sessions for {user_id}: {e!s}")
            return updated
        except (DatabaseConnectionError, DatabaseTimeoutError) as e:
            logger.error(f"Database connection error setting roles for {user_id}: {e!s}")
            return None
        except (DatabaseOperationError, DatabaseDuplicateKeyError) as e:
            logger.error(f"Database operation error setting roles for {user_id}: {e!s}")
            return None
        except Exception as e:  # noqa: BLE001 - last-resort catch after specific DB/value errors; auth operations must fail safe, not crash
            logger.error(f"Unexpected error setting role for {user_id}: {e!s}")
            return None

    def _ensure_utc_datetime(self, dt):
        """
        Ensure a datetime is timezone-aware (UTC)
        
        Args:
            dt: A datetime object that might be naive or aware
            
        Returns:
            A timezone-aware datetime in UTC
        """
        if dt is None:
            return None
        
        if dt.tzinfo is None:
            return dt.replace(tzinfo=UTC)
        return dt
    
    async def bump_authz_version(self, user_id: str, expected_version: int) -> bool:
        """Increment a user's authz_version if it still equals ``expected_version``.

        Claims the user for a change stored outside the users row (e.g. a 2FA
        reset): fails if the user changed since it was checked, and invalidates
        the user's existing sessions."""
        try:
            user_id_converted = await self.database.ensure_id_is_object_id(user_id)
            updated = await self.database.find_one_and_update(
                self.users_collection_name,
                {"_id": user_id_converted, "authz_version": expected_version},
                {"$inc": {"authz_version": 1}}
            )
            return updated is not None
        except (ValueError, DatabaseConnectionError, DatabaseTimeoutError, DatabaseOperationError) as e:
            logger.error(f"Error bumping authz_version for {user_id}: {e!s}")
            return False

    async def validate_token(self, token: str) -> tuple[bool, Optional[dict[str, Any]]]:
        """
        Validate a session token
        
        Args:
            token: The bearer token to validate
            
        Returns:
            Tuple of (is_valid, user_info)
        """
        # External-provider JWTs carry two dots; opaque session tokens (hex)
        # carry none. Route JWT-shaped tokens to OIDC validation when enabled;
        # everything else uses the database-backed session path below.
        if self._oidc_enabled and token.count(".") == 2:
            ok, claims = await self._oidc.validate(token)
            if not ok:
                return False, None
            # Hardcoded, not auth.providers.default_role: this is the inference-surface
            # JIT-provisioning path (chat/files/voice/A2A clients like orbitchat), which
            # must never grant more than baseline access no matter how default_role is
            # configured. Admin-panel access is a separate path (provision_sso_user)
            # gated by the admin_users allowlist.
            user = await self._find_or_create_external_user(
                claims["provider"], claims["external_id"], claims.get("email"), role="user"
            )
            if not user or not user.get("active", True):
                return False, None
            if await self._is_blacklisted(user):
                return False, None
            # Re-checked per request, not just at provisioning: removing an
            # allowlist rule must deny an already-provisioned user, and does so
            # within the rule cache's TTL.
            if not await self._is_cleared(user):
                return False, None
            # Cap the *effective* role for this surface too, not just at creation:
            # an identity that already holds an elevated role (e.g. an admin
            # provisioned via provision_sso_user, or provisioned before this
            # guardrail existed under a misconfigured default_role) must still
            # only get baseline access when authenticating as a chat/API client.
            # Their stored role is untouched - admin-panel logins are unaffected.
            return True, self._user_info({**user, "role": "user", "roles": ["user"]})

        if self._authz_schema_error:
            return False, None

        try:
            # Find session
            session = await self.database.find_one(
                self.sessions_collection_name,
                {"token": self._hash_token(token)}
            )
            
            if not session:
                return False, None
            
            # Check if expired - ensure both datetimes are timezone-aware
            expires = self._ensure_utc_datetime(session["expires"])
            now = datetime.now(UTC)
            
            if expires < now:
                # Clean up expired session
                await self.database.delete_one(
                    self.sessions_collection_name,
                    {"_id": session["_id"]}
                )
                return False, None
            
            # Get user info
            user = await self.database.find_one(
                self.users_collection_name,
                {"_id": session["user_id"]}
            )
            
            if not user or not user.get("active", True):
                return False, None

            # The user's roles changed after this session was created.
            if session.get("authz_version", 0) != user.get("authz_version", 0):
                await self.database.delete_one(
                    self.sessions_collection_name,
                    {"_id": session["_id"]}
                )
                return False, None

            if await self._is_blacklisted(user):
                return False, None

            # Also enforced on this branch, not just the JWT one. An admin-SSO
            # login mints an *opaque* session, so a callback still in flight when
            # a rule is removed - or one served by a worker whose rule cache is
            # stale - can create a session after _revoke_uncleared has run. Only
            # a per-request check makes rule removal reliable for those.
            if not await self._is_cleared(user):
                return False, None

            await self._touch_session_last_seen(session, now)

            return True, self._user_info(user)

        except (DatabaseConnectionError, DatabaseTimeoutError) as e:
            logger.error(f"Database connection error validating token: {e!s}")
            return False, None
        except (DatabaseOperationError, DatabaseDuplicateKeyError) as e:
            logger.error(f"Database operation error validating token: {e!s}")
            return False, None
        except Exception as e:  # noqa: BLE001 - last-resort catch after specific DB/value errors; auth operations must fail safe, not crash
            logger.error(f"Unexpected error validating token: {e!s}")
            return False, None

    async def _touch_session_last_seen(self, session: dict[str, Any], now: datetime) -> None:
        """Refresh a session's ``last_seen_at``, throttled to avoid a write on
        every authenticated request. Best-effort: a failure here must never
        fail token validation."""
        last_seen = self._as_utc_datetime(session.get("last_seen_at"))
        if last_seen is not None and (now - last_seen).total_seconds() < self._SESSION_LAST_SEEN_THROTTLE_SECONDS:
            return
        try:
            await self.database.update_one(
                self.sessions_collection_name,
                {"_id": session["_id"]},
                {"$set": {"last_seen_at": now}}
            )
        except Exception as e:  # noqa: BLE001 - last-resort catch after specific DB/value errors; auth operations must fail safe, not crash
            logger.warning(f"Failed to update session last_seen_at: {e!s}")
    
    async def logout(self, token: str) -> bool:
        """
        Logout a user by invalidating their token
        
        Args:
            token: The bearer token to invalidate
            
        Returns:
            True if successful, False otherwise
        """
        # External-provider JWTs are stateless - there is no local session row
        # to delete. Logout is a no-op success; the client discards the token.
        if self._oidc_enabled and token.count(".") == 2:
            return True

        try:
            result = await self.database.delete_one(
                self.sessions_collection_name,
                {"token": self._hash_token(token)}
            )

            if result:
                logger.debug("User logged out successfully")

            return result
            
        except (DatabaseConnectionError, DatabaseTimeoutError) as e:
            logger.error(f"Database connection error during logout: {e!s}")
            return False
        except (DatabaseOperationError, DatabaseDuplicateKeyError) as e:
            logger.error(f"Database operation error during logout: {e!s}")
            return False
        except Exception as e:  # noqa: BLE001 - last-resort catch after specific DB/value errors; auth operations must fail safe, not crash
            logger.error(f"Unexpected error during logout: {e!s}")
            return False

    async def list_sessions(self, user_id: str) -> list[dict[str, Any]]:
        """List a user's active sessions, newest first.

        Returns session dicts shaped for the API layer (string id, no token),
        so a session listing can never leak a bearer token that could be
        replayed - the token is a secret and revocation is done by id.
        """
        try:
            user_id_converted = await self.database.ensure_id_is_object_id(user_id)
        except ValueError as e:
            logger.error(f"Invalid user ID format: {e!s}")
            return []

        now = datetime.now(UTC)

        # Filter expiry in the query itself and sort at the database layer,
        # rather than fetching up to 1000 rows and filtering in Python - if
        # the first 1000 rows returned were all expired, a Python-side filter
        # would hide every valid session behind them. Query expiry is a
        # supported operator on every backend (SQLite/Postgres convert the
        # datetime to its stored ISO string; MongoDB compares natively).
        try:
            sessions = await self.database.find_many(
                self.sessions_collection_name,
                {"user_id": user_id_converted, "expires": {"$gt": now}},
                limit=1000,
                sort=[("created_at", -1)],
            )
        except (DatabaseConnectionError, DatabaseTimeoutError, DatabaseOperationError) as e:
            logger.error(f"Database error listing sessions for {user_id}: {e!s}")
            return []

        # Expired sessions are only cleaned up lazily, at validate_token time
        # for that specific token - an abandoned session can otherwise sit in
        # the table indefinitely. Opportunistically sweep a bounded batch of
        # them here too, as a best-effort side effect - this must never block
        # or fail the (already-fetched) active-session listing above.
        try:
            expired_sessions = await self.database.find_many(
                self.sessions_collection_name,
                {"user_id": user_id_converted, "expires": {"$lte": now}},
                limit=100,
            )
            for expired in expired_sessions:
                # One delete per row: the query abstraction's "_id" handling
                # is equality-only (it does not support "$in" against _id the
                # way it does for other fields), so a single $in-based bulk
                # delete would silently match nothing on SQL backends.
                await self.database.delete_one(
                    self.sessions_collection_name,
                    {"_id": expired["_id"]},
                )
        except Exception as e:  # noqa: BLE001 - last-resort catch after specific DB/value errors; auth operations must fail safe, not crash
            logger.warning(f"Failed to opportunistically clean up expired sessions for {user_id}: {e!s}")
        return [
            {
                "id": str(session["_id"]),
                "ip_address": session.get("ip_address"),
                "user_agent": session.get("user_agent"),
                "created_at": session.get("created_at"),
                "last_seen_at": session.get("last_seen_at"),
                "expires": session.get("expires"),
            }
            for session in sessions
        ]

    async def revoke_session(self, session_id: str, requesting_user: dict[str, Any]) -> bool:
        """Revoke one session by id.

        Allowed when the session belongs to the requesting user, or when the
        requester holds ``sessions.manage``. Mirrors the caller-owns-it-or-has-
        the-permission shape used elsewhere (e.g. the blacklist routes), but
        inverted: revoking your own session is always allowed and is just a
        targeted logout, not a lockout, so there is no "last session" guard.
        """
        try:
            session_id_converted = await self.database.ensure_id_is_object_id(session_id)
        except ValueError as e:
            logger.warning(f"Invalid session ID format: {e!s}")
            return False

        try:
            session = await self.database.find_one(
                self.sessions_collection_name,
                {"_id": session_id_converted},
            )
        except (DatabaseConnectionError, DatabaseTimeoutError, DatabaseOperationError) as e:
            logger.error(f"Database error looking up session {session_id}: {e!s}")
            return False

        if not session:
            return False

        is_own_session = str(session.get("user_id")) == str(requesting_user.get("id"))
        if not is_own_session and not has_permission(requesting_user, "sessions.manage"):
            logger.warning(
                f"User {requesting_user.get('username')} attempted to revoke a session "
                "they do not own without sessions.manage"
            )
            return False

        try:
            return await self.database.delete_one(
                self.sessions_collection_name,
                {"_id": session_id_converted},
            )
        except (DatabaseConnectionError, DatabaseTimeoutError, DatabaseOperationError) as e:
            logger.error(f"Database error revoking session {session_id}: {e!s}")
            return False

    async def change_password(self, user_id: str, old_password: str, new_password: str) -> bool:
        """
        Change a user's password
        
        Args:
            user_id: The user's ID
            old_password: The current password
            new_password: The new password
            
        Returns:
            True if successful, False otherwise
        """
        try:
            password_error = self.validate_password(new_password, self.password_policy)
            if password_error:
                logger.warning(f"Rejected password change for invalid new password: {password_error}")
                return False

            # Get user
            # Use database service to ensure ID is in correct format for backend
            user_id_converted = await self.database.ensure_id_is_object_id(user_id)
            user = await self.database.find_one(
                self.users_collection_name,
                {"_id": user_id_converted}
            )
            
            if not user:
                return False

            # External users have no local password to change
            if user.get("provider"):
                logger.warning(f"Password change attempt for external user: {user['username']}")
                return False

            # Verify old password
            if not self._verify_password(old_password, user["password"]):
                logger.warning(f"Invalid old password for user: {user['username']}")
                return False
            
            # Update password and invalidate all sessions
            result = await self.database.update_one(
                self.users_collection_name,
                {"_id": user["_id"]},
                {"$set": {"password": self._hash_and_encode(new_password)}}
            )

            if result:
                await self.database.delete_many(
                    self.sessions_collection_name,
                    {"user_id": user["_id"]}
                )
                logger.debug(f"Password changed for user: {user['username']}")
            
            return result
            
        except ValueError as e:
            logger.error(f"Invalid user ID format: {e!s}")
            return False
        except (DatabaseConnectionError, DatabaseTimeoutError) as e:
            logger.error(f"Database connection error changing password: {e!s}")
            return False
        except (DatabaseOperationError, DatabaseDuplicateKeyError) as e:
            logger.error(f"Database operation error changing password: {e!s}")
            return False
        except Exception as e:  # noqa: BLE001 - last-resort catch after specific DB/value errors; auth operations must fail safe, not crash
            logger.error(f"Unexpected error changing password: {e!s}")
            return False
    
    async def create_user(
        self, username: str, password: str, role: str = "user", roles: Optional[list[str]] = None
    ) -> Optional[str]:
        """
        Create a new user

        Args:
            username: The username
            password: The password
            role: The user's primary role (default: user), stored for display/backward compat
            roles: The full list of roles to assign. Defaults to [role] when omitted.

        Returns:
            The new user's ID if successful, None otherwise
        """
        try:
            username_error = self.validate_username(username)
            if username_error:
                logger.warning(f"Rejected user creation for invalid username: {username_error}")
                return None

            password_error = self.validate_password(password, self.password_policy)
            if password_error:
                logger.warning(f"Rejected user creation for invalid password: {password_error}")
                return None

            assigned_roles = list(roles) if roles else [role]
            if not assigned_roles or any(not is_valid_role(r) for r in assigned_roles):
                logger.warning(f"Rejected user creation for invalid roles: {assigned_roles}")
                return None

            # Check if username already exists
            existing = await self.database.find_one(
                self.users_collection_name,
                {"username": username}
            )

            if existing:
                logger.warning(f"Username already exists: {username}")
                return None

            # Create user document
            user_doc = {
                "username": username,
                "password": self._hash_and_encode(password),
                "role": assigned_roles[0],
                "roles": assigned_roles,
                "active": True,
                "created_at": datetime.now(UTC),
                "last_login": None,
                "authz_version": 0,
            }

            # Insert user
            user_id = await self.database.insert_one(self.users_collection_name, user_doc)

            logger.debug(f"Created new user: {username} with roles: {assigned_roles}")

            return str(user_id)

        except (DatabaseConnectionError, DatabaseTimeoutError) as e:
            logger.error(f"Database connection error creating user {username}: {e!s}")
            return None
        except (DatabaseOperationError, DatabaseDuplicateKeyError) as e:
            logger.error(f"Database operation error creating user {username}: {e!s}")
            return None
        except Exception as e:  # noqa: BLE001 - last-resort catch after specific DB/value errors; auth operations must fail safe, not crash
            logger.error(f"Unexpected error creating user {username}: {e!s}")
            return None

    async def _find_or_create_external_user(
        self, provider: str, external_id: str, email: Optional[str], role: Optional[str] = None
    ) -> Optional[dict[str, Any]]:
        """Look up a JIT-provisioned external user, creating one on first sight.

        The stored username is ``"{provider}:{external_id}"`` which is unique per
        subject, so this reuses the existing UNIQUE(username) index. External
        users get a random unusable password (they authenticate only via their
        provider). The creation role defaults to the configured provider default;
        callers (e.g. admin SSO) may pass an explicit role. The role is assigned
        at creation and never overwritten on subsequent logins here, so ORBIT-side
        role changes are preserved.
        """
        create_role = role or self._oidc_default_role
        username = f"{provider}:{external_id}"
        try:
            user = await self.database.find_one(
                self.users_collection_name, {"username": username}
            )
            if user:
                # Respect deactivation - do not silently reactivate on re-login.
                # Backfill email if it was missing at creation (e.g. the provider
                # didn't supply a claim yet, or email_claim was configured later).
                if email and not user.get("email"):
                    await self.database.update_one(
                        self.users_collection_name,
                        {"_id": user["_id"]},
                        {"$set": {"email": email}}
                    )
                    user["email"] = email
                return user

            # Refuse to provision a blacklisted identity at all, so a blocked
            # external user never gains a row in the users table. The user_id
            # dimension can't apply here - there is no id until insert.
            if self.blacklist and await self.blacklist.match_identity(
                email=email, username=username
            ):
                logger.warning(
                    f"Refused to provision blacklisted external user: {username}"
                )
                return None

            # Pre-clearing: under `access_control: allowlist` an unknown subject
            # gets no row at all, so an identity the operator never approved
            # never becomes an ORBIT user on any surface. Evaluated after the
            # blacklist so a deny rule always wins.
            if self.allowlist and not await self.allowlist.is_cleared(
                email=email, username=username
            ):
                logger.warning(
                    f"Refused to provision external user not on the identity "
                    f"allowlist: {username} (email={email!r})"
                )
                return None

            user_doc = {
                "username": username,
                "password": self._hash_and_encode(secrets.token_hex(32)),
                "role": create_role,
                "roles": [create_role],
                "active": True,
                "provider": provider,
                "external_id": external_id,
                "email": email,
                "created_at": datetime.now(UTC),
                "last_login": datetime.now(UTC),
                "authz_version": 0,
            }
            try:
                user_id = await self.database.insert_one(self.users_collection_name, user_doc)
                user_doc["_id"] = user_id
                logger.debug(f"Provisioned external user: {username} (provider={provider})")
                return user_doc
            except DatabaseDuplicateKeyError:
                # Concurrent first-login created the row; fetch the winner.
                return await self.database.find_one(
                    self.users_collection_name, {"username": username}
                )
        except (DatabaseConnectionError, DatabaseTimeoutError) as e:
            logger.error(f"Database connection error provisioning external user {username}: {e!s}")
            return None
        except (DatabaseOperationError, DatabaseDuplicateKeyError) as e:
            logger.error(f"Database operation error provisioning external user {username}: {e!s}")
            return None
        except Exception as e:  # noqa: BLE001 - last-resort catch after specific DB/value errors; auth operations must fail safe, not crash
            logger.error(f"Unexpected error provisioning external user {username}: {e!s}")
            return None

    async def provision_sso_user(
        self, provider: str, external_id: str, email: Optional[str], is_admin: bool
    ) -> Optional[dict[str, Any]]:
        """Provision (or fetch) an SSO user and reconcile admin role.

        Called by the admin-panel SSO callback after the id_token is validated
        and the admin allowlist is checked. Creates the user with the right role
        on first login, and promotes an existing user to admin when they are on
        the allowlist. When ``is_admin`` is False, any existing user's roles are
        left untouched (a non-allowlisted identity's admin-panel permissions are
        managed entirely via manual role assignment, not by this method).
        Returns the user document (including ``_id``) or None.
        """
        role = "admin" if is_admin else self._oidc_default_role
        user = await self._find_or_create_external_user(provider, external_id, email, role=role)
        if not user:
            return None

        # Promote an existing (previously non-admin) user now on the allowlist.
        # The updated document carries the new authz_version, which the session
        # created from it must be bound to.
        if is_admin and user.get("role") != "admin":
            updated = await self._update_roles(str(user["_id"]), ["admin"])
            if updated:
                user = updated
        return user

    async def list_users(self, filter_query: Optional[dict[str, Any]] = None, limit: Optional[int] = 100, offset: int = 0) -> list:
        """
        List all users with optional filtering and pagination
        
        Args:
            filter_query: Optional MongoDB filter query
            limit: Maximum number of users to return; None for no limit
            offset: Number of users to skip for pagination
            
        Returns:
            List of user records (without passwords)
        """
        try:
            # Use the provided filter query or default to empty dict
            query = filter_query or {}
            
            # Use database service abstraction for backend-agnostic querying
            results = await self.database.find_many(
                self.users_collection_name,
                query,
                limit=limit,
                skip=offset,
                sort=[("created_at", -1)]  # Sort by created_at descending
            )
            
            return [self._user_record(u) for u in results]

        except (DatabaseConnectionError, DatabaseTimeoutError) as e:
            logger.error(f"Database connection error listing users: {e!s}")
            return []
        except (DatabaseOperationError, DatabaseDuplicateKeyError) as e:
            logger.error(f"Database operation error listing users: {e!s}")
            return []
        except Exception as e:  # noqa: BLE001 - last-resort catch after specific DB/value errors; auth operations must fail safe, not crash
            logger.error(f"Unexpected error listing users: {e!s}")
            return []
    
    async def get_user_by_id(self, user_id: str) -> Optional[dict[str, Any]]:
        """
        Get a single user by ID with full details
        
        Args:
            user_id: The user's ID
            
        Returns:
            User record with full details (without password) or None if not found
        """
        try:
            # Use database service to ensure ID is in correct format for backend
            user_id_converted = await self.database.ensure_id_is_object_id(user_id)
            
            user = await self.database.find_one(
                self.users_collection_name,
                {"_id": user_id_converted}
            )
            
            if not user:
                return None

            return self._user_record(user)

        except ValueError as e:
            logger.error(f"Invalid user ID format: {e!s}")
            return None
        except (DatabaseConnectionError, DatabaseTimeoutError) as e:
            logger.error(f"Database connection error getting user by ID: {e!s}")
            return None
        except (DatabaseOperationError, DatabaseDuplicateKeyError) as e:
            logger.error(f"Database operation error getting user by ID: {e!s}")
            return None
        except Exception as e:  # noqa: BLE001 - last-resort catch after specific DB/value errors; auth operations must fail safe, not crash
            logger.error(f"Unexpected error getting user by ID: {e!s}")
            return None
    
    async def get_user_by_username(self, username: str) -> Optional[dict[str, Any]]:
        """
        Get a single user by username with efficient database lookup
        
        Args:
            username: The username to search for
            
        Returns:
            User record with basic details (without password) or None if not found
        """
        try:
            user = await self.database.find_one(
                self.users_collection_name,
                {"username": username}
            )
            
            if not user:
                return None

            return self._user_record(user)

        except (DatabaseConnectionError, DatabaseTimeoutError) as e:
            logger.error(f"Database connection error getting user by username: {e!s}")
            return None
        except (DatabaseOperationError, DatabaseDuplicateKeyError) as e:
            logger.error(f"Database operation error getting user by username: {e!s}")
            return None
        except Exception as e:  # noqa: BLE001 - last-resort catch after specific DB/value errors; auth operations must fail safe, not crash
            logger.error(f"Unexpected error getting user by username: {e!s}")
            return None
    
    async def update_user_status(self, user_id: str, active: bool, expected_version: Optional[int] = None) -> bool:
        """
        Activate or deactivate a user
        
        Args:
            user_id: The user's ID
            active: Whether the user should be active
            expected_version: If given, apply only while the user's authz_version still equals it
            
        Returns:
            True if successful, False otherwise
        """
        try:
            # Use database service to ensure ID is in correct format for backend
            user_id_converted = await self.database.ensure_id_is_object_id(user_id)
            
            query: dict[str, Any] = {"_id": user_id_converted}
            if expected_version is not None:
                query["authz_version"] = expected_version
            result = await self.database.update_one(
                self.users_collection_name,
                query,
                {"$set": {"active": active}}
            )
            
            if result and not active:
                await self.database.delete_many(
                    self.sessions_collection_name,
                    {"user_id": user_id_converted}
                )
            
            return result
            
        except ValueError as e:
            logger.error(f"Invalid user ID format: {e!s}")
            return False
        except (DatabaseConnectionError, DatabaseTimeoutError) as e:
            logger.error(f"Database connection error updating user status: {e!s}")
            return False
        except (DatabaseOperationError, DatabaseDuplicateKeyError) as e:
            logger.error(f"Database operation error updating user status: {e!s}")
            return False
        except Exception as e:  # noqa: BLE001 - last-resort catch after specific DB/value errors; auth operations must fail safe, not crash
            logger.error(f"Unexpected error updating user status: {e!s}")
            return False
    
    async def reset_user_password(
        self, user_id: str, new_password: str, expected_version: Optional[int] = None
    ) -> bool:
        """
        Reset a user's password (admin function - doesn't require old password)
        
        Args:
            user_id: The user's ID
            new_password: The new password
            expected_version: If given, apply only while the user's authz_version still equals it
            
        Returns:
            True if successful, False otherwise
        """
        try:
            password_error = self.validate_password(new_password, self.password_policy)
            if password_error:
                logger.warning(f"Rejected password reset for invalid new password: {password_error}")
                return False

            # Use database service to ensure ID is in correct format for backend
            user_id_converted = await self.database.ensure_id_is_object_id(user_id)
            
            # Get user
            user = await self.database.find_one(
                self.users_collection_name,
                {"_id": user_id_converted}
            )
            
            if not user:
                logger.warning(f"User not found for password reset: {user_id}")
                return False

            # External users have no local password to reset
            if user.get("provider"):
                logger.warning(f"Password reset attempt for external user: {user['username']}")
                return False

            query: dict[str, Any] = {"_id": user["_id"]}
            if expected_version is not None:
                query["authz_version"] = expected_version
            result = await self.database.update_one(
                self.users_collection_name,
                query,
                {"$set": {"password": self._hash_and_encode(new_password)}}
            )

            if result:
                await self.database.delete_many(
                    self.sessions_collection_name,
                    {"user_id": user["_id"]}
                )
                logger.debug(f"Password reset for user: {user['username']} (ID: {user_id})")
            
            return result
            
        except ValueError as e:
            logger.error(f"Invalid user ID format: {e!s}")
            return False
        except (DatabaseConnectionError, DatabaseTimeoutError) as e:
            logger.error(f"Database connection error resetting password: {e!s}")
            return False
        except (DatabaseOperationError, DatabaseDuplicateKeyError) as e:
            logger.error(f"Database operation error resetting password: {e!s}")
            return False
        except Exception as e:  # noqa: BLE001 - last-resort catch after specific DB/value errors; auth operations must fail safe, not crash
            logger.error(f"Unexpected error resetting password: {e!s}")
            return False
    
    async def delete_user(self, user_id: str, expected_version: Optional[int] = None) -> bool:
        """
        Delete a user and all associated sessions
        
        Args:
            user_id: The user's ID to delete
            
        Returns:
            True if successful, False otherwise
        """
        try:
            # Use database service to ensure ID is in correct format for backend
            user_id_converted = await self.database.ensure_id_is_object_id(user_id)
            
            # Get user first to check if exists
            user = await self.database.find_one(
                self.users_collection_name,
                {"_id": user_id_converted}
            )
            
            if not user:
                logger.warning(f"User not found for deletion: {user_id}")
                return False
            
            # Don't allow deletion of default admin user
            if user["username"] == self.default_admin_username:
                logger.warning(f"Cannot delete default admin user: {user['username']}")
                return False
            
            # Delete the user before its sessions: if the version check fails, the
            # sessions must survive, and a session without a user is already invalid.
            query: dict[str, Any] = {"_id": user_id_converted}
            if expected_version is not None:
                query["authz_version"] = expected_version
            result = await self.database.delete_one(
                self.users_collection_name,
                query
            )

            if result:
                await self.database.delete_many(
                    self.sessions_collection_name,
                    {"user_id": user["_id"]}
                )
                logger.debug(f"Deleted user: {user['username']} (ID: {user_id})")

            return result
            
        except ValueError as e:
            logger.error(f"Invalid user ID format: {e!s}")
            return False
        except (DatabaseConnectionError, DatabaseTimeoutError) as e:
            logger.error(f"Database connection error deleting user: {e!s}")
            return False
        except (DatabaseOperationError, DatabaseDuplicateKeyError) as e:
            logger.error(f"Database operation error deleting user: {e!s}")
            return False
        except Exception as e:  # noqa: BLE001 - last-resort catch after specific DB/value errors; auth operations must fail safe, not crash
            logger.error(f"Unexpected error deleting user: {e!s}")
            return False
    
    async def close(self) -> None:
        """Close the authentication service"""
        # MongoDB service will be closed by the main shutdown process
        logger.info("Authentication service closed")
