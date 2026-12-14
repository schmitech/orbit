# Reranker Context Formatting Parity — Implementation Plan

## Summary

`DocumentRerankingStep` rebuilds `context.formatted_context` after reranking
using its own formatter. That formatter differs from the one
`ContextRetrievalStep` uses, so reranking can change how context looks to the
LLM in ways that have nothing to do with document order:

1. **Wrong adapter on threaded skill requests.** The thread path formats cached
   datasets with the *original* adapter's capabilities
   (`context.original_adapter_name or context.adapter_name`,
   `context_retrieval.py` ~L261). The reranker always uses
   `context.adapter_name` (`document_reranking.py` ~L196). When a skill swap
   happens (for example, a PDF skill invoked from an intent-SQL thread), the
   cached rows are formatted with the original adapter's STANDARD/table style
   first. The reranker then replaces that with the skill adapter's CLEAN style,
   which is bare content.
2. **`custom_format_context` ignored.** `ContextRetrievalStep._format_context`
   defers to `capabilities.custom_format_context` when it is set. The reranker
   never calls it.
3. **`context_max_tokens` cap bypassed.** The retrieval step trims context to
   the adapter's token budget (`_trim_to_token_budget`). The reranker
   reformats without applying the cap, so reranked context can exceed it.
4. **Truncation notice dropped.** The retrieval step adds a "Showing N of M
   results" notice from `truncation_info`. The reranker's formatter has no
   such input.

## Background

This came up while fixing the missing file label on transcribed audio uploads
(the LLM answered "I don't have any audio file"). That fix made the reranker
reuse `ContextRetrievalStep._format_clean` for uploaded-file chunks only. The
gate checks file provenance (`file_metadata` or `metadata.file_id`), so
non-file rows aren't labeled as uploads. The gate is a narrow guard. It is
not a fix for the parity problems listed above.

## Proposed change

Let a single formatter own context formatting, and have the reranker
delegate to it:

- Move `_format_context`, `_format_clean`, `_format_standard`, and
  `_trim_to_token_budget` from `ContextRetrievalStep` into a shared helper,
  for example `inference/pipeline/steps/_context_formatting.py`. Both steps
  call it.
- In the reranker, resolve capabilities the same way the retrieval step does:
  - Thread path: `original_adapter_name or adapter_name`.
  - Normal path: the adapter returned by `_resolve_retrieval_adapter`.

  Simplest approach: have `ContextRetrievalStep` record the adapter it
  formatted with on the context (for example, `context.formatting_adapter_name`),
  and have the reranker read it.
- Pass `truncation_info` through. Either recompute it from `retrieved_docs`
  or store it on the context during retrieval.
- Decide how the STANDARD header should show scores after reranking. Today
  the retrieval formatter prints `confidence`; the reranker prints the
  rerank `relevance`. Keep `relevance` when `doc['reranked']` is set.
- Remove `DocumentRerankingStep._format_context` and the provenance gate.
  Once the right adapter's capabilities are used, the gate is no longer
  needed.

## Tests

- Threaded skill request: intent-SQL thread dataset, skill adapter with CLEAN
  style, reranker enabled. The formatted context matches the original
  adapter's format, and there is no upload label.
- Adapter with `custom_format_context`: the custom output survives reranking.
- Adapter with `context_max_tokens`: reranked context stays within budget.
- Uploaded audio or PDF on a file/multimodal adapter: the
  `Content extracted from [filename]` label survives reranking. This is a
  regression test for the original bug, currently covered by
  `tests/test_pipeline_steps/test_clean_context_file_label.py`.
- Existing `tests/test_retrievers/test_reranker_integration.py` still passes,
  or is updated to match the score-display decision above.
