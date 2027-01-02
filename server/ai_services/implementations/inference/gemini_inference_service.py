"""
Gemini inference service implementation using unified architecture.

Uses the google-genai SDK (replacement for deprecated google-generativeai).
"""

import json
from typing import Any, Optional
from collections.abc import AsyncGenerator
import asyncio
import logging
from urllib.parse import unquote

from ...base import ServiceType
from ...providers import GoogleBaseService
from ...providers.usage_reporting import UsageReportingMixin
from ...services import InferenceService, ToolCallingResult

logger = logging.getLogger(__name__)

# JSON Schema keywords that Gemini's function declarations accept.
_SCHEMA_KEYWORDS = frozenset({
    "type", "title", "description", "format", "nullable", "default", "example", "enum", "anyOf",
    "items", "minItems", "maxItems",
    "properties", "required", "propertyOrdering", "minProperties", "maxProperties",
    "minimum", "maximum", "minLength", "maxLength", "pattern",
})

# The ones of them that say what kind of value is expected.
_TYPE_KEYWORDS = frozenset({"type", "enum", "properties", "items", "anyOf"})

# How much JSON the $refs of one tool may add, in characters. Types that all
# refer to each other multiply at every level, and the declaration is sent
# again on every tool round; past this, a $ref is cut to its type.
_MAX_REF_CHARS = 50_000

# How many $refs deep a type is written out. A long chain of small types would
# hit Python's recursion limit before it used up _MAX_REF_CHARS.
_MAX_REF_DEPTH = 20


def _resolve_schema_ref(root: dict[str, Any], ref: Any) -> dict[str, Any] | None:
    """Return the schema that a local $ref (e.g. "#/$defs/Address") points to, or None."""
    if not isinstance(ref, str) or not ref.startswith("#"):
        return None
    pointer = unquote(ref[1:])
    if pointer and not pointer.startswith("/"):
        definitions = [*(root.get("$defs") or {}).values(), *(root.get("definitions") or {}).values()]
        return next((d for d in definitions if isinstance(d, dict) and d.get("$anchor") == pointer), None)
    target: Any = root
    for step in pointer.split("/")[1:]:
        if isinstance(target, dict):
            target = target.get(step.replace("~1", "/").replace("~0", "~"))
        elif isinstance(target, list) and step.isdecimal() and int(step) < len(target):
            target = target[int(step)]
        else:
            return None
    return target if isinstance(target, dict) else None


def _cut_schema(target: dict[str, Any]) -> dict[str, Any]:
    """Reduce a $ref's target to its type, without the schemas nested in it."""
    cut = {k: target[k] for k in ("type", "enum", "const") if k in target}
    if "type" not in cut and target.get("properties"):
        cut["type"] = "object"
    if "array" in (cut.get("type") or ()):
        cut["items"] = {}
    return cut


def _merge_schema(schema: dict[str, Any], other: dict[str, Any]) -> None:
    """
    Add the keywords of `other`, which applies as well, to `schema`.

    Where both set a keyword that can't be combined, such as 'description' or
    'anyOf', `schema` keeps its own.
    """
    for k, v in other.items():
        if k not in schema:
            schema[k] = v
        elif k == "properties":
            for name, prop in v.items():
                if name in schema[k]:
                    _merge_schema(schema[k][name], prop)
                else:
                    schema[k][name] = prop
        elif k == "items" and isinstance(v, dict) and isinstance(schema[k], dict):
            _merge_schema(schema[k], v)
        elif k == "required":
            schema[k] = list(dict.fromkeys([*schema[k], *v]))
        elif k == "enum":
            schema[k] = [item for item in schema[k] if item in v] or schema[k]
        elif k in ("minimum", "minLength", "minItems", "minProperties"):
            schema[k] = max(schema[k], v)
        elif k in ("maximum", "maxLength", "maxItems", "maxProperties"):
            schema[k] = min(schema[k], v)


class GeminiInferenceService(UsageReportingMixin, InferenceService, GoogleBaseService):
    """
    Gemini inference service using unified architecture.

    Gemini is Google's latest multimodal AI model with:
    - Advanced reasoning capabilities
    - Long context windows
    - Multimodal understanding (text, images, video, audio)
    - Native code generation
    """

    def __init__(self, config: dict[str, Any]):
        """Initialize the Gemini inference service."""
        GoogleBaseService.__init__(self, config, ServiceType.INFERENCE, "gemini")

        self.temperature = self._get_temperature(default=0.7)
        self.max_tokens = self._get_max_tokens(default=2048)
        self.top_p = self._get_top_p(default=1.0)
        self.top_k = self._get_top_k(default=40)
        self.disable_safety = config.get('disable_safety', False)

    def _build_config(self, system_instruction: Optional[str] = None, web_search: bool = False, **kwargs):
        """Build GenerateContentConfig from parameters."""
        from google.genai import types

        config_params = {
            "temperature": kwargs.get('temperature', self.temperature),
            "max_output_tokens": kwargs.get('max_tokens', self.max_tokens),
            "top_p": kwargs.get('top_p', self.top_p),
            "top_k": kwargs.get('top_k', self.top_k),
        }

        if system_instruction:
            config_params["system_instruction"] = system_instruction

        # Enable Google Search grounding when web search is requested
        if web_search:
            config_params["tools"] = [types.Tool(google_search=types.GoogleSearch())]

        if self.disable_safety:
            config_params["safety_settings"] = [
                types.SafetySetting(category="HARM_CATEGORY_HARASSMENT", threshold="BLOCK_NONE"),
                types.SafetySetting(category="HARM_CATEGORY_HATE_SPEECH", threshold="BLOCK_NONE"),
                types.SafetySetting(category="HARM_CATEGORY_SEXUALLY_EXPLICIT", threshold="BLOCK_NONE"),
                types.SafetySetting(category="HARM_CATEGORY_DANGEROUS_CONTENT", threshold="BLOCK_NONE"),
            ]

        thinking_level = self._resolve_thinking_level(kwargs)
        if thinking_level:
            config_params["thinking_config"] = types.ThinkingConfig(thinking_level=thinking_level)

        return types.GenerateContentConfig(**config_params)

    def _supports_thinking_level(self) -> bool:
        """
        Return whether the current model supports the thinking_level parameter.

        See https://ai.google.dev/gemini-api/docs/thinking
        """
        model_name = (self.model or "").lower()
        supported_prefixes = (
            "gemini-2.5",
            "gemini-3",
        )
        return model_name.startswith(supported_prefixes)

    def _resolve_thinking_level(self, kwargs: dict[str, Any]) -> Any:
        """
        Resolve the thinking level for the current request.

        Accepts either the Gemini-native ``thinking_level`` kwarg or the
        provider-agnostic ``effort`` override (shared with allowed_models
        overrides), falling back to the same keys in inference.yaml. Returns
        None when the current model doesn't support thinking level control.
        """
        if not self._supports_thinking_level():
            kwargs.pop("thinking_level", None)
            kwargs.pop("effort", None)
            return None

        thinking_level = kwargs.pop("thinking_level", None)
        if thinking_level is None:
            thinking_level = kwargs.pop("effort", None)
        if thinking_level is None:
            provider_config = self._extract_provider_config()
            thinking_level = provider_config.get("thinking_level") or provider_config.get("effort")
        return thinking_level

    @staticmethod
    def _extract_system_and_contents(
        messages: list[dict[str, Any]],
    ) -> tuple[Optional[str], list[dict[str, Any]]]:
        """Split an OpenAI-format messages list into a Gemini system instruction and contents.

        Gemini requires:
        - system prompt passed separately as system_instruction (not in contents)
        - role "assistant" renamed to "model"
        - each turn wrapped as {"role": ..., "parts": [{"text": ...}]}
        """
        system_instruction = None
        contents = []
        for msg in messages:
            role = msg.get('role', 'user')
            content = msg.get('content', '')
            if role == 'system':
                system_instruction = content
            elif role == 'user':
                contents.append({"role": "user", "parts": [{"text": content}]})
            elif role == 'assistant':
                contents.append({"role": "model", "parts": [{"text": content}]})
        return system_instruction, contents

    def _extract_text(self, response) -> str:
        """Extract text from a Gemini response, with error checking."""
        if not response.candidates:
            raise ValueError("No candidates returned from Gemini")

        candidate = response.candidates[0]

        # Check finish reason
        finish_reason = getattr(candidate, 'finish_reason', None)
        if finish_reason == 2:  # SAFETY
            raise ValueError("Response blocked due to safety concerns")
        elif finish_reason == 3:  # RECITATION
            raise ValueError("Response blocked due to recitation concerns")
        elif finish_reason == 4:  # OTHER
            raise ValueError("Response blocked for other reasons")

        if not candidate.content or not candidate.content.parts:
            raise ValueError("No content parts in response")

        first_part = candidate.content.parts[0]
        if not hasattr(first_part, 'text') or not first_part.text:
            raise ValueError("No text content in response part")

        return first_part.text

    @staticmethod
    def _format_grounding_sources(candidate) -> str:
        """Format grounding_metadata web sources as a markdown citation list, if present."""
        grounding_metadata = getattr(candidate, 'grounding_metadata', None)
        if not grounding_metadata:
            return ""

        chunks = getattr(grounding_metadata, 'grounding_chunks', None)
        if not chunks:
            return ""

        seen_uris = set()
        lines = []
        for chunk in chunks:
            web = getattr(chunk, 'web', None)
            uri = getattr(web, 'uri', None) if web else None
            if not uri or uri in seen_uris:
                continue
            seen_uris.add(uri)
            title = getattr(web, 'title', None) or uri
            lines.append(f"- [{title}]({uri})")

        if not lines:
            return ""

        return "\n\n**Sources:**\n" + "\n".join(lines)

    async def generate_with_tools(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        **kwargs,
    ) -> ToolCallingResult:
        """Single round of tool-enabled generation using the Gemini API."""
        usage_sink = self._take_usage_sink(kwargs)
        if not self.initialized:
            await self.initialize()

        from google.genai import types as gtypes

        # Convert OpenAI-format tools to Gemini FunctionDeclarations.
        # Reduce the parameters to the keywords Gemini has — its
        # FunctionDeclaration Pydantic model uses extra=forbid and rejects
        # any other (e.g. MCP servers include $schema).
        function_declarations = []
        for tool in tools:
            fn = tool.get("function", {})
            parameters = fn.get("parameters") or {"type": "object", "properties": {}}
            parameters = self._strip_schema_meta(parameters)
            function_declarations.append(
                gtypes.FunctionDeclaration(
                    name=fn.get("name", ""),
                    description=fn.get("description", ""),
                    parameters=parameters,
                )
            )

        # Convert messages, handling tool call history
        system_instruction, contents = self._extract_system_and_contents_for_tools(messages)

        client = self._get_client()

        config_kwargs: dict[str, Any] = {
            "temperature": kwargs.get("temperature", self.temperature),
            "max_output_tokens": kwargs.get("max_tokens", self.max_tokens),
            "system_instruction": system_instruction,
        }
        # Omit tools when none are offered — the final synthesis call passes []
        # on purpose to force a text answer instead of further tool calls.
        if function_declarations:
            config_kwargs["tools"] = [
                gtypes.Tool(function_declarations=function_declarations)
            ]

        thinking_level = self._resolve_thinking_level(kwargs)
        if thinking_level:
            config_kwargs["thinking_config"] = gtypes.ThinkingConfig(thinking_level=thinking_level)

        try:
            response = await asyncio.to_thread(
                client.models.generate_content,
                model=self.model,
                contents=contents,
                config=gtypes.GenerateContentConfig(**config_kwargs),
            )
        except Exception as e:  # noqa: BLE001 - provider boundary fallback
            self._handle_google_error(e, "tool-calling generation")
            raise

        usage = getattr(response, "usage_metadata", None)
        if usage is not None:
            self._report_usage(
                usage_sink,
                getattr(usage, "prompt_token_count", None),
                self._billed_completion_tokens(usage),
                reasoning_tokens=getattr(usage, "thoughts_token_count", None),
            )

        if not response.candidates:
            return ToolCallingResult(
                text=None,
                tool_calls=None,
                assistant_message={"role": "assistant", "content": None},
                finish_reason="stop",
            )

        candidate = response.candidates[0]
        text = None
        tool_calls_result = None
        function_call_parts = []

        for part in (candidate.content.parts if candidate.content else []):
            if hasattr(part, "function_call") and part.function_call:
                function_call_parts.append(part)
            elif hasattr(part, "text") and part.text:
                text = part.text

        if function_call_parts:
            tool_calls_result = []
            for idx, part in enumerate(function_call_parts):
                fc = part.function_call
                args = dict(fc.args) if fc.args else {}
                # Include the index so parallel calls to the same tool in one
                # turn get distinct ids (Gemini omits call ids of its own).
                tool_calls_result.append({
                    "id": f"gemini_{fc.name}_{idx}",
                    "name": fc.name,
                    "arguments": args,
                })

        # Build OpenAI-format assistant message for the loop.
        # Also stash the raw Gemini Content under _gemini_raw_content so that
        # _extract_system_and_contents_for_tools can echo it back verbatim on
        # the next round. Thinking models (gemini-3.1-pro-preview and similar)
        # embed a thought_signature in function_call Parts; reconstructing the
        # parts from the OpenAI format drops it and causes a 400 on round 2+.
        assistant_msg: dict[str, Any] = {"role": "assistant", "content": text}
        if tool_calls_result:
            assistant_msg["tool_calls"] = [
                {
                    "id": tc["id"],
                    "type": "function",
                    "function": {
                        "name": tc["name"],
                        "arguments": json.dumps(tc["arguments"]),
                    },
                }
                for tc in tool_calls_result
            ]
        if candidate.content is not None:
            assistant_msg["_gemini_raw_content"] = candidate.content

        return ToolCallingResult(
            text=text,
            tool_calls=tool_calls_result,
            assistant_message=assistant_msg,
            finish_reason=str(getattr(candidate, "finish_reason", "stop")),
        )

    @staticmethod
    def _extract_system_and_contents_for_tools(
        messages: list[dict[str, Any]],
    ) -> tuple[Optional[str], list[dict[str, Any]]]:
        """Convert OpenAI messages (including tool history) to Gemini contents format."""
        system_instruction = None
        contents = []
        i = 0
        while i < len(messages):
            msg = messages[i]
            role = msg.get("role", "user")
            if role == "system":
                system_instruction = msg.get("content", "")
            elif role == "assistant":
                # Prefer the raw Gemini Content when available — it preserves
                # thought_signature in function_call Parts, which thinking models
                # (e.g. gemini-3.1-pro-preview) require to be echoed back verbatim.
                raw = msg.get("_gemini_raw_content")
                if raw is not None:
                    contents.append(raw)
                else:
                    # Fallback: reconstruct from OpenAI-format fields (no thought_signature,
                    # works for non-thinking models or single-round calls).
                    parts = []
                    if msg.get("content"):
                        parts.append({"text": msg["content"]})
                    for tc in msg.get("tool_calls", []):
                        parts.append({
                            "function_call": {
                                "name": tc["function"]["name"],
                                "args": json.loads(tc["function"].get("arguments") or "{}"),
                            }
                        })
                    if parts:
                        contents.append({"role": "model", "parts": parts})
            elif role == "tool":
                # Collect consecutive tool results into one user turn
                fn_responses = []
                while i < len(messages) and messages[i].get("role") == "tool":
                    t = messages[i]
                    # Find the original tool name from previous assistant turn
                    fn_name = t.get("name", "tool")
                    fn_responses.append({
                        "function_response": {
                            "name": fn_name,
                            "response": {"result": t.get("content", "")},
                        }
                    })
                    i += 1
                contents.append({"role": "user", "parts": fn_responses})
                continue
            else:
                contents.append({"role": "user", "parts": [{"text": msg.get("content", "")}]})
            i += 1
        return system_instruction, contents

    @staticmethod
    def _strip_schema_meta(schema: dict[str, Any]) -> dict[str, Any]:
        """
        Convert a tool's JSON Schema to the subset Gemini's Schema type has.

        Gemini's Pydantic model uses extra=forbid, so one unknown keyword in
        one MCP tool (e.g. 'exclusiveMinimum' from Field(gt=0), '$schema',
        'deprecated' or a vendor extension like 'x-mcp-header') raises a
        ValidationError and fails the whole request. Only the keywords in
        _SCHEMA_KEYWORDS are kept. 'additionalProperties' is left out of them:
        the SDK accepts it, but the API rejects it as an unknown field.

        Keywords that carry a type are rewritten instead of dropped:
        - '$ref' and 'allOf' are written out in place. A type that refers to
          itself is cut at its second occurrence, and any type past
          _MAX_REF_DEPTH or once _MAX_REF_CHARS is used up.
        - 'oneOf' becomes 'anyOf', and a string 'const' a one-value 'enum'.
          If a branch has no type, such as {"required": ["a"]}, the whole
          union is left out: without that branch it would exclude valid values.
        - a union 'type' (e.g. ["string", "number"]) keeps its first
          non-'null' entry, since Gemini only accepts a single type string.
        - non-string 'enum' values (e.g. booleans) are JSON-stringified, since
          Gemini's enum is string-only.
        """
        if not isinstance(schema, dict):
            return schema

        ref_chars_left = _MAX_REF_CHARS

        def convert(node: Any, seen: tuple[str, ...]) -> dict[str, Any]:
            nonlocal ref_chars_left
            if not isinstance(node, dict):
                return {}  # a boolean schema, which Gemini doesn't have
            cleaned: dict[str, Any] = {}
            for k, v in node.items():
                if k == "oneOf":
                    k = "anyOf"
                elif k == "const" and isinstance(v, str):
                    k, v = "enum", [v]
                if k not in _SCHEMA_KEYWORDS or v is None:
                    continue
                if k == "type" and isinstance(v, list):
                    non_null = [t for t in v if t != "null"]
                    v = non_null[0] if non_null else v[0]
                elif k == "enum" and isinstance(v, list):
                    v = [item if isinstance(item, str) else json.dumps(item) for item in v]
                elif k == "properties" and isinstance(v, dict):
                    # The keys here are parameter names, not keywords
                    v = {name: convert(prop, seen) for name, prop in v.items()}
                elif k == "items":
                    v = [convert(item, seen) for item in v] if isinstance(v, list) else convert(v, seen)
                elif k == "anyOf":
                    v = [convert(item, seen) for item in v]
                    if not all(branch.keys() & _TYPE_KEYWORDS for branch in v):
                        continue
                cleaned[k] = v

            merged = [convert(part, seen) for part in node.get("allOf") or []]
            ref = node.get("$ref")
            target = _resolve_schema_ref(schema, ref)
            if target is not None:
                size = len(json.dumps(target))
                if ref in seen or len(seen) >= _MAX_REF_DEPTH or size > ref_chars_left:
                    cut = _cut_schema(target)
                    if "enum" in cut or "const" in cut:
                        size = len(json.dumps(cut))
                        if size > ref_chars_left:
                            cut.pop("enum", None)
                            cut.pop("const", None)
                        else:
                            ref_chars_left -= size
                    merged.append(convert(cut, seen))
                else:
                    ref_chars_left -= size
                    merged.append(convert(target, (*seen, ref)))
            for part in merged:
                _merge_schema(cleaned, part)
            return cleaned

        return convert(schema, ())

    @staticmethod
    def _billed_completion_tokens(usage) -> int:
        """
        Completion-side token count actually billed by Gemini.

        candidates_token_count alone excludes thoughts_token_count (the
        separately reported reasoning/thinking tokens on models with
        thinking enabled), even though those tokens are billed as output —
        omitting them understates both tokens and estimated cost for
        reasoning-enabled requests.
        """
        candidates = getattr(usage, "candidates_token_count", None) or 0
        thoughts = getattr(usage, "thoughts_token_count", None) or 0
        return candidates + thoughts

    async def generate(self, prompt: str, **kwargs) -> str:
        """Generate response using Gemini."""
        usage_sink = self._take_usage_sink(kwargs)
        if not self.initialized:
            await self.initialize()

        try:
            kwargs.pop('api_key', None)
            messages = kwargs.pop('messages', None)
            web_search = kwargs.pop('web_search', False)
            client = self._get_client()

            if messages:
                system_instruction, contents = self._extract_system_and_contents(messages)
                config = self._build_config(system_instruction=system_instruction, web_search=web_search, **kwargs)
            else:
                contents = prompt
                config = self._build_config(web_search=web_search, **kwargs)

            response = await asyncio.to_thread(
                client.models.generate_content,
                model=self.model,
                contents=contents,
                config=config,
            )

            usage = getattr(response, "usage_metadata", None)
            if usage is not None:
                self._report_usage(
                    usage_sink,
                    getattr(usage, "prompt_token_count", None),
                    self._billed_completion_tokens(usage),
                    reasoning_tokens=getattr(usage, "thoughts_token_count", None),
                )

            text = self._extract_text(response)
            if web_search:
                text += self._format_grounding_sources(response.candidates[0])
            return text

        except Exception as e:  # noqa: BLE001 - provider boundary fallback
            self._handle_google_error(e, "text generation")
            raise

    async def generate_stream(self, prompt: str, **kwargs) -> AsyncGenerator[str, None]:
        """Generate streaming response using Gemini."""
        usage_sink = self._take_usage_sink(kwargs)
        if not self.initialized:
            await self.initialize()

        try:
            kwargs.pop('api_key', None)
            messages = kwargs.pop('messages', None)
            web_search = kwargs.pop('web_search', False)
            client = self._get_client()

            if messages:
                system_instruction, contents = self._extract_system_and_contents(messages)
                config = self._build_config(system_instruction=system_instruction, web_search=web_search, **kwargs)
            else:
                contents = prompt
                config = self._build_config(web_search=web_search, **kwargs)

            response_iter = client.models.generate_content_stream(
                model=self.model,
                contents=contents,
                config=config,
            )

            last_candidate = None
            last_usage = None
            for chunk in response_iter:
                if getattr(chunk, "usage_metadata", None) is not None:
                    last_usage = chunk.usage_metadata
                if chunk.candidates:
                    last_candidate = chunk.candidates[0]
                    if last_candidate.content and last_candidate.content.parts:
                        part = last_candidate.content.parts[0]
                        if hasattr(part, 'text') and part.text:
                            yield part.text
                            await asyncio.sleep(0)

            if last_usage is not None:
                self._report_usage(
                    usage_sink,
                    getattr(last_usage, "prompt_token_count", None),
                    self._billed_completion_tokens(last_usage),
                    reasoning_tokens=getattr(last_usage, "thoughts_token_count", None),
                )

            if web_search and last_candidate is not None:
                sources = self._format_grounding_sources(last_candidate)
                if sources:
                    yield sources

        except Exception as e:  # noqa: BLE001 - provider boundary fallback
            self._handle_google_error(e, "streaming generation")
            yield f"Error: {e!s}"
