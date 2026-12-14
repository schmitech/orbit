"""
Reranking only changes document order: DocumentRerankingStep reformats context with
the same shared formatter, the same adapter capabilities and the same source
truncation total that ContextRetrievalStep used.

See docs/roadmap/complete/reranker-context-formatting-parity.md.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest
from adapters.capabilities import (
    AdapterCapabilities,
    AdapterCapabilityRegistry,
    FormattingStyle,
    RetrievalBehavior,
)
from inference.pipeline.base import ProcessingContext
from inference.pipeline.steps._context_formatting import get_truncation_info
from inference.pipeline.steps.context_retrieval import ContextRetrievalStep
from inference.pipeline.steps.document_reranking import DocumentRerankingStep

INTENT = 'orders-intent'   # intent-SQL adapter (STANDARD)
SKILL = 'pdf-generator'    # skill adapter (CLEAN)
FILES = 'chat-with-files'  # file adapter (CLEAN)


def _registry(**extra):
    registry = AdapterCapabilityRegistry()
    registry.register(INTENT, AdapterCapabilities(retrieval_behavior=RetrievalBehavior.ALWAYS))
    registry.register(SKILL, AdapterCapabilities(formatting_style=FormattingStyle.CLEAN))
    registry.register(FILES, AdapterCapabilities(formatting_style=FormattingStyle.CLEAN))
    for name, capabilities in extra.items():
        registry.register(name, capabilities)
    return registry


def _reranker(registry, reranked_indices):
    """A reranker step whose service returns the given original indices, best first."""
    step = DocumentRerankingStep(MagicMock())
    step._capability_registry = registry
    service = MagicMock()
    service.rerank_tracked = AsyncMock(
        return_value=[{'index': i, 'score': 0.9 - n * 0.1} for n, i in enumerate(reranked_indices)]
    )
    step._get_reranker_service = AsyncMock(return_value=service)
    step._get_top_n_config = MagicMock(return_value=None)
    return step


def _retrieved(adapter_name, docs, formatting_adapter_name, formatted="original formatted context"):
    """Context as ContextRetrievalStep leaves it."""
    context = ProcessingContext(message="q", adapter_name=adapter_name)
    context.retrieved_docs = docs
    context.formatted_context = formatted
    context.formatting_adapter_name = formatting_adapter_name
    context.truncation_info = get_truncation_info(docs)
    return context


def _bundle(rows=50, total=200, legacy=False):
    """An intent-SQL bundle: many result rows packed into one document."""
    metadata = {
        'source': 'intent', 'template_id': 'orders_by_city',
        'result_count': rows, 'total_available': total, 'truncated': rows < total,
    }
    if not legacy:
        metadata['bundled_row_count'] = rows
    return {'content': f'{rows} order rows', 'metadata': metadata, 'confidence': 0.8}


def _batch_docs(returned=10, total=40):
    """Document-per-result retriever output: batch size repeated on every document."""
    return [
        {
            'content': f'row {i}',
            'metadata': {
                'source': 'products', 'result_count': returned,
                'total_available': total, 'truncated': returned < total,
            },
            'confidence': 0.5,
        }
        for i in range(returned)
    ]


def _side_by_side(docs, adapter, label):
    """Tag documents the way IntentCompositeRetriever._merge_side_by_side does."""
    return [
        {**d, 'metadata': {**d['metadata'], 'cross_adapter_source': {'adapter': adapter, 'label': label}}}
        for d in docs
    ]


AUDIO_DOC = {
    'content': 'The stale smell of old beer lingers.',
    'metadata': {'chunk_id': 'f1_chunk_0', 'file_id': 'f1', 'chunk_index': 0},
    'file_metadata': {'file_id': 'f1', 'chunk_metadata': {'filename': 'harvard.wav'}},
}


# --- Adapter selection -------------------------------------------------------

@pytest.mark.asyncio
async def test_threaded_skill_reranks_with_original_adapter_format():
    context = _retrieved(SKILL, [_bundle(rows=5, total=5)], formatting_adapter_name=INTENT)

    await _reranker(_registry(), [0]).process(context)

    assert context.formatted_context.startswith("## [1] intent (relevance: 0.90)")
    assert "Content extracted from" not in context.formatted_context


def _thread_step(capabilities_by_adapter, dataset, retriever_docs=None):
    step = ContextRetrievalStep.__new__(ContextRetrievalStep)
    thread_service = MagicMock()
    thread_service.get_thread_dataset = AsyncMock(return_value=dataset)
    thread_service.get_thread = AsyncMock(return_value=None)
    retriever = MagicMock()
    retriever.get_relevant_context = AsyncMock(return_value=retriever_docs or [])
    adapter_manager = MagicMock()
    adapter_manager.get_adapter = AsyncMock(return_value=retriever)
    services = {'thread_service': thread_service, 'adapter_manager': adapter_manager}
    step.container = MagicMock()
    step.container.has.side_effect = lambda key: key in services
    step.container.get.side_effect = lambda key: services.get(key, MagicMock())
    step._get_capabilities = MagicMock(side_effect=lambda name: capabilities_by_adapter.get(name))
    return step


def _threaded_context():
    return ProcessingContext(
        message="make a pdf of that", adapter_name=SKILL,
        original_adapter_name=INTENT, thread_id="thread-1",
    )


@pytest.mark.asyncio
async def test_thread_path_records_original_adapter():
    step = _thread_step(
        {SKILL: AdapterCapabilities(formatting_style=FormattingStyle.CLEAN), INTENT: AdapterCapabilities()},
        dataset=("query context", [_bundle()]),
    )

    context = await step.process(_threaded_context())

    assert context.formatting_adapter_name == INTENT
    assert (context.truncation_info['shown'], context.truncation_info['total']) == (50, 200)


@pytest.mark.asyncio
async def test_expired_thread_dataset_records_normally_resolved_adapter():
    # The dataset expired, so retrieval falls back to normal retrieval, which
    # resolves the skill adapter itself (it retrieves): not original_adapter_name.
    skill_capabilities = AdapterCapabilities(
        retrieval_behavior=RetrievalBehavior.ALWAYS, formatting_style=FormattingStyle.CLEAN,
    )
    step = _thread_step(
        {SKILL: skill_capabilities, INTENT: AdapterCapabilities()},
        dataset=None,
        retriever_docs=[AUDIO_DOC],
    )

    context = await step.process(_threaded_context())

    assert context.formatting_adapter_name == SKILL
    assert "Content extracted from [harvard.wav]" in context.formatted_context


# --- Truncation notice -------------------------------------------------------

@pytest.mark.asyncio
async def test_bundled_truncation_notice_survives_reranking():
    context = _retrieved(INTENT, [_bundle()], formatting_adapter_name=INTENT)

    await _reranker(_registry(), [0]).process(context)

    assert "Showing 50 of 200" in context.formatted_context


@pytest.mark.asyncio
async def test_bundled_notice_when_bundle_is_not_first_or_others_are_dropped():
    plain = {'content': 'note', 'metadata': {'source': 'notes'}, 'confidence': 0.9}
    docs = [plain, _bundle()]

    moved = _retrieved(INTENT, docs, formatting_adapter_name=INTENT)
    await _reranker(_registry(), [0, 1]).process(moved)
    assert "Showing 51 of 200" in moved.formatted_context

    dropped = _retrieved(INTENT, docs, formatting_adapter_name=INTENT)
    await _reranker(_registry(), [1]).process(dropped)
    assert "Showing 50 of 200" in dropped.formatted_context


@pytest.mark.asyncio
async def test_repeated_batch_count_counts_one_per_document():
    context = _retrieved(INTENT, _batch_docs(returned=10, total=40), formatting_adapter_name=INTENT)

    await _reranker(_registry(), [4, 0, 7]).process(context)

    assert "Showing 3 of 40" in context.formatted_context
    assert "Showing 30 of 40" not in context.formatted_context


@pytest.mark.asyncio
async def test_legacy_thread_bundle_without_bundled_row_count_shows_50_of_200():
    step = _thread_step(
        {SKILL: AdapterCapabilities(formatting_style=FormattingStyle.CLEAN), INTENT: AdapterCapabilities()},
        dataset=("query context", [_bundle(legacy=True)]),
    )
    context = await step.process(_threaded_context())
    assert "Showing 50 of 200" in context.formatted_context

    await _reranker(_registry(), [0]).process(context)

    assert "Showing 50 of 200" in context.formatted_context


@pytest.mark.asyncio
async def test_legacy_thread_batch_docs_are_not_normalized():
    step = _thread_step(
        {SKILL: AdapterCapabilities(formatting_style=FormattingStyle.CLEAN), INTENT: AdapterCapabilities()},
        dataset=("query context", _batch_docs(returned=10, total=40)),
    )

    context = await step.process(_threaded_context())

    assert all('bundled_row_count' not in d['metadata'] for d in context.retrieved_docs)
    assert "Showing 10 of 40" in context.formatted_context


def _composite_docs():
    """Side-by-side composite: billing returns 10 of 40 rows, SLA returns all 30 (one bundle)."""
    billing = _side_by_side(_batch_docs(returned=10, total=40), 'billing-intent', 'Billing')
    sla = _side_by_side([_bundle(rows=30, total=30)], 'sla-intent', 'SLA')
    return billing + sla  # SLA bundle is index 10


@pytest.mark.asyncio
async def test_side_by_side_counts_each_child_against_its_own_total():
    context = _retrieved(INTENT, _composite_docs(), formatting_adapter_name=INTENT)

    await _reranker(_registry(), list(range(11))).process(context)

    assert "Showing 10 of 40 total results from Billing" in context.formatted_context
    assert "SLA. Results have been truncated" not in context.formatted_context


@pytest.mark.asyncio
async def test_side_by_side_child_dropped_by_reranking_loses_its_notice():
    context = _retrieved(INTENT, _composite_docs(), formatting_adapter_name=INTENT)

    await _reranker(_registry(), [10]).process(context)  # keep only SLA

    assert "NOTE: Showing" not in context.formatted_context


@pytest.mark.asyncio
async def test_side_by_side_reports_each_truncated_child():
    billing = _side_by_side(_batch_docs(returned=10, total=40), 'billing-intent', 'Billing')
    sla = _side_by_side([_bundle(rows=50, total=200)], 'sla-intent', 'SLA')
    context = _retrieved(INTENT, billing + sla, formatting_adapter_name=INTENT)

    await _reranker(_registry(), [10, 3, 5]).process(context)

    assert "Showing 2 of 40 total results from Billing" in context.formatted_context
    assert "Showing 50 of 200 total results from SLA" in context.formatted_context


@pytest.mark.asyncio
async def test_thread_cache_with_non_string_source_is_used_not_bypassed():
    cached = [{'content': 'custom row', 'metadata': {'source': ['crm', 'erp'], 'template_id': 't1', 'result_count': 3}}]
    step = _thread_step(
        {SKILL: AdapterCapabilities(formatting_style=FormattingStyle.CLEAN), INTENT: AdapterCapabilities()},
        dataset=("query context", cached),
    )

    context = await step.process(_threaded_context())

    assert context.error is None
    assert context.formatting_adapter_name == INTENT  # cached dataset used, no fresh retrieval
    assert context.retrieved_docs == cached
    assert 'custom row' in context.formatted_context


# --- Custom formatter and token budget ---------------------------------------

@pytest.mark.asyncio
async def test_custom_formatter_output_survives_reranking():
    custom = AdapterCapabilities(
        custom_format_context=lambda docs, info: "CUSTOM:" + "|".join(d['content'] for d in docs),
    )
    docs = [{'content': 'a'}, {'content': 'b'}]
    context = _retrieved('custom', docs, formatting_adapter_name='custom')

    await _reranker(_registry(custom=custom), [1, 0]).process(context)

    assert context.formatted_context == "CUSTOM:b|a"


@pytest.mark.asyncio
async def test_failing_custom_formatter_keeps_docs_and_text_matched():
    def explode(docs, info):
        raise ValueError("boom")

    docs = [{'content': 'a'}, {'content': 'b'}]
    context = _retrieved(
        'custom', list(docs), formatting_adapter_name='custom', formatted="a then b",
    )

    await _reranker(_registry(custom=AdapterCapabilities(custom_format_context=explode)), [1, 0]).process(context)

    assert [d['content'] for d in context.retrieved_docs] == ['a', 'b']
    assert context.formatted_context == "a then b"


@pytest.mark.asyncio
async def test_token_budget_applies_after_reranking():
    capped = AdapterCapabilities(context_max_tokens=30)
    docs = [{'content': f'doc{i} ' + 'x' * 80, 'metadata': {'source': f's{i}'}} for i in range(3)]
    context = _retrieved('capped', docs, formatting_adapter_name='capped')

    await _reranker(_registry(capped=capped), [2, 1, 0]).process(context)

    # Best effort: the top reranked document is kept even though it alone exceeds the budget.
    assert 'doc2' in context.formatted_context
    assert 'doc1' not in context.formatted_context
    assert 'doc0' not in context.formatted_context


@pytest.mark.asyncio
async def test_custom_formatter_output_is_not_token_capped():
    custom = AdapterCapabilities(context_max_tokens=1, custom_format_context=lambda docs, info: "y" * 400)
    context = _retrieved('custom', [{'content': 'a'}], formatting_adapter_name='custom')

    await _reranker(_registry(custom=custom), [0]).process(context)

    assert context.formatted_context == "y" * 400


# --- CLEAN provenance --------------------------------------------------------

@pytest.mark.asyncio
async def test_reranked_upload_keeps_file_label():
    context = _retrieved(FILES, [AUDIO_DOC], formatting_adapter_name=FILES)

    await _reranker(_registry(), [0]).process(context)

    assert context.formatted_context.startswith("## Content extracted from [harvard.wav]:")


@pytest.mark.asyncio
async def test_reranked_clean_non_file_content_has_no_upload_label():
    rows = [{'content': 'order_id: 42'}, {'content': 'order_id: 43'}]
    context = _retrieved(SKILL, rows, formatting_adapter_name=SKILL)

    await _reranker(_registry(), [1, 0]).process(context)

    assert context.formatted_context == "order_id: 43\n\norder_id: 42"
