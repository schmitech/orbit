"""
Test script for the Authentication Service
=========================================

This script tests the basic functionality of the authentication service
to ensure it works correctly before integrating with the rest of the system.
"""

import asyncio
import logging
import os
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from dotenv import load_dotenv
import yaml
import pytest_asyncio

# Get the directory of this script
SCRIPT_DIR = Path(__file__).parent.absolute()

# Get the project root (parent of server directory)
PROJECT_ROOT = SCRIPT_DIR.parent.parent.parent

# Add server directory to Python path
SERVER_DIR = SCRIPT_DIR.parent.parent
sys.path.append(str(SERVER_DIR))

# Load environment variables from .env file in project root
env_path = PROJECT_ROOT / '.env'
if not env_path.exists():
    raise FileNotFoundError(f".env file not found at {env_path}")

load_dotenv(env_path)

from services.auth_service import AuthService
from services.database_service import create_database_service

# Configure logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

def resolve_env_variables(config_dict):
    """
    Recursively resolve environment variable placeholders in config dictionary.
    Replaces ${VAR_NAME} with the actual environment variable value.
    """
    if isinstance(config_dict, dict):
        return {key: resolve_env_variables(value) for key, value in config_dict.items()}
    elif isinstance(config_dict, list):
        return [resolve_env_variables(item) for item in config_dict]
    elif isinstance(config_dict, str):
        # Check if it's an environment variable placeholder
        if config_dict.startswith('${') and config_dict.endswith('}'):
            env_var_name = config_dict[2:-1]  # Extract variable name
            resolved_value = os.getenv(env_var_name)
            if resolved_value is None:
                logger.warning(f"Environment variable {env_var_name} not found, keeping placeholder")
                return config_dict
            return resolved_value
        return config_dict
    else:
        return config_dict

# Load config.yaml to detect backend type and configure tests
config_path = PROJECT_ROOT / 'config' / 'config.yaml'
if config_path.exists():
    with open(config_path, 'r') as f:
        project_config = yaml.safe_load(f)
    # Determine backend type from config file or environment variable, default to sqlite
    BACKEND_TYPE = os.getenv("TEST_BACKEND_TYPE", 
                             project_config.get('internal_services', {}).get('backend', {}).get('type', 'sqlite'))
    logger.info(f"Detected backend type from config: {BACKEND_TYPE}")
    
    # Use the project's internal_services configuration
    TEST_CONFIG = {
        'general': project_config.get('general', {}),
        'internal_services': project_config.get('internal_services', {}),
        'auth': project_config.get('auth', {})
    }

    # Resolve all environment variables in the config
    TEST_CONFIG = resolve_env_variables(TEST_CONFIG)
    logger.info("Resolved environment variables in test configuration")
    
    # Override backend type for tests
    TEST_CONFIG['internal_services']['backend']['type'] = BACKEND_TYPE
    # This suite exercises the legacy AuthService behavior and intentionally
    # uses short fixture passwords. Password-policy behavior is covered by the
    # dedicated test_password_policy.py suite instead of inheriting a local
    # deployment's opt-in policy from config.yaml.
    TEST_CONFIG['auth'].pop('password_policy', None)
    TEST_CONFIG['auth']['default_admin_password'] = 'admin123'
    TEST_CONFIG['auth']['providers'] = {'enabled': False}
    # This suite predates 2FA and exercises plain password login throughout.
    # Isolate it from whatever a real deployment's config.yaml has configured
    # for auth.two_factor, the same way password_policy/providers are
    # overridden above.
    TEST_CONFIG['auth']['two_factor'] = {'enabled': False}
    
    # Use test database path for SQLite
    if BACKEND_TYPE == 'sqlite':
        TEST_CONFIG['internal_services']['backend']['sqlite'] = {
            'database_path': 'orbit_test.db'  # Use separate test database
        }
    
    # Override MongoDB collections for testing
    if BACKEND_TYPE == 'mongodb':
        if 'mongodb' not in TEST_CONFIG['internal_services']:
            TEST_CONFIG['internal_services']['mongodb'] = {}
        TEST_CONFIG['internal_services']['mongodb']['users_collection'] = 'test_users'
        TEST_CONFIG['internal_services']['mongodb']['sessions_collection'] = 'test_sessions'
else:
    # Fallback configuration if config.yaml is not found
    # First set BACKEND_TYPE for fallback mode
    BACKEND_TYPE = os.getenv("TEST_BACKEND_TYPE", "sqlite")

    TEST_CONFIG = {
        'general': {},
        'internal_services': {
            'backend': {
                'type': BACKEND_TYPE,
                'sqlite': {
                    'database_path': 'orbit_test.db'
                }
            },
            'mongodb': {
                'host': os.getenv("INTERNAL_SERVICES_MONGODB_HOST"),
                'port': int(os.getenv("INTERNAL_SERVICES_MONGODB_PORT", 27017)),
                'database': os.getenv("INTERNAL_SERVICES_MONGODB_DATABASE", "orbit_test"),
                'username': os.getenv("INTERNAL_SERVICES_MONGODB_USERNAME"),
                'password': os.getenv("INTERNAL_SERVICES_MONGODB_PASSWORD"),
                'users_collection': 'test_users',
                'sessions_collection': 'test_sessions'
            }
        },
        'auth': {
            'session_duration_hours': 1,
            'default_admin_username': 'admin',
            'default_admin_password': 'admin123',
            'pbkdf2_iterations': 600000,
        }
    }

# Validate required environment variables only for MongoDB
if BACKEND_TYPE == 'mongodb':
    required_vars = ["INTERNAL_SERVICES_MONGODB_HOST", "INTERNAL_SERVICES_MONGODB_USERNAME", 
                     "INTERNAL_SERVICES_MONGODB_PASSWORD"]
    missing_vars = [var for var in required_vars if not os.getenv(var)]
    if missing_vars:
        logger.error(f"Missing required environment variables: {', '.join(missing_vars)}")
        logger.error("Please check your .env file and ensure all required MongoDB variables are set")
        sys.exit(1)

@pytest_asyncio.fixture(scope="function")
async def database_service():
    """Fixture for a database service instance (works with both SQLite and MongoDB)."""
    config = TEST_CONFIG
    backend_type = config['internal_services']['backend']['type']

    # Clean up SQLite singleton cache and test database BEFORE creating the service
    if backend_type == 'sqlite':
        from services.sqlite_service import SQLiteService
        # Clear the singleton cache to ensure a fresh instance
        SQLiteService.clear_cache()

        test_db_path = config['internal_services']['backend']['sqlite']['database_path']
        if os.path.exists(test_db_path):
            os.remove(test_db_path)
            logger.info(f"Removed existing SQLite test database before initialization: {test_db_path}")

    database = create_database_service(config)
    await database.initialize()

    logger.info(f"Testing with backend: {backend_type.upper()}")

    if backend_type == 'mongodb':
        logger.info(f"  MongoDB host: {config['internal_services']['mongodb']['host']}:{config['internal_services']['mongodb']['port']}")
        logger.info(f"  Database: {config['internal_services']['mongodb']['database']}")
    elif backend_type == 'sqlite':
        logger.info(f"  SQLite database: {config['internal_services']['backend']['sqlite']['database_path']}")

    yield database

    # Clean up after test
    if backend_type == 'sqlite':
        database.close()
        test_db_path = config['internal_services']['backend']['sqlite']['database_path']
        if os.path.exists(test_db_path):
            os.remove(test_db_path)
            logger.info(f"Cleaned up SQLite test database: {test_db_path}")
        # Clear cache again after closing
        from services.sqlite_service import SQLiteService
        SQLiteService.clear_cache()
    else:
        database.close()

@pytest_asyncio.fixture(scope="function")
async def auth_service(database_service):
    """Pytest fixture for initializing the AuthService and cleaning up."""
    config = TEST_CONFIG
    backend_type = config['internal_services']['backend']['type']

    # Get collection names based on backend
    if backend_type == 'mongodb':
        users_collection_name = config.get('internal_services', {}).get('mongodb', {}).get('users_collection', 'test_users')
        sessions_collection_name = config.get('internal_services', {}).get('mongodb', {}).get('sessions_collection', 'test_sessions')

        # Clean up MongoDB collections before starting
        if hasattr(database_service, 'database'):
            await database_service.database.drop_collection(users_collection_name)
            await database_service.database.drop_collection(sessions_collection_name)

    # Pass as database_service (renamed parameter for backend abstraction)
    service = AuthService(config, database_service=database_service)
    await service.initialize()

    yield service

    logger.info("\n=== Cleaning up all test data ===")
    # Clean up based on backend type
    if backend_type == 'mongodb' and hasattr(database_service, 'database'):
        await database_service.database.drop_collection(users_collection_name)
        await database_service.database.drop_collection(sessions_collection_name)

    await service.close()
    logger.info("✓ All test data cleaned up")

@pytest_asyncio.fixture
async def new_user(auth_service: AuthService):
    """Creates a new user for a test and cleans it up afterward."""
    unique_username = f"testuser_{time.time_ns()}"
    password = 'testpass123'
    new_user_id = await auth_service.create_user(unique_username, password, 'user')
    assert new_user_id is not None
    
    user_data = {"id": new_user_id, "username": unique_username, "password": password}
    
    yield user_data
    
    # Cleanup the created user
    await auth_service.delete_user(new_user_id)

# --- Test Cases ---

async def test_default_admin_login(auth_service: AuthService):
    """Test 1: Login with default admin credentials"""
    logger.info("\n=== Test: Login with default admin ===")
    success, token, user_info = await auth_service.authenticate_user('admin', 'admin123')
    assert success, "Default admin login should succeed"
    assert token is not None, "Should receive a token"
    assert user_info['username'] == 'admin', "Username should be admin"
    assert user_info['role'] == 'admin', "Role should be admin"

async def test_validate_token(auth_service: AuthService):
    """Test 2: Validate the token"""
    logger.info("\n=== Test: Validate token ===")
    success, token, _ = await auth_service.authenticate_user('admin', 'admin123')
    assert success
    is_valid, validated_user = await auth_service.validate_token(token)
    assert is_valid, "Token should be valid"
    assert validated_user['username'] == 'admin', "Should get correct user info"

async def test_invalid_login(auth_service: AuthService):
    """Test 3: Invalid login"""
    logger.info("\n=== Test: Invalid login ===")
    success, bad_token, _ = await auth_service.authenticate_user('admin', 'wrongpassword')
    assert not success, "Login with wrong password should fail"
    assert bad_token is None, "Should not receive a token"

async def test_account_lockout_blocks_correct_password_and_expires(auth_service: AuthService):
    auth_service.account_lockout_policy.update({
        "enabled": True,
        "max_failed_attempts": 3,
        "lockout_duration_minutes": 15,
        "reset_counter_after_minutes": 30,
    })
    user_id = await auth_service.create_user("lockoutuser", "password123")
    assert user_id

    for _ in range(3):
        success, _, _ = await auth_service.authenticate_user("lockoutuser", "wrongpassword")
        assert success is False

    user = await auth_service.database.find_one(
        auth_service.users_collection_name, {"_id": user_id}
    )
    assert user["failed_login_attempts"] == 3
    assert user["locked_until"]

    failure_context = {}
    success, _, _ = await auth_service.authenticate_user(
        "lockoutuser", "password123", failure_context
    )
    assert success is False
    assert failure_context == {"reason": "invalid_credentials", "locked_out": True}

    await auth_service.database.update_one(
        auth_service.users_collection_name,
        {"_id": user["_id"]},
        {"$set": {"locked_until": datetime.now(UTC) - timedelta(seconds=1)}},
    )
    success, _, _ = await auth_service.authenticate_user("lockoutuser", "password123")
    assert success is True

    user = await auth_service.database.find_one(
        auth_service.users_collection_name, {"_id": user_id}
    )
    assert user["failed_login_attempts"] == 0
    assert user["last_failed_login_at"] is None
    assert user["locked_until"] is None

async def test_account_lockout_resets_stale_failures(auth_service: AuthService):
    auth_service.account_lockout_policy.update({
        "enabled": True,
        "max_failed_attempts": 3,
        "lockout_duration_minutes": 15,
        "reset_counter_after_minutes": 30,
    })
    user_id = await auth_service.create_user("staleuser", "password123")
    user = await auth_service.database.find_one(
        auth_service.users_collection_name, {"_id": user_id}
    )
    await auth_service.database.update_one(
        auth_service.users_collection_name,
        {"_id": user["_id"]},
        {"$set": {
            "failed_login_attempts": 2,
            "last_failed_login_at": datetime.now(UTC) - timedelta(minutes=31),
        }},
    )

    success, _, _ = await auth_service.authenticate_user("staleuser", "wrongpassword")
    assert success is False
    user = await auth_service.database.find_one(
        auth_service.users_collection_name, {"_id": user_id}
    )
    assert user["failed_login_attempts"] == 1
    assert user["locked_until"] is None

async def test_account_lockout_does_not_touch_external_identity(auth_service: AuthService):
    auth_service.account_lockout_policy.update({"enabled": True, "max_failed_attempts": 1})
    user_id = await auth_service.create_user("externaluser", "password123")
    user = await auth_service.database.find_one(
        auth_service.users_collection_name, {"_id": user_id}
    )
    await auth_service.database.update_one(
        auth_service.users_collection_name,
        {"_id": user["_id"]},
        {"$set": {
            "provider": "entra",
            "failed_login_attempts": 7,
            "locked_until": datetime.now(UTC) + timedelta(minutes=15),
        }},
    )

    success, _, _ = await auth_service.authenticate_user("externaluser", "anything")
    assert success is False
    user = await auth_service.database.find_one(
        auth_service.users_collection_name, {"_id": user_id}
    )
    assert user["failed_login_attempts"] == 7
    assert user["locked_until"] is not None

async def test_verify_credentials_enforces_account_lockout(auth_service: AuthService):
    auth_service.account_lockout_policy.update({
        "enabled": True,
        "max_failed_attempts": 2,
        "lockout_duration_minutes": 15,
    })
    user_id = await auth_service.create_user("basiclockout", "password123")

    for _ in range(2):
        success, _ = await auth_service.verify_credentials("basiclockout", "wrongpassword")
        assert success is False

    success, _ = await auth_service.verify_credentials("basiclockout", "password123")
    assert success is False
    user = await auth_service.database.find_one(
        auth_service.users_collection_name, {"_id": user_id}
    )
    assert user["failed_login_attempts"] == 2
    assert user["locked_until"] is not None

async def test_concurrent_failed_logins_are_counted_atomically(auth_service: AuthService):
    auth_service.account_lockout_policy.update({
        "enabled": True,
        "max_failed_attempts": 20,
        "lockout_duration_minutes": 15,
        "reset_counter_after_minutes": 30,
    })
    user_id = await auth_service.create_user("concurrentlockout", "password123")

    results = await asyncio.gather(*[
        auth_service.authenticate_user("concurrentlockout", "wrongpassword")
        for _ in range(8)
    ])
    assert all(success is False for success, _, _ in results)
    user = await auth_service.database.find_one(
        auth_service.users_collection_name, {"_id": user_id}
    )
    assert user["failed_login_attempts"] == 8

async def test_create_new_user(new_user):
    """Test 4: Create a new user"""
    logger.info("\n=== Test: Create new user ===")
    assert new_user['id'] is not None, "Should create user successfully"

async def test_create_user_with_default_role(auth_service: AuthService):
    """Test 4.5: Create a user with default role (should be 'user')"""
    logger.info("\n=== Test: Create user with default role ===")
    default_username = f"defaultuser_{time.time_ns()}"
    default_user_id = await auth_service.create_user(default_username, 'testpass123')
    assert default_user_id is not None, "Should create user with default role successfully"
    
    success, _, default_user_info = await auth_service.authenticate_user(default_username, 'testpass123')
    assert success, "Default user login should succeed"
    assert default_user_info['role'] == 'user', "Default role should be 'user'"
    
    # Cleanup
    await auth_service.delete_user(default_user_id)

async def test_login_with_new_user(auth_service: AuthService, new_user):
    """Test 5: Login with new user"""
    logger.info("\n=== Test: Login with new user ===")
    success, new_token, new_user_info = await auth_service.authenticate_user(new_user['username'], new_user['password'])
    assert success, "New user login should succeed"
    assert new_token is not None, "Should receive a token"
    assert new_user_info['id'] == new_user['id']

async def test_change_password(auth_service: AuthService, new_user):
    """Test 6: Change password"""
    logger.info("\n=== Test: Change password ===")
    success = await auth_service.change_password(new_user['id'], new_user['password'], 'newpass456')
    assert success, "Password change should succeed"
    
    # Verify old password no longer works
    success, _, _ = await auth_service.authenticate_user(new_user['username'], new_user['password'])
    assert not success, "Old password should not work"
    
    # Verify new password works
    success, _, _ = await auth_service.authenticate_user(new_user['username'], 'newpass456')
    assert success, "New password should work"

async def test_list_users(auth_service: AuthService, new_user):
    """Test 7: List users"""
    logger.info("\n=== Test: List users ===")
    users = await auth_service.list_users()
    assert len(users) >= 2, "Should have at least admin and new_user"
    usernames = [u['username'] for u in users]
    assert 'admin' in usernames
    assert new_user['username'] in usernames

async def test_deactivate_and_reactivate_user(auth_service: AuthService, new_user):
    """Test 8 & 8.5: Deactivate and reactivate user"""
    logger.info("\n=== Test: Deactivate user ===")
    deactivate_success = await auth_service.update_user_status(new_user['id'], False)
    assert deactivate_success, "Should deactivate user successfully"
    
    # Verify deactivated user cannot login
    login_fail, _, _ = await auth_service.authenticate_user(new_user['username'], new_user['password'])
    assert not login_fail, "Deactivated user should not be able to login"
    
    logger.info("\n=== Test: Reactivate user ===")
    reactivate_success = await auth_service.update_user_status(new_user['id'], True)
    assert reactivate_success, "Should reactivate user successfully"
    
    # Verify reactivated user can login
    login_success, _, _ = await auth_service.authenticate_user(new_user['username'], new_user['password'])
    assert login_success, "Reactivated user should be able to login"

async def test_deactivate_invalidates_existing_sessions(auth_service: AuthService, new_user):
    """Test 8b: Deactivating a user invalidates their existing sessions"""
    # Log in first to create a session
    success, token, _ = await auth_service.authenticate_user(new_user['username'], new_user['password'])
    assert success and token is not None

    # Deactivate the user
    assert await auth_service.update_user_status(new_user['id'], False)

    # Existing session token should now be invalid
    is_valid, _ = await auth_service.validate_token(token)
    assert not is_valid, "Session should be invalidated when user is deactivated"

    # Re-activate so the fixture cleanup (delete_user) succeeds
    await auth_service.update_user_status(new_user['id'], True)


async def test_logout(auth_service: AuthService):
    """Test 9: Logout"""
    logger.info("\n=== Test: Logout ===")
    success, token, _ = await auth_service.authenticate_user('admin', 'admin123')
    assert success
    
    logout_success = await auth_service.logout(token)
    assert logout_success, "Logout should succeed"
    
    # Verify token is no longer valid
    is_valid, _ = await auth_service.validate_token(token)
    assert not is_valid, "Token should be invalid after logout"

async def test_invalid_objectid_handling(auth_service: AuthService):
    """Test 10: Exception handling with invalid ObjectId"""
    logger.info("\n=== Test: Exception handling with invalid ObjectId ===")
    # Test change_password with invalid ObjectId
    success_change = await auth_service.change_password("invalid_object_id", "oldpass", "newpass")
    assert not success_change, "change_password should fail with invalid ObjectId"
    
    # Test update_user_status with invalid ObjectId
    success_update = await auth_service.update_user_status("invalid_object_id", True)
    assert not success_update, "update_user_status should fail with invalid ObjectId"
    
    # Test delete_user with invalid ObjectId
    success_delete = await auth_service.delete_user("invalid_object_id")
    assert not success_delete, "delete_user should fail with invalid ObjectId"

async def test_create_existing_user(auth_service: AuthService, new_user):
    """Test 11: Attempt to create a user that already exists"""
    logger.info("\n=== Test: Attempt to create existing user ===")
    existing_user_id = await auth_service.create_user(new_user['username'], 'newpass123')
    assert existing_user_id is None, "Should not create user with existing username"

async def test_reset_user_password(auth_service: AuthService, new_user):
    """Test 12: Reset user password (as admin)"""
    logger.info("\n=== Test: Reset user password ===")
    success = await auth_service.reset_user_password(new_user['id'], 'resetpassword789')
    assert success, "Password reset should succeed"
    
    # Verify new password works
    success, _, _ = await auth_service.authenticate_user(new_user['username'], 'resetpassword789')
    assert success, "Reset password should work"

async def test_delete_default_admin_fails(auth_service: AuthService):
    """Test 13: Attempt to delete default admin user"""
    logger.info("\n=== Test: Attempt to delete default admin user ===")
    users = await auth_service.list_users()
    admin_user_id = next((user['id'] for user in users if user['username'] == 'admin'), None)
    assert admin_user_id is not None, "Could not find admin user"
    success = await auth_service.delete_user(admin_user_id)
    assert not success, "Should not be able to delete default admin user"

async def test_delete_user(auth_service: AuthService, new_user):
    """Test 14: Delete user"""
    logger.info("\n=== Test: Delete user ===")
    # new_user fixture will delete the user, but we want to test the function explicitly
    # So we create another user to delete
    username = f"user_to_delete_{time.time_ns()}"
    user_id = await auth_service.create_user(username, "password")
    assert user_id is not None

    success = await auth_service.delete_user(user_id)
    assert success, "Should delete user successfully"
    
    # Verify deleted user cannot login
    success_login, _, _ = await auth_service.authenticate_user(username, "password")
    assert not success_login, "Deleted user should not be able to login"

async def test_login_non_existent_user(auth_service: AuthService):
    """Test 15: Login with non-existent user"""
    logger.info("\n=== Test: Login with non-existent user ===")
    success, _, _ = await auth_service.authenticate_user('nonexistentuser', 'somepassword')
    assert not success, "Login with non-existent user should fail"

async def test_get_user_by_id(auth_service: AuthService, new_user):
    """Test 16: Get user by ID with full details"""
    logger.info("\n=== Test: Get user by ID ===")
    
    # Test getting existing user
    user = await auth_service.get_user_by_id(new_user['id'])
    assert user is not None, "Should get user successfully"
    assert user['id'] == new_user['id'], "User ID should match"
    assert user['username'] == new_user['username'], "Username should match"
    assert user['role'] == 'user', "Role should be 'user'"
    assert user['active'] is True, "User should be active"
    assert 'created_at' in user, "Should include created_at timestamp"
    assert 'last_login' in user, "Should include last_login timestamp"
    
    # Test getting non-existent user
    non_existent_user = await auth_service.get_user_by_id("507f1f77bcf86cd799439011")
    assert non_existent_user is None, "Should return None for non-existent user"
    
    # Test with invalid ObjectId
    invalid_user = await auth_service.get_user_by_id("invalid_object_id")
    assert invalid_user is None, "Should return None for invalid ObjectId"

async def test_get_user_by_username(auth_service: AuthService, new_user):
    """Test 16a: Get user by username with efficient database lookup"""
    logger.info("\n=== Test: Get user by username ===")
    
    # Test getting existing user by username
    user = await auth_service.get_user_by_username(new_user['username'])
    assert user is not None, "Should get user successfully"
    assert user['id'] == new_user['id'], "User ID should match"
    assert user['username'] == new_user['username'], "Username should match"
    assert user['role'] == 'user', "Role should be 'user'"
    assert user['active'] is True, "User should be active"
    assert 'created_at' in user, "Should include created_at timestamp"
    assert 'last_login' in user, "Should include last_login timestamp"
    
    # Test getting non-existent user by username
    non_existent_user = await auth_service.get_user_by_username("nonexistent_username")
    assert non_existent_user is None, "Should return None for non-existent username"
    
    # Test with empty username
    empty_user = await auth_service.get_user_by_username("")
    assert empty_user is None, "Should return None for empty username"

async def test_get_user_by_id_invalid_objectid(auth_service: AuthService):
    """Test 17: Get user by ID with invalid ObjectId"""
    logger.info("\n=== Test: Get user by ID with invalid ObjectId ===")
    
    # Test with various invalid ObjectId formats
    invalid_ids = [
        "invalid_object_id",
        "123",
        "not_a_valid_id",
        "",
        "507f1f77bcf86cd79943901"  # Too short
    ]
    
    for invalid_id in invalid_ids:
        user = await auth_service.get_user_by_id(invalid_id)
        assert user is None, f"Should return None for invalid ID: {invalid_id}"

async def test_create_user_defaults_roles_to_single_role_list(auth_service: AuthService):
    """A user created without an explicit roles list gets roles=[role]."""
    username = f"defaultroles_{time.time_ns()}"
    user_id = await auth_service.create_user(username, 'testpass123', role='user')
    assert user_id is not None

    success, _, user_info = await auth_service.authenticate_user(username, 'testpass123')
    assert success
    assert user_info['roles'] == ['user']
    assert user_info['permissions'] == []

    await auth_service.delete_user(user_id)


async def test_create_user_with_multiple_roles(auth_service: AuthService):
    """Roles passed explicitly are stored verbatim and their permissions unioned."""
    username = f"multirole_{time.time_ns()}"
    user_id = await auth_service.create_user(username, 'testpass123', roles=['operator', 'auditor'])
    assert user_id is not None

    success, _, user_info = await auth_service.authenticate_user(username, 'testpass123')
    assert success
    assert set(user_info['roles']) == {'operator', 'auditor'}
    assert 'config.manage' in user_info['permissions']
    assert 'conversations.read' not in user_info['permissions']

    await auth_service.delete_user(user_id)


async def test_create_user_rejects_invalid_role(auth_service: AuthService):
    username = f"badrole_{time.time_ns()}"
    user_id = await auth_service.create_user(username, 'testpass123', role='superadmin')
    assert user_id is None


async def test_set_roles_rejects_invalid_role(auth_service: AuthService, new_user):
    result = await auth_service.set_roles(new_user['id'], ['not-a-real-role'])
    assert result is False


async def test_set_roles_updates_both_role_and_roles(auth_service: AuthService, new_user):
    result = await auth_service.set_roles(new_user['id'], ['operator', 'analyst'])
    assert result is True

    success, _, user_info = await auth_service.authenticate_user(new_user['username'], new_user['password'])
    assert success
    assert user_info['role'] == 'operator'
    assert set(user_info['roles']) == {'operator', 'analyst'}


async def test_backfill_roles_for_legacy_user(auth_service: AuthService, database_service):
    """A user row written before multi-role support (role only, no roles) should
    be backfilled to roles=[role] by AuthService._backfill_roles()."""
    username = f"legacyuser_{time.time_ns()}"
    from datetime import datetime, UTC
    legacy_doc = {
        "username": username,
        "password": auth_service._hash_and_encode("testpass123"),
        "role": "admin",
        "active": True,
        "created_at": datetime.now(UTC),
        "last_login": None,
    }
    user_id = await database_service.insert_one(auth_service.users_collection_name, legacy_doc)

    await auth_service._backfill_roles()

    success, _, user_info = await auth_service.authenticate_user(username, "testpass123")
    assert success
    assert user_info['roles'] == ['admin']
    assert 'config.manage' in user_info['permissions']
    assert 'conversations.read' in user_info['permissions']

    await auth_service.delete_user(user_id)


async def test_list_sessions_excludes_expired_sessions(auth_service: AuthService, new_user, database_service):
    """list_sessions must not report an expired session as active, and should
    opportunistically clean it up rather than leaving it to accumulate."""
    success, token, user_info = await auth_service.authenticate_user(
        new_user['username'], new_user['password']
    )
    assert success

    # Force the session this login created into the past.
    session = await database_service.find_one(
        auth_service.sessions_collection_name, {"token": auth_service._hash_token(token)}
    )
    await database_service.update_one(
        auth_service.sessions_collection_name,
        {"_id": session["_id"]},
        {"$set": {"expires": datetime.now(UTC) - timedelta(hours=1)}}
    )

    sessions = await auth_service.list_sessions(user_info['id'])
    assert sessions == [], "An expired session must not be reported as active"

    # Opportunistic cleanup: the row should be gone, not just filtered.
    remaining = await database_service.find_one(
        auth_service.sessions_collection_name, {"_id": session["_id"]}
    )
    assert remaining is None


async def test_list_sessions_finds_valid_session_behind_many_expired_ones(
    auth_service: AuthService, new_user, database_service
):
    """A valid session must still be reported even if 1000+ expired sessions
    for the same user exist - filtering must happen in the query, not by
    fetching a limited page and filtering client-side (which would let a wall
    of expired rows hide every valid one)."""
    user = await database_service.find_one(auth_service.users_collection_name, {"username": new_user['username']})
    expired_at = datetime.now(UTC) - timedelta(hours=1)
    for _ in range(1005):
        await database_service.insert_one(auth_service.sessions_collection_name, {
            "token": f"expired-{time.time_ns()}-{_}",
            "user_id": user["_id"],
            "username": user["username"],
            "expires": expired_at,
            "created_at": expired_at,
        })

    success, token, user_info = await auth_service.authenticate_user(
        new_user['username'], new_user['password']
    )
    assert success

    sessions = await auth_service.list_sessions(user_info['id'])
    assert len(sessions) == 1, "The one valid session must be found despite 1000+ expired sessions"

    await auth_service.logout(token)


async def test_create_session_populates_ip_and_user_agent(auth_service: AuthService):
    """create_session records ip_address/user_agent, and a second login from a
    different IP/agent creates a second, independently identifiable session."""
    success, token_a, user_info = await auth_service.authenticate_user(
        'admin', 'admin123', ip_address="203.0.113.5", user_agent="agent-a/1.0"
    )
    assert success
    success, token_b, _ = await auth_service.authenticate_user(
        'admin', 'admin123', ip_address="198.51.100.9", user_agent="agent-b/2.0"
    )
    assert success

    sessions = await auth_service.list_sessions(user_info['id'])
    by_agent = {s['user_agent']: s for s in sessions}
    assert "agent-a/1.0" in by_agent
    assert "agent-b/2.0" in by_agent
    assert by_agent["agent-a/1.0"]['ip_address'] == "203.0.113.5"
    assert by_agent["agent-b/2.0"]['ip_address'] == "198.51.100.9"

    await auth_service.logout(token_a)
    await auth_service.logout(token_b)


async def test_list_and_revoke_own_session_without_permission(auth_service: AuthService, new_user):
    """A user can list and revoke their own sessions without sessions.manage."""
    success, token, user_info = await auth_service.authenticate_user(
        new_user['username'], new_user['password'], ip_address="10.0.0.1", user_agent="ua"
    )
    assert success
    assert 'sessions.manage' not in user_info.get('permissions', [])

    sessions = await auth_service.list_sessions(user_info['id'])
    assert len(sessions) == 1
    session_id = sessions[0]['id']

    revoked = await auth_service.revoke_session(session_id, user_info)
    assert revoked, "A user should be able to revoke their own session without sessions.manage"

    is_valid, _ = await auth_service.validate_token(token)
    assert not is_valid, "Revoking a session immediately invalidates its token"


async def test_revoke_another_users_session_requires_permission(auth_service: AuthService, new_user):
    """Revoking a session belonging to a different user requires sessions.manage."""
    success, token, target_user_info = await auth_service.authenticate_user(
        new_user['username'], new_user['password']
    )
    assert success
    sessions = await auth_service.list_sessions(target_user_info['id'])
    session_id = sessions[0]['id']

    unprivileged_requester = {"id": "not-the-owner", "username": "someone-else", "permissions": []}
    revoked = await auth_service.revoke_session(session_id, unprivileged_requester)
    assert not revoked, "Revoking another user's session without sessions.manage must be denied"

    is_valid, _ = await auth_service.validate_token(token)
    assert is_valid, "The session must remain valid after a denied revoke attempt"

    privileged_requester = {"id": "some-admin-id", "username": "an-admin", "permissions": ["sessions.manage"]}
    revoked = await auth_service.revoke_session(session_id, privileged_requester)
    assert revoked, "sessions.manage should allow revoking another user's session"

    is_valid, _ = await auth_service.validate_token(token)
    assert not is_valid


def test_auth_service():
    """Run all authentication service tests"""
    logger.info("Starting Authentication Service tests...")
    
    # Run all test functions
    test_functions = [
        test_default_admin_login,
        test_validate_token,
        test_invalid_login,
        test_create_new_user,
        test_create_user_with_default_role,
        test_login_with_new_user,
        test_change_password,
        test_list_users,
        test_deactivate_and_reactivate_user,
        test_deactivate_invalidates_existing_sessions,
        test_logout,
        test_invalid_objectid_handling,
        test_create_existing_user,
        test_reset_user_password,
        test_delete_default_admin_fails,
        test_delete_user,
        test_login_non_existent_user,
        test_get_user_by_id,
        test_get_user_by_username,
        test_get_user_by_id_invalid_objectid
    ]
    
    # Note: This is a placeholder. In practice, you would use pytest to run these tests
    logger.info(f"Found {len(test_functions)} test functions")
    logger.info("To run tests, use: pytest server/tests/test_auth_service.py -v")

async def test_set_roles_revokes_active_sessions(auth_service: AuthService, new_user):
    """GHSA-gv84-pf58-vjf8: a session from before a promotion must not carry the
    new role's permissions, since role-based 2FA is only enforced at login."""
    success, token, _ = await auth_service.authenticate_user(new_user['username'], new_user['password'])
    assert success
    assert (await auth_service.validate_token(token))[0] is True

    assert await auth_service.set_roles(new_user['id'], ['admin']) is True

    assert (await auth_service.validate_token(token))[0] is False


async def test_promotion_invalidates_session_even_if_session_delete_fails(
    auth_service: AuthService, new_user, monkeypatch
):
    """The role write itself invalidates old sessions; deleting them is only cleanup."""
    from services.database_service import DatabaseOperationError

    success, token, _ = await auth_service.authenticate_user(new_user['username'], new_user['password'])
    assert success

    async def failing_delete_many(*_args, **_kwargs):
        raise DatabaseOperationError("simulated timeout")

    monkeypatch.setattr(auth_service.database, "delete_many", failing_delete_many)
    assert await auth_service.set_roles(new_user['id'], ['admin']) is True
    monkeypatch.undo()

    assert (await auth_service.validate_token(token))[0] is False

    success, fresh_token, _ = await auth_service.authenticate_user(new_user['username'], new_user['password'])
    assert success
    assert (await auth_service.validate_token(fresh_token))[0] is True


async def test_mutations_with_stale_version_are_rejected(auth_service: AuthService, new_user):
    """A change checked against the user's earlier roles must not apply after a promotion."""
    checked = (await auth_service.get_user_by_id(new_user['id']))['authz_version']
    assert await auth_service.set_roles(new_user['id'], ['admin']) is True
    current = (await auth_service.get_user_by_id(new_user['id']))['authz_version']
    assert current == checked + 1

    assert await auth_service.reset_user_password(new_user['id'], 'Changed-Passw0rd!', expected_version=checked) is False
    assert await auth_service.update_user_status(new_user['id'], False, expected_version=checked) is False
    assert await auth_service.set_roles(new_user['id'], ['user'], expected_version=checked) is False
    assert await auth_service.bump_authz_version(new_user['id'], checked) is False
    assert await auth_service.delete_user(new_user['id'], expected_version=checked) is False

    user = await auth_service.get_user_by_id(new_user['id'])
    assert user['roles'] == ['admin'] and user['active'] is True
    success, _, _ = await auth_service.authenticate_user(new_user['username'], new_user['password'])
    assert success, "the stale password reset must not have applied"

    assert await auth_service.reset_user_password(new_user['id'], 'Changed-Passw0rd!', expected_version=current) is True
    assert await auth_service.bump_authz_version(new_user['id'], current) is True
    assert await auth_service.delete_user(new_user['id'], expected_version=current + 1) is True


async def test_sso_promotion_session_is_bound_to_new_version(auth_service: AuthService):
    """provision_sso_user must return the post-promotion user, or the session
    created from it would carry the old version and be rejected at once."""
    external_id = f"sso-{time.time_ns()}"
    user = await auth_service.provision_sso_user("entra", external_id, f"{external_id}@example.com", is_admin=False)
    assert user and user.get("role") != "admin"

    promoted = await auth_service.provision_sso_user("entra", external_id, f"{external_id}@example.com", is_admin=True)
    assert promoted["roles"] == ["admin"]
    token = await auth_service.create_session(promoted)
    valid, info = await auth_service.validate_token(token)
    assert valid and info["roles"] == ["admin"]


async def test_missing_authz_version_column_refuses_sessions(auth_service: AuthService, new_user, monkeypatch):
    """A SQL table created before v2.3.3 must not silently skip version checks."""
    success, token, user_info = await auth_service.authenticate_user(new_user['username'], new_user['password'])
    assert success

    async def old_columns(_table):
        return {"id", "username"}

    monkeypatch.setattr(auth_service.database, "table_columns", old_columns)
    await auth_service._check_authz_schema()
    assert "ALTER TABLE" in auth_service._authz_schema_error

    assert (await auth_service.validate_token(token))[0] is False
    success, _, _ = await auth_service.authenticate_user(new_user['username'], new_user['password'])
    assert not success


if __name__ == "__main__":
    asyncio.run(test_auth_service())

