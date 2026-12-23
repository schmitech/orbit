"""
File Management API Routes

Provides endpoints for uploading, querying, and managing files.
"""

import logging
import mimetypes
import re
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from services.file_processing.file_processing_service import FileProcessingService
from services.file_processing.magika_detector import FileValidationError

from routes.auth_helpers import (
    require_authenticated_user_dependency,
    resolve_authenticated_user,
)

logger = logging.getLogger(__name__)


def get_processing_service(request: Request) -> FileProcessingService:
    """
    Get file processing service from app state.
    
    Args:
        request: The incoming request
        
    Returns:
        FileProcessingService instance
        
    Raises:
        HTTPException: If service is not available
    """
    processing_service = getattr(request.app.state, 'file_processing_service', None)
    if not processing_service:
        raise HTTPException(status_code=503, detail="File processing service not available")
    return processing_service


async def require_valid_file_api_key(
    request: Request,
    x_api_key: str | None = Header(None, alias="X-API-Key"),
) -> str | None:
    """
    Require a currently valid X-API-Key on every file route.

    Ownership checks (verify_ownership / list_files) only prove possession of
    the key that uploaded a file; they never consult the API-key record. This
    dependency enforces the key's current state (active, unexpired, allowlist,
    adapter enabled) so revoking a key also revokes access to its files
    (GHSA-36fr-cpmp-q22r).

    Returns the name of the key's adapter (None without an API key service).
    """
    if not x_api_key:
        raise HTTPException(status_code=401, detail="API key required")

    api_key_service = getattr(request.app.state, 'api_key_service', None)
    if not api_key_service:
        return None

    current_user = await resolve_authenticated_user(request)
    try:
        # Adapter manager lets validation check live configs (respects hot-reload)
        is_valid, adapter_name, _ = await api_key_service.validate_api_key(
            x_api_key,
            getattr(request.app.state, 'adapter_manager', None),
            current_user_id=current_user.get("id") if current_user else None,
            current_user_email=current_user.get("email") if current_user else None,
        )
    except Exception as e:  # noqa: BLE001 - auth check must fail closed, never crash the route
        logger.error(f"Error validating API key: {e}")
        raise HTTPException(status_code=401, detail="API key validation failed")
    if not is_valid:
        # validate_api_key() already logs the rejection with a masked key
        raise HTTPException(status_code=401, detail="Invalid API key")
    return adapter_name


def _sanitize_upload_filename(filename: str | None) -> str:
    """
    Reduce a client-supplied multipart filename to a safe basename.

    The raw filename is later embedded in the storage_key used to build a
    filesystem path (see FilesystemStorage._get_file_path), so it must not be
    able to carry directory separators or traversal segments (GHSA-f946-p3h8-h2f2).
    """
    candidate = (filename or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    if not candidate or candidate in {".", ".."} or ".." in candidate:
        raise HTTPException(status_code=400, detail="Invalid filename")

    candidate = re.sub(r"[^A-Za-z0-9._-]", "_", candidate).lstrip(".")
    if not candidate:
        raise HTTPException(status_code=400, detail="Invalid filename")

    return candidate[:255]


# Request/Response Models
class UploadResponse(BaseModel):
    """Response model for file upload."""
    file_id: str
    filename: str
    mime_type: str
    file_size: int
    status: str
    chunk_count: int
    message: str


class FileInfoResponse(BaseModel):
    """Response model for file info."""
    file_id: str
    filename: str
    mime_type: str
    file_size: int
    upload_timestamp: str
    processing_status: str
    chunk_count: int
    storage_type: str
    error_message: str | None = None  # Error message if processing failed


class QueryRequest(BaseModel):
    """Request model for file query."""
    query: str
    max_results: int | None = 10


class QueryResponse(BaseModel):
    """Response model for query results."""
    file_id: str
    filename: str
    results: list[dict[str, Any]]


def create_file_router() -> APIRouter:
    """
    Create file management router with all endpoints.
    
    Returns:
        APIRouter configured with file management endpoints
    """
    # File routes have no adapter context, so only the global
    # auth.require_authenticated_user flag applies here. Attaching the check
    # at the router level (rather than per-route) covers every route below,
    # including any added later, in one place. The API-key validity check is
    # attached the same way so no file route can skip it.
    router = APIRouter(
        tags=["files"],
        dependencies=[
            Depends(require_authenticated_user_dependency),
            Depends(require_valid_file_api_key),
        ],
    )
    
    @router.post("/api/files/upload", response_model=UploadResponse)
    async def upload_file(
        background_tasks: BackgroundTasks,
        request: Request,
        file: UploadFile = File(...),
        prompt: str | None = Form(None),
        x_api_key: str | None = Header(None, alias="X-API-Key"),
        processing_service: FileProcessingService = Depends(get_processing_service)
    ):
        """
        Upload and process a file.
        
        Supports multiple file formats: PDF, DOCX, TXT, CSV, JSON, HTML, Markdown.
        
        Args:
            file: The uploaded file
            request: The incoming request
            x_api_key: API key for authentication
            processing_service: File processing service
            
        Returns:
            Upload response with file_id and processing status
            
        Raises:
            HTTPException: If upload or processing fails
        """
        try:
            # Validate API key
            if not x_api_key:
                raise HTTPException(status_code=401, detail="API key required")
            
            # Key validity is enforced by the router-level require_valid_file_api_key
            current_user = await resolve_authenticated_user(request)
            current_user_id = current_user.get("id") if current_user else None
            current_user_email = current_user.get("email") if current_user else None

            # Read file data
            file_data = await file.read()

            # Reduce the client-supplied filename to a safe basename before it
            # is used anywhere downstream (MIME sniffing, storage key, response).
            safe_filename = _sanitize_upload_filename(file.filename)

            # Determine MIME type
            # First try the provided content_type
            mime_type = file.content_type

            # If content_type is missing or generic, try to detect from filename
            if not mime_type or mime_type == 'application/octet-stream':
                if safe_filename:
                    guessed_type, _ = mimetypes.guess_type(safe_filename)
                    if guessed_type:
                        mime_type = guessed_type
                    else:
                        # Fallback for common file extensions
                        ext = safe_filename.lower().split('.')[-1] if '.' in safe_filename else ''
                        extension_map = {
                            'md': 'text/markdown',
                            'txt': 'text/plain',
                            'csv': 'text/csv',
                            'json': 'application/json',
                            'html': 'text/html',
                            'htm': 'text/html',
                            'pdf': 'application/pdf',
                            'docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
                            'doc': 'application/msword',
                            # Code file extensions
                            'py': 'text/x-python',
                            'java': 'text/x-java-source',
                            'sql': 'application/x-sql',
                            'js': 'text/javascript',
                            'mjs': 'text/javascript',
                            'ts': 'text/typescript',
                            'tsx': 'text/typescript',
                            'cpp': 'text/x-c++src',
                            'cxx': 'text/x-c++src',
                            'cc': 'text/x-c++src',
                            'c': 'text/x-csrc',
                            'h': 'text/x-csrc',
                            'hpp': 'text/x-c++src',
                            'go': 'text/x-go',
                            'rs': 'text/x-rust',
                            'rb': 'text/x-ruby',
                            'php': 'text/x-php',
                            'sh': 'text/x-shellscript',
                            'bash': 'text/x-shellscript',
                            'zsh': 'text/x-shellscript',
                            'yaml': 'text/yaml',
                            'yml': 'text/yaml',
                            'xml': 'text/xml',
                            'css': 'text/css',
                            'scss': 'text/x-scss',
                            'sass': 'text/x-sass',
                            'less': 'text/x-less',
                            # Audio file extensions
                            'wav': 'audio/wav',
                            'mp3': 'audio/mpeg',
                            'm4a': 'audio/x-m4a',
                            'ogg': 'audio/ogg',
                            'flac': 'audio/flac',
                            'webm': 'audio/webm',
                            'aac': 'audio/aac',
                        }
                        mime_type = extension_map.get(ext, 'application/octet-stream')
                else:
                    mime_type = 'application/octet-stream'
            
            # Log MIME type detection for debugging
            if mime_type == 'application/octet-stream':
                logger.warning(f"Could not determine MIME type for file: {safe_filename}")

            mime_type = processing_service.inspect_upload(
                file_data=file_data,
                filename=safe_filename,
                claimed_mime_type=mime_type,
            )

            # Store the file and return immediately; extraction/chunking/indexing
            # (which can be slow for large documents or vision/audio API calls)
            # runs in the background so the client gets a file_id to poll and
            # cancel against right away, instead of blocking the request.
            file_id = await processing_service.quick_upload(
                file_data=file_data,
                filename=safe_filename,
                mime_type=mime_type,
                api_key=x_api_key,
                current_user_id=current_user_id,
                current_user_email=current_user_email
            )

            background_tasks.add_task(
                processing_service.process_file_content,
                file_id=file_id,
                file_data=file_data,
                filename=safe_filename,
                mime_type=mime_type,
                api_key=x_api_key,
                vision_prompt=prompt if mime_type.startswith('image/') else None,
                current_user_id=current_user_id,
                current_user_email=current_user_email
            )

            logger.info(f"File uploaded (processing in background): {file_id}")

            return UploadResponse(
                file_id=file_id,
                filename=safe_filename,
                mime_type=mime_type,
                file_size=len(file_data),
                status='processing',
                chunk_count=0,
                message="File uploaded, processing in background"
            )
        
        except HTTPException:
            # Re-raise HTTP exceptions (like 401 for invalid API key)
            raise
        except FileValidationError as e:
            raise HTTPException(status_code=e.status_code, detail=str(e))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except Exception as e:  # noqa: BLE001 - route handler must not crash; convert to 5xx
            logger.error(f"Error uploading file: {e}")
            raise HTTPException(status_code=500, detail=f"File upload failed: {e!s}")
    
    
    @router.get("/api/files/{file_id}", response_model=FileInfoResponse)
    async def get_file_info(
        file_id: str,
        request: Request,
        x_api_key: str | None = Header(None, alias="X-API-Key"),
        processing_service: FileProcessingService = Depends(get_processing_service)
    ):
        """
        Get file metadata and processing status.
        
        Args:
            file_id: File identifier
            x_api_key: API key for authentication
            processing_service: File processing service
            
        Returns:
            File information
            
        Raises:
            HTTPException: If file not found or access denied
        """
        try:
            if not x_api_key:
                raise HTTPException(status_code=401, detail="API key required")

            # Get file metadata from the processing service's metadata store
            # Reuse existing connection instead of creating a new one
            file_info = await processing_service.metadata_store.get_file_info(file_id)
            
            if not file_info:
                raise HTTPException(status_code=404, detail="File not found")
            
            # Check API key matches
            if not processing_service.metadata_store.verify_ownership(file_info, x_api_key):
                raise HTTPException(status_code=403, detail="Access denied")

            error_message = None
            if file_info['processing_status'] == 'failed':
                metadata = file_info.get('metadata')
                stored_error = metadata.get('error') if isinstance(metadata, dict) else None
                error_message = "File processing failed. See server logs for details."
                if isinstance(stored_error, str) and re.fullmatch(r"File processing timed out after [0-9]+s", stored_error):
                    error_message = stored_error

            return FileInfoResponse(
                file_id=file_info['file_id'],
                filename=file_info['filename'],
                mime_type=file_info['mime_type'],
                file_size=file_info['file_size'],
                upload_timestamp=file_info['upload_timestamp'],
                processing_status=file_info['processing_status'],
                chunk_count=file_info['chunk_count'],
                storage_type=file_info['storage_type'],
                error_message=error_message
            )
        
        except HTTPException:
            raise
        except Exception as e:  # noqa: BLE001 - route handler must not crash; convert to 5xx
            logger.error(f"Error getting file info: {e}")
            raise HTTPException(status_code=500, detail=f"Error retrieving file info: {e!s}")
    
    
    @router.get("/api/files/{file_id}/content")
    async def get_file_content(
        file_id: str,
        request: Request,
        x_api_key: str | None = Header(None, alias="X-API-Key"),
        processing_service: FileProcessingService = Depends(get_processing_service)
    ):
        """
        Return raw file bytes for a stored file (used for generated-image persistence).

        Requires the same X-API-Key that was used when the file was stored.
        """
        from fastapi.responses import Response as FastAPIResponse
        if not x_api_key:
            raise HTTPException(status_code=401, detail="API key required")
        try:
            file_bytes = await processing_service.get_file(file_id, x_api_key)
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail="File not found")
        except PermissionError:
            raise HTTPException(status_code=403, detail="Access denied")
        except Exception as e:  # noqa: BLE001 - route handler must not crash; convert to 5xx
            logger.error(f"Error retrieving file content {file_id}: {e}")
            raise HTTPException(status_code=500, detail="Error retrieving file")

        file_info = await processing_service.metadata_store.get_file_info(file_id)
        mime_type = file_info.get("mime_type", "application/octet-stream") if file_info else "application/octet-stream"
        return FastAPIResponse(content=file_bytes, media_type=mime_type)


    @router.get("/api/files", response_model=list[FileInfoResponse])
    async def list_files(
        request: Request,
        x_api_key: str | None = Header(None, alias="X-API-Key"),
        processing_service: FileProcessingService = Depends(get_processing_service)
    ):
        """
        List all files for an API key.
        
        Args:
            x_api_key: API key for authentication
            processing_service: File processing service
            
        Returns:
            List of file information
            
        Raises:
            HTTPException: If API key is invalid
        """
        try:
            if not x_api_key:
                raise HTTPException(status_code=401, detail="API key required")
            
            # Use the processing service's metadata store to avoid creating new connections
            files = await processing_service.metadata_store.list_files(x_api_key)
            
            return [
                FileInfoResponse(
                    file_id=file['file_id'],
                    filename=file['filename'],
                    mime_type=file['mime_type'],
                    file_size=file['file_size'],
                    upload_timestamp=file['upload_timestamp'],
                    processing_status=file['processing_status'],
                    chunk_count=file['chunk_count'],
                    storage_type=file['storage_type']
                )
                for file in files
            ]
        
        except HTTPException:
            raise
        except Exception as e:  # noqa: BLE001 - route handler must not crash; convert to 5xx
            logger.error(f"Error listing files: {e}")
            raise HTTPException(status_code=500, detail=f"Error listing files: {e!s}")
    
    
    @router.delete("/api/files")
    async def delete_all_files(
        request: Request,
        x_api_key: str | None = Header(None, alias="X-API-Key"),
        processing_service: FileProcessingService = Depends(get_processing_service)
    ):
        """
        Delete all files for an API key.
        
        Args:
            x_api_key: API key for authentication
            processing_service: File processing service
            
        Returns:
            Success message with count of deleted files
        """
        try:
            if not x_api_key:
                raise HTTPException(status_code=401, detail="API key required")

            current_user = await resolve_authenticated_user(request)
            current_user_id = current_user.get("id") if current_user else None
            current_user_email = current_user.get("email") if current_user else None

            # List all files for this API key using the processing service's metadata store
            files = await processing_service.metadata_store.list_files(x_api_key)

            # Delete each file
            deleted_count = 0
            errors = []

            for file in files:
                try:
                    success = await processing_service.delete_file(
                        file['file_id'], x_api_key,
                        current_user_id=current_user_id, current_user_email=current_user_email
                    )
                    if success:
                        deleted_count += 1
                    else:
                        errors.append(file['file_id'])
                except Exception as e:  # noqa: BLE001 - per-item best-effort bulk-delete loop; one failure must not abort the batch
                    logger.error(f"Error deleting file {file['file_id']}: {e}")
                    errors.append(file['file_id'])

            logger.debug(f"Deleted {deleted_count} files for API key {x_api_key}")

            return JSONResponse(
                content={
                    "message": f"Deleted {deleted_count} file(s)",
                    "deleted_count": deleted_count,
                    "errors": errors if errors else None
                }
            )
        
        except HTTPException:
            raise
        except Exception as e:  # noqa: BLE001 - route handler must not crash; convert to 5xx
            logger.error(f"Error deleting all files: {e}")
            raise HTTPException(status_code=500, detail=f"Error deleting all files: {e!s}")
    
    
    @router.delete("/api/files/{file_id}")
    async def delete_file(
        file_id: str,
        request: Request,
        x_api_key: str | None = Header(None, alias="X-API-Key"),
        processing_service: FileProcessingService = Depends(get_processing_service)
    ):
        """
        Delete a file and all associated chunks.
        
        Args:
            file_id: File identifier
            x_api_key: API key for authentication
            processing_service: File processing service
            
        Returns:
            Success message
            
        Raises:
            HTTPException: If file not found or access denied
        """
        try:
            if not x_api_key:
                raise HTTPException(status_code=401, detail="API key required")
            
            # Check file exists and API key matches using the processing service's metadata store
            file_info = await processing_service.metadata_store.get_file_info(file_id)
            if not file_info:
                raise HTTPException(status_code=404, detail="File not found")
            
            if not processing_service.metadata_store.verify_ownership(file_info, x_api_key):
                raise HTTPException(status_code=403, detail="Access denied")

            # Delete file
            current_user = await resolve_authenticated_user(request)
            current_user_id = current_user.get("id") if current_user else None
            current_user_email = current_user.get("email") if current_user else None
            success = await processing_service.delete_file(
                file_id, x_api_key, current_user_id=current_user_id, current_user_email=current_user_email
            )

            if not success:
                raise HTTPException(status_code=500, detail="Failed to delete file")

            logger.debug(f"File deleted: {file_id}")

            return JSONResponse(
                content={"message": "File deleted successfully", "file_id": file_id}
            )
        
        except HTTPException:
            raise
        except Exception as e:  # noqa: BLE001 - route handler must not crash; convert to 5xx
            logger.error(f"Error deleting file: {e}")
            raise HTTPException(status_code=500, detail=f"Error deleting file: {e!s}")
    
    
    @router.post("/api/files/{file_id}/reprocess")
    async def reprocess_file(
        file_id: str,
        request: Request,
        background_tasks: BackgroundTasks,
        x_api_key: str | None = Header(None, alias="X-API-Key"),
        processing_service: FileProcessingService = Depends(get_processing_service)
    ):
        """
        Re-extract and re-index an existing file using the currently configured
        providers (e.g. after changing an adapter's vision_provider and reloading).

        Vision/STT only run at processing time, so an already-uploaded file keeps
        the extraction from its original upload. This re-runs the pipeline against
        the stored bytes with the live provider, without requiring a re-upload.

        Runs in the background; poll GET /api/files/{file_id} for status.

        Args:
            file_id: File identifier
            x_api_key: API key for authentication
            processing_service: File processing service

        Returns:
            202 with the file_id and status="processing"

        Raises:
            HTTPException: If file not found or access denied
        """
        try:
            if not x_api_key:
                raise HTTPException(status_code=401, detail="API key required")

            file_info = await processing_service.metadata_store.get_file_info(file_id)
            if not file_info:
                raise HTTPException(status_code=404, detail="File not found")
            if not processing_service.metadata_store.verify_ownership(file_info, x_api_key):
                raise HTTPException(status_code=403, detail="Access denied")

            # Mark as processing immediately so clients polling status see the change
            await processing_service.metadata_store.update_processing_status(
                file_id, 'processing', chunk_count=0
            )

            current_user = await resolve_authenticated_user(request)
            current_user_id = current_user.get("id") if current_user else None
            current_user_email = current_user.get("email") if current_user else None
            background_tasks.add_task(
                processing_service.reprocess_file,
                file_id,
                x_api_key,
                current_user_id=current_user_id,
                current_user_email=current_user_email,
            )

            logger.info(f"File re-processing started: {file_id}")

            return JSONResponse(
                status_code=202,
                content={
                    "message": "File re-processing started",
                    "file_id": file_id,
                    "status": "processing"
                }
            )

        except HTTPException:
            raise
        except Exception as e:  # noqa: BLE001 - route handler must not crash; convert to 5xx
            logger.error(f"Error starting file re-processing: {e}")
            raise HTTPException(status_code=500, detail=f"Error re-processing file: {e!s}")

    @router.post("/api/files/reprocess")
    async def reprocess_all_files(
        request: Request,
        background_tasks: BackgroundTasks,
        x_api_key: str | None = Header(None, alias="X-API-Key"),
        processing_service: FileProcessingService = Depends(get_processing_service)
    ):
        """
        Re-process all image and audio files for an API key using the currently
        configured providers. Useful after changing an adapter's vision_provider
        or stt_provider so existing uploads pick up the new provider.

        Only image/* and audio/* files are re-processed, since text extraction is
        provider-independent. Runs in the background; poll per-file status.

        Args:
            x_api_key: API key for authentication
            processing_service: File processing service

        Returns:
            202 with the count of files queued for re-processing
        """
        try:
            if not x_api_key:
                raise HTTPException(status_code=401, detail="API key required")

            current_user = await resolve_authenticated_user(request)
            current_user_id = current_user.get("id") if current_user else None
            current_user_email = current_user.get("email") if current_user else None
            files = await processing_service.metadata_store.list_files(x_api_key)
            queued = []
            for file in files:
                mime_type = file.get('mime_type') or ''
                if not mime_type.startswith(('image/', 'audio/')):
                    continue
                await processing_service.metadata_store.update_processing_status(
                    file['file_id'], 'processing', chunk_count=0
                )
                background_tasks.add_task(
                    processing_service.reprocess_file,
                    file['file_id'],
                    x_api_key,
                    current_user_id=current_user_id,
                    current_user_email=current_user_email,
                )
                queued.append(file['file_id'])

            logger.info(f"Queued {len(queued)} file(s) for re-processing for API key {x_api_key[:8]}...")

            return JSONResponse(
                status_code=202,
                content={
                    "message": f"Re-processing started for {len(queued)} file(s)",
                    "file_ids": queued,
                    "status": "processing"
                }
            )

        except HTTPException:
            raise
        except Exception as e:  # noqa: BLE001 - route handler must not crash; convert to 5xx
            logger.error(f"Error starting bulk file re-processing: {e}")
            raise HTTPException(status_code=500, detail=f"Error re-processing files: {e!s}")

    @router.post("/api/files/{file_id}/query", response_model=QueryResponse)
    async def query_file(
        file_id: str,
        query_request: QueryRequest,
        request: Request,
        x_api_key: str | None = Header(None, alias="X-API-Key"),
        processing_service: FileProcessingService = Depends(get_processing_service)
    ):
        """
        Query a specific file using semantic search.
        
        Args:
            file_id: File identifier
            query_request: Query request with search text
            x_api_key: API key for authentication
            processing_service: File processing service
            
        Returns:
            Query results from file content
            
        Raises:
            HTTPException: If file not found or query fails
        """
        try:
            if not x_api_key:
                raise HTTPException(status_code=401, detail="API key required")
            
            # Get file info using the processing service's metadata store
            file_info = await processing_service.metadata_store.get_file_info(file_id)
            if not file_info:
                raise HTTPException(status_code=404, detail="File not found")
            
            if not processing_service.metadata_store.verify_ownership(file_info, x_api_key):
                raise HTTPException(status_code=403, detail="Access denied")
            
            # Initialize retriever and query
            from services.retriever_cache import get_retriever_cache

            # Get adapter-specific config to ensure embedding provider matches
            # what was used during indexing (prevents dimension mismatch)
            current_user = await resolve_authenticated_user(request)
            current_user_id = current_user.get("id") if current_user else None
            current_user_email = current_user.get("email") if current_user else None
            config = await processing_service._get_adapter_config_for_api_key(
                x_api_key, current_user_id=current_user_id, current_user_email=current_user_email
            )

            # Get or create cached retriever
            retriever_cache = get_retriever_cache()
            retriever = await retriever_cache.get_retriever(config)
            
            # Get collection name from file info
            collection_name = file_info.get('collection_name')
            if not collection_name:
                raise HTTPException(
                    status_code=400,
                    detail="File not indexed in vector store. Please re-upload the file."
                )
            
            # Query the vector store
            max_results = query_request.max_results or 10
            embedding_usage: dict[str, Any] = {}
            try:
                results = await retriever.get_relevant_context(
                    query=query_request.query,
                    api_key=x_api_key,
                    file_ids=[file_id],  # Use file_ids array instead of legacy file_id
                    collection_name=collection_name,
                    limit=max_results,
                    usage_sink=embedding_usage,
                )
            finally:
                from inference.pipeline.steps._utils import summarize_embedding_usage

                usage = summarize_embedding_usage(
                    embedding_usage,
                    getattr(request.app.state, "pricing_service", None),
                )
                audit_service = getattr(request.app.state, "audit_service", None)
                if usage and audit_service:
                    try:
                        await audit_service.log_conversation(
                            query=query_request.query,
                            response="[file semantic search]",
                            ip=request.client.host if request.client else None,
                            provider=usage.get("provider"),
                            blocked=False,
                            api_key=x_api_key,
                            adapter_name="file-query",
                            model=usage.get("model"),
                            usage=usage,
                        )
                    except Exception:
                        logger.debug("Failed to audit file-query embedding usage", exc_info=True)
            
            # Results are already formatted by FileVectorRetriever._format_results()
            # They have the structure: {'content': '...', 'metadata': {'chunk_id': '...', ...}}
            # Just ensure file_id is set correctly in metadata
            for result in results:
                if 'metadata' in result:
                    result['metadata']['file_id'] = result['metadata'].get('file_id', file_id)
            
            return QueryResponse(
                file_id=file_id,
                filename=file_info['filename'],
                results=results  # Already formatted correctly
            )
        
        except HTTPException:
            raise
        except Exception as e:  # noqa: BLE001 - route handler must not crash; convert to 5xx
            logger.error(f"Error querying file: {e}")
            raise HTTPException(status_code=500, detail=f"Error querying file: {e!s}")
    
    return router
