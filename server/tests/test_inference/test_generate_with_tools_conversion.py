#!/usr/bin/env python3
"""
Unit tests for the message-format conversion logic used by generate_with_tools.

These translations (OpenAI tool-call format <-> each provider's native format)
are the most regression-prone part of the MCP agent feature and are testable
without any network access or full service construction:

  - Gemini: _strip_schema_meta, _extract_system_and_contents_for_tools (static)
  - Anthropic: _convert_messages_for_tools (instance method, but only depends on
    the static _extract_system_message, so we bypass __init__ with __new__)
"""

import json
import os
import sys
from types import SimpleNamespace

import pytest
from google.genai import types

server_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.append(server_dir)

from ai_services.implementations.inference.gemini_inference_service import GeminiInferenceService
from ai_services.implementations.inference.anthropic_inference_service import AnthropicInferenceService
from ai_services.implementations.inference.ollama_inference_service import OllamaInferenceService
from ai_services.implementations.inference.ollama_cloud_inference_service import OllamaCloudInferenceService
from ai_services.implementations.inference.vllm_inference_service import VLLMInferenceService
from ai_services.errors import ProviderServiceError


# ----------------------------------------------------------------------------
# Gemini: $schema stripping
# ----------------------------------------------------------------------------

class TestGeminiStripSchemaMeta:
    def test_strips_top_level_dollar_fields(self):
        cleaned = GeminiInferenceService._strip_schema_meta(
            {
                "$schema": "http://json-schema.org/draft-07/schema#",
                "$id": "x",
                "type": "object",
                "properties": {"a": {"type": "string"}},
            }
        )
        assert "$schema" not in cleaned
        assert "$id" not in cleaned
        assert cleaned["type"] == "object"
        assert cleaned["properties"] == {"a": {"type": "string"}}

    def test_strips_nested_dollar_fields(self):
        cleaned = GeminiInferenceService._strip_schema_meta(
            {
                "type": "object",
                "properties": {
                    "inner": {"$schema": "draft-07", "type": "string"},
                },
                "items": [{"$ref": "#/d", "type": "number"}],
            }
        )
        assert "$schema" not in cleaned["properties"]["inner"]
        assert cleaned["properties"]["inner"]["type"] == "string"
        assert cleaned["items"][0] == {"type": "number"}

    def test_non_dict_returned_unchanged(self):
        assert GeminiInferenceService._strip_schema_meta("nope") == "nope"

    def test_strips_vendor_x_prefixed_fields(self):
        cleaned = GeminiInferenceService._strip_schema_meta(
            {
                "type": "object",
                "properties": {
                    "owner": {"type": "string", "x-mcp-header": "owner"},
                    "repo": {"type": "string", "x-mcp-header": "repo"},
                },
            }
        )
        assert "x-mcp-header" not in cleaned["properties"]["owner"]
        assert "x-mcp-header" not in cleaned["properties"]["repo"]
        assert cleaned["properties"]["owner"]["type"] == "string"
        assert cleaned["properties"]["repo"]["type"] == "string"

    def test_strips_deprecated_field(self):
        cleaned = GeminiInferenceService._strip_schema_meta(
            {
                "type": "object",
                "properties": {
                    "content": {"type": "string", "deprecated": True},
                    "mimeType": {"type": "string", "deprecated": True},
                },
            }
        )
        assert "deprecated" not in cleaned["properties"]["content"]
        assert "deprecated" not in cleaned["properties"]["mimeType"]
        assert cleaned["properties"]["content"]["type"] == "string"

    def test_union_type_list_collapsed_to_first_non_null(self):
        cleaned = GeminiInferenceService._strip_schema_meta(
            {"type": ["string", "number", "boolean"], "properties": {}}
        )
        assert cleaned["type"] == "string"

    def test_union_type_list_drops_null_entry(self):
        cleaned = GeminiInferenceService._strip_schema_meta(
            {"type": ["null", "integer"]}
        )
        assert cleaned["type"] == "integer"

    def test_non_string_enum_values_are_stringified(self):
        cleaned = GeminiInferenceService._strip_schema_meta(
            {"type": "boolean", "enum": [True, False]}
        )
        assert cleaned["enum"] == ["true", "false"]

    @pytest.mark.parametrize("keyword, value", [
        ("exclusiveMinimum", 0),      # Field(gt=0)
        ("multipleOf", 5),
        ("examples", [10]),
        ("readOnly", True),
    ])
    def test_keyword_unknown_to_gemini_does_not_fail_the_declaration(self, keyword, value):
        cleaned = GeminiInferenceService._strip_schema_meta(
            {"type": "object", "properties": {"limit": {"type": "integer", keyword: value}}}
        )
        types.FunctionDeclaration(name="search", parameters=cleaned)
        assert cleaned["properties"]["limit"] == {"type": "integer"}

    def test_refs_are_written_out(self):
        # What Pydantic generates for list[Address] and an enum with a description
        address = {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}
        cleaned = GeminiInferenceService._strip_schema_meta(
            {
                "type": "object",
                "properties": {
                    "addresses": {"type": "array", "items": {"$ref": "#/$defs/Address"}},
                    "status": {"allOf": [{"$ref": "#/$defs/Status"}], "description": "Order status"},
                },
                "$defs": {"Address": address, "Status": {"type": "string", "enum": ["new", "paid"]}},
            }
        )
        assert cleaned["properties"] == {
            "addresses": {"type": "array", "items": address},
            "status": {"type": "string", "enum": ["new", "paid"], "description": "Order status"},
        }

    def test_recursive_ref_is_cut(self):
        node = {"type": "object", "properties": {"child": {"$ref": "#/$defs/Node"}}}
        cleaned = GeminiInferenceService._strip_schema_meta(
            {"type": "object", "properties": {"tree": {"$ref": "#/$defs/Node"}}, "$defs": {"Node": node}}
        )
        assert cleaned["properties"]["tree"] == {"type": "object", "properties": {"child": {"type": "object"}}}

    def test_const_and_one_of_are_rewritten(self):
        cleaned = GeminiInferenceService._strip_schema_meta(
            {"oneOf": [{"type": "string", "const": "fast"}, {"type": "integer", "const": 1}]}
        )
        assert cleaned == {"anyOf": [{"type": "string", "enum": ["fast"]}, {"type": "integer"}]}

    def test_parameter_named_like_a_keyword_is_kept(self):
        schema = {
            "type": "object",
            "properties": {"deprecated": {"type": "boolean"}, "$filter": {"type": "string"}},
            "required": ["deprecated"],
        }
        assert GeminiInferenceService._strip_schema_meta(schema) == schema

    @staticmethod
    def _convert(properties, **root):
        """Convert an object schema, check the SDK accepts it, and return its properties."""
        cleaned = GeminiInferenceService._strip_schema_meta({"type": "object", "properties": properties, **root})
        types.FunctionDeclaration(name="tool", parameters=cleaned)
        return cleaned["properties"]

    @pytest.mark.parametrize("keyword", ["required", "properties"])
    def test_null_keyword_in_referenced_type(self, keyword):
        target = {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"], keyword: None}
        props = self._convert({"a": {"$ref": "#/$defs/A"}}, **{"$defs": {"A": target}})
        assert props["a"] == {k: v for k, v in target.items() if v is not None}

    def test_mutually_referencing_types_stay_small(self):
        names = [f"T{i}" for i in range(12)]
        defs = {
            name: {
                "type": "object",
                "properties": {
                    **{f"f{i}": {"type": "string", "description": "x" * 200} for i in range(40)},
                    **{other: {"$ref": f"#/$defs/{other}"} for other in names},
                },
            }
            for name in names
        }
        defs["Mode"] = {"type": "string", "enum": ["a", "b"]}
        props = self._convert({"t": {"$ref": "#/$defs/T0"}, "mode": {"$ref": "#/$defs/Mode"}}, **{"$defs": defs})
        assert len(json.dumps(props)) < 100_000
        # Reached after the budget is spent, and still declared with its own type
        assert props["mode"] == {"type": "string", "enum": ["a", "b"]}

    @pytest.mark.parametrize("size", [1_000, 4_000])  # below and above the whole budget
    def test_repeated_large_enum_stays_small(self, size):
        big = {"type": "string", "enum": [f"value-{i:05d}" for i in range(size)]}
        props = self._convert({f"p{i}": {"$ref": "#/$defs/Big"} for i in range(100)}, **{"$defs": {"Big": big}})
        assert len(json.dumps(props)) < 60_000
        assert all(prop["type"] == "string" for prop in props.values())

    def test_long_chain_of_refs_is_cut(self):
        defs = {f"N{i}": {"properties": {"n": {"$ref": f"#/$defs/N{i + 1}"}}} for i in range(1_100)}
        props = self._convert({"a": {"$ref": "#/$defs/N0"}}, **{"$defs": defs})
        assert props["a"]["properties"]["n"]["properties"]["n"]

    def test_recursive_ref_is_cut_to_its_own_type(self):
        nested = {"type": "array", "items": {"anyOf": [{"type": "string"}, {"$ref": "#/$defs/F"}]}}
        props = self._convert({"f": {"$ref": "#/$defs/F"}}, **{"$defs": {"F": nested}})
        assert props["f"]["items"]["anyOf"] == [{"type": "string"}, {"type": "array", "items": {}}]

    def test_property_described_in_several_parts_is_combined(self):
        cleaned = GeminiInferenceService._strip_schema_meta(
            {
                "properties": {"a": {"description": "d"}},
                "allOf": [
                    {"properties": {"a": {"type": "string"}}},
                    {"properties": {"a": {"enum": ["x", "y"]}}},
                ],
            }
        )
        assert cleaned["properties"]["a"] == {"description": "d", "type": "string", "enum": ["x", "y"]}

    def test_strictest_limits_win(self):
        props = self._convert({
            "n": {"type": "integer", "allOf": [{"minimum": 0, "maximum": 9}, {"minimum": 5, "maximum": 20}]},
            "s": {"type": "string", "allOf": [{"enum": ["a", "b"]}, {"enum": ["b", "c"]}]},
        })
        assert props["n"] == {"type": "integer", "minimum": 5, "maximum": 9}
        assert props["s"] == {"type": "string", "enum": ["b"]}

    def test_one_of_with_only_untyped_branches_is_dropped(self):
        schema = {"type": "object", "properties": {"a": {"type": "string"}, "b": {"type": "string"}}}
        cleaned = GeminiInferenceService._strip_schema_meta(
            {**schema, "oneOf": [{"required": ["a"]}, {"required": ["b"]}]}
        )
        assert cleaned == schema

    @pytest.mark.parametrize("keyword", ["anyOf", "oneOf"])
    def test_union_with_an_untyped_branch_is_not_narrowed(self, keyword):
        props = self._convert({"a": {"description": "d", keyword: [{"type": "string"}, {"required": ["id"]}]}})
        assert props["a"] == {"description": "d"}

    @pytest.mark.parametrize("ref", [
        "#/properties/a/anyOf/0",     # through a list
        "#Foo",                       # $anchor
        "#/$defs/Foo%3CBar%3E",       # percent-encoded name
    ])
    def test_ref_forms_are_resolved(self, ref):
        props = self._convert(
            {"a": {"anyOf": [{"type": "string"}, {"type": "integer"}]}, "b": {"$ref": ref}},
            **{"$defs": {"Foo": {"$anchor": "Foo", "type": "string"}, "Foo<Bar>": {"type": "string"}}},
        )
        assert props["b"] == {"type": "string"}

    @pytest.mark.parametrize("ref", ["#Missing", "#/properties/a/anyOf/7", "#/$defs/Missing"])
    def test_unresolvable_ref_is_left_untyped(self, ref):
        props = self._convert({"a": {"anyOf": [{"type": "string"}]}, "b": {"$ref": ref}})
        assert props["b"] == {}


# ----------------------------------------------------------------------------
# Gemini: OpenAI messages -> Gemini contents
# ----------------------------------------------------------------------------

class TestGeminiExtractContentsForTools:
    def test_system_extracted_separately(self):
        system, contents = GeminiInferenceService._extract_system_and_contents_for_tools(
            [
                {"role": "system", "content": "be helpful"},
                {"role": "user", "content": "hi"},
            ]
        )
        assert system == "be helpful"
        assert contents == [{"role": "user", "parts": [{"text": "hi"}]}]

    def test_raw_gemini_content_preserved_verbatim(self):
        # Thinking models require the raw Content (with thought_signature) echoed
        # back. When _gemini_raw_content is present it must be used unchanged.
        sentinel = object()
        _, contents = GeminiInferenceService._extract_system_and_contents_for_tools(
            [
                {"role": "user", "content": "q"},
                {"role": "assistant", "content": None, "_gemini_raw_content": sentinel},
            ]
        )
        assert contents[-1] is sentinel

    def test_assistant_tool_calls_reconstructed_when_no_raw(self):
        _, contents = GeminiInferenceService._extract_system_and_contents_for_tools(
            [
                {
                    "role": "assistant",
                    "content": "thinking",
                    "tool_calls": [
                        {
                            "id": "x",
                            "type": "function",
                            "function": {
                                "name": "filesystem__read_file",
                                "arguments": json.dumps({"path": "/tmp/a"}),
                            },
                        }
                    ],
                }
            ]
        )
        model_turn = contents[-1]
        assert model_turn["role"] == "model"
        assert {"text": "thinking"} in model_turn["parts"]
        fc_part = [p for p in model_turn["parts"] if "function_call" in p][0]
        assert fc_part["function_call"]["name"] == "filesystem__read_file"
        assert fc_part["function_call"]["args"] == {"path": "/tmp/a"}

    def test_consecutive_tool_results_merged_into_one_user_turn(self):
        _, contents = GeminiInferenceService._extract_system_and_contents_for_tools(
            [
                {"role": "tool", "name": "a", "content": "r1"},
                {"role": "tool", "name": "b", "content": "r2"},
                {"role": "user", "content": "next"},
            ]
        )
        # First turn holds both function_responses, second is the user message
        assert contents[0]["role"] == "user"
        assert len(contents[0]["parts"]) == 2
        assert contents[0]["parts"][0]["function_response"]["name"] == "a"
        assert contents[0]["parts"][1]["function_response"]["name"] == "b"
        assert contents[1] == {"role": "user", "parts": [{"text": "next"}]}


# ----------------------------------------------------------------------------
# Anthropic: OpenAI messages -> Anthropic messages
# ----------------------------------------------------------------------------

class TestAnthropicConvertMessages:
    def _svc(self):
        # Bypass __init__ (no network / config needed) — the method only uses
        # the static _extract_system_message.
        return object.__new__(AnthropicInferenceService)

    def test_system_pulled_out(self):
        system, msgs = self._svc()._convert_messages_for_tools(
            [
                {"role": "system", "content": "sys"},
                {"role": "user", "content": "hi"},
            ]
        )
        assert system == "sys"
        assert msgs == [{"role": "user", "content": "hi"}]

    def test_assistant_tool_calls_become_tool_use_blocks(self):
        _, msgs = self._svc()._convert_messages_for_tools(
            [
                {
                    "role": "assistant",
                    "content": "let me check",
                    "tool_calls": [
                        {
                            "id": "tu_1",
                            "type": "function",
                            "function": {
                                "name": "github__list_issues",
                                "arguments": json.dumps({"state": "open"}),
                            },
                        }
                    ],
                }
            ]
        )
        blocks = msgs[0]["content"]
        assert {"type": "text", "text": "let me check"} in blocks
        tool_use = [b for b in blocks if b["type"] == "tool_use"][0]
        assert tool_use["id"] == "tu_1"
        assert tool_use["name"] == "github__list_issues"
        assert tool_use["input"] == {"state": "open"}

    def test_consecutive_tool_results_merged_into_one_user_turn(self):
        _, msgs = self._svc()._convert_messages_for_tools(
            [
                {"role": "tool", "tool_call_id": "tu_1", "content": "r1"},
                {"role": "tool", "tool_call_id": "tu_2", "content": "r2"},
            ]
        )
        assert len(msgs) == 1
        assert msgs[0]["role"] == "user"
        results = msgs[0]["content"]
        assert len(results) == 2
        assert results[0] == {"type": "tool_result", "tool_use_id": "tu_1", "content": "r1"}
        assert results[1] == {"type": "tool_result", "tool_use_id": "tu_2", "content": "r2"}


class _FakeAnthropicStream:
    def __init__(self, response):
        self._response = response

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_value, traceback):
        return False

    async def get_final_message(self):
        return self._response


class _FakeAnthropicMessages:
    def __init__(self, response):
        self._response = response
        self.stream_params = None

    def stream(self, **params):
        self.stream_params = params
        return _FakeAnthropicStream(self._response)


class TestAnthropicToolCallingStreaming:
    async def test_tool_calls_are_read_from_final_stream_message(self):
        service = AnthropicInferenceService({
            "inference": {
                "anthropic": {
                    "api_key": "test-key",
                    "model": "claude-sonnet-4-5-20250929",
                }
            }
        })
        service.initialized = True
        messages = _FakeAnthropicMessages(SimpleNamespace(
            content=[SimpleNamespace(
                type="tool_use",
                id="toolu_1",
                name="read_file",
                input={"path": "/tmp/example.txt"},
            )],
            stop_reason="tool_use",
        ))
        service.client = SimpleNamespace(messages=messages)

        result = await service.generate_with_tools(
            [{"role": "user", "content": "Read the file"}],
            [{
                "type": "function",
                "function": {
                    "name": "read_file",
                    "description": "Read a file",
                    "parameters": {"type": "object", "properties": {}},
                },
            }],
        )

        assert messages.stream_params is not None
        assert result.tool_calls == [
            {"id": "toolu_1", "name": "read_file", "arguments": {"path": "/tmp/example.txt"}}
        ]
        assert result.assistant_message["tool_calls"][0]["function"]["name"] == "read_file"

    async def test_cache_prefix_len_adds_cache_control_breakpoint(self):
        """
        Regression: cache_prefix_len was accepted by generate()/generate_stream()
        but silently dropped by generate_with_tools() — every MCP-tool-calling
        turn (mcp_tools: true opportunistic path, or the explicit mcp-agent
        skill) therefore never got Anthropic's cache_control breakpoint, so
        cached_prompt_tokens stayed 0 forever on any adapter using tools.
        """
        service = AnthropicInferenceService({
            "inference": {"anthropic": {"api_key": "test-key", "model": "claude-sonnet-4-5-20250929"}}
        })
        service.initialized = True
        messages = _FakeAnthropicMessages(SimpleNamespace(
            content=[SimpleNamespace(type="text", text="done")],
            stop_reason="end_turn",
        ))
        service.client = SimpleNamespace(messages=messages)

        system = "You are ORBIT Assistant.\nCHART RULES...\n"
        tail = "\nIMPORTANT: current time is now."
        await service.generate_with_tools(
            [
                {"role": "system", "content": system + tail},
                {"role": "user", "content": "hello"},
            ],
            [],
            cache_prefix_len=len(system),
        )

        sent_system = messages.stream_params["system"]
        assert isinstance(sent_system, list)
        assert sent_system[0]["text"] == system
        assert sent_system[0]["cache_control"] == {"type": "ephemeral"}
        assert sent_system[1]["text"] == tail
        assert "cache_control" not in sent_system[1]

    async def test_cache_prefix_len_never_reaches_stream_kwargs(self):
        """cache_prefix_len must be consumed, never forwarded raw into the SDK call."""
        service = AnthropicInferenceService({
            "inference": {"anthropic": {"api_key": "test-key", "model": "claude-sonnet-4-5-20250929"}}
        })
        service.initialized = True
        messages = _FakeAnthropicMessages(SimpleNamespace(
            content=[SimpleNamespace(type="text", text="done")],
            stop_reason="end_turn",
        ))
        service.client = SimpleNamespace(messages=messages)

        await service.generate_with_tools(
            [{"role": "system", "content": "sys"}, {"role": "user", "content": "hello"}],
            [],
            cache_prefix_len=1,
        )

        assert "cache_prefix_len" not in messages.stream_params


# ----------------------------------------------------------------------------
# Ollama: OpenAI loop history -> Ollama /api/chat messages
# ----------------------------------------------------------------------------

class TestOllamaNormalizeMessages:
    _norm = staticmethod(OllamaInferenceService._normalize_messages_for_ollama)

    def test_tool_result_keeps_name_as_tool_name(self):
        # The loop emits role:"tool" with both name and tool_call_id; Ollama
        # needs tool_name to disambiguate parallel results.
        out = self._norm(
            [{"role": "tool", "tool_call_id": "c1", "name": "fs__read", "content": "data"}]
        )
        assert out == [{"role": "tool", "content": "data", "tool_name": "fs__read"}]

    def test_tool_result_without_name_omits_tool_name(self):
        out = self._norm([{"role": "tool", "content": "data"}])
        assert out == [{"role": "tool", "content": "data"}]

    def test_assistant_string_args_decoded_to_dict(self):
        out = self._norm(
            [
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {"id": "c1", "type": "function",
                         "function": {"name": "fs__read", "arguments": json.dumps({"path": "/x"})}}
                    ],
                }
            ]
        )
        assert out[0]["role"] == "assistant"
        assert out[0]["content"] == ""  # None coerced to "" for Ollama
        assert out[0]["tool_calls"][0]["function"] == {"name": "fs__read", "arguments": {"path": "/x"}}

    def test_assistant_dict_args_passed_through(self):
        out = self._norm(
            [
                {
                    "role": "assistant",
                    "content": "x",
                    "tool_calls": [
                        {"function": {"name": "t", "arguments": {"a": 1}}}
                    ],
                }
            ]
        )
        assert out[0]["tool_calls"][0]["function"]["arguments"] == {"a": 1}

    def test_malformed_args_become_empty_dict(self):
        out = self._norm(
            [
                {
                    "role": "assistant",
                    "content": "x",
                    "tool_calls": [
                        {"function": {"name": "t", "arguments": "{not json"}}
                    ],
                }
            ]
        )
        assert out[0]["tool_calls"][0]["function"]["arguments"] == {}

    def test_user_and_system_pass_through_unchanged(self):
        history = [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "hi"},
        ]
        assert self._norm(history) == history


# ----------------------------------------------------------------------------
# vLLM: direct (in-process) mode does not support tool calling
# ----------------------------------------------------------------------------

class TestVLLMDirectModeUnsupported:
    async def test_direct_mode_raises_not_implemented(self):
        # Bypass __init__ (no engine load / network) and set only the two
        # attributes the method reads before the mode guard fires.
        svc = object.__new__(VLLMInferenceService)
        svc.initialized = True
        svc.mode = "direct"
        with pytest.raises(NotImplementedError, match="only supported in API mode"):
            await svc.generate_with_tools([{"role": "user", "content": "hi"}], [])


# ----------------------------------------------------------------------------
# Ollama Cloud: SDK ChatResponse -> ToolCallingResult
# ----------------------------------------------------------------------------

class _FakeFn:
    def __init__(self, name, arguments):
        self.name = name
        self.arguments = arguments


class _FakeToolCall:
    def __init__(self, name, arguments):
        self.function = _FakeFn(name, arguments)


class _FakeMessage:
    def __init__(self, content=None, tool_calls=None):
        self.content = content
        self.tool_calls = tool_calls


class _FakeChatResponse:
    def __init__(self, message):
        self.message = message


class TestOllamaCloudToolCalling:
    def _svc(self, response):
        # Bypass __init__ (no network) and stub the SDK client's chat().
        svc = object.__new__(OllamaCloudInferenceService)
        svc.initialized = True
        svc.model = "gpt-oss:120b"
        svc.think = False
        svc._default_options = {"temperature": 0.1}
        captured = {}

        async def _chat(**kwargs):
            captured.update(kwargs)
            return response

        svc.client = type("_Client", (), {"chat": staticmethod(_chat)})()
        return svc, captured

    async def test_tool_calls_normalized_with_synthetic_ids(self):
        # The Ollama SDK returns dict arguments and no call id.
        resp = _FakeChatResponse(_FakeMessage(
            content=None,
            tool_calls=[_FakeToolCall("filesystem__read_file", {"path": "/tmp/x"})],
        ))
        svc, captured = self._svc(resp)
        tools = [{"type": "function", "function": {"name": "filesystem__read_file", "parameters": {}}}]

        result = await svc.generate_with_tools([{"role": "user", "content": "read it"}], tools)

        assert result.finish_reason == "tool_calls"
        tc = result.tool_calls[0]
        assert tc["name"] == "filesystem__read_file"
        assert tc["arguments"] == {"path": "/tmp/x"}      # dict args preserved
        assert tc["id"].startswith("call_")               # synthetic id generated
        oai = result.assistant_message["tool_calls"][0]
        assert json.loads(oai["function"]["arguments"]) == {"path": "/tmp/x"}  # OpenAI = JSON string
        assert captured["tools"] == tools                 # tools forwarded to the SDK

    async def test_empty_tools_omitted_and_plain_text(self):
        # The final synthesis call passes [] — tools must be omitted, and a
        # plain text answer parses with finish_reason "stop".
        resp = _FakeChatResponse(_FakeMessage(content="here is the answer", tool_calls=None))
        svc, captured = self._svc(resp)

        result = await svc.generate_with_tools([{"role": "user", "content": "hi"}], [])

        assert result.text == "here is the answer"
        assert result.tool_calls is None
        assert result.finish_reason == "stop"
        assert "tools" not in captured  # empty tools list omitted

    async def test_provider_error_is_sanitized(self):
        class _BillingError(Exception):
            status_code = 403

        raw_error = _BillingError(
            "your subscription payment is past due. update your payment method"
        )
        svc, _ = self._svc(None)

        async def _failing_chat(**kwargs):
            raise raw_error

        svc.client = type("_Client", (), {"chat": staticmethod(_failing_chat)})()

        with pytest.raises(ProviderServiceError) as exc_info:
            await svc.generate_with_tools([{"role": "user", "content": "hi"}], [])

        assert exc_info.value.user_message == (
            "The AI service rejected this request. Please contact your administrator."
        )
        assert "past due" not in exc_info.value.user_message
        assert exc_info.value.original_error is raw_error
