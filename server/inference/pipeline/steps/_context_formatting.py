"""
Shared formatting of retrieved documents into the LLM context string.

Used by ContextRetrievalStep and DocumentRerankingStep so that reranking only
changes document order, never how the context is formatted.
"""

from __future__ import annotations

import logging
from typing import Any

from adapters.capabilities import AdapterCapabilities, FormattingStyle

logger = logging.getLogger(__name__)

NO_CONTEXT = "No relevant information found."

# Intent bundle sources that wrote truncation metadata before bundled_row_count
# existed. Only intent_sql_base writes total_available today; other intent
# retrievers (mongodb, elasticsearch, ...) never produce a truncation notice,
# so their legacy bundles safely count as one row.
_LEGACY_TRUNCATION_BUNDLE_SOURCES = frozenset({'intent', 'intent_http', 'intent_agent', 'intent_agent_http'})


def _is_count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def has_file_provenance(doc: dict[str, Any]) -> bool:
    """Whether a document is a chunk of an uploaded file (set by FileVectorRetriever)."""
    return bool(doc.get('file_metadata') or (doc.get('metadata') or {}).get('file_id'))


def document_row_count(doc: dict[str, Any]) -> int:
    """
    Result rows a document represents: its explicit bundled_row_count, else 1.

    metadata.result_count is deliberately not used: document-per-result retrievers
    (SQL, vector) repeat the whole batch size on every document.
    """
    bundled = (doc.get('metadata') or {}).get('bundled_row_count')
    return bundled if _is_count(bundled) else 1


def _source_of(doc: dict[str, Any]) -> tuple[str | None, str | None]:
    """
    (key, label) of the retrieval source a document came from.

    Side-by-side composite results keep each child adapter's own truncation
    metadata, so each child is a separate source; anything else is one source (None).
    """
    cross = (doc.get('metadata') or {}).get('cross_adapter_source')
    if isinstance(cross, dict) and isinstance(cross.get('adapter'), str):
        return cross['adapter'], cross.get('label') or cross['adapter']
    return None, None


def _rows_by_source(docs: list[dict[str, Any]]) -> dict[str | None, int]:
    rows: dict[str | None, int] = {}
    for doc in docs:
        key, _ = _source_of(doc)
        rows[key] = rows.get(key, 0) + document_row_count(doc)
    return rows


def _truncation_info(sources: list[dict[str, Any]]) -> dict[str, Any] | None:
    """
    {'sources': [{'source', 'label', 'shown', 'total'}, ...]}, or None when nothing
    was truncated. With a single source, its 'shown'/'total' are also top-level.
    """
    if not sources:
        return None
    info: dict[str, Any] = {'sources': sources}
    if len(sources) == 1:
        info.update(shown=sources[0]['shown'], total=sources[0]['total'])
    return info


def get_truncation_info(docs: list[dict[str, Any]]) -> dict[str, Any] | None:
    """
    Truncation info per source, or None when no source truncated.

    For each truncated source, 'total' is that source's total and 'shown' counts
    the rows of that source's documents.
    """
    rows = _rows_by_source(docs or [])
    sources: list[dict[str, Any]] = []
    seen: set[str | None] = set()
    for doc in docs or []:
        key, label = _source_of(doc)
        metadata = doc.get('metadata') or {}
        if key in seen or not metadata.get('truncated', False):
            continue
        seen.add(key)
        total = metadata.get('total_available')
        sources.append({
            'source': key, 'label': label, 'shown': rows[key],
            'total': total if _is_count(total) else rows[key],
        })
    return _truncation_info(sources)


def recount_shown(
    truncation_info: dict[str, Any] | None, docs: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """Keep each source's total and recount its 'shown' over the remaining documents."""
    if not truncation_info:
        return None
    rows = _rows_by_source(docs)
    return _truncation_info([
        {**source, 'shown': rows[source['source']]}
        for source in truncation_info.get('sources', [])
        if source['source'] in rows
    ])


def normalize_legacy_bundles(docs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Backfill bundled_row_count on intent bundles cached before it existed.

    Compatibility for legacy bundles that carry truncation metadata, applied to
    documents loaded from a thread dataset cache. Only documents known to be
    intent bundles (intent source + template_id) are touched; result_count is
    otherwise ambiguous (see document_row_count).

    Remove once the longest configured thread-dataset cache lifetime has passed
    since the last ORBIT version that does not write bundled_row_count stopped
    writing thread datasets.
    """
    normalized = []
    for doc in docs:
        metadata = doc.get('metadata') if isinstance(doc, dict) else None
        if (
            isinstance(metadata, dict)
            and isinstance(metadata.get('source'), str)
            and metadata['source'] in _LEGACY_TRUNCATION_BUNDLE_SOURCES
            and metadata.get('template_id')
            and 'bundled_row_count' not in metadata
            and _is_count(metadata.get('result_count'))
        ):
            doc = {**doc, 'metadata': {**metadata, 'bundled_row_count': metadata['result_count']}}
        normalized.append(doc)
    return normalized


def format_context(
    documents: list[dict[str, Any]],
    capabilities: AdapterCapabilities | None,
    truncation_info: dict[str, Any] | None = None,
) -> str:
    """
    Format documents into a context string according to adapter capabilities.

    context_max_tokens is a best-effort cap: tokens are estimated from characters,
    at least one document is always kept, and custom_format_context output is not
    trimmed.
    """
    if not documents:
        return NO_CONTEXT

    if capabilities and capabilities.custom_format_context:
        return capabilities.custom_format_context(documents, truncation_info)

    formatting_style = capabilities.formatting_style if capabilities else FormattingStyle.STANDARD
    formatted = _format(documents, formatting_style, truncation_info)

    max_tokens = capabilities.context_max_tokens if capabilities else None
    if max_tokens:
        formatted = _trim_to_token_budget(formatted, documents, max_tokens, formatting_style, truncation_info)

    return formatted


def _format(
    documents: list[dict[str, Any]],
    formatting_style: FormattingStyle,
    truncation_info: dict[str, Any] | None,
) -> str:
    if formatting_style == FormattingStyle.CLEAN:
        return format_clean(documents, truncation_info)
    return format_standard(documents, truncation_info)


def _truncation_notice(truncation_info: dict[str, Any] | None) -> str:
    """One notice line per source whose shown rows are fewer than its total."""
    lines = []
    for source in (truncation_info or {}).get('sources', []):
        if source['shown'] < source['total']:
            origin = source['label'] or 'database'
            lines.append(
                f"NOTE: Showing {source['shown']} of {source['total']} total results from {origin}. "
                "Results have been truncated."
            )
    return "\n".join(lines) + "\n\n" if lines else ""


def format_clean(
    documents: list[dict[str, Any]],
    truncation_info: dict[str, Any] | None = None,
) -> str:
    """
    Format documents in clean style (no citations), used by file/multimodal adapters.

    The "Content extracted from ..." upload header is added only when every
    document is an uploaded-file chunk; other content is never labeled as an upload.
    """
    context = _truncation_notice(truncation_info)

    if all(has_file_provenance(doc) for doc in documents):
        context += f"## {_file_label(documents)}:\n\n"

    for doc in documents:
        context += f"{doc.get('content', '')}\n\n"

    return context.strip()


def _file_label(documents: list[dict[str, Any]]) -> str:
    filenames = []
    for doc in documents:
        metadata = doc.get('metadata', {})
        file_metadata = doc.get('file_metadata') or {}
        # chunk_metadata stays a raw string when its JSON could not be decoded
        chunk_metadata = file_metadata.get('chunk_metadata')
        if not isinstance(chunk_metadata, dict):
            chunk_metadata = {}
        filename = (
            metadata.get('filename') or
            file_metadata.get('filename') or
            chunk_metadata.get('filename') or
            metadata.get('source')
        )
        if filename and filename not in filenames:
            filenames.append(filename)

    if not filenames:
        logger.debug("No filename found in document metadata, using generic label")
        return "Content extracted from uploaded file(s)"
    if len(filenames) == 1:
        return f"Content extracted from [{filenames[0]}]"
    return "Content extracted from files: " + ", ".join(f"[{f}]" for f in filenames)


def format_standard(
    documents: list[dict[str, Any]],
    truncation_info: dict[str, Any] | None = None,
) -> str:
    """
    Format documents in standard style (with citations).

    Reranked documents show their rerank relevance; others their retrieval confidence.
    """
    context = _truncation_notice(truncation_info)

    for i, doc in enumerate(documents):
        content = doc.get('content', '')
        metadata = doc.get('metadata', {})
        source = metadata.get('source', f"Document {i+1}")
        if doc.get('reranked'):
            score_label, score = 'relevance', doc.get('relevance', 0.0)
        else:
            score_label, score = 'confidence', doc.get('confidence', doc.get('relevance', 0.0))
        context += f"## [{i+1}] {source} ({score_label}: {score:.2f})\n\n{content}\n\n"

    return context.strip()


def _trim_to_token_budget(
    formatted: str,
    documents: list[dict[str, Any]],
    max_tokens: int,
    formatting_style: FormattingStyle,
    truncation_info: dict[str, Any] | None = None,
) -> str:
    """Drop documents from the end (lowest ranked) until the estimate fits, keeping at least one."""
    if len(formatted) // 4 <= max_tokens:
        return formatted

    trimmed_docs = list(documents)
    while len(trimmed_docs) > 1 and len(formatted) // 4 > max_tokens:
        trimmed_docs.pop()
        formatted = _format(trimmed_docs, formatting_style, recount_shown(truncation_info, trimmed_docs))

    if len(trimmed_docs) < len(documents):
        logger.debug(
            "Trimmed context from %d to %d documents to fit token budget of %d",
            len(documents), len(trimmed_docs), max_tokens
        )

    return formatted
