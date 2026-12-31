"""
Tests for File Processing Pipeline

Tests file processors, processing service, and processor registry.
"""

import asyncio
import pytest
import pytest_asyncio
import sys
import warnings
import types
from unittest.mock import AsyncMock
from pathlib import Path

# Suppress SWIG-related deprecation warnings from dependencies (FAISS, numpy, etc.)
# These warnings come from SWIG-generated bindings and are harmless
# They're raised during import of dependencies that use SWIG bindings
warnings.filterwarnings("ignore", category=DeprecationWarning, message=".*builtin type SwigPyPacked.*")
warnings.filterwarnings("ignore", category=DeprecationWarning, message=".*builtin type SwigPyObject.*")
warnings.filterwarnings("ignore", category=DeprecationWarning, message=".*builtin type swigvarlink.*")
warnings.filterwarnings("ignore", category=DeprecationWarning, message=".*__module__ attribute.*")

# Add server directory to Python path
SCRIPT_DIR = Path(__file__).parent.absolute()
SERVER_DIR = SCRIPT_DIR.parent.parent
sys.path.append(str(SERVER_DIR))

from services.file_processing.base_processor import FileProcessor
from services.file_processing.text_processor import TextProcessor
from services.file_processing.processor_registry import FileProcessorRegistry
from services.file_processing.file_processing_service import FileProcessingService
from services.file_processing.chunking import FixedSizeChunker, SemanticChunker
from services.file_processing.magika_detector import FileValidationError


def create_test_config(tmp_path, db_name="test_orbit.db", **extra_config):
    """Helper to create test config with isolated SQLite database"""
    test_db_path = str(tmp_path / db_name)
    config = {
        'storage_root': str(tmp_path / "uploads"),
        'internal_services': {
            'backend': {
                'type': 'sqlite',
                'sqlite': {
                    'database_path': test_db_path
                }
            }
        }
    }
    config.update(extra_config)
    return config, test_db_path


def cleanup_metadata_store(test_db_path):
    """Helper to cleanup metadata store after tests"""
    from services.file_metadata.metadata_store import FileMetadataStore
    FileMetadataStore.reset_instance()
    import os
    if os.path.exists(test_db_path):
        os.remove(test_db_path)


# Sample file content
SAMPLE_TEXT = "This is a test document with multiple lines.\nSecond line here.\nThird line."
SAMPLE_PDF_CONTENT = b"%PDF-1.4\n%Test PDF content"


class FakePredictionMode:
    HIGH_CONFIDENCE = "HIGH_CONFIDENCE"


class FakeMagikaResult:
    def __init__(
        self,
        *,
        label: str,
        mime_type: str,
        score: float = 0.99,
        is_text: bool = True,
        group: str = "document",
        description: str = "Fake result"
    ):
        self.ok = True
        self.output = types.SimpleNamespace(
            label=label,
            mime_type=mime_type,
            is_text=is_text,
            group=group,
            description=description,
        )
        self.score = score


class FakeMagika:
    next_result = FakeMagikaResult(label="txt", mime_type="text/plain")
    last_prediction_mode = None

    def __init__(self, prediction_mode=None, **_kwargs):
        FakeMagika.last_prediction_mode = prediction_mode

    def identify_bytes(self, _file_data):
        return FakeMagika.next_result


def install_fake_magika(monkeypatch):
    fake_module = types.SimpleNamespace(Magika=FakeMagika, PredictionMode=FakePredictionMode)
    monkeypatch.setitem(sys.modules, "magika", fake_module)


def test_text_processor_supports_mime_types():
    """Test text processor MIME type support"""
    processor = TextProcessor()

    assert processor.supports_mime_type("text/plain")
    assert processor.supports_mime_type("text/markdown")
    assert not processor.supports_mime_type("application/pdf")
    assert not processor.supports_mime_type("image/png")


@pytest.mark.asyncio
async def test_text_processor_extract_text():
    """Test text extraction from plain text"""
    processor = TextProcessor()

    text_data = b"Hello, World!\nThis is a test."
    extracted_text = await processor.extract_text(text_data, "test.txt")

    assert extracted_text == "Hello, World!\nThis is a test."


@pytest.mark.asyncio
async def test_text_processor_extract_metadata():
    """Test metadata extraction from text file"""
    processor = TextProcessor()

    text_data = b"Sample text content"
    metadata = await processor.extract_metadata(text_data, "sample.txt")

    assert metadata["filename"] == "sample.txt"
    assert metadata["file_size"] == len(text_data)


@pytest.mark.asyncio
async def test_text_processor_empty_file():
    """Test processing empty text file"""
    processor = TextProcessor()

    empty_data = b""
    extracted_text = await processor.extract_text(empty_data, "empty.txt")

    assert extracted_text == ""


@pytest.mark.asyncio
async def test_text_processor_utf8_encoding():
    """Test UTF-8 encoded text with special characters"""
    processor = TextProcessor()

    text_with_unicode = "Hello 世界 🌍 äöü".encode('utf-8')
    extracted_text = await processor.extract_text(text_with_unicode, "unicode.txt")

    assert "世界" in extracted_text
    assert "🌍" in extracted_text
    assert "äöü" in extracted_text


@pytest.mark.asyncio
async def test_text_processor_extract_honors_subclass_metadata_override():
    """A subclass overriding extract_metadata() must have that override
    honored by extract(), not bypassed by the single-decode fast path that
    only applies to the base, unmodified extract_metadata()."""

    class _TaggedTextProcessor(TextProcessor):
        async def extract_metadata(self, file_data, filename=None):
            metadata = await super().extract_metadata(file_data, filename)
            metadata['custom_field'] = 'custom_value'
            return metadata

    processor = _TaggedTextProcessor()
    result = await processor.extract(b"hello world", filename="test.txt")

    assert result.text == "hello world"
    assert result.metadata['custom_field'] == 'custom_value'
    assert result.metadata['line_count'] == 1


@pytest.mark.asyncio
async def test_text_processor_extract_honors_subclass_page_segments():
    """A subclass that stashes _last_page_segments/_last_tables (the
    getattr-based bridge contract) during extract_metadata() must still
    have those surfaced on the returned ExtractionResult, not just its
    metadata dict field."""

    class _SegmentingTextProcessor(TextProcessor):
        async def extract_metadata(self, file_data, filename=None):
            metadata = await super().extract_metadata(file_data, filename)
            self._last_page_segments = [{"start": 0, "end": 5, "page_numbers": [1]}]
            return metadata

    processor = _SegmentingTextProcessor()
    result = await processor.extract(b"hello world", filename="test.txt")

    assert result.text == "hello world"
    assert result.page_segments == [{"start": 0, "end": 5, "page_numbers": [1]}]


def test_processor_registry_initialization():
    """Test processor registry initialization"""
    registry = FileProcessorRegistry()

    # Should have processors registered
    assert len(registry._processors) > 0


def test_processor_registry_get_processor():
    """Test getting processor by MIME type"""
    registry = FileProcessorRegistry()

    # Get text processor
    processor = registry.get_processor("text/plain")
    assert processor is not None
    assert isinstance(processor, FileProcessor)


def test_processor_registry_get_processor_not_found():
    """Test getting processor for unsupported MIME type"""
    registry = FileProcessorRegistry()

    # Try to get processor for unsupported type
    registry.get_processor("application/x-unknown")
    # May return None or a fallback processor depending on implementation
    # Just verify it doesn't crash
    assert True


def test_processor_registry_register_custom():
    """Test registering custom processor"""
    registry = FileProcessorRegistry()

    class CustomProcessor(FileProcessor):
        def supports_mime_type(self, mime_type: str) -> bool:
            return mime_type == "application/custom"

        async def extract_text(self, file_data: bytes, filename: str = None) -> str:
            return "custom text"

    custom_processor = CustomProcessor()
    registry.register(custom_processor)

    # Should be able to retrieve it
    processor = registry.get_processor("application/custom")
    assert processor is not None


@pytest_asyncio.fixture
async def processing_service(tmp_path):
    """Fixture to provide file processing service with isolated test database"""
    # Use temporary database for test isolation
    test_db_path = str(tmp_path / "test_orbit.db")

    # Config with SQLite backend pointing to temp database
    config = {
        'storage_root': str(tmp_path / "uploads"),
        'chunking_strategy': 'fixed',
        'chunk_size': 100,
        'chunk_overlap': 20,
        'max_file_size': 10485760,  # 10MB
        'supported_types': [
            'text/plain',
            'text/markdown',
            'application/pdf',
            'text/csv',
            'application/x-sql',
        ],
        'internal_services': {
            'backend': {
                'type': 'sqlite',
                'sqlite': {
                    'database_path': test_db_path
                }
            }
        }
    }

    service = FileProcessingService(config)
    # Reset singleton and create fresh instance with test config
    from services.file_metadata.metadata_store import FileMetadataStore
    FileMetadataStore.reset_instance()
    service.metadata_store = FileMetadataStore(config=config)

    yield service
    # Cleanup
    service.metadata_store.close()
    FileMetadataStore.reset_instance()
    # Clean up temporary database
    import os
    if os.path.exists(test_db_path):
        os.remove(test_db_path)


@pytest.mark.asyncio
async def test_file_processing_service_initialization(tmp_path):
    """Test file processing service initialization"""
    config, test_db_path = create_test_config(
        tmp_path,
        db_name="test_orbit_init.db",
        chunking_strategy='semantic',
        chunk_size=1000,
        chunk_overlap=200
    )

    from services.file_metadata.metadata_store import FileMetadataStore
    FileMetadataStore.reset_instance()

    service = FileProcessingService(config)
    service.metadata_store = FileMetadataStore(config=config)

    assert service.storage is not None
    assert service.metadata_store is not None
    assert service.processor_registry is not None
    assert service.chunker is not None

    service.metadata_store.close()
    cleanup_metadata_store(test_db_path)


@pytest.mark.asyncio
async def test_process_text_file(processing_service):
    """Test processing a plain text file"""
    file_data = b"This is a test document.\nWith multiple lines.\nFor testing purposes."
    filename = "test.txt"
    mime_type = "text/plain"
    api_key = "test_api_key"

    result = await processing_service.process_file(
        file_data=file_data,
        filename=filename,
        mime_type=mime_type,
        api_key=api_key
    )

    assert result["status"] == "completed"
    assert result["filename"] == filename
    assert result["mime_type"] == mime_type
    assert result["file_size"] == len(file_data)
    assert "file_id" in result
    assert result["chunk_count"] > 0
    assert len(result["chunks"]) > 0


@pytest.mark.asyncio
async def test_process_file_validation_unsupported_type(processing_service):
    """Test processing file with unsupported MIME type"""
    file_data = b"fake image data"
    filename = "image.png"
    mime_type = "image/png"  # Not in supported_types
    api_key = "test_api_key"

    with pytest.raises(ValueError, match="Unsupported file type"):
        await processing_service.process_file(
            file_data=file_data,
            filename=filename,
            mime_type=mime_type,
            api_key=api_key
        )


@pytest.mark.asyncio
async def test_process_file_size_limit(processing_service):
    """Test file size validation"""
    # Create file larger than max_file_size (10MB)
    large_file_data = b"x" * (11 * 1024 * 1024)  # 11MB
    filename = "large.txt"
    mime_type = "text/plain"
    api_key = "test_api_key"

    with pytest.raises(ValueError, match="exceeds maximum"):
        await processing_service.process_file(
            file_data=large_file_data,
            filename=filename,
            mime_type=mime_type,
            api_key=api_key
        )


@pytest.mark.asyncio
async def test_get_file(processing_service):
    """Test retrieving file after processing"""
    file_data = b"Test content"
    filename = "retrieve.txt"
    mime_type = "text/plain"
    api_key = "test_api_key"

    # Process file
    result = await processing_service.process_file(
        file_data=file_data,
        filename=filename,
        mime_type=mime_type,
        api_key=api_key
    )

    file_id = result["file_id"]

    # Retrieve file
    retrieved_data = await processing_service.get_file(file_id, api_key)

    assert retrieved_data == file_data


@pytest.mark.asyncio
async def test_get_file_wrong_api_key(processing_service):
    """Test retrieving file with wrong API key"""
    file_data = b"Test content"
    filename = "secure.txt"
    mime_type = "text/plain"
    api_key = "correct_key"

    # Process file
    result = await processing_service.process_file(
        file_data=file_data,
        filename=filename,
        mime_type=mime_type,
        api_key=api_key
    )

    file_id = result["file_id"]

    # Try to retrieve with wrong API key
    with pytest.raises(PermissionError, match="Access denied"):
        await processing_service.get_file(file_id, "wrong_key")


@pytest.mark.asyncio
async def test_get_file_not_found(processing_service):
    """Test retrieving non-existent file"""
    with pytest.raises(FileNotFoundError):
        await processing_service.get_file("nonexistent_file", "api_key")


@pytest.mark.asyncio
async def test_delete_file(processing_service):
    """Test deleting a file"""
    file_data = b"Delete me"
    filename = "delete.txt"
    mime_type = "text/plain"
    api_key = "test_api_key"

    # Process file
    result = await processing_service.process_file(
        file_data=file_data,
        filename=filename,
        mime_type=mime_type,
        api_key=api_key
    )

    file_id = result["file_id"]

    # Delete file
    success = await processing_service.delete_file(file_id, api_key)
    assert success is True

    # Verify file is gone
    with pytest.raises(FileNotFoundError):
        await processing_service.get_file(file_id, api_key)


@pytest.mark.asyncio
async def test_delete_file_resolves_adapter_config_as_caller(processing_service, monkeypatch):
    """A user-restricted key only resolves its adapter (and vector store) with the caller's identity."""
    result = await processing_service.process_file(
        file_data=b"Delete me", filename="delete.txt", mime_type="text/plain", api_key="test_api_key"
    )
    seen = []

    async def capture(api_key, **caller):
        seen.append(caller)
        return processing_service.config

    monkeypatch.setattr(processing_service, "_get_adapter_config_for_api_key", capture)
    caller = {"current_user_id": "u1", "current_user_email": "alice@example.com"}

    assert await processing_service.delete_file(result["file_id"], "test_api_key", **caller) is True
    assert seen == [caller]


@pytest.mark.asyncio
async def test_reprocess_file_runs_as_caller(processing_service, monkeypatch):
    """Both the old chunks' removal and the new extraction resolve the key as the caller."""
    result = await processing_service.process_file(
        file_data=b"Redo me", filename="redo.txt", mime_type="text/plain", api_key="test_api_key"
    )
    delete_chunks, process = AsyncMock(return_value=True), AsyncMock()
    monkeypatch.setattr(processing_service, "_delete_file_chunks", delete_chunks)
    monkeypatch.setattr(processing_service, "process_file_content", process)
    caller = {"current_user_id": "u1", "current_user_email": "alice@example.com"}

    await processing_service.reprocess_file(result["file_id"], "test_api_key", **caller)

    for call in (delete_chunks.await_args, process.await_args):
        assert {k: call.kwargs[k] for k in caller} == caller


@pytest.mark.asyncio
async def test_delete_file_wrong_api_key(processing_service):
    """Test deleting file with wrong API key"""
    file_data = b"Protected file"
    filename = "protected.txt"
    mime_type = "text/plain"
    api_key = "correct_key"

    # Process file
    result = await processing_service.process_file(
        file_data=file_data,
        filename=filename,
        mime_type=mime_type,
        api_key=api_key
    )

    file_id = result["file_id"]

    # Try to delete with wrong API key
    with pytest.raises(PermissionError, match="Access denied"):
        await processing_service.delete_file(file_id, "wrong_key")


@pytest.mark.asyncio
async def test_list_files(processing_service):
    """Test listing files for an API key"""
    api_key = "test_api_key"

    # Process multiple files
    for i in range(3):
        await processing_service.process_file(
            file_data=f"Content {i}".encode(),
            filename=f"file_{i}.txt",
            mime_type="text/plain",
            api_key=api_key
        )

    # List files
    files = await processing_service.list_files(api_key)

    assert len(files) == 3
    for file_info in files:
        assert processing_service.metadata_store.verify_ownership(file_info, api_key) is True


@pytest.mark.asyncio
async def test_chunking_strategy_fixed(tmp_path):
    """Test fixed chunking strategy"""
    config, test_db_path = create_test_config(
        tmp_path,
        db_name="test_orbit_fixed.db",
        chunking_strategy='fixed',
        chunk_size=50,
        chunk_overlap=10
    )

    from services.file_metadata.metadata_store import FileMetadataStore
    FileMetadataStore.reset_instance()

    service = FileProcessingService(config)
    service.metadata_store = FileMetadataStore(config=config)

    # Verify fixed chunker was initialized
    from services.file_processing.chunking.fixed_chunker import FixedSizeChunker
    assert isinstance(service.chunker, FixedSizeChunker)
    assert service.chunker.chunk_size == 50
    assert service.chunker.overlap == 10

    service.metadata_store.close()
    cleanup_metadata_store(test_db_path)


@pytest.mark.asyncio
async def test_chunking_strategy_semantic(tmp_path):
    """Test semantic chunking strategy"""
    config, test_db_path = create_test_config(
        tmp_path,
        db_name="test_orbit_semantic.db",
        chunking_strategy='semantic',
        chunk_size=10,
        chunk_overlap=2
    )

    from services.file_metadata.metadata_store import FileMetadataStore
    FileMetadataStore.reset_instance()

    service = FileProcessingService(config)
    service.metadata_store = FileMetadataStore(config=config)

    # Verify semantic chunker was initialized
    from services.file_processing.chunking.semantic_chunker import SemanticChunker
    assert isinstance(service.chunker, SemanticChunker)
    assert service.chunker.chunk_size == 10
    assert service.chunker.overlap == 2

    service.metadata_store.close()
    cleanup_metadata_store(test_db_path)


@pytest.mark.asyncio
async def test_process_file_metadata_tracking(processing_service):
    """Test that file processing updates metadata correctly"""
    file_data = b"Track this file"
    filename = "tracked.txt"
    mime_type = "text/plain"
    api_key = "test_api_key"

    result = await processing_service.process_file(
        file_data=file_data,
        filename=filename,
        mime_type=mime_type,
        api_key=api_key
    )

    file_id = result["file_id"]

    # Check metadata store
    file_info = await processing_service.metadata_store.get_file_info(file_id)

    assert file_info is not None
    assert file_info["processing_status"] == "completed"
    assert file_info["chunk_count"] == result["chunk_count"]


@pytest.mark.asyncio
async def test_process_empty_file(processing_service):
    """Test processing empty file"""
    file_data = b""
    filename = "empty.txt"
    mime_type = "text/plain"
    api_key = "test_api_key"

    result = await processing_service.process_file(
        file_data=file_data,
        filename=filename,
        mime_type=mime_type,
        api_key=api_key
    )

    assert result["status"] == "completed"
    assert result["file_size"] == 0
    # Empty file may have 0 chunks
    assert result["chunk_count"] >= 0


@pytest.mark.asyncio
async def test_process_file_with_special_characters(processing_service):
    """Test processing file with special characters in name"""
    file_data = b"Content with special chars"
    filename = "test file (copy) #1.txt"
    mime_type = "text/plain"
    api_key = "test_api_key"

    result = await processing_service.process_file(
        file_data=file_data,
        filename=filename,
        mime_type=mime_type,
        api_key=api_key
    )

    assert result["status"] == "completed"
    assert result["filename"] == filename


@pytest.mark.asyncio
async def test_concurrent_file_processing(processing_service):
    """Test processing multiple files concurrently"""
    import asyncio

    api_key = "test_api_key"

    async def process_file(index):
        return await processing_service.process_file(
            file_data=f"Content {index}".encode(),
            filename=f"concurrent_{index}.txt",
            mime_type="text/plain",
            api_key=api_key
        )

    # Process 5 files concurrently
    results = await asyncio.gather(*[process_file(i) for i in range(5)])

    # All should succeed
    assert len(results) == 5
    for result in results:
        assert result["status"] == "completed"

    # Verify all files are listed
    files = await processing_service.list_files(api_key)
    assert len(files) == 5


@pytest.mark.asyncio
async def test_processor_error_handling(processing_service):
    """Test handling of processor errors"""
    # Create a scenario that might cause processing errors
    # For example, invalid data for a specific processor
    # This is a placeholder - actual implementation depends on processor behavior
    pass


@pytest.mark.asyncio
async def test_storage_key_generation(processing_service):
    """Test storage key is generated correctly"""
    file_data = b"Test content"
    filename = "test.txt"
    mime_type = "text/plain"
    api_key = "my_api_key"

    result = await processing_service.process_file(
        file_data=file_data,
        filename=filename,
        mime_type=mime_type,
        api_key=api_key
    )

    file_id = result["file_id"]

    # Check metadata for storage key
    file_info = await processing_service.metadata_store.get_file_info(file_id)

    # Storage key should contain a non-reversible namespace for the api_key
    # (never the raw key itself), plus file_id and filename
    storage_key = file_info["storage_key"]
    assert api_key not in storage_key
    assert processing_service._storage_key_namespace(api_key) in storage_key
    assert file_id in storage_key
    assert filename in storage_key


@pytest.mark.asyncio
async def test_chunk_generation(processing_service):
    """Test that chunks are generated with correct properties"""
    file_data = b"This is a test. " * 50  # Repeat to create multiple chunks
    filename = "chunked.txt"
    mime_type = "text/plain"
    api_key = "test_api_key"

    result = await processing_service.process_file(
        file_data=file_data,
        filename=filename,
        mime_type=mime_type,
        api_key=api_key
    )

    chunks = result["chunks"]

    # Verify chunk properties
    for i, chunk in enumerate(chunks):
        assert chunk.chunk_index == i
        assert chunk.file_id == result["file_id"]
        assert len(chunk.text) > 0
        assert chunk.chunk_id.startswith(result["file_id"])


@pytest.mark.asyncio
async def test_file_processing_failure_status(tmp_path):
    """Test that processing failures are tracked correctly"""
    # This is a more complex test that would require mocking processor failures
    # For now, we'll create a basic version
    config, test_db_path = create_test_config(
        tmp_path,
        db_name="test_orbit_failure.db",
        chunking_strategy='fixed',
        chunk_size=100,
        chunk_overlap=20
    )

    from services.file_metadata.metadata_store import FileMetadataStore
    FileMetadataStore.reset_instance()

    service = FileProcessingService(config)
    service.metadata_store = FileMetadataStore(config=config)

    # We'd need to mock a processor failure here
    # For now, just verify the service handles errors gracefully

    service.metadata_store.close()
    cleanup_metadata_store(test_db_path)


# Configuration Handling Tests

@pytest.mark.asyncio
async def test_config_uses_global_storage_root(tmp_path):
    """Test that FileProcessingService uses global files.storage_root when not in adapter config"""
    test_db_path = str(tmp_path / "test_config.db")

    from services.file_metadata.metadata_store import FileMetadataStore
    FileMetadataStore.reset_instance()

    # Global config with files.storage_root and backend config
    config = {
        'files': {
            'storage_root': str(tmp_path / "global_uploads")
        },
        'internal_services': {
            'backend': {
                'type': 'sqlite',
                'sqlite': {
                    'database_path': test_db_path
                }
            }
        }
    }

    service = FileProcessingService(config)
    service.metadata_store = FileMetadataStore(config=config)

    # Storage root should come from global config
    assert str(service.storage.storage_root) == str(tmp_path / "global_uploads")

    service.metadata_store.close()
    cleanup_metadata_store(test_db_path)


@pytest.mark.asyncio
async def test_config_adapter_overrides_global_storage_root(tmp_path):
    """Test that adapter config storage_root overrides global config"""
    test_db_path = str(tmp_path / "test_config.db")

    from services.file_metadata.metadata_store import FileMetadataStore
    FileMetadataStore.reset_instance()

    # Both global and adapter config
    config = {
        'storage_root': str(tmp_path / "adapter_uploads"),  # Adapter config (should win)
        'files': {
            'storage_root': str(tmp_path / "global_uploads")  # Global config
        },
        'internal_services': {
            'backend': {
                'type': 'sqlite',
                'sqlite': {
                    'database_path': test_db_path
                }
            }
        }
    }

    service = FileProcessingService(config)
    service.metadata_store = FileMetadataStore(config=config)

    # Storage root should come from adapter config (higher priority)
    assert str(service.storage.storage_root) == str(tmp_path / "adapter_uploads")

    service.metadata_store.close()
    cleanup_metadata_store(test_db_path)


@pytest.mark.asyncio
async def test_config_uses_global_chunking_settings(tmp_path):
    """Test that chunking uses global files.default_chunking_strategy defaults"""
    test_db_path = str(tmp_path / "test_config.db")

    from services.file_metadata.metadata_store import FileMetadataStore
    FileMetadataStore.reset_instance()

    # Global config with chunking defaults (flat structure as implemented)
    config = {
        'files': {
            'default_chunking_strategy': 'semantic',
            'default_chunk_size': 10,
            'default_chunk_overlap': 2
        },
        'internal_services': {
            'backend': {
                'type': 'sqlite',
                'sqlite': {
                    'database_path': test_db_path
                }
            }
        }
    }

    service = FileProcessingService(config)
    service.metadata_store = FileMetadataStore(config=config)

    # Should use semantic chunking from global config
    assert isinstance(service.chunker, SemanticChunker)
    assert service.chunker.chunk_size == 10  # From global config
    assert service.chunker.overlap == 2

    service.metadata_store.close()
    cleanup_metadata_store(test_db_path)


@pytest.mark.asyncio
async def test_config_adapter_overrides_global_chunking(tmp_path):
    """Test that adapter chunking config overrides global defaults"""
    test_db_path = str(tmp_path / "test_config.db")

    from services.file_metadata.metadata_store import FileMetadataStore
    FileMetadataStore.reset_instance()

    config = {
        'chunking_strategy': 'fixed',  # Adapter config
        'chunk_size': 200,  # Adapter config
        'chunk_overlap': 50,  # Adapter config
        'files': {
            'default_chunking_strategy': 'semantic',  # Global config (should be overridden)
            'default_chunk_size': 1000,  # Global config (should be overridden)
            'default_chunk_overlap': 200  # Global config (should be overridden)
        },
        'internal_services': {
            'backend': {
                'type': 'sqlite',
                'sqlite': {
                    'database_path': test_db_path
                }
            }
        }
    }

    service = FileProcessingService(config)
    service.metadata_store = FileMetadataStore(config=config)

    # Should use adapter config (higher priority)
    assert isinstance(service.chunker, FixedSizeChunker)
    assert service.chunker.chunk_size == 200  # From adapter config
    assert service.chunker.overlap == 50

    service.metadata_store.close()
    cleanup_metadata_store(test_db_path)


@pytest.mark.asyncio
async def test_config_fallback_to_hardcoded_defaults(tmp_path):
    """Test that hardcoded defaults are used when no config provided"""
    test_db_path = str(tmp_path / "test_config.db")

    from services.file_metadata.metadata_store import FileMetadataStore
    FileMetadataStore.reset_instance()

    # Minimal config - only backend required for metadata store
    config = {
        'internal_services': {
            'backend': {
                'type': 'sqlite',
                'sqlite': {
                    'database_path': test_db_path
                }
            }
        }
    }

    service = FileProcessingService(config)
    service.metadata_store = FileMetadataStore(config=config)

    # Should fall back to hardcoded defaults
    assert isinstance(service.chunker, FixedSizeChunker)
    assert service.chunker.chunk_size == 1000  # Hardcoded default
    assert service.chunker.overlap == 200  # Hardcoded default
    assert str(service.storage.storage_root).endswith('uploads')  # Hardcoded default

    service.metadata_store.close()
    cleanup_metadata_store(test_db_path)


@pytest.mark.asyncio
async def test_config_global_default_chunking_strategy(tmp_path):
    """Test using global default_chunking_strategy"""
    test_db_path = str(tmp_path / "test_config.db")

    from services.file_metadata.metadata_store import FileMetadataStore
    FileMetadataStore.reset_instance()

    config = {
        'files': {
            'default_chunking_strategy': 'semantic',
            'default_chunk_size': 10,
            'default_chunk_overlap': 2
        },
        'internal_services': {
            'backend': {
                'type': 'sqlite',
                'sqlite': {
                    'database_path': test_db_path
                }
            }
        }
    }

    service = FileProcessingService(config)
    service.metadata_store = FileMetadataStore(config=config)

    # Should use semantic chunking from global default
    assert isinstance(service.chunker, SemanticChunker)

    service.metadata_store.close()
    cleanup_metadata_store(test_db_path)


@pytest.mark.asyncio
async def test_config_vision_settings_from_global_config(tmp_path):
    """Test that vision settings come from global vision config"""
    test_db_path = str(tmp_path / "test_config.db")

    from services.file_metadata.metadata_store import FileMetadataStore
    FileMetadataStore.reset_instance()

    # Updated to use modern config structure: config['vision'] instead of config['files']['processing']['vision']
    config = {
        'vision': {
            'enabled': False,
            'provider': 'anthropic'
        },
        'internal_services': {
            'backend': {
                'type': 'sqlite',
                'sqlite': {
                    'database_path': test_db_path
                }
            }
        }
    }

    service = FileProcessingService(config)
    service.metadata_store = FileMetadataStore(config=config)

    assert service.enable_vision is False
    assert service.default_vision_provider == 'anthropic'

    service.metadata_store.close()
    cleanup_metadata_store(test_db_path)


@pytest.mark.asyncio
async def test_config_adapter_overrides_global_vision(tmp_path):
    """Test that adapter vision config overrides global config"""
    test_db_path = str(tmp_path / "test_config.db")

    from services.file_metadata.metadata_store import FileMetadataStore
    FileMetadataStore.reset_instance()

    # Updated to use modern config structure
    config = {
        'enable_vision': True,  # Adapter config (top-level override)
        'vision_provider': 'custom',  # Adapter config (top-level override)
        'vision': {
            'enabled': False,  # Global config (should be overridden)
            'provider': 'openai'  # Global config (should be overridden)
        },
        'internal_services': {
            'backend': {
                'type': 'sqlite',
                'sqlite': {
                    'database_path': test_db_path
                }
            }
        }
    }

    service = FileProcessingService(config)
    service.metadata_store = FileMetadataStore(config=config)

    # Should use adapter config (top-level overrides)
    assert service.enable_vision is True
    assert service.default_vision_provider == 'custom'

    service.metadata_store.close()
    cleanup_metadata_store(test_db_path)


@pytest.mark.asyncio
async def test_config_max_file_size_from_global(tmp_path):
    """Test that max_file_size uses global files.processing.max_file_size when adapter config not provided"""
    test_db_path = str(tmp_path / "test_config.db")

    from services.file_metadata.metadata_store import FileMetadataStore
    FileMetadataStore.reset_instance()

    config = {
        'files': {
            'processing': {
                'max_file_size': 104857600  # 100MB (global config)
            }
        },
        'internal_services': {
            'backend': {
                'type': 'sqlite',
                'sqlite': {
                    'database_path': test_db_path
                }
            }
        }
    }

    service = FileProcessingService(config)
    service.metadata_store = FileMetadataStore(config=config)

    assert service.max_file_size == 104857600

    service.metadata_store.close()
    cleanup_metadata_store(test_db_path)


@pytest.mark.asyncio
async def test_config_max_file_size_adapter_overrides_global(tmp_path):
    """Test that adapter max_file_size overrides global config"""
    test_db_path = str(tmp_path / "test_config.db")

    from services.file_metadata.metadata_store import FileMetadataStore
    FileMetadataStore.reset_instance()

    config = {
        'max_file_size': 209715200,  # 200MB (adapter config, should win)
        'files': {
            'processing': {
                'max_file_size': 104857600  # 100MB (global config)
            }
        },
        'internal_services': {
            'backend': {
                'type': 'sqlite',
                'sqlite': {
                    'database_path': test_db_path
                }
            }
        }
    }

    service = FileProcessingService(config)
    service.metadata_store = FileMetadataStore(config=config)

    assert service.max_file_size == 209715200  # Adapter config should win

    service.metadata_store.close()
    cleanup_metadata_store(test_db_path)


@pytest.mark.asyncio
async def test_config_supported_types_from_global(tmp_path):
    """Test that supported_types uses global files.processing.supported_types"""
    test_db_path = str(tmp_path / "test_config.db")

    from services.file_metadata.metadata_store import FileMetadataStore
    FileMetadataStore.reset_instance()

    config = {
        'files': {
            'processing': {
                'supported_types': [
                    'text/plain',
                    'application/custom',
                    'image/png'
                ]
            }
        },
        'internal_services': {
            'backend': {
                'type': 'sqlite',
                'sqlite': {
                    'database_path': test_db_path
                }
            }
        }
    }

    service = FileProcessingService(config)
    service.metadata_store = FileMetadataStore(config=config)

    assert 'text/plain' in service.supported_types
    assert 'application/custom' in service.supported_types
    assert 'image/png' in service.supported_types

    service.metadata_store.close()
    cleanup_metadata_store(test_db_path)


@pytest.mark.asyncio
async def test_config_magika_enabled_initializes_detector(tmp_path, monkeypatch):
    """Test that Magika is initialized from global config when enabled."""
    test_db_path = str(tmp_path / "test_config.db")
    install_fake_magika(monkeypatch)

    from services.file_metadata.metadata_store import FileMetadataStore
    FileMetadataStore.reset_instance()

    config = {
        'files': {
            'processing': {
                'magika': {
                    'enabled': True,
                    'prediction_mode': 'HIGH_CONFIDENCE',
                }
            }
        },
        'internal_services': {
            'backend': {
                'type': 'sqlite',
                'sqlite': {
                    'database_path': test_db_path
                }
            }
        }
    }

    service = FileProcessingService(config)
    service.metadata_store = FileMetadataStore(config=config)

    assert service.magika_detector is not None
    assert FakeMagika.last_prediction_mode == FakePredictionMode.HIGH_CONFIDENCE

    service.metadata_store.close()
    cleanup_metadata_store(test_db_path)


@pytest.mark.asyncio
async def test_inspect_upload_disabled_preserves_claimed_type(tmp_path):
    """Test that disabled Magika keeps current MIME behavior."""
    test_db_path = str(tmp_path / "test_config.db")

    from services.file_metadata.metadata_store import FileMetadataStore
    FileMetadataStore.reset_instance()

    config = {
        'supported_types': ['text/plain', 'text/markdown'],
        'files': {
            'processing': {
                'magika': {
                    'enabled': False,
                }
            }
        },
        'internal_services': {
            'backend': {
                'type': 'sqlite',
                'sqlite': {
                    'database_path': test_db_path
                }
            }
        }
    }

    service = FileProcessingService(config)
    service.metadata_store = FileMetadataStore(config=config)

    assert service.inspect_upload(
        file_data=b"# heading\n",
        filename="test.md",
        claimed_mime_type="text/markdown",
    ) == "text/markdown"

    service.metadata_store.close()
    cleanup_metadata_store(test_db_path)


@pytest.mark.asyncio
async def test_inspect_upload_uses_detected_type_for_octet_stream(tmp_path, monkeypatch):
    """Test that generic client MIME can be replaced by Magika's supported type."""
    test_db_path = str(tmp_path / "test_config.db")
    install_fake_magika(monkeypatch)
    FakeMagika.next_result = FakeMagikaResult(label="markdown", mime_type="text/markdown")

    from services.file_metadata.metadata_store import FileMetadataStore
    FileMetadataStore.reset_instance()

    config = {
        'supported_types': ['text/plain', 'text/markdown'],
        'files': {
            'processing': {
                'magika': {
                    'enabled': True,
                }
            }
        },
        'internal_services': {
            'backend': {
                'type': 'sqlite',
                'sqlite': {
                    'database_path': test_db_path
                }
            }
        }
    }

    service = FileProcessingService(config)
    service.metadata_store = FileMetadataStore(config=config)

    resolved = service.inspect_upload(
        file_data=b"# heading\n",
        filename="test.md",
        claimed_mime_type="application/octet-stream",
    )

    assert resolved == "text/markdown"

    service.metadata_store.close()
    cleanup_metadata_store(test_db_path)


@pytest.mark.asyncio
async def test_inspect_upload_rejects_mismatch(tmp_path, monkeypatch):
    """Test that Magika blocks declared MIME mismatches."""
    test_db_path = str(tmp_path / "test_config.db")
    install_fake_magika(monkeypatch)
    FakeMagika.next_result = FakeMagikaResult(label="png", mime_type="image/png", is_text=False, group="image")

    from services.file_metadata.metadata_store import FileMetadataStore
    FileMetadataStore.reset_instance()

    config = {
        'supported_types': ['text/plain', 'image/png'],
        'files': {
            'processing': {
                'magika': {
                    'enabled': True,
                }
            }
        },
        'internal_services': {
            'backend': {
                'type': 'sqlite',
                'sqlite': {
                    'database_path': test_db_path
                }
            }
        }
    }

    service = FileProcessingService(config)
    service.metadata_store = FileMetadataStore(config=config)

    with pytest.raises(FileValidationError, match="does not match the declared file type"):
        service.inspect_upload(
            file_data=b"fake png bytes",
            filename="test.txt",
            claimed_mime_type="text/plain",
        )

    service.metadata_store.close()
    cleanup_metadata_store(test_db_path)


@pytest.mark.asyncio
async def test_inspect_upload_rejects_generic_text(tmp_path, monkeypatch):
    """Test that generic text fallback is blocked by default."""
    test_db_path = str(tmp_path / "test_config.db")
    install_fake_magika(monkeypatch)
    FakeMagika.next_result = FakeMagikaResult(label="txt", mime_type="text/plain")

    from services.file_metadata.metadata_store import FileMetadataStore
    FileMetadataStore.reset_instance()

    config = {
        'supported_types': ['text/plain'],
        'files': {
            'processing': {
                'magika': {
                    'enabled': True,
                }
            }
        },
        'internal_services': {
            'backend': {
                'type': 'sqlite',
                'sqlite': {
                    'database_path': test_db_path
                }
            }
        }
    }

    service = FileProcessingService(config)
    service.metadata_store = FileMetadataStore(config=config)

    with pytest.raises(FileValidationError, match="generic text"):
        service.inspect_upload(
            file_data=b"plain text",
            filename="test.txt",
            claimed_mime_type="text/plain",
        )

    service.metadata_store.close()
    cleanup_metadata_store(test_db_path)


@pytest.mark.asyncio
async def test_inspect_upload_rejects_unknown_binary(tmp_path, monkeypatch):
    """Test that unknown binary fallback is blocked by default."""
    test_db_path = str(tmp_path / "test_config.db")
    install_fake_magika(monkeypatch)
    FakeMagika.next_result = FakeMagikaResult(
        label="unknown",
        mime_type="application/octet-stream",
        is_text=False,
        group="unknown",
        description="Unknown binary data",
    )

    from services.file_metadata.metadata_store import FileMetadataStore
    FileMetadataStore.reset_instance()

    config = {
        'supported_types': ['text/plain', 'image/png'],
        'files': {
            'processing': {
                'magika': {
                    'enabled': True,
                }
            }
        },
        'internal_services': {
            'backend': {
                'type': 'sqlite',
                'sqlite': {
                    'database_path': test_db_path
                }
            }
        }
    }

    service = FileProcessingService(config)
    service.metadata_store = FileMetadataStore(config=config)

    with pytest.raises(FileValidationError, match="unknown binary data"):
        service.inspect_upload(
            file_data=b"\x00\x01\x02",
            filename="payload.bin",
            claimed_mime_type="application/octet-stream",
        )

    service.metadata_store.close()
    cleanup_metadata_store(test_db_path)


# ============================================================================
# Dangerous Content Scan Tests
# ============================================================================


@pytest.mark.asyncio
async def test_inspect_upload_blocks_dangerous_content_magika_disabled(tmp_path):
    """Dangerous HTML/JS content is rejected even when Magika is disabled."""
    test_db_path = str(tmp_path / "test_dangerous_disabled.db")

    from services.file_metadata.metadata_store import FileMetadataStore
    FileMetadataStore.reset_instance()

    config = {
        'supported_types': ['text/plain'],
        'files': {
            'processing': {
                'magika': {'enabled': False}
            }
        },
        'internal_services': {
            'backend': {
                'type': 'sqlite',
                'sqlite': {'database_path': test_db_path}
            }
        }
    }

    service = FileProcessingService(config)
    service.metadata_store = FileMetadataStore(config=config)

    with pytest.raises(FileValidationError, match="dangerous"):
        service.inspect_upload(
            file_data=b"some text <script>alert(1)</script> more text",
            filename="disguised.txt",
            claimed_mime_type="text/plain",
        )

    service.metadata_store.close()
    cleanup_metadata_store(test_db_path)


@pytest.mark.asyncio
@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16", "utf-16-le", "utf-16-be", "utf-32"])
async def test_inspect_upload_blocks_dangerous_content_in_any_json_encoding(tmp_path, encoding):
    """JSON is parsed as UTF-8, UTF-16 or UTF-32, so the scan must see through each of them."""
    test_db_path = str(tmp_path / "test_dangerous_encodings.db")

    from services.file_metadata.metadata_store import FileMetadataStore
    FileMetadataStore.reset_instance()

    config = {
        'supported_types': ['application/json'],
        'files': {
            'processing': {
                'magika': {'enabled': False}
            }
        },
        'internal_services': {
            'backend': {
                'type': 'sqlite',
                'sqlite': {'database_path': test_db_path}
            }
        }
    }

    service = FileProcessingService(config)
    service.metadata_store = FileMetadataStore(config=config)

    # Past the first 8 KB of the file in UTF-16 and UTF-32, but within the first 8,192 characters
    padding = "x" * 8000
    with pytest.raises(FileValidationError, match="dangerous"):
        service.inspect_upload(
            file_data=f'{{"p": "{padding}", "a": "<SCRIPT>alert(1)</SCRIPT>"}}'.encode(encoding),
            filename="a.json",
            claimed_mime_type="application/json",
        )

    clean = '{"city": "Zürich"}'.encode(encoding)
    assert service.inspect_upload(
        file_data=clean, filename="b.json", claimed_mime_type="application/json"
    ) == "application/json"

    service.metadata_store.close()
    cleanup_metadata_store(test_db_path)


@pytest.mark.asyncio
async def test_inspect_upload_blocks_dangerous_content_magika_enabled(tmp_path, monkeypatch):
    """Dangerous HTML/JS content is rejected after Magika resolves the type."""
    test_db_path = str(tmp_path / "test_dangerous_enabled.db")
    install_fake_magika(monkeypatch)
    # Use a label that won't trigger the generic-text guard
    FakeMagika.next_result = FakeMagikaResult(label="markdown", mime_type="text/markdown")

    from services.file_metadata.metadata_store import FileMetadataStore
    FileMetadataStore.reset_instance()

    config = {
        'supported_types': ['text/markdown'],
        'files': {
            'processing': {
                'magika': {'enabled': True}
            }
        },
        'internal_services': {
            'backend': {
                'type': 'sqlite',
                'sqlite': {'database_path': test_db_path}
            }
        }
    }

    service = FileProcessingService(config)
    service.metadata_store = FileMetadataStore(config=config)

    with pytest.raises(FileValidationError, match="dangerous"):
        service.inspect_upload(
            file_data=b"# Title\n<iframe src='http://evil.example/'></iframe>",
            filename="malicious.md",
            claimed_mime_type="application/octet-stream",
        )

    service.metadata_store.close()
    cleanup_metadata_store(test_db_path)


def _magika_service(tmp_path, monkeypatch, detection):
    """Build a service with default supported types whose Magika returns `detection`."""
    install_fake_magika(monkeypatch)
    FakeMagika.next_result = detection

    from services.file_metadata.metadata_store import FileMetadataStore
    FileMetadataStore.reset_instance()

    config = {
        'files': {'processing': {'magika': {'enabled': True}}},
        'internal_services': {
            'backend': {'type': 'sqlite', 'sqlite': {'database_path': str(tmp_path / "test_freeform.db")}}
        }
    }
    service = FileProcessingService(config)
    service.metadata_store = FileMetadataStore(config=config)
    return service


@pytest.mark.asyncio
@pytest.mark.parametrize("claimed", ["text/markdown", "text/plain"])
@pytest.mark.parametrize(("label", "detected_mime"), [
    ("csv", "text/csv"),
    ("yaml", "application/x-yaml"),
    ("rst", "text/x-rst"),
])
async def test_inspect_upload_trusts_declared_freeform_text(tmp_path, monkeypatch, claimed, label, detected_mime):
    """Markdown and plain text keep their declared type when Magika guesses another text type."""
    service = _magika_service(tmp_path, monkeypatch, FakeMagikaResult(label=label, mime_type=detected_mime))
    try:
        assert service.inspect_upload(
            file_data=b"# Intro\n\nHello, world\n", filename="intro.md", claimed_mime_type=claimed,
        ) == claimed
    finally:
        service.metadata_store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(("detection", "content", "claimed", "match"), [
    # Binary content declared as Markdown
    (FakeMagikaResult(label="png", mime_type="image/png", is_text=False), b"png", "text/markdown", "does not match"),
    # Injection scan still applies
    (FakeMagikaResult(label="csv", mime_type="text/csv"), b"a,<script>x</script>", "text/markdown", "dangerous"),
    # Other declared text types must still match
    (FakeMagikaResult(label="csv", mime_type="text/csv"), b"a,b", "application/json", "does not match"),
])
async def test_inspect_upload_freeform_text_still_validated(
    tmp_path, monkeypatch, detection, content, claimed, match
):
    """Trusting declared Markdown/plain text doesn't weaken the other upload checks."""
    service = _magika_service(tmp_path, monkeypatch, detection)
    try:
        with pytest.raises(FileValidationError, match=match):
            service.inspect_upload(file_data=content, filename="intro.md", claimed_mime_type=claimed)
    finally:
        service.metadata_store.close()


@pytest.mark.asyncio
async def test_inspect_upload_allows_dangerous_patterns_in_code_files(tmp_path):
    """Patterns like eval() and <script> are legitimate in code files and must not be blocked."""
    test_db_path = str(tmp_path / "test_code_exempt.db")

    from services.file_metadata.metadata_store import FileMetadataStore
    FileMetadataStore.reset_instance()

    config = {
        'supported_types': ['text/javascript'],
        'files': {
            'processing': {
                'magika': {'enabled': False}
            }
        },
        'internal_services': {
            'backend': {
                'type': 'sqlite',
                'sqlite': {'database_path': test_db_path}
            }
        }
    }

    service = FileProcessingService(config)
    service.metadata_store = FileMetadataStore(config=config)

    # Should not raise — eval() and <script> are valid JS content
    result = service.inspect_upload(
        file_data=b"function run() { eval(userCode); }",
        filename="app.js",
        claimed_mime_type="text/javascript",
    )
    assert result == "text/javascript"

    service.metadata_store.close()
    cleanup_metadata_store(test_db_path)


# ============================================================================
# Retriever Cache Integration Tests
# ============================================================================


@pytest.mark.asyncio
async def test_file_processing_uses_retriever_cache(tmp_path):
    """Test that FileProcessingService uses retriever cache to avoid re-initialization"""
    from services.retriever_cache import get_retriever_cache
    from unittest.mock import patch, Mock, AsyncMock

    test_db_path = str(tmp_path / "test_cache.db")

    from services.file_metadata.metadata_store import FileMetadataStore
    FileMetadataStore.reset_instance()

    config = {
        'embedding': {'provider': 'ollama', 'model': 'test'},
        'files': {'default_vector_store': 'chroma'},
        'internal_services': {
            'backend': {
                'type': 'sqlite',
                'sqlite': {
                    'database_path': test_db_path
                }
            }
        }
    }

    service = FileProcessingService(config)
    service.metadata_store = FileMetadataStore(config=config)

    # Clear the cache before test
    cache = get_retriever_cache()
    cache.clear_cache()

    # Mock FileVectorRetriever to track initialization calls
    with patch('services.retriever_cache.FileVectorRetriever') as mock_retriever_class:
        mock_retriever = Mock()
        mock_retriever.initialized = False
        mock_retriever.initialize = AsyncMock()
        mock_retriever.embeddings = Mock()
        mock_retriever.embeddings.get_dimensions = AsyncMock(return_value=768)
        mock_retriever.index_file_chunks = AsyncMock(return_value=True)
        mock_retriever_class.return_value = mock_retriever

        # Create mock chunks
        from services.file_processing.chunking import Chunk
        chunks = [
            Chunk(
                file_id="file1",
                text="Test chunk 1",
                chunk_index=0,
                chunk_id="chunk1",
                metadata={}
            )
        ]

        # Call _index_chunks_in_vector_store multiple times (simulating multiple file uploads)
        await service._index_chunks_in_vector_store(
            file_id="file1",
            api_key="test_key",
            chunks=chunks
        )

        # Second call should reuse cached retriever
        mock_retriever.initialized = True  # Mark as initialized
        await service._index_chunks_in_vector_store(
            file_id="file2",
            api_key="test_key",
            chunks=chunks
        )

        # Third call should still reuse cached retriever
        await service._index_chunks_in_vector_store(
            file_id="file3",
            api_key="test_key",
            chunks=chunks
        )

        # FileVectorRetriever should only be instantiated once (cached for subsequent calls)
        assert mock_retriever_class.call_count == 1

        # But index_file_chunks should be called three times (once per file)
        assert mock_retriever.index_file_chunks.call_count == 3

    service.metadata_store.close()
    cleanup_metadata_store(test_db_path)


@pytest.mark.asyncio
async def test_different_configs_create_separate_cached_retrievers(tmp_path):
    """Test that different configurations create separate cached retriever instances"""
    from services.retriever_cache import get_retriever_cache
    from unittest.mock import patch, Mock, AsyncMock

    test_db_path = str(tmp_path / "test_cache_multi.db")

    from services.file_metadata.metadata_store import FileMetadataStore
    FileMetadataStore.reset_instance()

    # Clear the cache before test
    cache = get_retriever_cache()
    cache.clear_cache()

    backend_config = {
        'internal_services': {
            'backend': {
                'type': 'sqlite',
                'sqlite': {
                    'database_path': test_db_path
                }
            }
        }
    }

    config1 = {
        'embedding': {'provider': 'ollama', 'model': 'model1'},
        'files': {'default_vector_store': 'chroma'},
        **backend_config
    }

    config2 = {
        'embedding': {'provider': 'openai', 'model': 'model2'},
        'files': {'default_vector_store': 'chroma'},
        **backend_config
    }

    service1 = FileProcessingService(config1)
    service1.metadata_store = FileMetadataStore(config=config1)

    FileMetadataStore.reset_instance()
    service2 = FileProcessingService(config2)
    service2.metadata_store = FileMetadataStore(config=config2)

    # Mock FileVectorRetriever
    with patch('services.retriever_cache.FileVectorRetriever') as mock_retriever_class:
        # Create two different mock retrievers
        mock_retriever1 = Mock()
        mock_retriever1.initialized = False
        mock_retriever1.initialize = AsyncMock()
        mock_retriever1.embeddings = Mock()
        mock_retriever1.embeddings.get_dimensions = AsyncMock(return_value=768)
        mock_retriever1.index_file_chunks = AsyncMock(return_value=True)

        mock_retriever2 = Mock()
        mock_retriever2.initialized = False
        mock_retriever2.initialize = AsyncMock()
        mock_retriever2.embeddings = Mock()
        mock_retriever2.embeddings.get_dimensions = AsyncMock(return_value=1536)
        mock_retriever2.index_file_chunks = AsyncMock(return_value=True)

        mock_retriever_class.side_effect = [mock_retriever1, mock_retriever2]

        from services.file_processing.chunking import Chunk
        chunks = [
            Chunk(
                file_id="test_file",
                text="Test chunk",
                chunk_index=0,
                chunk_id="chunk1",
                metadata={}
            )
        ]

        # Use service1 (ollama config)
        await service1._index_chunks_in_vector_store(
            file_id="file1",
            api_key="key1",
            chunks=chunks
        )

        # Use service2 (openai config)
        await service2._index_chunks_in_vector_store(
            file_id="file2",
            api_key="key2",
            chunks=chunks
        )

        # Should have created TWO separate retriever instances (different configs)
        assert mock_retriever_class.call_count == 2

    service1.metadata_store.close()
    service2.metadata_store.close()
    cleanup_metadata_store(test_db_path)


@pytest.mark.asyncio
async def test_delete_file_uses_cached_retriever(tmp_path):
    """Test that delete_file uses cached retriever"""
    from services.retriever_cache import get_retriever_cache
    from unittest.mock import patch, Mock, AsyncMock

    test_db_path = str(tmp_path / "test_delete_cache.db")

    from services.file_metadata.metadata_store import FileMetadataStore
    FileMetadataStore.reset_instance()

    config = {
        'embedding': {'provider': 'ollama'},
        'files': {'default_vector_store': 'chroma'},
        'internal_services': {
            'backend': {
                'type': 'sqlite',
                'sqlite': {
                    'database_path': test_db_path
                }
            }
        }
    }

    service = FileProcessingService(config)
    service.metadata_store = FileMetadataStore(config=config)

    # Clear cache
    cache = get_retriever_cache()
    cache.clear_cache()

    # Create a mock file in metadata store
    file_id = "test_file_123"
    await service.metadata_store.record_file_upload(
        file_id=file_id,
        api_key="test_api_key",
        filename="test.txt",
        mime_type="text/plain",
        file_size=100,
        storage_key="test_key",
        storage_type='vector'
    )
    # Update with collection name
    await service.metadata_store.update_processing_status(
        file_id=file_id,
        status="completed",
        collection_name="test_collection"
    )

    # Mock storage
    service.storage = Mock()
    service.storage.delete_file = AsyncMock(return_value=True)

    with patch('services.retriever_cache.FileVectorRetriever') as mock_retriever_class:
        mock_retriever = Mock()
        mock_retriever.initialized = False
        mock_retriever.initialize = AsyncMock()
        mock_retriever.delete_file_chunks = AsyncMock(return_value=True)
        mock_retriever_class.return_value = mock_retriever

        # Delete file multiple times (should use cached retriever)
        await service.delete_file(file_id, "test_api_key")

        # Recreate file for second deletion
        await service.metadata_store.record_file_upload(
            file_id="test_file_456",
            api_key="test_api_key",
            filename="test2.txt",
            mime_type="text/plain",
            file_size=100,
            storage_key="test_key2",
            storage_type='vector'
        )
        await service.metadata_store.update_processing_status(
            file_id="test_file_456",
            status="completed",
            collection_name="test_collection"
        )

        mock_retriever.initialized = True
        await service.delete_file("test_file_456", "test_api_key")

        # Should only create retriever once (cached)
        assert mock_retriever_class.call_count == 1
        assert mock_retriever.delete_file_chunks.call_count == 2

    service.metadata_store.close()
    cleanup_metadata_store(test_db_path)


@pytest.mark.asyncio
async def test_cache_stats_tracking(tmp_path):
    """Test that cache properly tracks statistics"""
    from services.retriever_cache import get_retriever_cache
    from unittest.mock import patch, Mock, AsyncMock

    test_db_path = str(tmp_path / "test_stats.db")

    from services.file_metadata.metadata_store import FileMetadataStore
    FileMetadataStore.reset_instance()

    cache = get_retriever_cache()
    cache.clear_cache()

    # Initially empty
    stats = cache.get_cache_stats()
    assert stats['cached_retrievers'] == 0

    config = {
        'embedding': {'provider': 'ollama'},
        'files': {'default_vector_store': 'chroma'},
        'internal_services': {
            'backend': {
                'type': 'sqlite',
                'sqlite': {
                    'database_path': test_db_path
                }
            }
        }
    }

    service = FileProcessingService(config)
    service.metadata_store = FileMetadataStore(config=config)

    with patch('services.retriever_cache.FileVectorRetriever') as mock_retriever_class:
        mock_retriever = Mock()
        mock_retriever.initialized = False
        mock_retriever.initialize = AsyncMock()
        mock_retriever.embeddings = Mock()
        mock_retriever.embeddings.get_dimensions = AsyncMock(return_value=768)
        mock_retriever.index_file_chunks = AsyncMock(return_value=True)
        mock_retriever_class.return_value = mock_retriever

        from services.file_processing.chunking import Chunk
        chunks = [
            Chunk(
                file_id="file1",
                text="Test",
                chunk_index=0,
                chunk_id="c1",
                metadata={}
            )
        ]

        # Use the cache
        await service._index_chunks_in_vector_store(
            file_id="file1",
            api_key="key1",
            chunks=chunks
        )

        # Check stats
        stats = cache.get_cache_stats()
        assert stats['cached_retrievers'] == 1
        assert len(stats['cache_keys']) == 1

    service.metadata_store.close()
    cleanup_metadata_store(test_db_path)


# ---------------------------------------------------------------------------
# _log_extraction_usage: new audit writes for STT/vision/OCR file extraction
# (previously these paths produced no audit record at all)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_log_extraction_usage_writes_audit_record_when_reported(tmp_path):
    from unittest.mock import AsyncMock, Mock

    config, test_db_path = create_test_config(tmp_path, db_name="test_extraction_usage.db")
    service = FileProcessingService(config)

    mock_pricing = Mock()
    mock_pricing.estimate_media.return_value = Mock(cost_usd=0.5, pricing_source="pattern")
    mock_audit = Mock()
    mock_audit.chat_events_enabled = True
    mock_audit.log_conversation = AsyncMock()

    service.app_state = Mock(audit_service=mock_audit, pricing_service=mock_pricing)

    await service._log_extraction_usage(
        api_key="key1", filename="scan.pdf", provider="mistral", model="mistral-ocr-latest",
        usage={"reported": True, "usage_unit": "pages", "usage_quantity": 3},
        call_type="document",
    )

    mock_audit.log_conversation.assert_awaited_once()
    kwargs = mock_audit.log_conversation.call_args.kwargs
    assert kwargs["provider"] == "mistral"
    assert kwargs["api_key"] == "key1"
    assert kwargs["usage"]["usage_unit"] == "pages"
    assert kwargs["usage"]["usage_quantity"] == 3
    assert kwargs["usage"]["cost_usd"] == 0.5
    mock_pricing.estimate_media.assert_called_once_with("mistral", "mistral-ocr-latest", "pages", 3)

    cleanup_metadata_store(test_db_path)


@pytest.mark.asyncio
async def test_log_extraction_usage_skips_when_not_reported(tmp_path):
    """A file-processing call that produced no usage (un-migrated provider,
    or the API call itself failed) must never write a fabricated audit row."""
    from unittest.mock import AsyncMock, Mock

    config, test_db_path = create_test_config(tmp_path, db_name="test_extraction_usage_skip.db")
    service = FileProcessingService(config)

    mock_audit = Mock()
    mock_audit.chat_events_enabled = True
    mock_audit.log_conversation = AsyncMock()
    service.app_state = Mock(audit_service=mock_audit, pricing_service=None)

    await service._log_extraction_usage(
        api_key="key1", filename="scan.pdf", provider="cohere", model="c4ai-vision",
        usage={}, call_type="document",
    )
    await service._log_extraction_usage(
        api_key="key1", filename="scan.pdf", provider="cohere", model="c4ai-vision",
        usage=None, call_type="document",
    )

    mock_audit.log_conversation.assert_not_awaited()

    cleanup_metadata_store(test_db_path)


@pytest.mark.asyncio
async def test_extract_audio_content_requests_verbose_json_for_usage_reporting(tmp_path):
    """Whisper-1 needs verbose_json to return an authoritative duration."""
    from unittest.mock import AsyncMock, Mock, patch

    config, test_db_path = create_test_config(tmp_path, db_name="test_stt_verbose.db")
    service = FileProcessingService(config)

    mock_audio_service = Mock()
    mock_audio_service.SUPPORTS_USAGE_REPORTING = True
    mock_audio_service.initialized = True
    mock_audio_service.stt_model = "whisper-1"

    async def fake_transcribe(audio, language, filename, mime_type, usage_sink=None, **kwargs):
        assert kwargs.get("response_format") == "verbose_json"
        if usage_sink is not None:
            usage_sink.update({"reported": True, "usage_unit": "audio_seconds", "usage_quantity": 12.5})
        return "hello world"

    mock_audio_service.transcribe = AsyncMock(side_effect=fake_transcribe)

    mock_audit = Mock()
    mock_audit.chat_events_enabled = True
    mock_audit.log_conversation = AsyncMock()
    service.app_state = Mock(audit_service=mock_audit, pricing_service=None)

    with patch.object(service, '_get_audio_provider_for_api_key', AsyncMock(return_value="openai")), \
         patch('ai_services.AIServiceFactory.create_service', return_value=mock_audio_service):
        text, metadata = await service._extract_audio_content(
            file_data=b"fake-audio-bytes", filename="clip.mp3", mime_type="audio/mpeg", api_key="key1",
        )

    assert text == "hello world"
    mock_audit.log_conversation.assert_awaited_once()
    kwargs = mock_audit.log_conversation.call_args.kwargs
    assert kwargs["usage"]["usage_unit"] == "audio_seconds"
    assert kwargs["usage"]["usage_quantity"] == 12.5

    cleanup_metadata_store(test_db_path)


@pytest.mark.asyncio
@pytest.mark.parametrize("stt_model", [
    "gpt-4o-mini-transcribe", "gpt-4o-mini-transcribe-api-ev3", "gpt-4o-transcribe",
])
async def test_extract_audio_content_uses_default_format_for_newer_openai_models(tmp_path, stt_model):
    from unittest.mock import AsyncMock, Mock, patch

    config, test_db_path = create_test_config(tmp_path, db_name="test_stt_default_format.db")
    service = FileProcessingService(config)

    mock_audio_service = Mock()
    mock_audio_service.SUPPORTS_USAGE_REPORTING = True
    mock_audio_service.initialized = True
    mock_audio_service.stt_model = stt_model
    mock_audio_service.transcribe = AsyncMock(return_value="hello world")

    mock_audit = Mock()
    mock_audit.chat_events_enabled = True
    mock_audit.log_conversation = AsyncMock()
    service.app_state = Mock(audit_service=mock_audit, pricing_service=None)

    with patch.object(service, '_get_audio_provider_for_api_key', AsyncMock(return_value="openai")), \
         patch('ai_services.AIServiceFactory.create_service', return_value=mock_audio_service):
        text, metadata = await service._extract_audio_content(
            file_data=b"fake-audio-bytes", filename="clip.mp3", mime_type="audio/mpeg", api_key="key1",
        )

    assert text == "hello world"
    assert metadata["transcribed_text"] == "hello world"
    kwargs = mock_audio_service.transcribe.call_args.kwargs
    assert "response_format" not in kwargs
    assert kwargs["usage_sink"] == {}
    mock_audit.log_conversation.assert_not_awaited()

    cleanup_metadata_store(test_db_path)


@pytest.mark.asyncio
async def test_log_extraction_usage_noop_without_app_state(tmp_path):
    """No app_state / no audit_service configured must never raise —
    audit is best-effort and must not block file processing."""
    config, test_db_path = create_test_config(tmp_path, db_name="test_extraction_usage_noapp.db")
    service = FileProcessingService(config)
    service.app_state = None

    await service._log_extraction_usage(
        api_key="key1", filename="scan.pdf", provider="mistral", model="mistral-ocr-latest",
        usage={"reported": True, "usage_unit": "pages", "usage_quantity": 3},
        call_type="document",
    )

    cleanup_metadata_store(test_db_path)


# ---------------------------------------------------------------------------
# Phase 1.2 (docs/roadmap/document-understanding-enhancements.md):
# persisting Docling table structure into chunk metadata.
# ---------------------------------------------------------------------------

def test_render_table_as_markdown_reconstructs_grid(tmp_path):
    config, test_db_path = create_test_config(tmp_path, db_name="test_render_table.db")
    service = FileProcessingService(config)

    cells = [
        {"row": 0, "col": 0, "text": "Name"},
        {"row": 0, "col": 1, "text": "Age"},
        {"row": 1, "col": 0, "text": "Alice"},
        {"row": 1, "col": 1, "text": "30"},
    ]
    markdown = service._render_table_as_markdown(cells, num_rows=2, num_cols=2)

    assert markdown == "| Name | Age |\n| --- | --- |\n| Alice | 30 |"
    cleanup_metadata_store(test_db_path)


def test_render_table_as_markdown_handles_missing_dimensions(tmp_path):
    config, test_db_path = create_test_config(tmp_path, db_name="test_render_table_empty.db")
    service = FileProcessingService(config)

    assert service._render_table_as_markdown([], num_rows=None, num_cols=None) == ''
    cleanup_metadata_store(test_db_path)


_NAME_AGE_TABLE = [{
    "table_index": 0,
    "num_rows": 3,
    "num_cols": 2,
    "cells": [
        {"row": 0, "col": 0, "text": "Name"},
        {"row": 0, "col": 1, "text": "Age"},
        {"row": 1, "col": 0, "text": "Alice"},
        {"row": 1, "col": 1, "text": "30"},
        {"row": 2, "col": 0, "text": "Bob"},
        {"row": 2, "col": 1, "text": "25"},
    ],
}]

_NAME_AGE_SINGLE_ROW_TABLE = [{
    "table_index": 0,
    "num_rows": 2,
    "num_cols": 2,
    "cells": [
        {"row": 0, "col": 0, "text": "Name"},
        {"row": 0, "col": 1, "text": "Age"},
        {"row": 1, "col": 0, "text": "Alice"},
        {"row": 1, "col": 1, "text": "30"},
    ],
}]


def test_strip_markdown_tables_removes_table_block_only(tmp_path):
    config, test_db_path = create_test_config(tmp_path, db_name="test_strip_table.db")
    service = FileProcessingService(config)

    text = (
        "# Report\n\n"
        "Some prose before the table.\n\n"
        "| Name | Age |\n| --- | --- |\n| Alice | 30 |\n| Bob | 25 |\n\n"
        "Some prose after the table.\n"
    )
    stripped = service._strip_markdown_tables(text, _NAME_AGE_TABLE)

    assert "| Name | Age |" not in stripped
    assert "Alice" not in stripped
    assert "Some prose before the table." in stripped
    assert "Some prose after the table." in stripped
    cleanup_metadata_store(test_db_path)


def test_strip_markdown_tables_leaves_fenced_code_block_tables_alone(tmp_path):
    """A table-shaped block inside a fenced code block is example/sample text,
    not something Docling parsed as a real table — stripping must not touch it,
    even when the document also has a real table outside the fence."""
    config, test_db_path = create_test_config(tmp_path, db_name="test_strip_table_fenced.db")
    service = FileProcessingService(config)

    text = (
        "# Report\n\n"
        "Here is an example of markdown table syntax:\n\n"
        "```\n| Example | Col |\n| --- | --- |\n| x | y |\n```\n\n"
        "The real extracted table:\n\n"
        "| Name | Age |\n| --- | --- |\n| Alice | 30 |\n"
    )
    stripped = service._strip_markdown_tables(text, _NAME_AGE_SINGLE_ROW_TABLE)

    # Fenced example table survives untouched.
    assert "| Example | Col |" in stripped
    assert "| x | y |" in stripped
    # The real table outside the fence is still stripped.
    assert "| Name | Age |" not in stripped
    assert "Alice" not in stripped
    cleanup_metadata_store(test_db_path)


def test_strip_markdown_tables_does_not_substring_match_similar_headers(tmp_path):
    """A header that merely *contains* an extracted table's header cells as
    substrings (e.g. 'UserName'/'AgeGroup' vs 'Name'/'Age') must not be treated
    as a match — matching requires the header cells to be exactly equal."""
    config, test_db_path = create_test_config(tmp_path, db_name="test_strip_table_similar_headers.db")
    service = FileProcessingService(config)

    text = (
        "# Report\n\n"
        "An unrelated table with superficially similar header text:\n\n"
        "| UserName | AgeGroup |\n| --- | --- |\n| alice123 | 30-40 |\n\n"
        "The real extracted table:\n\n"
        "| Name | Age |\n| --- | --- |\n| Alice | 30 |\n"
    )
    stripped = service._strip_markdown_tables(text, _NAME_AGE_SINGLE_ROW_TABLE)

    # Unrelated table with similar-but-not-equal headers survives.
    assert "| UserName | AgeGroup |" in stripped
    assert "alice123" in stripped
    # The real extracted table is stripped.
    assert "| Name | Age |" not in stripped
    assert "Alice" not in stripped
    cleanup_metadata_store(test_db_path)


def test_strip_markdown_tables_leaves_unrelated_unfenced_table_alone(tmp_path):
    """A table-shaped block outside any code fence that Docling did NOT report
    as an extracted table (header doesn't match any table's header cells) must
    survive stripping — only blocks matching an actual extracted table go."""
    config, test_db_path = create_test_config(tmp_path, db_name="test_strip_table_unrelated.db")
    service = FileProcessingService(config)

    text = (
        "# Report\n\n"
        "An unrelated markdown table Docling never parsed as a structured table:\n\n"
        "| Color | Code |\n| --- | --- |\n| Red | FF0000 |\n\n"
        "The real extracted table:\n\n"
        "| Name | Age |\n| --- | --- |\n| Alice | 30 |\n"
    )
    stripped = service._strip_markdown_tables(text, _NAME_AGE_SINGLE_ROW_TABLE)

    # Unrelated table-shaped block survives.
    assert "| Color | Code |" in stripped
    assert "Red" in stripped
    # The real extracted table is stripped.
    assert "| Name | Age |" not in stripped
    assert "Alice" not in stripped
    cleanup_metadata_store(test_db_path)


def test_strip_markdown_tables_matches_by_full_content_not_just_header(tmp_path):
    """Two unfenced tables sharing identical headers but different rows must
    not both be stripped when only one of them was actually extracted by
    Docling — matching must compare the full header+data grid, not just the
    header row, and each extracted table is consumed by at most one match."""
    config, test_db_path = create_test_config(tmp_path, db_name="test_strip_table_same_headers.db")
    service = FileProcessingService(config)

    text = (
        "# Report\n\n"
        "An unrelated table Docling never parsed, with the same headers:\n\n"
        "| Name | Age |\n| --- | --- |\n| Carol | 40 |\n\n"
        "The real extracted table:\n\n"
        "| Name | Age |\n| --- | --- |\n| Alice | 30 |\n"
    )
    stripped = service._strip_markdown_tables(text, _NAME_AGE_SINGLE_ROW_TABLE)

    # Unrelated table with the same headers but different rows survives.
    assert "Carol" in stripped
    assert "| Name | Age |\n| --- | --- |\n| Carol | 40 |" in stripped
    # Only the row-matching extracted table is stripped.
    assert "Alice" not in stripped
    cleanup_metadata_store(test_db_path)


def test_extract_tables_as_chunks_splits_vector_and_db_metadata(tmp_path):
    config, test_db_path = create_test_config(tmp_path, db_name="test_tables_as_chunks.db")
    service = FileProcessingService(config)

    tables = [
        {
            "table_index": 0,
            "page_number": 2,
            "page_range": None,
            "num_rows": 2,
            "num_cols": 2,
            "cells": [
                {"row": 0, "col": 0, "text": "Name"},
                {"row": 0, "col": 1, "text": "Age"},
                {"row": 1, "col": 0, "text": "Alice"},
                {"row": 1, "col": 1, "text": "30"},
            ],
        }
    ]

    chunks = service._extract_tables_as_chunks(tables, file_id="f1", start_index=3)

    assert len(chunks) == 1
    chunk = chunks[0]
    assert chunk.file_id == "f1"
    assert chunk.chunk_index == 3
    assert "Alice" in chunk.text

    # Vector-store-safe metadata: flat scalars only, no cell grid, and no
    # None values / integer lists (not every vector store backend accepts
    # them, e.g. Pinecone), so unknown/None fields are simply omitted.
    assert chunk.metadata == {
        "content_type": "table",
        "table_index": 0,
        "row_count": 2,
        "column_count": 2,
        "page_number": 2,
    }
    assert "cells" not in chunk.metadata
    assert "page_range" not in chunk.metadata

    # DB-only metadata carries the full cell grid and un-flattened page
    # attribution (including explicit None) alongside the same scalars.
    assert chunk.db_metadata["content_type"] == "table"
    assert chunk.db_metadata["page_number"] == 2
    assert chunk.db_metadata["page_range"] is None
    assert chunk.db_metadata["cells"] == tables[0]["cells"]

    cleanup_metadata_store(test_db_path)


def test_extract_tables_as_chunks_flattens_page_range_for_vector_metadata(tmp_path):
    config, test_db_path = create_test_config(tmp_path, db_name="test_tables_page_range.db")
    service = FileProcessingService(config)

    tables = [
        {
            "table_index": 0,
            "page_number": None,
            "page_range": [3, 5],
            "num_rows": 1,
            "num_cols": 1,
            "cells": [],
        }
    ]

    chunk = service._extract_tables_as_chunks(tables, file_id="f1", start_index=0)[0]

    # page_range (a list of ints) is never sent to the vector store as-is;
    # it's flattened into two scalar ints instead.
    assert "page_range" not in chunk.metadata
    assert "page_number" not in chunk.metadata
    assert chunk.metadata["page_range_start"] == 3
    assert chunk.metadata["page_range_end"] == 5

    assert chunk.db_metadata["page_range"] == [3, 5]
    assert chunk.db_metadata["page_number"] is None

    cleanup_metadata_store(test_db_path)


def test_extract_tables_as_chunks_indexes_sequentially_from_start_index(tmp_path):
    config, test_db_path = create_test_config(tmp_path, db_name="test_tables_as_chunks_multi.db")
    service = FileProcessingService(config)

    tables = [
        {"table_index": 0, "page_number": 1, "page_range": None, "num_rows": 1, "num_cols": 1, "cells": []},
        {"table_index": 1, "page_number": 2, "page_range": None, "num_rows": 1, "num_cols": 1, "cells": []},
    ]

    chunks = service._extract_tables_as_chunks(tables, file_id="f1", start_index=5)

    assert [c.chunk_index for c in chunks] == [5, 6]
    assert [c.metadata["table_index"] for c in chunks] == [0, 1]


def _make_chunk(text, content_type=None):
    from services.file_processing.chunking import Chunk
    metadata = {"content_type": content_type} if content_type else {}
    return Chunk(file_id="f1", text=text, chunk_index=0, chunk_id="c", metadata=metadata)


def test_assign_page_attribution_stamps_single_page_number(tmp_path):
    config, test_db_path = create_test_config(tmp_path, db_name="test_page_attr_single.db")
    service = FileProcessingService(config)

    text_for_pages = "Page one content. Page two content."
    page_segments = [
        {"start": 0, "end": 18, "page_numbers": [1]},
        {"start": 18, "end": 35, "page_numbers": [2]},
    ]
    chunk = _make_chunk("Page two content.")

    service._assign_page_attribution([chunk], text_for_pages, page_segments)

    assert chunk.metadata["page_number"] == 2
    assert "page_range_start" not in chunk.metadata
    cleanup_metadata_store(test_db_path)


def test_assign_page_attribution_stamps_page_range_for_spanning_chunk(tmp_path):
    config, test_db_path = create_test_config(tmp_path, db_name="test_page_attr_range.db")
    service = FileProcessingService(config)

    text_for_pages = "Page one content. Page two content."
    page_segments = [
        {"start": 0, "end": 18, "page_numbers": [1]},
        {"start": 18, "end": 35, "page_numbers": [2]},
    ]
    chunk = _make_chunk(text_for_pages)

    service._assign_page_attribution([chunk], text_for_pages, page_segments)

    assert chunk.metadata["page_range_start"] == 1
    assert chunk.metadata["page_range_end"] == 2
    assert "page_number" not in chunk.metadata
    cleanup_metadata_store(test_db_path)


def test_assign_page_attribution_leaves_table_chunks_untouched(tmp_path):
    config, test_db_path = create_test_config(tmp_path, db_name="test_page_attr_table.db")
    service = FileProcessingService(config)

    text_for_pages = "Some prose."
    page_segments = [{"start": 0, "end": len(text_for_pages), "page_numbers": [1]}]
    chunk = _make_chunk("| Name |\n| --- |\n", content_type="table")
    chunk.metadata["page_number"] = 7

    service._assign_page_attribution([chunk], text_for_pages, page_segments)

    assert chunk.metadata["page_number"] == 7
    cleanup_metadata_store(test_db_path)


def test_assign_page_attribution_matches_whitespace_collapsed_table_fallback_pieces(tmp_path):
    # Regression: when a table's header+separator alone already exceed
    # chunk_size, TableAwareChunker's word-level budget fallback joins the
    # table's own words with single spaces, collapsing the original newlines
    # between header/separator/row - an exact substring search against the
    # source text (which still has real newlines) then can't find the piece,
    # leaving it with no page attribution at all.
    from services.file_processing.chunking.table_aware_chunker import TableAwareChunker

    config, test_db_path = create_test_config(tmp_path, db_name="test_page_attr_table_fallback.db")
    service = FileProcessingService(config)

    header = "| " + " | ".join(f"Column{i}" for i in range(15)) + " |"
    separator = "| " + " | ".join(["---"] * 15) + " |"
    row = "| " + " | ".join(f"value{i}" for i in range(15)) + " |"
    table_text = f"{header}\n{separator}\n{row}"

    chunker = TableAwareChunker(chunk_size=30, min_characters_per_chunk=5)
    chunks = chunker.chunk_text(table_text, file_id="f1", metadata={})
    assert len(chunks) > 1
    assert all(c.metadata["table_structure_preserved"] is False for c in chunks)

    text_for_pages = f"Intro text on page 3.\n\n{table_text}\n\nMore text on page 5."
    table_start = text_for_pages.index(table_text)
    page_segments = [
        {"start": 0, "end": table_start, "page_numbers": [3]},
        {"start": table_start, "end": table_start + len(table_text), "page_numbers": [4]},
        {"start": table_start + len(table_text), "end": len(text_for_pages), "page_numbers": [5]},
    ]

    service._assign_page_attribution(chunks, text_for_pages, page_segments)

    assert all(c.metadata.get("page_number") == 4 for c in chunks)
    cleanup_metadata_store(test_db_path)


def test_assign_page_attribution_prefers_cursor_over_later_exact_duplicate(tmp_path):
    # Regression: an exact match against the whole document (the second
    # fallback step for ordinary chunks) could find a later, coincidentally
    # identical occurrence of a collapsed table piece before the
    # whitespace-tolerant match ever ran, misattributing the chunk to that
    # later page even though the real occurrence was right at the cursor.
    from services.file_processing.chunking.table_aware_chunker import TableAwareChunker

    config, test_db_path = create_test_config(tmp_path, db_name="test_page_attr_table_duplicate.db")
    service = FileProcessingService(config)

    header = "| " + " | ".join(f"Column{i}" for i in range(15)) + " |"
    separator = "| " + " | ".join(["---"] * 15) + " |"
    row = "| " + " | ".join(f"value{i}" for i in range(15)) + " |"
    table_text = f"{header}\n{separator}\n{row}"

    chunker = TableAwareChunker(chunk_size=30, min_characters_per_chunk=5)
    chunks = chunker.chunk_text(table_text, file_id="f1", metadata={})
    assert len(chunks) > 1
    assert all(c.metadata["table_structure_preserved"] is False for c in chunks)

    # The same table text appears twice: once on page 4 (where the chunks
    # actually came from) and again, verbatim, on page 5.
    text_for_pages = (
        f"Intro text on page 3.\n\n{table_text}\n\n"
        f"Separator text.\n\n{table_text}\n\nMore text on page 6."
    )
    first_start = text_for_pages.index(table_text)
    second_start = text_for_pages.index(table_text, first_start + len(table_text))
    page_segments = [
        {"start": 0, "end": first_start, "page_numbers": [3]},
        {"start": first_start, "end": first_start + len(table_text), "page_numbers": [4]},
        {"start": first_start + len(table_text), "end": second_start, "page_numbers": [4]},
        {"start": second_start, "end": second_start + len(table_text), "page_numbers": [5]},
        {"start": second_start + len(table_text), "end": len(text_for_pages), "page_numbers": [6]},
    ]

    service._assign_page_attribution(chunks, text_for_pages, page_segments)

    assert all(c.metadata.get("page_number") == 4 for c in chunks)
    cleanup_metadata_store(test_db_path)


def test_assign_page_attribution_leaves_unmatched_chunk_with_no_page_fields(tmp_path):
    config, test_db_path = create_test_config(tmp_path, db_name="test_page_attr_unmatched.db")
    service = FileProcessingService(config)

    text_for_pages = "Original document text."
    page_segments = [{"start": 0, "end": len(text_for_pages), "page_numbers": [1]}]
    chunk = _make_chunk("This text was never in the source document.")

    service._assign_page_attribution([chunk], text_for_pages, page_segments)

    assert "page_number" not in chunk.metadata
    assert "page_range_start" not in chunk.metadata
    cleanup_metadata_store(test_db_path)


def test_assign_page_attribution_advances_search_cursor_for_repeated_text(tmp_path):
    """Two chunks with identical text (e.g. a repeated header) must each be
    matched to their own occurrence in document order, not both to the first."""
    config, test_db_path = create_test_config(tmp_path, db_name="test_page_attr_repeat.db")
    service = FileProcessingService(config)

    text_for_pages = "Repeat.Page one middle.Repeat.Page two middle."
    page_segments = [
        {"start": 0, "end": 23, "page_numbers": [1]},
        {"start": 23, "end": len(text_for_pages), "page_numbers": [2]},
    ]
    first_chunk = _make_chunk("Repeat.")
    second_chunk = _make_chunk("Repeat.")

    service._assign_page_attribution([first_chunk, second_chunk], text_for_pages, page_segments)

    assert first_chunk.metadata["page_number"] == 1
    assert second_chunk.metadata["page_number"] == 2
    cleanup_metadata_store(test_db_path)


def test_mask_markdown_tables_preserves_offsets_and_blocks_matching(tmp_path):
    config, test_db_path = create_test_config(tmp_path, db_name="test_mask_tables.db")
    service = FileProcessingService(config)

    text = (
        "Before.\n\n"
        "| Name | Age |\n| --- | --- |\n| Alice | 30 |\n| Bob | 25 |\n\n"
        "After."
    )
    masked = service._mask_markdown_tables_for_page_matching(text, _NAME_AGE_TABLE)

    assert len(masked) == len(text)
    assert "Alice" not in masked
    assert "Name" not in masked
    assert masked.startswith("Before.\n\n")
    assert masked.endswith("\nAfter.")
    cleanup_metadata_store(test_db_path)


def test_assign_page_attribution_does_not_match_prose_to_masked_table_text(tmp_path):
    """A table pulled from an earlier page must not let an identical-looking
    prose chunk on a later page inherit the table's page via text matching."""
    config, test_db_path = create_test_config(tmp_path, db_name="test_page_attr_masked_table.db")
    service = FileProcessingService(config)

    table_block = "| Name | Age |\n| --- | --- |\n| Alice | 30 |\n| Bob | 25 |\n"
    raw_text = f"Page one has a table.\n\n{table_block}\n\nAlice later became the manager."
    tables = _NAME_AGE_TABLE

    masked_text_for_pages = service._mask_markdown_tables_for_page_matching(raw_text, tables)
    page_one_end = raw_text.index(table_block) + len(table_block)
    page_segments = [
        {"start": 0, "end": page_one_end, "page_numbers": [1]},
        {"start": page_one_end, "end": len(raw_text), "page_numbers": [2]},
    ]

    prose_chunk = _make_chunk("Alice later became the manager.")

    service._assign_page_attribution([prose_chunk], masked_text_for_pages, page_segments)

    assert prose_chunk.metadata["page_number"] == 2
    cleanup_metadata_store(test_db_path)


# ---------------------------------------------------------------------------
# Regression tests for two bugs introduced (and fixed) by a /simplify pass:
# docs/roadmap/file-processing-service-simplification.md
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_init_chunker_handles_null_chunking_options(tmp_path):
    """An explicit YAML null for files.chunking_options (e.g. `chunking_options:`
    with no value) must not crash chunker construction for strategies that
    don't use chunking_options, such as 'fixed'."""
    config, test_db_path = create_test_config(
        tmp_path,
        db_name="test_null_chunking_options.db",
        chunking_strategy='fixed',
        chunk_size=100,
        chunk_overlap=20,
        files={'chunking_options': None},
    )

    from services.file_metadata.metadata_store import FileMetadataStore
    FileMetadataStore.reset_instance()

    service = FileProcessingService(config)
    service.metadata_store = FileMetadataStore(config=config)

    assert isinstance(service.chunker, FixedSizeChunker)

    service.metadata_store.close()
    cleanup_metadata_store(test_db_path)


@pytest.mark.asyncio
async def test_init_chunker_falls_back_to_fixed_for_non_string_strategy(tmp_path):
    """A malformed config (e.g. a YAML list/mapping for chunking_strategy)
    must still fall back to the fixed chunker, matching the old if/elif
    chain's behavior, instead of raising from an unhashable dict lookup -
    a startup error here disables file processing entirely."""
    config, test_db_path = create_test_config(
        tmp_path,
        db_name="test_non_string_chunking_strategy.db",
        chunking_strategy=['fixed'],
        chunk_size=100,
        chunk_overlap=20,
    )

    from services.file_metadata.metadata_store import FileMetadataStore
    FileMetadataStore.reset_instance()

    service = FileProcessingService(config)
    service.metadata_store = FileMetadataStore(config=config)

    assert isinstance(service.chunker, FixedSizeChunker)

    service.metadata_store.close()
    cleanup_metadata_store(test_db_path)


class _RacyProcessor(FileProcessor):
    """A fake processor that mimics a processor like Docling: it stashes
    per-extraction results (tables/page segments) on shared instance
    attributes, written during extract_text and read back by the caller
    after extract_metadata returns."""

    def __init__(self, events: list[str]):
        super().__init__()
        self._events = events
        self._last_tables = None
        self._last_page_segments = None

    def supports_mime_type(self, mime_type: str) -> bool:
        return mime_type == "application/x-racy-test"

    async def extract_text(self, file_data: bytes, filename: str | None = None) -> str:
        marker = file_data.decode()
        self._events.append(f"text_start:{marker}")
        self._last_tables = [{"marker": marker}]
        await asyncio.sleep(0.02)
        self._events.append(f"text_end:{marker}")
        return f"text-{marker}"

    async def extract_metadata(self, file_data: bytes, filename: str | None = None) -> dict:
        marker = file_data.decode()
        self._events.append(f"metadata_start:{marker}")
        await asyncio.sleep(0.02)
        self._last_page_segments = [{"marker": marker}]
        self._events.append(f"metadata_end:{marker}")
        return {"marker": marker}


@pytest.mark.asyncio
async def test_extract_content_runs_text_then_metadata_sequentially(processing_service):
    """extract_text and extract_metadata must not run concurrently via
    asyncio.gather: a processor that stashes per-call results on shared
    instance attributes (_last_tables/_last_page_segments) between the two
    calls would otherwise let a second in-flight extraction clobber the
    first's results before they're read back."""
    events: list[str] = []
    processor = _RacyProcessor(events)
    processing_service.processor_registry.register(processor)

    text, metadata, tables, page_segments = await processing_service._extract_content(
        file_data=b"A",
        filename="racy.bin",
        mime_type="application/x-racy-test",
        api_key="test_api_key",
    )

    assert text == "text-A"
    assert metadata == {"marker": "A"}
    assert tables == [{"marker": "A"}]
    assert page_segments == [{"marker": "A"}]
    # extract_text must fully complete before extract_metadata starts
    assert events == ["text_start:A", "text_end:A", "metadata_start:A", "metadata_end:A"]
