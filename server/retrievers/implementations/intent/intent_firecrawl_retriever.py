"""
Firecrawl intent retriever implementation.

This retriever extends IntentHTTPRetriever to provide web scraping capabilities using Firecrawl,
allowing natural language queries to be translated into web scraping requests.
Supports both cloud API (api.firecrawl.dev) and self-hosted Firecrawl deployments.

Features:
- Intelligent content chunking for large documents
- Vector store caching for improved performance
- Embedding-based chunk ranking for relevance
"""

import logging
import traceback
import json
import httpx
from typing import Any, Optional

from retrievers.base.intent_http_base import IntentHTTPRetriever
from retrievers.base.intent_domain_components import record_intent_telemetry
from retrievers.base.base_retriever import RetrieverFactory
from utils.content_chunker import ContentChunker
from utils.chunk_manager import ChunkManager, IngestionStatus
from utils.embedding_budget import resolve_embedding_budget, split_text_to_budget

logger = logging.getLogger(__name__)


class IntentFirecrawlRetriever(IntentHTTPRetriever):
    """
    Firecrawl intent retriever for web scraping.

    Translates natural language queries to Firecrawl web scraping requests.
    Supports both cloud API and self-hosted Firecrawl deployments.

    Features:
    - URL extraction from natural language
    - Format specification (markdown, html, text)
    - Support for both cloud and self-hosted Firecrawl
    - Fresh content fetching (no local caching)
    - Error handling for invalid URLs and API failures
    """

    # Below this many tokens of remaining budget, no formatted excerpt is
    # worth attempting -- return an explicit bounded "unavailable" result
    # instead of a fragment too small to be useful.
    _MIN_USEFUL_CONTEXT_TOKENS = 40

    # Estimated-mode counting sums pieces' token counts separately (each
    # rounded down) when reserving budget, then counts the assembled result
    # as one joined string -- rounding can differ by a few tokens between
    # the two. This small fixed slack keeps the assembled result within
    # budget despite that quantization gap.
    _ESTIMATION_SLACK_TOKENS = 8

    def __init__(self, config: dict[str, Any], domain_adapter=None, datasource=None, **kwargs):
        """
        Initialize Firecrawl retriever.

        Args:
            config: Configuration dictionary with datasource settings
            domain_adapter: Optional domain adapter
            datasource: Optional pre-initialized datasource
            **kwargs: Additional arguments
        """
        super().__init__(config=config, domain_adapter=domain_adapter, datasource=datasource, **kwargs)

        # Disable response_generator to use custom Firecrawl formatting
        # The generic response_generator doesn't understand Firecrawl's response structure
        self.response_generator = None
        self.parameter_extractor = None

        # Firecrawl-specific settings from adapter config
        self.default_timeout = self.intent_config.get('default_timeout', 60)
        self.default_formats = self.intent_config.get('default_formats', ['markdown'])
        self.enable_retries = self.intent_config.get('enable_retries', True)
        self.max_retries = self.intent_config.get('max_retries', 2)
        self.retry_delay = self.intent_config.get('retry_delay', 2.0)

        # Content chunking configuration
        self.enable_chunking = self.intent_config.get('enable_chunking', True)
        self.max_chunk_tokens = self.intent_config.get('max_chunk_tokens', 4000)
        self.chunk_overlap_tokens = self.intent_config.get('chunk_overlap_tokens', 200)
        self.min_chunk_tokens = self.intent_config.get('min_chunk_tokens', 500)
        self.chunks_collection = self.intent_config.get('chunks_collection', 'firecrawl_chunks')
        self.chunk_cache_ttl_hours = self.intent_config.get('chunk_cache_ttl_hours', 24)
        self.top_chunks_to_return = self.intent_config.get('top_chunks_to_return', 3)
        self.min_chunk_similarity = self.intent_config.get('min_chunk_similarity', 0.3)
        # Max tokens for embedding model (OpenAI: 8191, Cohere: 512, Jina: 8192)
        # Use 7500 default to provide safety buffer for estimation errors
        self.max_embedding_tokens = self.intent_config.get('max_embedding_tokens', 7500)

        # Bound on formatted retrieval output (chunked results and the
        # raw-content fallback alike). The pipeline does not currently pass
        # this retriever the caller's remaining prompt-context allowance, so
        # this is an explicit configured cap -- the final prompt assembler
        # remains responsible for the complete prompt budget.
        self.max_retrieval_context_tokens = self.intent_config.get('max_retrieval_context_tokens', 6000)

        # Initialize chunking components (will be set up in initialize())
        self.content_chunker: Optional[ContentChunker] = None
        self.chunk_manager: Optional[ChunkManager] = None
        self.embedding_budget = None
        self.retrieval_context_budget = None

        
        logger.debug(f"Firecrawl retriever initialized with base_url: {self.base_url}")
        if self.enable_chunking:
            logger.debug(
                f"Content chunking enabled: max_tokens={self.max_chunk_tokens}, "
                f"top_chunks={self.top_chunks_to_return}"
            )

    async def initialize(self) -> None:
        """Initialize the Firecrawl retriever and chunking components."""
        # Call parent initialization
        await super().initialize()

        # The base class's initialize() unconditionally calls
        # _rebuild_domain_components(), which overwrites parameter_extractor
        # and response_generator with domain-aware versions -- undoing the
        # __init__ above. Firecrawl needs its own simpler _extract_parameters
        # (the domain extractor's LLM fallback only asks for a literal value
        # copied from the query, e.g. "find the url value in the user's
        # text" -- it was never built to synthesize a URL from a template
        # pattern/parameter description, which is what a parameterized
        # Firecrawl template's "url" parameter needs) and its own Firecrawl-
        # aware formatting, so re-clear both here.
        self.response_generator = None
        self.parameter_extractor = None

        # Retrieval-context budget for formatted output (both the chunked
        # path and the raw-content fallback), independent of whether
        # chunking itself is enabled -- no LLM tokenizer is plumbed through
        # here, so counting is always the explicit "estimated" mode.
        try:
            self.retrieval_context_budget = resolve_embedding_budget(
                max_embedding_tokens=self.max_retrieval_context_tokens,
                safety_margin=1.0,
            )
        except ValueError as e:
            logger.warning(f"Invalid max_retrieval_context_tokens, using default bound: {e}")
            self.retrieval_context_budget = resolve_embedding_budget(max_embedding_tokens=6000, safety_margin=1.0)

        # Initialize chunking if enabled
        if self.enable_chunking:
            # One effective embedding budget shared by preparation (ContentChunker)
            # and submission (ChunkManager), so neither applies a different cutoff.
            embedding_model = getattr(self.embedding_client, "model", None) if self.embedding_client else None
            self.embedding_budget = resolve_embedding_budget(
                max_embedding_tokens=self.max_embedding_tokens,
                model=embedding_model,
                chunk_target_tokens=self.max_chunk_tokens,
                overlap_tokens=self.chunk_overlap_tokens,
                min_chunk_tokens=self.min_chunk_tokens,
            )

            # Create content chunker
            self.content_chunker = ContentChunker(budget=self.embedding_budget)

            # Create chunk manager with vector store and embedding client
            if self.store_manager and self.embedding_client:
                try:
                    # Get store configuration from config
                    store_config = self._get_store_config()

                    # Get or create vector store for chunks
                    # Use the same store as templates but with a different collection
                    chunk_store = await self.store_manager.get_or_create_store(
                        name=f'firecrawl_chunks_{self.store_name}',
                        store_type=self.store_name,  # Use same type (chroma, qdrant, etc.)
                        config={'connection_params': store_config.get('connection_params', {})}
                    )

                    if not chunk_store:
                        raise Exception("Failed to create/get chunk vector store")

                    self.chunk_manager = ChunkManager(
                        vector_store=chunk_store,
                        embedding_client=self.embedding_client,
                        collection_name=self.chunks_collection,
                        cache_ttl_hours=self.chunk_cache_ttl_hours,
                        min_similarity_score=self.min_chunk_similarity,
                        budget=self.embedding_budget
                    )

                    # Initialize chunk manager
                    await self.chunk_manager.initialize()

                    logger.info(f"Chunk manager initialized successfully with {self.store_name} store")
                except Exception as e:  # noqa: BLE001 - pluggable chunk manager/embedding backend; must degrade to chunking disabled
                    logger.warning(f"Failed to initialize chunk manager: {e}")
                    logger.warning("Chunking will be disabled for this session")
                    logger.error(traceback.format_exc())
                    self.enable_chunking = False
            else:
                logger.warning("Store manager or embedding client not available, disabling chunking")
                self.enable_chunking = False

    def _get_datasource_name(self) -> str:
        """
        Return the datasource identifier for Firecrawl.

        Note: Firecrawl uses the HTTP placeholder datasource since it's a remote API.
        """
        return "http"

    async def get_relevant_context(self, query: str, api_key: Optional[str] = None,
                                   collection_name: Optional[str] = None,
                                   **kwargs) -> list[dict[str, Any]]:
        """Process a query using intent-based Firecrawl scraping with chunking,
        then record match-outcome metrics and misses for observability.

        This overrides IntentHTTPRetriever.get_relevant_context entirely (for
        chunking support), so it must call record_intent_telemetry itself —
        the base class's wrapper never runs for this subclass.
        """
        result = await self._get_relevant_context_impl(
            query, api_key=api_key, collection_name=collection_name, **kwargs
        )
        record_intent_telemetry(self, query, result)
        return result

    async def _get_relevant_context_impl(self, query: str, api_key: Optional[str] = None,
                                   collection_name: Optional[str] = None,
                                   **kwargs) -> list[dict[str, Any]]:
        """
        Process a natural language query using intent-based Firecrawl scraping with chunking.

        This override adds chunking support to the base intent HTTP retriever.

        Args:
            query: The natural language query
            api_key: Optional API key
            collection_name: Optional collection name
            **kwargs: Additional arguments

        Returns:
            List of context dictionaries with scraped and chunked content
        """
        cancel_event = kwargs.pop('cancel_event', None)

        try:
            logger.debug(f"Processing Firecrawl query with chunking: {query}")

            # Check cancellation before starting (reconciled onto the base
            # IntentHTTPRetriever's behavior -- see
            # docs/roadmap/sql-connection-dedup-and-firecrawl-reconciliation.md
            # Item 2; Firecrawl previously had no cancel_event handling at all).
            if cancel_event and cancel_event.is_set():
                logger.debug("Firecrawl query cancelled before template search")
                return []

            # Find best matching templates
            usage_sink = kwargs.get("usage_sink")
            templates = await self._find_best_templates(query, usage_sink=usage_sink)

            if not templates:
                logger.warning("No matching templates found")
                return [{
                    "content": "I couldn't find a matching query pattern for your request.",
                    "metadata": {"source": "firecrawl", "error": "no_matching_template"},
                    "confidence": 0.0
                }]

            # Rerank templates using domain-specific rules
            if self.template_reranker:
                templates = self.template_reranker.rerank_templates(templates, query)

            # Try templates in order of relevance
            any_above_threshold = False
            for template_info in templates:
                # Check cancellation between template attempts (reconciled
                # onto the base's behavior -- see Item 2 above).
                if cancel_event and cancel_event.is_set():
                    logger.debug("Firecrawl query cancelled during template iteration")
                    return []

                template = template_info['template']
                similarity = template_info['similarity']

                if similarity < self.confidence_threshold:
                    continue
                any_above_threshold = True

                logger.debug(f"Trying template: {template.get('id')} (similarity: {similarity:.2%})")

                # Extract parameters
                if self.parameter_extractor:
                    parameters = await self.parameter_extractor.extract_parameters(query, template)
                    validation_errors = self.parameter_extractor.validate_parameters(parameters)
                    if validation_errors:
                        logger.debug(f"Parameter validation failed: {validation_errors}")
                        continue
                else:
                    parameters = await self._extract_parameters(query, template)

                # Skip template if any required parameter is still missing
                # after extraction (reconciled onto the base's behavior --
                # see Item 2 above; otherwise this falls through to a doomed
                # scrape request with an unfilled placeholder).
                missing_required = [
                    p['name'] for p in template.get('parameters', [])
                    if p.get('required', False)
                    and (p['name'] not in parameters or parameters[p['name']] is None)
                ]
                if missing_required:
                    logger.debug(
                        "Template %s missing required params %s, trying next candidate",
                        template.get('id'), missing_required,
                    )
                    continue

                # Execute template (scrape content)
                results, error = await self._execute_template(template, parameters)

                if error:
                    logger.debug(f"Template execution failed: {error}")
                    continue

                # Format results with chunking support
                formatted_results = await self._format_http_results_async(
                    results=results,
                    template=template,
                    parameters=parameters,
                    similarity=similarity,
                    query=query,  # Pass query for chunk ranking
                    usage_sink=usage_sink,
                )

                # Empty-result handling reconciled onto the base's behavior
                # (try the next template candidate instead of stopping on an
                # empty result) -- see Item 2 above.
                if formatted_results:
                    logger.debug("Successfully processed Firecrawl query")
                    return formatted_results

            # If no template succeeded
            candidates = [
                {"template_id": t['template'].get('id'), "similarity": t['similarity']}
                for t in templates[:5]
            ]
            if not any_above_threshold:
                logger.warning("No template matches met the confidence threshold")
                return [{
                    "content": "I found potential matches but none met the confidence threshold.",
                    "metadata": {"source": "firecrawl", "error": "below_threshold", "candidates": candidates},
                    "confidence": 0.0
                }]

            logger.warning("All templates failed to execute")
            return [{
                "content": "I couldn't scrape content with the available templates.",
                "metadata": {"source": "firecrawl", "error": "all_templates_failed", "candidates": candidates},
                "confidence": 0.0
            }]

        except Exception as e:  # noqa: BLE001 - top-level retriever entry point must not crash the caller
            logger.error(f"Error in get_relevant_context: {e}")
            logger.error(traceback.format_exc())
            return [{
                "content": f"An error occurred while processing your query: {e!s}",
                "metadata": {"source": "firecrawl", "error": "exception"},
                "confidence": 0.0
            }]

    async def _execute_template(self, template: dict[str, Any],
                                parameters: dict[str, Any]) -> tuple[Any, Optional[str]]:
        """
        Execute Firecrawl scraping template with parameters.

        Args:
            template: The template dictionary containing scraping configuration
            parameters: Extracted parameters for the scraping request

        Returns:
            Tuple of (results, error_message)
        """
        try:
            # Extract URL from parameters or template's url_mapping (for hardcoded URLs)
            url = parameters.get('url')
            if not url and 'url_mapping' in template:
                url = template['url_mapping'].get('url')

            if not url:
                # Try to extract from request_body JSON
                request_body_str = template.get('request_body', '')
                if request_body_str:
                    try:
                        request_data = json.loads(request_body_str)
                        url = request_data.get('url')
                    except json.JSONDecodeError:
                        pass

            if not url:
                return [], "URL parameter is required for web scraping. Provide url in parameters, url_mapping, or request_body."

            # Extract formats from parameters, template, or use defaults
            formats = parameters.get('formats')
            if not formats and 'url_mapping' not in template:
                # Only try extracting from request_body if we're using hardcoded templates
                request_body_str = template.get('request_body', '')
                if request_body_str:
                    try:
                        request_data = json.loads(request_body_str)
                        formats = request_data.get('formats', self.default_formats)
                    except json.JSONDecodeError:
                        formats = self.default_formats
            if not formats:
                formats = self.default_formats

            if isinstance(formats, str):
                formats = [formats]

            # Build Firecrawl scrape parameters
            scrape_params = self._build_scrape_params(url, formats, template)

            logger.debug(f"Scraping URL: {url} with formats: {formats}")
            logger.debug(f"Scrape params: {json.dumps(scrape_params, indent=2)}")

            # Execute the Firecrawl scrape request
            response = await self._execute_firecrawl_request(scrape_params)

            # Parse and extract results
            results = self._parse_firecrawl_response(response, formats)

            return results, None

        except httpx.HTTPStatusError as e:
            error_msg = f"Firecrawl API error {e.response.status_code}: {e.response.text}"
            logger.error(f"Firecrawl request failed: {error_msg}")
            return [], error_msg
        except Exception as e:  # noqa: BLE001 - httpx client boundary with an unstable exception hierarchy
            error_msg = str(e)
            logger.error(f"Error executing Firecrawl template: {error_msg}")
            logger.error(traceback.format_exc())
            return [], error_msg

    def _build_scrape_params(self, url: str, formats: list[str], template: dict[str, Any]) -> dict[str, Any]:
        """
        Build Firecrawl scrape parameters from URL, formats, and template.

        Args:
            url: URL to scrape
            formats: List of desired output formats
            template: Template configuration

        Returns:
            Dictionary of Firecrawl API parameters
        """
        params = {
            'url': url,
            'formats': formats,
            'timeout': template.get('timeout', self.default_timeout) * 1000,  # Convert to milliseconds
        }

        # Add optional parameters from template
        if 'mobile' in template:
            params['mobile'] = template['mobile']

        # v2 API: a single `waitFor` (ms) delay; v1's separate `waitTime` key
        # is gone (a v2 scrape request with it is rejected outright with
        # "Unrecognized key: waitTime"). Templates that still set wait_time
        # fall back onto the same waitFor delay.
        wait_for_ms = template.get('wait_for', template.get('wait_time'))
        if wait_for_ms is not None:
            params['waitFor'] = wait_for_ms

        # v2 API: no top-level `screenshot` boolean -- a screenshot is
        # requested as an entry in `formats` instead.
        if template.get('screenshot') and 'screenshot' not in params['formats']:
            params['formats'] = [*params['formats'], 'screenshot']

        if 'include_tags' in template:
            params['includeTags'] = template['include_tags']
        
        if 'exclude_tags' in template:
            params['excludeTags'] = template['exclude_tags']

        return params

    async def _execute_firecrawl_request(self, params: dict[str, Any]) -> httpx.Response:
        """
        Execute Firecrawl scrape request with retry logic.

        Args:
            params: Firecrawl API parameters

        Returns:
            HTTP response
        """
        # Retry loop is shared via the base class
        # (base/intent_http_base.py:_execute_http_request).
        return await self._execute_http_request(
            method='POST',
            url='/scrape',
            max_retries=self.max_retries if self.enable_retries else 0,
            retry_delay=self.retry_delay,
            json=params,
            timeout=self.default_timeout,
        )

    def _parse_firecrawl_response(self, response: httpx.Response, formats: list[str]) -> list[dict[str, Any]]:
        """
        Parse Firecrawl API response.

        Args:
            response: HTTP response from Firecrawl
            formats: List of requested formats

        Returns:
            List of result dictionaries
        """
        try:
            response_data = response.json()

            # Debug logging to see actual response structure
            logger.debug(f"Raw Firecrawl API response: {json.dumps(response_data, indent=2)[:1000]}")

            # Firecrawl v1 API nests content in 'data' field
            data = response_data.get('data', {})

            # Extract the scraped content
            result = {
                'url': data.get('metadata', {}).get('url', ''),
                'success': response_data.get('success', False),
                'metadata': data.get('metadata', {}),
            }

            # Add content based on requested formats
            for format_type in formats:
                if format_type in data:
                    result[format_type] = data[format_type]
                    content_preview = str(data[format_type])[:200]
                    logger.debug(f"Extracted {format_type} content: {content_preview}...")

            # Add screenshot if present
            if 'screenshot' in data:
                result['screenshot'] = data['screenshot']

            # Add links if present
            if 'links' in data:
                result['links'] = data['links']

            logger.debug(f"Parsed result keys: {list(result.keys())}")
            logger.debug(f"Has markdown: {'markdown' in result}, Has metadata: {bool(result.get('metadata'))}")

            return [result]

        except Exception as e:  # noqa: BLE001 - third-party API response shape is not guaranteed; must degrade to an error result
            logger.error(f"Error parsing Firecrawl response: {e}")
            logger.error(traceback.format_exc())
            return [{'error': str(e), 'raw_response': response.text[:500]}]

    async def _format_http_results_async(self, results: Any, template: dict,
                                         parameters: dict, similarity: float,
                                         query: str, usage_sink=None) -> list[dict[str, Any]]:
        """
        Format Firecrawl results with chunking support (async version).

        Args:
            results: Firecrawl scraping results
            template: The template that was executed
            parameters: Parameters used in the request
            similarity: Template matching similarity score
            query: The original user query for chunk ranking

        Returns:
            List of formatted context items
        """
        if not results:
            return [{
                "content": "No content was scraped from the provided URL.",
                "metadata": {
                    "source": "firecrawl",
                    "template_id": template.get('id'),
                    "parameters_used": parameters,
                    "similarity": similarity,
                    "bundled_row_count": 0,
                    "result_count": 0
                },
                "confidence": similarity
            }]

        # Get the scraped result
        result = results[0] if results else {}
        source_url = result.get('url', parameters.get('url', ''))

        # Check if we should use chunking
        should_chunk = False
        if self.enable_chunking and self.content_chunker and self.chunk_manager:
            # Check if content exists and is markdown
            if 'markdown' in result and result['markdown']:
                should_chunk = self.content_chunker.should_chunk(result['markdown'])

        # If chunking is enabled and content is large enough
        chunk_meta_updates: dict[str, Any] = {}
        if should_chunk:
            try:
                content, chunk_meta_updates = await self._process_with_chunking(
                    results, template, parameters, query, source_url,
                    usage_sink=usage_sink,
                )
            except Exception as e:  # noqa: BLE001 - pluggable chunker must fall back to unchunked content, not crash
                logger.warning(f"Chunking failed, falling back to full content: {e}")
                content = self._format_firecrawl_results(results, template)
        else:
            # Use regular formatting
            content = self._format_firecrawl_results(results, template)

        # Build metadata
        metadata = {
            "source": "firecrawl",
            "template_id": template.get('id'),
            "query_intent": template.get('description', ''),
            "parameters_used": parameters,
            "similarity": similarity,
            "bundled_row_count": len(results),
            "result_count": len(results),
            "results": results,
            "chunked": should_chunk
        }
        metadata.update(chunk_meta_updates)

        # Add URL and success status
        if results and len(results) > 0:
            metadata['scraped_url'] = result.get('url', '')
            metadata['scrape_success'] = result.get('success', False)

            # Add metadata from Firecrawl
            if 'metadata' in result:
                metadata['page_metadata'] = result['metadata']

        return [{
            "content": content,
            "metadata": metadata,
            "confidence": similarity
        }]

    def _format_http_results(self, results: Any, template: dict,
                            parameters: dict, similarity: float) -> list[dict[str, Any]]:
        """
        Format Firecrawl results into context documents (sync wrapper).

        Note: This is kept for compatibility but chunking requires the async version.

        Args:
            results: Firecrawl scraping results
            template: The template that was executed
            parameters: Parameters used in the request
            similarity: Template matching similarity score

        Returns:
            List of formatted context items
        """
        if not results:
            return [{
                "content": "No content was scraped from the provided URL.",
                "metadata": {
                    "source": "firecrawl",
                    "template_id": template.get('id'),
                    "parameters_used": parameters,
                    "similarity": similarity,
                    "bundled_row_count": 0,
                    "result_count": 0
                },
                "confidence": similarity
            }]

        # Format the response (without chunking)
        content = self._format_firecrawl_results(results, template)

        # Build metadata
        metadata = {
            "source": "firecrawl",
            "template_id": template.get('id'),
            "query_intent": template.get('description', ''),
            "parameters_used": parameters,
            "similarity": similarity,
            "bundled_row_count": len(results),
            "result_count": len(results),
            "results": results,
            "chunked": False
        }

        # Add URL and success status
        if results and len(results) > 0:
            result = results[0]
            metadata['scraped_url'] = result.get('url', '')
            metadata['scrape_success'] = result.get('success', False)

            # Add metadata from Firecrawl
            if 'metadata' in result:
                metadata['page_metadata'] = result['metadata']

        return [{
            "content": content,
            "metadata": metadata,
            "confidence": similarity
        }]

    async def _process_with_chunking(self, results: list[dict], template: dict,
                                     parameters: dict, query: str,
                                     source_url: str, usage_sink=None) -> tuple[str, dict[str, Any]]:
        """
        Process large content with chunking and ranking.

        Args:
            results: Firecrawl results
            template: Template used
            parameters: Extracted parameters
            query: User's query for ranking
            source_url: URL of the scraped page

        Returns:
            (formatted string, metadata updates) -- the metadata updates
            surface ingestion completeness explicitly (never inferred from
            content alone) so callers can see incomplete coverage.
        """
        result = results[0]
        markdown_content = result.get('markdown', '')

        if not markdown_content:
            return "No markdown content available.", {}

        # Prepare metadata for chunking
        page_metadata = result.get('metadata', {})
        chunk_metadata = {
            'url': source_url,
            'title': page_metadata.get('title', 'Document'),
            'description': page_metadata.get('description', ''),
            'author': page_metadata.get('author', ''),
            'language': page_metadata.get('language', '')
        }

        # Check if we have cached chunks. A prior COMPLETE ingestion is the
        # only thing has_cached_chunks reports true for, so this call's
        # ingestion status is implicitly COMPLETE without re-storing.
        ingestion_status = IngestionStatus.COMPLETE
        if await self.chunk_manager.has_cached_chunks(source_url):
            logger.debug(f"Using cached chunks for {source_url}")
        else:
            # Chunk the content
            logger.debug(f"Chunking content ({len(markdown_content)} chars)")

            chunks = self.content_chunker.chunk_markdown(markdown_content, chunk_metadata)

            # Store chunks in vector store, consuming the structured result
            # explicitly rather than assuming storage succeeded.
            ingestion_result = await self.chunk_manager.store_chunks(
                chunks, source_url, chunk_metadata, usage_sink=usage_sink
            )
            ingestion_status = ingestion_result.status

            if ingestion_status == IngestionStatus.FAILED:
                logger.warning(
                    f"Embedding/storage failed for {source_url} "
                    f"(expected={ingestion_result.expected_count}, stored=0); "
                    "returning a bounded content excerpt instead of ranked sections."
                )
                content = self._format_firecrawl_results(results, template)
                return content, {"ingestion_status": ingestion_status.value}

            if ingestion_status == IngestionStatus.PARTIAL:
                logger.warning(
                    f"Partial embedding/storage for {source_url}: "
                    f"{ingestion_result.stored_count}/{ingestion_result.expected_count} piece(s) stored"
                )

            logger.debug(
                f"Ingestion for {source_url}: status={ingestion_status.value}, "
                f"stored={ingestion_result.stored_count}/{ingestion_result.expected_count}"
            )

        # Retrieve relevant chunks based on query
        relevant_chunks = await self.chunk_manager.retrieve_chunks(
            query=query,
            source_url=source_url,
            top_k=self.top_chunks_to_return,
            min_score=self.min_chunk_similarity,
            usage_sink=usage_sink,
        )

        if not relevant_chunks:
            logger.warning("No relevant chunks found, returning a bounded content excerpt")
            content = self._format_firecrawl_results(results, template)
            return content, {"ingestion_status": ingestion_status.value}

        # Format the chunked response, bounded to the retrieval context budget
        content = self._format_chunked_results(
            chunks=relevant_chunks,
            source_url=source_url,
            page_metadata=page_metadata,
            total_content_size=len(markdown_content),
            ingestion_status=ingestion_status,
        )
        return content, {"ingestion_status": ingestion_status.value}

    def _format_chunked_results(self, chunks: list[dict[str, Any]],
                                source_url: str,
                                page_metadata: dict[str, Any],
                                total_content_size: int,
                                ingestion_status: Optional[IngestionStatus] = None) -> str:
        """
        Format chunked results for display, bounded to the retrieval context
        budget. Sections are included in relevance order until the budget is
        exhausted; a section that doesn't fully fit is truncated once (never
        silently dropped mid-section), and any dropped/truncated coverage is
        disclosed in the footer rather than left implicit.

        Args:
            chunks: List of relevant chunks, already ordered by relevance
            source_url: Source URL
            page_metadata: Page metadata
            total_content_size: Total size of original content
            ingestion_status: The IngestionStatus for this content's storage,
                if known -- disclosed when PARTIAL so incomplete indexing
                coverage is visible, not silently mixed in with full coverage.

        Returns:
            Formatted string
        """
        budget = self.retrieval_context_budget or resolve_embedding_budget(
            max_embedding_tokens=self.max_retrieval_context_tokens, safety_margin=1.0,
        )

        header_lines = [
            f"Successfully scraped and analyzed content from: {source_url}",
            f"Original content size: {total_content_size // 4} tokens (~{total_content_size} chars)",
        ]
        if ingestion_status == IngestionStatus.PARTIAL:
            header_lines.append("Note: only part of this page's content could be indexed; results may be incomplete.")
        header_lines.append(f"Showing up to {len(chunks)} most relevant section(s):\n")
        if page_metadata.get('title'):
            header_lines.append(f"Title: {page_metadata['title']}")
        if page_metadata.get('description'):
            header_lines.append(f"Description: {page_metadata['description']}")
        header_lines.append("")
        header_text = "\n".join(header_lines)

        total_sections = chunks[0].get('total_chunks', '?') if chunks else '?'
        # Reserve room for the footer using its longest ("truncated") form so
        # the actually-emitted footer never pushes the result over budget.
        footer_reserved = budget.count(
            f"{'=' * 70}\n"
            f"Note: Showing {len(chunks)} of {len(chunks)} relevant section(s) out of {total_sections} "
            f"total section(s) (truncated to fit the available context budget).\n"
            "The full content has been cached for follow-up queries.\n"
            f"{'=' * 70}"
        ).count

        available = (
            budget.effective_max_tokens - budget.count(header_text).count
            - footer_reserved - self._ESTIMATION_SLACK_TOKENS
        )
        if available < self._MIN_USEFUL_CONTEXT_TOKENS:
            return self._bounded_unavailable_message(source_url)

        shown_blocks: list[str] = []
        truncated = False
        for i, chunk in enumerate(chunks, 1):
            similarity = chunk.get('similarity_score', 0.0)
            hierarchy = chunk.get('hierarchy', [])
            position = chunk.get('position', 0)
            total_chunks = chunk.get('total_chunks', 1)
            content = chunk['content']

            block_header = (
                f"{'=' * 70}\n"
                f"RELEVANT SECTION {i}/{len(chunks)} "
                f"(Relevance: {similarity:.1%}, Part {position + 1}/{total_chunks})\n"
                f"Path: {' > '.join(hierarchy)}\n"
                f"{'=' * 70}\n"
            )
            full_block = f"{block_header}\n{content}\n"
            full_block_tokens = budget.count(full_block).count

            if full_block_tokens <= available:
                shown_blocks.append(full_block)
                available -= full_block_tokens
                continue

            # Doesn't fit whole -- include a deterministic, bounded excerpt of
            # this section if there's enough budget left to be useful, then
            # stop (later, lower-relevance sections are dropped either way).
            remaining_for_content = available - budget.count(block_header).count
            if remaining_for_content >= self._MIN_USEFUL_CONTEXT_TOKENS:
                excerpt_budget = resolve_embedding_budget(
                    max_embedding_tokens=remaining_for_content, safety_margin=1.0,
                )
                excerpt = split_text_to_budget(content, excerpt_budget)[0]
                shown_blocks.append(f"{block_header}\n{excerpt}\n")
            truncated = True
            break

        if len(shown_blocks) < len(chunks):
            truncated = True

        footer = (
            f"{'=' * 70}\n"
            f"Note: Showing {len(shown_blocks)} of {len(chunks)} relevant section(s) "
            f"out of {total_sections} total section(s)"
            f"{' (truncated to fit the available context budget)' if truncated else ''}.\n"
            "The full content has been cached for follow-up queries.\n"
            f"{'=' * 70}"
        )

        return "\n".join([header_text, *shown_blocks, footer])

    def _bounded_unavailable_message(self, source_url: str) -> str:
        """Explicit, bounded result for when the available context budget is
        too small to include any useful content -- never an unbounded error
        or a silent full-content dump. Implementation details (which store,
        which recovery path, etc.) stay in logs, not this user-facing text.

        The message itself must fit the configured budget -- a long enough
        source URL, or a small enough budget, could otherwise make this
        "unavailable" response bigger than the budget it's reporting on."""
        budget = self.retrieval_context_budget or resolve_embedding_budget(
            max_embedding_tokens=self.max_retrieval_context_tokens, safety_margin=1.0,
        )
        message = (
            f"Content from {source_url} is available but could not be shown "
            "within the available context budget. Try a narrower or more specific query."
        )
        if budget.fits(message):
            return message

        minimal = "Content unavailable within the available context budget."
        if budget.fits(minimal):
            return minimal

        # Budget smaller than even the minimal constant message -- hard-split
        # it deterministically rather than exceed the budget regardless.
        return split_text_to_budget(minimal, budget)[0]

    def _format_firecrawl_results(self, results: list[dict], template: dict) -> str:
        """
        Format Firecrawl results as human-readable text.

        This is the raw-content fallback used both for pages too small to
        chunk and for pages where chunking/ranking couldn't produce a
        result (indexing failure, no similarity matches, etc.). Its content
        section is a deterministic, bounded excerpt of the page -- never the
        whole page unconditionally -- with truncation disclosed.

        Args:
            results: List of Firecrawl result dictionaries
            template: The template being executed

        Returns:
            Formatted string representation
        """
        lines = []
        budget = self.retrieval_context_budget or resolve_embedding_budget(
            max_embedding_tokens=self.max_retrieval_context_tokens, safety_margin=1.0,
        )

        if not results:
            no_results_message = "No content was scraped."
            if budget.fits(no_results_message):
                return no_results_message
            return self._bounded_unavailable_message("the requested page")

        result = results[0]
        url = result.get('url', 'Unknown URL')
        success = result.get('success', False)

        if not success:
            lines.append(f"Failed to scrape content from: {url}")
            if 'error' in result:
                lines.append(f"Error: {result['error']}")
            failure_message = '\n'.join(lines)
            if budget.fits(failure_message):
                return failure_message
            return self._bounded_unavailable_message(url)

        lines.append(f"Successfully scraped content from: {url}")

        # Add page metadata if available
        if 'metadata' in result and result['metadata']:
            metadata = result['metadata']
            lines.append("\nPage Information:")
            if metadata.get('title'):
                lines.append(f"Title: {metadata['title']}")
            if metadata.get('description'):
                lines.append(f"Description: {metadata['description']}")
            if metadata.get('author'):
                lines.append(f"Author: {metadata['author']}")
            if metadata.get('language'):
                lines.append(f"Language: {metadata['language']}")

        raw_content = result.get('markdown') or result.get('html') or result.get('text') or ''
        content_label = 'Markdown' if result.get('markdown') else ('HTML' if result.get('html') else 'Text')

        link_lines: list[str] = []
        if result.get('links'):
            links = result['links']
            link_lines.append(f"\nFound {len(links)} links:")
            for i, link in enumerate(links[:10], 1):  # Show first 10 links
                link_lines.append(f"{i}. {link}")
            if len(links) > 10:
                link_lines.append(f"... and {len(links) - 10} more links")

        if not raw_content.strip():
            lines.append("\nNo content was extracted from the page.")
            lines.extend(link_lines)
            no_content_result = '\n'.join(lines)
            # Metadata (e.g. an arbitrarily long title) and links (arbitrary
            # URL lengths, up to 10 of them) are otherwise unbounded -- this
            # path must still respect the configured budget, not bypass it
            # just because there's no main content to size against it.
            if budget.fits(no_content_result):
                return no_content_result
            return self._bounded_unavailable_message(url)

        # Reserve for the label line, the truncation-disclosure line (using
        # its longest, "truncated" form), and the links section, so the
        # eventually-assembled output can never exceed the budget.
        truncation_notice = f"\n[Source: {url} -- content truncated; not the full page.]"
        label_reserved = budget.count(f"\n{content_label} Content (excerpt, truncated to fit the available context budget):\n").count
        reserved = (
            budget.count('\n'.join(lines)).count
            + (budget.count('\n'.join(link_lines)).count if link_lines else 0)
            + label_reserved
            + budget.count(truncation_notice).count
        )
        available = budget.effective_max_tokens - reserved - self._ESTIMATION_SLACK_TOKENS

        if available < self._MIN_USEFUL_CONTEXT_TOKENS:
            return self._bounded_unavailable_message(url)

        content_budget = resolve_embedding_budget(max_embedding_tokens=available, safety_margin=1.0)
        try:
            pieces = split_text_to_budget(raw_content, content_budget)
        except ValueError:
            return self._bounded_unavailable_message(url)
        excerpt, truncated = pieces[0], len(pieces) > 1

        label = f"{content_label} Content" + (" (excerpt, truncated to fit the available context budget)" if truncated else "")
        lines.append(f"\n{label}:\n{excerpt}")
        if truncated:
            lines.append(f"\n[Source: {url} -- content truncated; not the full page.]")
        lines.extend(link_lines)

        return '\n'.join(lines)


# Register the Firecrawl retriever
RetrieverFactory.register_retriever('intent_firecrawl', IntentFirecrawlRetriever)
logger.info("Registered IntentFirecrawlRetriever as 'intent_firecrawl'")
