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
3. **`context_max_tokens` budget bypassed.** The retrieval step trims context to
   the adapter's token budget (`_trim_to_token_budget`). The reranker
   reformats without applying it, so reranked context can exceed it.
4. **Truncation notice dropped.** The retrieval step adds a "Showing N of M
   results" notice from `truncation_info`. The reranker's formatter has no
   such input.

## Background

This came up while fixing the missing file label on transcribed audio uploads
(the LLM answered "I don't have any audio file"). That fix did two things:

- It made the reranker reuse `ContextRetrievalStep._format_clean` for
  uploaded-file chunks. The reranker checks file provenance first
  (`file_metadata` or `metadata.file_id`), so non-file rows aren't labeled as
  uploads.
- It made the filename lookup tolerate a `chunk_metadata` that is still an
  undecoded string.

The fix solved the audio bug. It did not solve the parity problems listed
above.

## Proposed change

### 1. Shared formatter

Move `_format_context`, `_format_clean`, `_format_standard`,
`_trim_to_token_budget` and `_get_truncation_info` from
`ContextRetrievalStep` into a shared module, for example
`inference/pipeline/steps/_context_formatting.py`. Both steps call it, and
`DocumentRerankingStep._format_context` is deleted.

### 2. Retrieval records the adapter it formatted with

Choose the formatting adapter from the path retrieval actually took. A thread
ID on its own doesn't settle it: when the cached dataset is missing or has
expired, the thread path falls back to normal retrieval (`context_retrieval.py`
~L270–273).

- Add `context.formatting_adapter_name` to `ProcessingContext`.
- Set it wherever retrieval formats context:
  - Thread path: `original_adapter_name or adapter_name`.
  - Normal path: the adapter returned by `_resolve_retrieval_adapter`.
- The reranker reads it to look up capabilities. It falls back to
  `context.adapter_name` only when the field is unset, for example when
  retrieval did no formatting.

### 3. Truncation metadata is captured before reranking

`_get_truncation_info` reads only `docs[0]`, and reranking can move or drop
that document. Intent-SQL also puts many rows into a single document and
stores `result_count` and `total_available` in that document's metadata
(`intent_sql_base.py` ~L969–971). Using `len(reranked_docs)` as "shown" would
therefore turn "Showing 50 of 200" into "Showing 1 of 200".

- Retrieval stores the computed `truncation_info` on the context, for
  example as `context.truncation_info`, alongside the formatting adapter.
- Define the fields:
  - `total` is the source total from retrieval. Reranking and the token
    budget never change it.
  - `shown` is computed per document over the documents that remain after
    reranking drops documents (`top_n`) and after token-budget trimming.
    Each remaining document adds its row count:
    - **Bundled documents** (one document holds many result rows) use an
      explicit `metadata.bundled_row_count`.
    - **Every other document** counts as 1.
- Do not read `metadata.result_count` to compute `shown`. The field has two
  meanings:
  - In intent retrievers it is the number of rows packed into one document
    (`intent_sql_base.py` ~L969/L1640, `intent_http_base.py` ~L923, and the
    other `implementations/intent/*` retrievers).
  - The document-per-result retrievers stamp the whole batch size onto every
    document (`sql_retriever.py` ~L429, `abstract_vector_retriever.py`
    ~L515).

  Summing it would turn "10 of 40, reranked to 3" into "Showing 30 of 40".
- Add `bundled_row_count` wherever an intent retriever builds a bundled
  document, next to its existing `result_count`. `result_count` stays as-is
  for its current readers, for example `intent_domain_components.py` ~L62.
- **Compatibility for legacy bundles that carry truncation metadata.** Thread
  datasets store the raw retrieved documents. An intent-SQL bundle cached
  before deployment has `total_available` but no `bundled_row_count`, so it
  would show "1 of 200" until the cache expires. When the thread path in
  `ContextRetrievalStep` loads a cached dataset, normalize it before
  formatting:
  - Normalize only documents that are known to be bundles: `metadata.source`
    is one of `intent`, `intent_http`, `intent_agent`, `intent_agent_http`,
    `metadata.template_id` is set, and `bundled_row_count` is absent.
  - For those documents, copy an integer `metadata.result_count` into
    `bundled_row_count`.
  - Leave every other document alone. This includes intent error documents
    (no `template_id`) and documents from the SQL and vector retrievers
    (neither of the two markers), so the repeated batch count is never read.
  - The allowlist is deliberately narrow. Other intent retrievers that
    support threading also build bundles under their own source values, for
    example `mongodb` (`intent_mongodb_retriever.py` ~L466) and
    `elasticsearch` (`intent_elasticsearch_retriever.py` ~L310). They don't
    write `total_available`, so their legacy bundles can never produce a
    truncation notice, and counting them as 1 is harmless. Today only
    `intent_sql_base.py` writes truncation metadata among the intent
    retrievers. If another bundling retriever starts writing it, that
    retriever sets `bundled_row_count` from the start and needs no shim.

  Normalize documents fresh out of the cache, not ones passed in from the
  caller. The shim can be removed once the longest configured thread-dataset
  cache lifetime has passed since the last old-version writer stopped.
  Measure from the end of the rollout, not from the first deploy: during a
  rolling deploy or a mixed-version fleet, old workers keep writing bundles
  without the new field. Record that condition, and the date it was met, in a
  comment where the normalization lives.
- The notice is shown only when `shown < total`. If reranking drops documents
  without any source truncation, the notice should not appear. Decide whether
  that case deserves its own wording or should stay silent, as it is today.

### 4. Token budget: best-effort (decide and document)

The existing behavior, which both steps will share, is best-effort:

- Tokens are estimated as character count / 4.
- At least one document is always kept, even if it alone exceeds the budget.
- `custom_format_context` output is returned before the budget is applied,
  so it is never capped.

Decide between:

- **Best-effort (recommended to start).** Keep the behavior above and
  document `context_max_tokens` as a soft limit in the adapter config docs.
- **Strict.** Define what happens to an oversized single document
  (truncate the text? drop it and show a notice?) and to custom formatter
  output (cap it after formatting?). Each needs its own tests. If strict
  limits are wanted, do this as a follow-up rather than as part of the
  parity work.

### 5. Provenance check lives in the shared CLEAN formatter

Choosing the right adapter fixes the threaded SQL case, but the upload header
still claims something about where the documents came from. Today
`_format_clean` adds it unconditionally. Move the provenance decision into the
shared CLEAN formatter, so that both steps treat CLEAN non-file content the
same way:

- Add the `Content extracted from …` header only when every document has file
  provenance (`file_metadata` or `metadata.file_id`).
- Otherwise output clean content with no upload header.
- Remove the separate check that currently sits in the reranker.

### 6. Reranker: format before assigning

Today the reranker assigns `context.retrieved_docs` first and formats
afterward. If a `custom_format_context` raises at that point, the step's
error handler keeps the new document order with the old formatted text.
Instead:

```python
reranked_docs = self._apply_reranking_results(context.retrieved_docs, reranked_results)
formatted = format_context(reranked_docs, capabilities, truncation_info)  # may raise
context.retrieved_docs = reranked_docs
context.formatted_context = formatted
```

On an exception, both fields keep their original, matching values.

## Tests

- **Threaded skill:** intent-SQL thread dataset, CLEAN skill adapter,
  reranker on. Formatted context uses the original adapter's style, with no
  upload header.
- **Thread fallback:** thread ID set but dataset expired. The formatting
  adapter is the one normal retrieval resolved, not
  `original_adapter_name`.
- **Truncation notice, bundled:** an intent-SQL document with
  `bundled_row_count=50`, `total_available=200`, reranked. The notice still
  reads "Showing 50 of 200". Also test: the truncated document isn't first
  after reranking, and `top_n` drops documents.
- **Truncation notice, repeated batch count:** a SQL or vector retriever
  returns 10 of 40 documents, each with `result_count=10` and
  `total_available=40`, and reranking keeps 3. The notice reads "Showing 3 of
  40", not "Showing 30 of 40".
- **Truncation notice, legacy thread cache:** a thread dataset holds a cached
  intent-SQL bundle with `source="intent"`, a `template_id`,
  `result_count=50` and `total_available=200`, and no `bundled_row_count`.
  Load it through the thread path, then rerank. The notice still reads
  "Showing 50 of 200". Companion case: cached SQL or vector documents with a
  repeated `result_count` are not normalized and still count 1 each.
- **Custom formatter:** `custom_format_context` output survives reranking.
  If the custom formatter raises, `retrieved_docs` and `formatted_context`
  both keep their pre-rerank values.
- **Token budget:** reranked context respects `context_max_tokens` under the
  chosen semantics. Include an oversized single document and custom formatter
  output.
- **CLEAN provenance:** non-file CLEAN content gets no upload header, from
  both the retrieval step and the reranker.
- **Keep existing regressions:** the audio filename found in
  `file_metadata.chunk_metadata`, and `chunk_metadata` that is an undecodable
  string (both in
  `tests/test_pipeline_steps/test_clean_context_file_label.py`).
- `tests/test_retrievers/test_reranker_integration.py` still passes. Decide
  which score the STANDARD header shows after reranking: the rerank
  `relevance` when `doc['reranked']` is set, otherwise `confidence`. Update the
  test to match that decision.
