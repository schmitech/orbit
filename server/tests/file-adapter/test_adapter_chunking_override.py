"""
Tests that chunking settings in an adapter's `config:` block override the global
`files.default_*` settings for files uploaded through that adapter.

The config is shaped as in production: one service built from the global config,
with adapter settings reachable only through the adapter manager.
"""

import asyncio
import sys
import threading
from pathlib import Path

import pytest
import pytest_asyncio

SCRIPT_DIR = Path(__file__).parent.absolute()
SERVER_DIR = SCRIPT_DIR.parent.parent
sys.path.append(str(SERVER_DIR))

from services.file_metadata.metadata_store import FileMetadataStore
from services.file_processing.chunking import FixedSizeChunker, RecursiveChunker, SemanticChunker, TableAwareChunker
from services.file_processing.file_processing_service import FileProcessingService

ADAPTERS = {
    'fixed': {'config': {'chunking_strategy': 'fixed', 'chunk_size': 50, 'chunk_overlap': 10}},
    'semantic': {'config': {'chunking_strategy': 'semantic', 'chunk_size': 3, 'chunk_overlap': 1}},
    'table': {'config': {'chunking_strategy': 'table_aware', 'chunk_size': 60}},
    'size-only': {'config': {'chunk_size': 300}},
    'falsy': {'config': {'chunking_strategy': 'fixed', 'chunk_overlap': 0, 'use_tokens': False}},
    'options': {'config': {'chunking_options': {'min_characters_per_chunk': 5}}},
    'nulls': {'config': {'chunking_strategy': None, 'chunk_size': None}},
    'unset': {'config': {'max_results': 5}},
    'null-config': {'config': None},
    'invalid': {'config': {'chunking_strategy': 'fixed', 'chunk_size': 50, 'chunk_overlap': 50}},
}
TEXT = b"The quick brown fox jumps over the lazy dog near the river. " * 10
UPLOAD = (TEXT, "doc.txt", "text/plain")


class _AdapterManager:
    def __init__(self):
        self.configs = dict(ADAPTERS)

    def get_adapter_config(self, name):
        return self.configs.get(name)


class _ApiKeyService:
    """Each API key is named after its adapter; 'restricted' needs a caller identity."""

    async def get_adapter_for_api_key(self, api_key, adapter_manager, current_user_id=None, current_user_email=None):
        if api_key == 'restricted':
            if (current_user_id, current_user_email) != ('user-1', 'user@example.com'):
                raise PermissionError("not allowed")
            return 'fixed', None
        return api_key, None


class _AppState:
    def __init__(self):
        self.adapter_manager = _AdapterManager()
        self.api_key_service = _ApiKeyService()


@pytest_asyncio.fixture
async def service(tmp_path, monkeypatch):
    config = {
        'storage_root': str(tmp_path / "uploads"),
        'files': {
            'default_chunking_strategy': 'recursive',
            'default_chunk_size': 2048,
            'default_chunk_overlap': 200,
            'use_tokens': True,
            'chunking_options': {'min_characters_per_chunk': 24},
        },
        'internal_services': {
            'backend': {'type': 'sqlite', 'sqlite': {'database_path': str(tmp_path / "chunking.db")}},
        },
    }
    FileMetadataStore.reset_instance()
    svc = FileProcessingService(config, app_state=_AppState())

    async def _no_index(*args, **kwargs):
        return None

    monkeypatch.setattr(svc, '_index_chunks_in_vector_store', _no_index)
    yield svc
    svc.metadata_store.close()
    FileMetadataStore.reset_instance()


@pytest.mark.asyncio
@pytest.mark.parametrize("adapter, chunker_cls, size, overlap", [
    ('fixed', FixedSizeChunker, 50, 10),
    ('semantic', SemanticChunker, 3, 1),
])
async def test_adapter_settings_override_global(service, adapter, chunker_cls, size, overlap):
    chunker = await service._get_chunker_for_api_key(adapter)
    assert type(chunker) is chunker_cls
    assert (chunker.chunk_size, chunker.overlap) == (size, overlap)


@pytest.mark.asyncio
async def test_unset_keys_inherit_global_values(service):
    chunker = await service._get_chunker_for_api_key('size-only')
    assert type(chunker) is RecursiveChunker
    assert chunker.chunk_size == 300
    assert chunker.min_characters_per_chunk == 24


@pytest.mark.asyncio
async def test_zero_and_false_are_valid_overrides(service):
    chunker = await service._get_chunker_for_api_key('falsy')
    assert chunker.overlap == 0
    assert chunker.use_tokens is False
    assert chunker.chunk_size == 2048


@pytest.mark.asyncio
async def test_chunking_options_override(service):
    chunker = await service._get_chunker_for_api_key('options')
    assert chunker.min_characters_per_chunk == 5


@pytest.mark.asyncio
async def test_partial_chunking_options_keep_other_global_options(service):
    service.config['files']['chunking_options'] = {'similarity_window': 7, 'threshold': 0.8}
    service.app_state.adapter_manager.configs['partial'] = {
        'config': {'chunking_strategy': 'semantic', 'chunk_size': 3, 'chunk_overlap': 1, 'chunking_options': {'threshold': 0.5}}
    }

    chunker = await service._get_chunker_for_api_key('partial')
    assert chunker.threshold == 0.5
    assert chunker.similarity_window == 7
    assert service.config['files']['chunking_options']['threshold'] == 0.8


@pytest.fixture
def slow_init(service, monkeypatch):
    """Hold chunker construction until `release` is set, recording each call."""
    original, calls, release = service._init_chunker, [], threading.Event()

    def _init(overrides=None):
        calls.append(overrides)
        assert release.wait(5)
        return original(overrides)

    monkeypatch.setattr(service, '_init_chunker', _init)
    yield calls, release
    release.set()


@pytest.mark.asyncio
async def test_concurrent_uploads_share_one_chunker_initialization(service, slow_init):
    calls, release = slow_init
    lookups = [asyncio.create_task(service._get_chunker_for_api_key('fixed')) for _ in range(5)]
    await asyncio.sleep(0.05)  # All five reach the cache before the first build ends
    release.set()
    chunkers = await asyncio.gather(*lookups)

    assert len(calls) == 1
    assert all(c is chunkers[0] for c in chunkers)


@pytest.mark.asyncio
async def test_cancelled_upload_does_not_restart_chunker_initialization(service, slow_init):
    calls, release = slow_init
    first = asyncio.create_task(service._get_chunker_for_api_key('fixed'))
    await asyncio.sleep(0.05)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first

    second = asyncio.create_task(service._get_chunker_for_api_key('fixed'))
    await asyncio.sleep(0.05)
    release.set()
    assert (await second).chunk_size == 50
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_failed_chunker_initialization_is_retried(service, monkeypatch):
    original, calls = service._init_chunker, []

    def _fail_once(overrides=None):
        calls.append(overrides)
        if len(calls) == 1:
            raise RuntimeError("transient")
        return original(overrides)

    monkeypatch.setattr(service, '_init_chunker', _fail_once)
    with pytest.raises(RuntimeError):
        await service._get_chunker_for_api_key('fixed')
    assert (await service._get_chunker_for_api_key('fixed')).chunk_size == 50


@pytest.mark.asyncio
@pytest.mark.parametrize("adapter", ['nulls', 'unset', 'null-config', 'unknown-adapter'])
async def test_global_chunker_used_without_overrides(service, adapter):
    assert await service._get_chunker_for_api_key(adapter) is service.chunker


@pytest.mark.asyncio
async def test_chunker_is_reused_until_adapter_config_changes(service):
    first = await service._get_chunker_for_api_key('fixed')
    assert await service._get_chunker_for_api_key('fixed') is first

    # As after an adapter reload from the admin panel
    service.app_state.adapter_manager.configs['fixed'] = {'config': {'chunking_strategy': 'fixed', 'chunk_size': 80, 'chunk_overlap': 5}}
    assert (await service._get_chunker_for_api_key('fixed')).chunk_size == 80


@pytest.mark.asyncio
async def test_process_file_chunks_with_adapter_settings(service):
    fixed = await service.process_file(*UPLOAD, 'fixed')
    default = await service.process_file(*UPLOAD, 'unset')

    assert max(len(c.text) for c in fixed['chunks']) == 50
    assert default['chunk_count'] == 1


@pytest.mark.asyncio
async def test_background_processing_chunks_with_adapter_settings(service):
    """Also covers a restricted key, whose adapter resolves only with the caller's identity."""
    identity = {'current_user_id': 'user-1', 'current_user_email': 'user@example.com'}
    counts = {}
    for key in ('restricted', 'unset'):
        file_id = await service.quick_upload(*UPLOAD, key, **identity)
        await service.process_file_content(file_id, *UPLOAD, key, **identity)
        info = await service.metadata_store.get_file_info(file_id)
        assert info['processing_status'] == 'completed'
        counts[key] = info['chunk_count']

    assert counts['unset'] == 1
    assert counts['restricted'] == 15  # 600 characters, advancing 40 at a time


@pytest.mark.asyncio
async def test_invalid_adapter_settings_fail_the_file_with_the_reason(service):
    file_id = await service.quick_upload(*UPLOAD, 'invalid')
    await service.process_file_content(file_id, *UPLOAD, 'invalid')

    info = await service.metadata_store.get_file_info(file_id)
    assert info['processing_status'] == 'failed'
    assert 'smaller than chunk_size' in info['metadata']['error']


@pytest.mark.asyncio
@pytest.mark.parametrize("background", [False, True])
async def test_tables_are_split_with_the_adapter_chunker(service, monkeypatch, background):
    rows = [["Name", "City"]] + [[f"Person {i}", f"City {i}"] for i in range(12)]
    table = {
        'table_index': 0, 'num_rows': len(rows), 'num_cols': 2,
        'cells': [{'row': r, 'col': c, 'text': text} for r, row in enumerate(rows) for c, text in enumerate(row)],
    }

    async def _extract(*args, **kwargs):
        return "Intro.", {}, [table], []

    monkeypatch.setattr(service, '_extract_content', _extract)

    async def table_chunks(key):
        if background:
            file_id = await service.quick_upload(*UPLOAD, key)
            await service.process_file_content(file_id, *UPLOAD, key)
            return (await service.metadata_store.get_file_info(file_id))['chunk_count'] - 1
        result = await service.process_file(*UPLOAD, key)
        return sum(c.metadata.get('content_type') == 'table' for c in result['chunks'])

    assert type(await service._get_chunker_for_api_key('table')) is TableAwareChunker
    assert await table_chunks('table') > 1
    assert await table_chunks('unset') == 1
