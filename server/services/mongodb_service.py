"""
MongoDB Service
==============

This service provides a reusable MongoDB connection and database access layer.
It handles connection initialization, maintenance, and provides helper methods
for common database operations across multiple services.

Implements singleton pattern to share MongoDB connections across services.
"""

import logging
import motor.motor_asyncio
import pymongo.errors
import threading
from typing import Any, Optional, Union
from collections.abc import Callable, Awaitable
from fastapi import HTTPException
from datetime import datetime
from bson import ObjectId
from bson.errors import InvalidId

from services.database_service import (
    DatabaseDuplicateKeyError,
    DatabaseLockLostError,
    DatabaseOperationError,
    DatabaseService,
    LockClaim,
)
from utils.id_utils import id_to_string

logger = logging.getLogger(__name__)

class MongoDBService(DatabaseService):
    """Service for handling MongoDB connections and operations with singleton pattern"""
    
    _instances: dict[str, 'MongoDBService'] = {}
    _lock = threading.Lock()
    
    def __new__(cls, config: dict[str, Any]):
        """
        Implement singleton pattern for MongoDB service.
        Returns existing instance if configuration matches.
        """
        # Create cache key based on MongoDB configuration
        cache_key = cls._create_cache_key(config)
        
        with cls._lock:
            if cache_key not in cls._instances:
                logger.debug(f"Creating new MongoDB service instance for key: {cache_key}")
                instance = super().__new__(cls)
                cls._instances[cache_key] = instance
            else:
                logger.debug(f"Reusing cached MongoDB service instance for key: {cache_key}")
            
            return cls._instances[cache_key]
    
    @classmethod
    def _create_cache_key(cls, config: dict[str, Any]) -> str:
        """Create a cache key based on MongoDB configuration."""
        mongodb_config = config.get('internal_services', {}).get('mongodb', {})
        
        # Use host, port, and database to create unique key
        host = mongodb_config.get('host', 'localhost')
        port = mongodb_config.get('port', 27017)
        database = mongodb_config.get('database', 'default')
        
        return f"mongodb:{host}:{port}:{database}"
    
    def __init__(self, config: dict[str, Any]):
        """Initialize the MongoDB service with configuration"""
        # Prevent re-initialization of singleton instances
        if hasattr(self, '_initialized') and self._initialized:
            return

        # Call parent class __init__
        super().__init__(config)

        self.client = None
        self.database = None
        self._collections = {}
        
    async def initialize(self) -> None:
        """Initialize connection to MongoDB"""
        if self._initialized:
            return
            
        mongodb_config = self.config.get('internal_services', {}).get('mongodb', {})
        try:
            # Log MongoDB configuration (without sensitive data)
            logger.debug(f"Initializing MongoDB connection with config: host={mongodb_config.get('host')}, port={mongodb_config.get('port')}, database={mongodb_config.get('database')}")

            host = mongodb_config.get('host', '')
            port = mongodb_config.get('port', '')
            database = mongodb_config.get('database', '')
            username = mongodb_config.get('username', '')
            password = mongodb_config.get('password', '')

            if "mongodb.net" in host and username and password:
                # MongoDB Atlas with authentication
                connection_string = f"mongodb+srv://{username}:{password}@{host}/{database}?retryWrites=true&w=majority"
                logger.debug("Using MongoDB Atlas connection string format")
            elif username and password:
                # Local or remote MongoDB with authentication
                connection_string = f"mongodb://{username}:{password}@{host}:{port}/{database}"
                logger.info("Using standard MongoDB connection string format with authentication")
            else:
                # Local MongoDB without authentication
                connection_string = f"mongodb://{host}:{port}/{database}"
                logger.info("Using standard MongoDB connection string format without authentication")

            logger.debug(f"Attempting to connect to MongoDB at {host}")

            # Connect to MongoDB
            self.client = motor.motor_asyncio.AsyncIOMotorClient(connection_string)
            logger.debug("MongoDB client created successfully")

            # Test the connection
            await self.client.admin.command('ping')
            logger.debug("MongoDB connection test successful")

            self.database = self.client[database]
            logger.debug(f"Using database '{database}'")
            logger.debug("MongoDB Service initialized successfully")
            self._initialized = True
        except Exception as e:  # noqa: BLE001 - motor/pymongo connection setup can raise from a wide, version-dependent driver hierarchy
            logger.error(f"Failed to initialize MongoDB Service: {e!s}")
            logger.error(f"MongoDB connection details: host={mongodb_config.get('host')}, port={mongodb_config.get('port')}")
            raise HTTPException(status_code=500, detail=f"Failed to initialize MongoDB Service: {e!s}")
    
    def get_collection(self, collection_name: str):
        """
        Get a MongoDB collection by name
        
        Args:
            collection_name: Name of the collection
            
        Returns:
            The MongoDB collection
        """
        if collection_name in self._collections:
            return self._collections[collection_name]
            
        if not self._initialized:
            raise ValueError("MongoDB Service not initialized. Call initialize() first.")
            
        collection = self.database[collection_name]
        self._collections[collection_name] = collection
        return collection
    
    async def create_index(self, collection_name: str, field_name: Union[str, list[tuple[str, int]]], unique: bool = False, sparse: bool = False, ttl_seconds: Optional[int] = None) -> str:
        """
        Create an index on a collection field
        
        Args:
            collection_name: Name of the collection
            field_name: Field to index (string) or list of (field, direction) tuples for compound indexes
            unique: Whether the index should enforce uniqueness
            sparse: Whether the index should be sparse (only include documents with the field)
            ttl_seconds: TTL (Time To Live) in seconds for automatic document expiration (only for date fields)
            
        Returns:
            Name of the created index
        """
        if not self._initialized:
            await self.initialize()
            
        collection = self.get_collection(collection_name)
        
        # Build index options
        index_options = {}
        if unique:
            index_options['unique'] = unique
        if sparse:
            index_options['sparse'] = sparse
        if ttl_seconds is not None:
            index_options['expireAfterSeconds'] = ttl_seconds
        
        # Handle compound indexes
        if isinstance(field_name, list):
            index_name = await collection.create_index(field_name, **index_options)
        else:
            index_name = await collection.create_index(field_name, **index_options)
            
        index_type_desc = []
        if unique:
            index_type_desc.append('unique')
        if sparse:
            index_type_desc.append('sparse')
        if ttl_seconds is not None:
            index_type_desc.append(f'TTL ({ttl_seconds}s)')

        desc = ' '.join(index_type_desc) + ' ' if index_type_desc else ''
        logger.debug(f"Created {desc}index on {collection_name}.{field_name}")
        return index_name
    
    def _convert_string_ids_to_objectid(self, query: dict[str, Any]) -> dict[str, Any]:
        """
        Convert string IDs to ObjectId in queries for MongoDB compatibility

        Args:
            query: MongoDB query dict

        Returns:
            Query with string IDs converted to ObjectId where appropriate
        """
        converted_query = {}
        for key, value in query.items():
            # Convert _id field if it's a string that looks like an ObjectId
            if key == '_id' and isinstance(value, str):
                try:
                    # Check if it's a valid 24-character hex string (ObjectId format)
                    if len(value) == 24 and all(c in '0123456789abcdefABCDEF' for c in value):
                        converted_query[key] = ObjectId(value)
                    else:
                        # Not an ObjectId format, keep as string
                        converted_query[key] = value
                except (TypeError, ValueError, InvalidId):
                    # If conversion fails, keep as string
                    converted_query[key] = value
            elif key == '_id' and isinstance(value, dict) and '$in' in value:
                # $in list elements are not caught by the generic dict recursion
                # below (it only converts values keyed directly by '_id'), so
                # convert each id in the list individually here.
                converted_query[key] = {
                    **value,
                    '$in': [
                        self._convert_string_ids_to_objectid({'_id': v})['_id']
                        for v in value['$in']
                    ]
                }
            elif isinstance(value, dict):
                # Recursively convert nested queries
                converted_query[key] = self._convert_string_ids_to_objectid(value)
            else:
                converted_query[key] = value
        return converted_query

    def _convert_objectids_to_string(self, data: Any) -> Any:
        """
        Convert ObjectId instances to strings for JSON serialization

        Args:
            data: Data to convert (dict, list, or any value)

        Returns:
            Data with ObjectIds converted to strings
        """
        if isinstance(data, dict):
            return {key: self._convert_objectids_to_string(value) for key, value in data.items()}
        elif isinstance(data, list):
            return [self._convert_objectids_to_string(item) for item in data]
        elif isinstance(data, ObjectId):
            return id_to_string(data)
        else:
            return data

    def _sanitize_document(self, data: Any) -> Any:
        """
        Recursively sanitize document to ensure all values are MongoDB/BSON serializable.
        Converts non-serializable objects (like ObjectApiResponse) to dictionaries.

        Args:
            data: Data to sanitize (dict, list, or any value)

        Returns:
            Sanitized data with all non-serializable objects converted to dictionaries
        """
        # Handle dictionaries
        if isinstance(data, dict):
            return {key: self._sanitize_document(value) for key, value in data.items()}
        
        # Handle lists
        elif isinstance(data, list):
            return [self._sanitize_document(item) for item in data]
        
        # Handle ObjectApiResponse and similar objects that have a dict-like structure
        elif hasattr(data, '__dict__') or hasattr(data, 'body'):
            # Check for ObjectApiResponse specifically - it usually has a 'body' attribute
            if hasattr(data, 'body'):
                try:
                    body = data.body
                    # If body is a dict, recursively sanitize it
                    if isinstance(body, dict):
                        return self._sanitize_document(body)
                    # If body is already serializable, return it
                    elif isinstance(body, (str, int, float, bool, type(None))):
                        return body
                    # Otherwise, recursively sanitize the body
                    else:
                        return self._sanitize_document(body)
                except Exception:  # noqa: BLE001 - best-effort probe of an arbitrary object's attributes; any failure falls through to the next strategy
                    pass

            # Try to convert object to dict if it has a to_dict method
            if hasattr(data, 'to_dict'):
                try:
                    return self._sanitize_document(data.to_dict())
                except Exception:  # noqa: BLE001 - to_dict() is caller-defined and can raise anything; fall through to the next strategy
                    pass

            # Try dict-like access (some response objects support this)
            try:
                if hasattr(data, 'get') and callable(data.get):
                    # Try to convert to dict using dict() constructor if possible
                    return self._sanitize_document(dict(data))
            except Exception:  # noqa: BLE001 - best-effort probe of an arbitrary object's dict-like interface; fall through to the next strategy
                pass

            # Try to convert using __dict__
            if hasattr(data, '__dict__'):
                try:
                    return self._sanitize_document(data.__dict__)
                except Exception:  # noqa: BLE001 - last-resort probe before falling back to str(data)
                    pass
            
            # Last resort: convert to string representation
            return str(data)
        
        # Handle datetime objects (already handled by BSON, but ensure timezone awareness)
        elif isinstance(data, datetime):
            return data
        
        # Return primitive types as-is
        else:
            return data

    async def find_one(self, collection_name: str, query: dict[str, Any]) -> Optional[dict[str, Any]]:
        """
        Find a single document in a collection

        Args:
            collection_name: Name of the collection
            query: MongoDB query

        Returns:
            The document if found, None otherwise (with ObjectIds converted to strings)
        """
        if not self._initialized:
            await self.initialize()

        try:
            collection = self.get_collection(collection_name)
            # Convert string IDs to ObjectId for MongoDB compatibility
            converted_query = self._convert_string_ids_to_objectid(query)
            result = await collection.find_one(converted_query)
            # Convert ObjectIds to strings for JSON serialization
            return self._convert_objectids_to_string(result) if result else None
        except Exception as e:  # noqa: BLE001 - motor/pymongo driver call; exception surface not fully known or stable across versions
            logger.error(f"Error finding document in {collection_name}: {e!s}")
            return None

    async def find_one_strict(self, collection_name: str, query: dict[str, Any]) -> Optional[dict[str, Any]]:
        if not self._initialized:
            await self.initialize()

        try:
            collection = self.get_collection(collection_name)
            converted_query = self._convert_string_ids_to_objectid(query)
            result = await collection.find_one(converted_query)
            return self._convert_objectids_to_string(result) if result else None
        except Exception as e:  # noqa: BLE001 - motor/pymongo driver call; exception surface not fully known or stable across versions
            logger.error(f"Error finding document in {collection_name}: {e!s}")
            raise DatabaseOperationError(str(e)) from e

    async def find_many(
        self,
        collection_name: str,
        query: dict[str, Any],
        limit: Optional[int] = 100,
        sort: Optional[list[tuple[str, int]]] = None,
        skip: int = 0,
        projection: Optional[list[str]] = None
    ) -> list[dict[str, Any]]:
        """
        Find multiple documents in a collection

        Args:
            collection_name: Name of the collection
            query: MongoDB query
            limit: Maximum number of documents to return; None for no limit
            sort: List of (field, direction) tuples for sorting
            skip: Number of documents to skip
            projection: Optional list of field names to return (`_id` is
                always included by MongoDB unless explicitly excluded)

        Returns:
            List of matching documents (with ObjectIds converted to strings)
        """
        if not self._initialized:
            await self.initialize()

        try:
            collection = self.get_collection(collection_name)
            # Convert string IDs to ObjectId for MongoDB compatibility
            converted_query = self._convert_string_ids_to_objectid(query)
            # An empty {} projection means "no projection" to MongoDB (all fields
            # returned), the same ambiguity as None, so an empty list must still
            # produce an explicit {"_id": 1} to restrict to just the id.
            if projection is not None:
                mongo_projection = {field: 1 for field in projection}
                mongo_projection.setdefault("_id", 1)
            else:
                mongo_projection = None
            cursor = collection.find(converted_query, mongo_projection)

            # Apply sorting if specified
            if sort:
                cursor = cursor.sort(sort)

            # Apply skip and limit
            cursor = cursor.skip(skip)
            if limit is not None:
                cursor = cursor.limit(limit)

            results = await cursor.to_list(length=limit)
            # Convert ObjectIds to strings for JSON serialization
            return self._convert_objectids_to_string(results)
        except Exception as e:  # noqa: BLE001 - motor/pymongo driver call; exception surface not fully known or stable across versions
            logger.error(f"Error finding documents in {collection_name}: {e!s}")
            return []
    
    async def insert_one(self, collection_name: str, document: dict[str, Any]) -> Optional[str]:
        """
        Insert a document into a collection

        Args:
            collection_name: Name of the collection
            document: Document to insert

        Returns:
            String ID of the inserted document, or None if insertion failed
        """
        if not self._initialized:
            await self.initialize()

        try:
            collection = self.get_collection(collection_name)
            # Sanitize document to ensure all values are MongoDB/BSON serializable
            sanitized_document = self._sanitize_document(document)
            result = await collection.insert_one(sanitized_document)
            # Convert ObjectId to string for JSON serialization
            return id_to_string(result.inserted_id)
        except pymongo.errors.DuplicateKeyError as e:
            logger.warning(f"Duplicate key error inserting into {collection_name}: {e!s}")
            # Raise the abstraction-layer exception, not the raw driver error, so
            # callers (e.g. auth_service._find_or_create_external_user) that catch
            # DatabaseDuplicateKeyError for graceful concurrent-insert handling work.
            raise DatabaseDuplicateKeyError(str(e)) from e
        except Exception as e:  # noqa: BLE001 - motor/pymongo driver call; exception surface not fully known or stable across versions
            logger.error(f"Error inserting document into {collection_name}: {e!s}")
            logger.error(f"Document that failed: {str(document)[:500]}...")  # Log first 500 chars for debugging
            return None
    
    async def update_one(self, collection_name: str, query: dict[str, Any], update: dict[str, Any]) -> bool:
        """
        Update a document in a collection
        
        Args:
            collection_name: Name of the collection
            query: MongoDB query to find the document
            update: MongoDB update operation
            
        Returns:
            True if a document was updated, False otherwise
        """
        if not self._initialized:
            await self.initialize()
            
        try:
            collection = self.get_collection(collection_name)
            # Convert string IDs to ObjectId for MongoDB compatibility
            converted_query = self._convert_string_ids_to_objectid(query)
            result = await collection.update_one(converted_query, update)
            return result.modified_count > 0
        except Exception as e:  # noqa: BLE001 - motor/pymongo driver call; exception surface not fully known or stable across versions
            logger.error(f"Error updating document in {collection_name}: {e!s}")
            return False

    async def find_one_and_update(
        self, collection_name: str, query: dict[str, Any], update: dict[str, Any]
    ) -> Optional[dict[str, Any]]:
        """Atomically update one document and return its post-update state (see DatabaseService)."""
        if not self._initialized:
            await self.initialize()

        try:
            collection = self.get_collection(collection_name)
            converted_query = self._convert_string_ids_to_objectid(query)
            result = await collection.find_one_and_update(
                converted_query, update, return_document=pymongo.ReturnDocument.AFTER
            )
            return self._convert_objectids_to_string(result) if result else None
        except Exception as e:
            logger.error(f"Error in find_one_and_update on {collection_name}: {e!s}")
            raise DatabaseOperationError(str(e)) from e

    async def record_failed_login_attempt(
        self,
        collection_name: str,
        user_id: Any,
        failed_at: datetime,
        reset_before: datetime,
        max_failed_attempts: int,
        locked_until: datetime,
    ) -> bool:
        """Atomically increment a user's durable failed-login state."""
        if not self._initialized:
            await self.initialize()

        try:
            collection = self.get_collection(collection_name)
            user_id = self._convert_string_ids_to_objectid({"_id": user_id})["_id"]
            attempts = {
                "$cond": [
                    {
                        "$or": [
                            {"$eq": [{"$ifNull": ["$last_failed_login_at", None]}, None]},
                            {"$lt": ["$last_failed_login_at", reset_before]},
                        ]
                    },
                    1,
                    {"$add": [{"$ifNull": ["$failed_login_attempts", 0]}, 1]},
                ]
            }
            result = await collection.update_one(
                {"_id": user_id},
                [
                    {"$set": {"_lockout_attempts": attempts}},
                    {"$set": {
                        "failed_login_attempts": "$_lockout_attempts",
                        "last_failed_login_at": failed_at,
                        "locked_until": {
                            "$cond": [
                                {"$gte": ["$_lockout_attempts", max_failed_attempts]},
                                locked_until,
                                "$locked_until",
                            ]
                        },
                    }},
                    {"$unset": "_lockout_attempts"},
                ],
            )
            return result.modified_count > 0
        except Exception as e:  # noqa: BLE001 - motor/pymongo driver call; exception surface not fully known or stable across versions
            logger.error(f"Error recording failed login attempt: {e!s}")
            return False
    
    async def delete_one(self, collection_name: str, query: dict[str, Any]) -> bool:
        """
        Delete a document from a collection
        
        Args:
            collection_name: Name of the collection
            query: MongoDB query to find the document
            
        Returns:
            True if a document was deleted, False otherwise
        """
        if not self._initialized:
            await self.initialize()
            
        try:
            collection = self.get_collection(collection_name)
            # Convert string IDs to ObjectId for MongoDB compatibility
            converted_query = self._convert_string_ids_to_objectid(query)
            result = await collection.delete_one(converted_query)
            return result.deleted_count > 0
        except Exception as e:  # noqa: BLE001 - motor/pymongo driver call; exception surface not fully known or stable across versions
            logger.error(f"Error deleting document from {collection_name}: {e!s}")
            return False
    
    async def delete_many(self, collection_name: str, query: dict[str, Any]) -> int:
        """
        Delete multiple documents from a collection
        
        Args:
            collection_name: Name of the collection
            query: MongoDB query to find the documents
            
        Returns:
            Number of documents deleted
        """
        if not self._initialized:
            await self.initialize()
            
        try:
            collection = self.get_collection(collection_name)
            # Convert string IDs to ObjectId for MongoDB compatibility
            converted_query = self._convert_string_ids_to_objectid(query)
            result = await collection.delete_many(converted_query)
            return result.deleted_count
        except Exception as e:  # noqa: BLE001 - motor/pymongo driver call; exception surface not fully known or stable across versions
            logger.error(f"Error deleting documents from {collection_name}: {e!s}")
            return 0

    async def count(self, collection_name: str, query: dict[str, Any]) -> int:
        """Count documents matching a query."""
        if not self._initialized:
            await self.initialize()

        try:
            collection = self.get_collection(collection_name)
            converted_query = self._convert_string_ids_to_objectid(query)
            return await collection.count_documents(converted_query)
        except Exception as e:  # noqa: BLE001 - motor/pymongo driver call; exception surface not fully known or stable across versions
            logger.error(f"Error counting documents in {collection_name}: {e!s}")
            return 0

    async def count_strict(self, collection_name: str, query: dict[str, Any]) -> int:
        """Like count(), but raises DatabaseOperationError on a query failure
        instead of swallowing it to 0 - see DatabaseService.count_strict()."""
        if not self._initialized:
            await self.initialize()

        try:
            collection = self.get_collection(collection_name)
            converted_query = self._convert_string_ids_to_objectid(query)
            return await collection.count_documents(converted_query)
        except Exception as e:
            logger.error(f"Error counting documents in {collection_name}: {e!s}")
            raise DatabaseOperationError(str(e)) from e

    async def find_user_session_summaries(
        self,
        collection_name: str,
        user_id: Any,
        offset: int,
        limit: int,
        include_summary: bool,
        content_field: str = "content",
        role_field: str = "role",
    ) -> list[dict[str, Any]]:
        if not self._initialized:
            await self.initialize()

        try:
            collection = self.get_collection(collection_name)

            group_stage = {
                "_id": "$session_id",
                "message_count": {"$sum": 1},
                "first_activity": {"$min": "$timestamp"},
                "last_activity": {"$max": "$timestamp"},
            }
            project_stage = {
                "_id": 0,
                "session_id": "$_id",
                "message_count": 1,
                "first_activity": 1,
                "last_activity": 1,
            }
            if include_summary:
                # Docs are pre-sorted timestamp DESC, _id DESC, so $first within
                # each group is the latest message by that exact ordering.
                group_stage["last_message_content"] = {"$first": f"${content_field}"}
                group_stage["last_message_role"] = {"$first": f"${role_field}"}
                project_stage["last_message_content"] = 1
                project_stage["last_message_role"] = 1

            pipeline = [
                {"$match": {"user_id": user_id}},
                {"$sort": {"timestamp": -1, "_id": -1}},
                {"$group": group_stage},
                {"$sort": {"last_activity": -1, "_id": 1}},
                {"$skip": offset},
                {"$limit": limit},
                {"$project": project_stage},
            ]
            cursor = collection.aggregate(pipeline)
            results = await cursor.to_list(length=limit)
            return self._convert_objectids_to_string(results)
        except Exception as e:  # noqa: BLE001 - motor/pymongo driver call; exception surface not fully known or stable across versions
            logger.error(f"Error finding session summaries in {collection_name}: {e!s}")
            return []

    async def delete_messages_beyond_token_budget(
        self,
        collection_name: str,
        session_filter: dict[str, Any],
        token_field: str,
        content_field: str,
        budget: int,
        chars_per_token_estimate: int,
        first_version_field: Optional[str] = None,
    ) -> dict[str, int]:
        if not self._initialized:
            await self.initialize()

        try:
            collection = self.get_collection(collection_name)
            converted_filter = self._convert_string_ids_to_objectid(session_filter)

            effective_tokens_expr = {
                "$cond": [
                    {"$ne": [f"${token_field}", None]},
                    f"${token_field}",
                    {
                        "$max": [
                            1,
                            {
                                "$floor": {
                                    "$divide": [
                                        {"$strLenCP": {"$ifNull": [f"${content_field}", ""]}},
                                        chars_per_token_estimate,
                                    ]
                                }
                            },
                        ]
                    },
                ]
            }

            boundary_pipeline = [
                {"$match": converted_filter},
                {"$sort": {"timestamp": -1, "_id": -1}},
                {"$project": {"timestamp": 1, "effective_tokens": effective_tokens_expr}},
                {
                    "$setWindowFields": {
                        "sortBy": {"timestamp": -1, "_id": -1},
                        "output": {
                            "running_total": {
                                "$sum": "$effective_tokens",
                                "window": {"documents": ["unbounded", "current"]},
                            }
                        },
                    }
                },
                {"$match": {"running_total": {"$gt": budget}}},
                {"$sort": {"timestamp": -1, "_id": -1}},
                {"$limit": 1},
            ]
            boundary_docs = await collection.aggregate(boundary_pipeline).to_list(length=1)
            if not boundary_docs:
                return {"deleted_count": 0, "tokens_removed": 0}

            boundary = boundary_docs[0]
            # Cut by timestamp alone: every document sharing the boundary's timestamp
            # goes with it. All versions of one message share its timestamp, so they
            # are trimmed together and an older version can never outlive the newest.
            b_ts = boundary["timestamp"]

            delete_predicate = {"timestamp": {"$lte": b_ts}}
            delete_query = {"$and": [converted_filter, delete_predicate]}

            tally_pipeline = [
                {"$match": delete_query},
                {"$project": {"effective_tokens": effective_tokens_expr}},
                {"$group": {"_id": None, "cnt": {"$sum": 1}, "total_tokens": {"$sum": "$effective_tokens"}}},
            ]

            async def _tally_and_delete(session: Any) -> dict[str, int]:
                # Tally and delete share one multi-document transaction so a
                # concurrent writer touching the same session's messages
                # between the two steps cannot make tokens_removed describe a
                # different set of rows than deleted_count.
                tally_docs = await collection.aggregate(tally_pipeline, session=session).to_list(length=1)
                tokens_removed = int(tally_docs[0]["total_tokens"]) if tally_docs else 0
                deleted_count = 0
                # First versions before later versions (see first_version_field).
                if first_version_field:
                    first = await collection.delete_many(
                        {"$and": [delete_query, {first_version_field: None}]}, session=session
                    )
                    deleted_count += first.deleted_count
                result = await collection.delete_many(delete_query, session=session)
                deleted_count += result.deleted_count
                return {"deleted_count": deleted_count, "tokens_removed": tokens_removed}

            try:
                return await self.execute_transaction(_tally_and_delete)
            except pymongo.errors.OperationFailure as txn_error:
                # Only a standalone deployment's inability to run multi-document
                # transactions selects the fallback below — error code 20 ("Transaction
                # numbers are only allowed on a replica set member or mongos"). Any other
                # OperationFailure (a transient one included) is a real failure and must
                # propagate to the outer handler, which returns zero without deleting,
                # rather than silently switching to a fallback that can misreport tokens.
                if txn_error.code != 20:
                    raise
                logger.warning(
                    f"Standalone MongoDB deployment (no replica set) for {collection_name}; "
                    "falling back to a per-document find_one_and_delete walk so "
                    "tokens_removed always matches what was actually deleted "
                    f"({txn_error!s})"
                )
                # find_one_and_delete is atomic per document, so this never tallies a
                # document that a concurrent writer already removed or changed — unlike
                # a separate tally-then-delete_many, deleted_count/tokens_removed can
                # only ever reflect documents this call itself deleted.
                deleted_count = 0
                tokens_removed = 0
                projection = {token_field: 1, content_field: 1}
                # First versions before later versions (see first_version_field).
                walk_queries = [delete_query]
                if first_version_field:
                    walk_queries.insert(0, {"$and": [delete_query, {first_version_field: None}]})
                while True:
                    doc = None
                    for walk_query in walk_queries:
                        doc = await collection.find_one_and_delete(walk_query, projection=projection)
                        if doc is not None:
                            break
                    if doc is None:
                        break
                    token_count = doc.get(token_field)
                    if token_count is None:
                        content = doc.get(content_field) or ""
                        token_count = max(1, len(content) // chars_per_token_estimate)
                    deleted_count += 1
                    tokens_removed += token_count
                return {"deleted_count": deleted_count, "tokens_removed": tokens_removed}
        except Exception as e:  # noqa: BLE001 - motor/pymongo driver call; exception surface not fully known or stable across versions
            logger.error(f"Error deleting messages beyond token budget in {collection_name}: {e!s}")
            return {"deleted_count": 0, "tokens_removed": 0}

    async def clear_collection(self, collection_name: str) -> int:
        """
        Delete ALL documents from a collection.

        This is an explicit method for clearing entire collections.

        Args:
            collection_name: Name of the collection to clear

        Returns:
            Number of documents deleted
        """
        if not self._initialized:
            await self.initialize()

        try:
            collection = self.get_collection(collection_name)
            result = await collection.delete_many({})
            deleted_count = result.deleted_count
            logger.info(f"Cleared {deleted_count} documents from collection '{collection_name}'")
            return deleted_count
        except Exception as e:  # noqa: BLE001 - motor/pymongo driver call; exception surface not fully known or stable across versions
            logger.error(f"Error clearing collection {collection_name}: {e!s}")
            return 0

    async def ensure_id_is_object_id(self, id_value: Union[str, ObjectId]) -> ObjectId:
        """
        Ensure that an ID is an ObjectId
        
        Args:
            id_value: ID value, either as string or ObjectId
            
        Returns:
            The ID as an ObjectId
        """
        if isinstance(id_value, str):
            try:
                return ObjectId(id_value)
            except (TypeError, ValueError, InvalidId) as e:
                logger.error(f"Failed to convert ID '{id_value}' to ObjectId: {e!s}")
                raise ValueError(f"Invalid ObjectId format: {id_value}")
        return id_value
    
    async def fence_collection(self, claim: LockClaim, collection_name: str) -> None:
        """Mark every document with the claim's token (see DatabaseService).

        A single-document write cannot also check the lock document, and a
        standalone MongoDB has no transactions, so the token is kept on the
        documents. It only ever grows, so a stale writer cannot lower it.
        """
        if not self._initialized:
            await self.initialize()

        try:
            await self.get_collection(collection_name).update_many(
                {"lock_token": {"$not": {"$gte": claim.token}}}, {"$set": {"lock_token": claim.token}}
            )
        except Exception as e:
            logger.error(f"Error fencing {collection_name}: {e!s}")
            raise DatabaseOperationError(str(e)) from e

    async def write_with_lock(
        self,
        claim: LockClaim,
        collection_name: str,
        record_id: Any,
        set_fields: Optional[dict[str, Any]] = None
    ) -> bool:
        """Write one document unless a newer claim marked it (see DatabaseService)."""
        if not self._initialized:
            await self.initialize()

        by_id = self._convert_string_ids_to_objectid({"_id": record_id})
        # Also matches a document added since fence_collection, which has no token.
        query = {**by_id, "lock_token": {"$not": {"$gt": claim.token}}}
        try:
            collection = self.get_collection(collection_name)
            if set_fields is None:
                written = (await collection.delete_one(query)).deleted_count > 0
            else:
                written = (await collection.update_one(query, {"$set": set_fields})).matched_count > 0
            superseded = not written and await collection.find_one(by_id) is not None
        except Exception as e:  # noqa: BLE001 - motor/pymongo driver call; same false-result fallback as update_one/delete_one
            logger.error(f"Error writing to {collection_name}: {e!s}")
            return False
        if superseded:
            raise DatabaseLockLostError(f"Lock {claim.lock_id} was claimed by another writer")
        return written

    def close(self) -> None:
        """Close the MongoDB connection"""
        if self.client:
            self.client.close()
            self._initialized = False
            self._collections = {}

    async def execute_transaction(self, operations: Callable[[Any], Awaitable[Any]]) -> Any:
        """
        Execute operations within a MongoDB transaction
        
        Args:
            operations: Async function that takes a session and performs operations
            
        Returns:
            Result of the operations
            
        Raises:
            Exception: If transaction fails or MongoDB is not initialized
        """
        if not self._initialized:
            await self.initialize()
            
        if not self.client:
            raise ValueError("MongoDB client not initialized")
            
        async with await self.client.start_session() as session:
            async with session.start_transaction():
                return await operations(session)

    async def aggregate_with_transaction(
        self,
        collection_name: str,
        pipeline: list[dict[str, Any]],
        session: Any
    ) -> list[dict[str, Any]]:
        """
        Execute an aggregation pipeline within a transaction

        Args:
            collection_name: Name of the collection
            pipeline: Aggregation pipeline
            session: MongoDB session from transaction

        Returns:
            List of documents from aggregation (with ObjectIds converted to strings)
        """
        if not self._initialized:
            await self.initialize()

        collection = self.get_collection(collection_name)
        cursor = collection.aggregate(pipeline, session=session)
        results = await cursor.to_list(length=None)
        # Convert ObjectIds to strings for JSON serialization
        return self._convert_objectids_to_string(results)

    async def delete_many_with_transaction(
        self,
        collection_name: str,
        query: dict[str, Any],
        session: Any
    ) -> int:
        """
        Delete multiple documents within a transaction
        
        Args:
            collection_name: Name of the collection
            query: Query to match documents
            session: MongoDB session from transaction
            
        Returns:
            Number of documents deleted
        """
        if not self._initialized:
            await self.initialize()
            
        collection = self.get_collection(collection_name)
        result = await collection.delete_many(query, session=session)
        return result.deleted_count
    
    @classmethod
    def clear_cache(cls) -> None:
        """Clear all cached MongoDB service instances. Useful for testing or reloading."""
        with cls._lock:
            # Close all cached instances
            for instance in cls._instances.values():
                try:
                    if hasattr(instance, 'close') and instance.client:
                        instance.client.close()
                except Exception as e:  # noqa: BLE001 - best-effort cleanup during cache clear; must not stop closing remaining instances
                    logger.warning(f"Error closing MongoDB client: {e}")
            
            cls._instances.clear()
            logger.debug("Cleared all MongoDB service instances from cache")
    
    @classmethod
    def get_cached_instances(cls) -> dict[str, 'MongoDBService']:
        """Get all currently cached MongoDB service instances. Useful for debugging."""
        with cls._lock:
            return cls._instances.copy()
    
    @classmethod
    def get_cache_stats(cls) -> dict[str, Any]:
        """Get statistics about cached MongoDB services."""
        with cls._lock:
            return {
                "total_cached_instances": len(cls._instances),
                "cached_connections": list(cls._instances.keys()),
                "memory_info": f"{len(cls._instances)} MongoDB service instances cached"
            }
