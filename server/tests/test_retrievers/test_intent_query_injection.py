"""
Regression tests for GHSA-8rc6-xvj3-j4pj: query injection in non-SQL intent
retrievers via unescaped NL-extracted string parameters.

Values are never modified; a value that could change the structure of the query
it is written into is rejected, so the request fails closed.
"""

import json
import os
import sys
from types import SimpleNamespace

import pytest

_server_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _server_dir not in sys.path:
    sys.path.insert(0, _server_dir)

from retrievers.implementations.intent.intent_agent_retriever import IntentAgentRetriever
from retrievers.implementations.intent.intent_elasticsearch_retriever import (
    IntentElasticsearchRetriever,
)
from retrievers.implementations.intent.intent_http_json_retriever import IntentHTTPJSONRetriever
from retrievers.implementations.intent.intent_mongodb_retriever import IntentMongoDBRetriever
from retrievers.implementations.intent.template_processor import TemplateProcessor, UnsafeParameterError

MONGO_PAYLOAD = 'zzz", "public": {"$ne": false}, "title": {"$exists": true}, "pad": "'
PATH_PAYLOAD = "1/../../admin/secret?x="


@pytest.fixture
def tp():
    return TemplateProcessor({"domain_name": "lab", "entities": {}, "fields": {}})


def _stub(tp, cls):
    """Minimal `self` for calling a retriever's template method without a datasource."""
    stub = SimpleNamespace(template_processor=tp)
    if cls is IntentMongoDBRetriever:
        stub._convert_extended_json = lambda parsed: parsed
    return stub


def _json(tp, template, **params):
    return json.loads(tp.render_sql(template, parameters=params, check="json"))


class TestJsonCheck:
    def test_default_rendering_unchanged(self, tp):
        assert tp.render_sql('"{{x}}"', parameters={"x": 'a"b'}) == '"a"b"'

    @pytest.mark.parametrize("value", [MONGO_PAYLOAD, 'a"b', "a\\", "a\nb", "a\x00b"])
    def test_structure_breaking_values_rejected(self, tp, value):
        with pytest.raises(UnsafeParameterError):
            tp.render_sql('{"public": true, "title": "{{t}}"}', parameters={"t": value}, check="json")

    def test_safe_values_written_unchanged(self, tp):
        value = "José O'Brien {x} $ne: [1], 50% <b>"
        assert _json(tp, '{"t": "{{t}}"}', t=value) == {"t": value}

    def test_non_strings_and_tojson(self, tp):
        assert _json(tp, '{"n": {{n}}, "g": {{ g | tojson }}}', n=5, g=['a"b', "c"]) == {"n": 5, "g": ['a"b', "c"]}

    def test_tojson_of_built_object(self, tp):
        assert _json(tp, '{"f": {{ {"user": u} | tojson }}}', u='a"b\\c') == {"f": {"user": 'a"b\\c'}}

    def test_filters_see_original_value(self, tp):
        assert _json(tp, '{"n": "{{ name | upper }}"}', name="josé") == {"n": "JOSÉ"}

    def test_filter_cannot_smuggle_rejected_value(self, tp):
        with pytest.raises(UnsafeParameterError):
            tp.render_sql('{"t": "{{ t | lower }}"}', parameters={"t": MONGO_PAYLOAD}, check="json")

    def test_comparisons_see_original_value(self, tp):
        template = '{"x": {% if u == \'a"b\' %}1{% else %}0{% endif %}}'
        assert _json(tp, template, u='a"b') == {"x": 1}

    def test_macro_output(self, tp):
        template = (
            '{% macro term(f, v) %}{"term": {"{{ f }}": "{{ v }}"}}{% endmacro %}'
            '{"query": {{ term("user", u) }}}'
        )
        assert _json(tp, template, u="bob") == {"query": {"term": {"user": "bob"}}}
        with pytest.raises(UnsafeParameterError):
            tp.render_sql(template, parameters={"u": MONGO_PAYLOAD}, check="json")

    def test_block_set_output(self, tp):
        template = '{% set q %}{"user": "{{ u }}"}{% endset %}{"query": {{ q }}}'
        assert _json(tp, template, u="José") == {"query": {"user": "José"}}

    def test_captured_value_compares_and_serializes_like_original(self, tp):
        template = (
            '{% set n %}{{ name }}{% endset %}'
            '{"same": {% if n == name %}true{% else %}false{% endif %}, "v": {{ n | tojson }}}'
        )
        assert _json(tp, template, name="José O'Brien") == {"same": True, "v": "José O'Brien"}

    def test_captured_quoted_value_fails_closed(self, tp):
        # Latest review: a captured value with quotes must never yield a different filter set
        template = (
            '{% set n %}{{ name }}{% endset %}'
            '{"public": true{% if n != name %}, "extra": 1{% endif %}}'
        )
        with pytest.raises(UnsafeParameterError):
            tp.render_sql(template, parameters={"name": 'say "hi"'}, check="json")

    @pytest.mark.parametrize("check", ["json", "url_path"])
    def test_filter_blocks_rejected(self, tp, check):
        # Filter block output is written directly, so it would bypass the per-value check
        template = '{% filter replace("a", "\\n/") %}{{ x }}{% endfilter %}'
        with pytest.raises(UnsafeParameterError):
            tp.render_sql(template, parameters={"x": "a"}, check=check)

    def test_filter_blocks_allowed_without_check(self, tp):
        assert tp.render_sql("{% filter upper %}{{ x }}{% endfilter %}", parameters={"x": "a"}) == "A"

    def test_check_with_preserve_unknown_raises(self, tp):
        with pytest.raises(ValueError):
            tp.render_sql('{"a": "{{ x }}"}', parameters={"x": "1"}, check="json", preserve_unknown=True)


class TestUrlPathCheck:
    @pytest.mark.parametrize("value", [PATH_PAYLOAD, ".", "..", "a/b", "a\\b", "a?b", "a#b", "%2e%2e", "a\nb"])
    def test_unsafe_segments_rejected(self, tp, value):
        with pytest.raises(UnsafeParameterError):
            tp.render_sql("/users/{{u}}/repos", parameters={"u": value}, check="url_path")

    def test_safe_values_written_unchanged(self, tp):
        # httpx percent-encodes these within the segment
        rendered = tp.render_sql("/users/{{u}}/repos", parameters={"u": "José a b;c"}, check="url_path")
        assert rendered == "/users/José a b;c/repos"

    def test_tojson_output_checked(self, tp):
        with pytest.raises(UnsafeParameterError):
            tp.render_sql("/users/{{ u | tojson }}/repos", parameters={"u": "a/../b"}, check="url_path")

    def test_non_string_output_checked(self, tp):
        with pytest.raises(UnsafeParameterError):
            tp.render_sql("/users/{{ u }}/repos", parameters={"u": ["x/../admin"]}, check="url_path")

    def test_macro_output(self, tp):
        template = "{% macro seg(v) %}{{ v }}{% endmacro %}/users/{{ seg(u) }}/repos"
        assert tp.render_sql(template, parameters={"u": "bob"}, check="url_path") == "/users/bob/repos"
        with pytest.raises(UnsafeParameterError):
            tp.render_sql(template, parameters={"u": "a/b"}, check="url_path")

    def test_unused_parameters_ignored(self, tp):
        assert tp.render_sql("/search", parameters={"q": ".."}, check="url_path") == "/search"


class TestElasticsearchSink:
    def test_query_dsl_injection_rejected(self, tp):
        payload = 'x"}}, "size": 10000, "q": {"a": "'
        with pytest.raises(UnsafeParameterError):
            IntentElasticsearchRetriever._process_query_dsl_template(
                _stub(tp, IntentElasticsearchRetriever), '{"query": {"term": {"user_id": "{{user_id}}"}}}',
                {"user_id": payload})

    def test_safe_value(self, tp):
        result = IntentElasticsearchRetriever._process_query_dsl_template(
            _stub(tp, IntentElasticsearchRetriever), '{"query": {"term": {"user_id": "{{user_id}}"}}}',
            {"user_id": "u-42"})
        assert result == {"query": {"term": {"user_id": "u-42"}}}

    def test_fallback_encodes_strings(self):
        template = '{"query": {"term": {"user_id": {{user_id}}}}}'
        result = IntentElasticsearchRetriever._process_query_dsl_template(
            SimpleNamespace(template_processor=None), template, {"user_id": 'a"b'})
        assert result == {"query": {"term": {"user_id": 'a"b'}}}


class TestMongoSink:
    def test_operator_injection_rejected(self, tp):
        with pytest.raises(UnsafeParameterError):
            IntentMongoDBRetriever._process_mongodb_query_template(
                _stub(tp, IntentMongoDBRetriever), '{"public": true, "title": "{{title}}"}', {"title": MONGO_PAYLOAD})

    def test_safe_value(self, tp):
        result = IntentMongoDBRetriever._process_mongodb_query_template(
            _stub(tp, IntentMongoDBRetriever), '{"public": true, "title": "{{title}}"}', {"title": "Public Demo"})
        assert result == {"public": True, "title": "Public Demo"}

    def test_fallback_encodes_backslash_breakout(self):
        # The old fallback escaped only '"', so a trailing backslash could still break out
        template = '{"public": true, "title": {{title}}}'
        stub = SimpleNamespace(template_processor=None, _convert_extended_json=lambda p: p)
        payload = 'x\\", "public": {"$ne": false}, "y": "'
        result = IntentMongoDBRetriever._process_mongodb_query_template(stub, template, {"title": payload})
        assert result == {"public": True, "title": payload}


class TestHTTPEndpointSink:
    @pytest.mark.parametrize("cls", [IntentHTTPJSONRetriever, IntentAgentRetriever])
    @pytest.mark.parametrize("template", ["/users/{{username}}/repos", "/users/{username}/repos"])
    @pytest.mark.parametrize("value", [PATH_PAYLOAD, ".."])
    def test_path_injection_rejected(self, tp, cls, template, value):
        with pytest.raises(UnsafeParameterError):
            cls._process_endpoint_template(_stub(tp, cls), template, {"username": value})

    @pytest.mark.parametrize("cls", [IntentHTTPJSONRetriever, IntentAgentRetriever])
    @pytest.mark.parametrize("template", ["/search", "/users/{{u}}", "/users/{u}"])
    def test_unrelated_dot_parameter_allowed(self, tp, cls, template):
        # A query/body-only parameter of "." or ".." must not fail the request
        endpoint = cls._process_endpoint_template(_stub(tp, cls), template, {"u": "bob", "q": ".."})
        assert endpoint == template.replace("{{u}}", "bob").replace("{u}", "bob")

    @pytest.mark.parametrize("cls", [IntentHTTPJSONRetriever, IntentAgentRetriever])
    def test_benign_values_unchanged(self, tp, cls):
        endpoint = cls._process_endpoint_template(
            _stub(tp, cls), "/repos/{{owner}}/{{repo}}", {"owner": "octocat", "repo": "hello-world"})
        assert endpoint == "/repos/octocat/hello-world"


class TestAgentBodySink:
    def test_json_body_injection_rejected(self, tp):
        template = {"body_template": '{"filter": {"name": "{{name}}", "scope": "public"}}'}
        payload = 'x", "scope": "private", "y": "'
        with pytest.raises(UnsafeParameterError):
            IntentAgentRetriever._build_request_body(_stub(tp, IntentAgentRetriever), template, {"name": payload})

    def test_json_body_safe_value(self, tp):
        template = {"body_template": '{"filter": {"name": "{{name}}", "scope": "public"}}'}
        body = IntentAgentRetriever._build_request_body(_stub(tp, IntentAgentRetriever), template, {"name": "José"})
        assert body == {"filter": {"name": "José", "scope": "public"}}

    @pytest.mark.parametrize("title", ['The "Hobbit"', "a\\b"])
    def test_json_body_quoted_value_fails_closed(self, tp, title):
        # Format is chosen from the template, so a value that breaks parsing cannot downgrade it to text
        template = {"body_template": '{"filter": {"title": "{{title}}"}}'}
        with pytest.raises(ValueError):
            IntentAgentRetriever._build_request_body(_stub(tp, IntentAgentRetriever), template, {"title": title})

    def test_json_body_template_parse_error_fails_closed(self, tp):
        template = {"body_template": '{"filter": {{title}}}'}
        with pytest.raises(ValueError):
            IntentAgentRetriever._build_request_body(_stub(tp, IntentAgentRetriever), template, {"title": "x"})

    def test_top_level_tojson_body_stays_json(self, tp):
        template = {"body_template": "{{ payload | tojson }}"}
        payload = {"title": 'The "Hobbit"', "n": 1}
        body = IntentAgentRetriever._build_request_body(_stub(tp, IntentAgentRetriever), template, {"payload": payload})
        assert body == payload

    def test_explicit_text_format_starting_with_placeholder(self, tp):
        template = {"body_template": "{{q}} please", "body_format": "text"}
        body = IntentAgentRetriever._build_request_body(_stub(tp, IntentAgentRetriever), template, {"q": '{"a": 1}'})
        assert body == {"data": '{"a": 1} please'}

    def test_explicit_text_format_starting_with_control_block(self, tp):
        template = {"body_template": "{% if q %}Search for {{q}}{% endif %}", "body_format": "text"}
        body = IntentAgentRetriever._build_request_body(_stub(tp, IntentAgentRetriever), template, {"q": 'a "b"'})
        assert body == {"data": 'Search for a "b"'}

    def test_explicit_json_format(self, tp):
        template = {"body_template": '  {"q": "{{q}}"}', "body_format": "json"}
        body = IntentAgentRetriever._build_request_body(_stub(tp, IntentAgentRetriever), template, {"q": "x"})
        assert body == {"q": "x"}
        with pytest.raises(ValueError):
            IntentAgentRetriever._build_request_body(_stub(tp, IntentAgentRetriever), template, {"q": 'a"b'})

    def test_placeholder_led_body_without_format_fails_closed(self, tp):
        # Inferred as JSON from the template; a non-JSON result errors instead of changing shape
        template = {"body_template": "{{q}} please"}
        with pytest.raises(ValueError):
            IntentAgentRetriever._build_request_body(_stub(tp, IntentAgentRetriever), template, {"q": "x"})

    def test_invalid_body_format_rejected(self, tp):
        template = {"body_template": "x", "body_format": "xml"}
        with pytest.raises(ValueError):
            IntentAgentRetriever._build_request_body(_stub(tp, IntentAgentRetriever), template, {})

    def test_plain_text_body_keeps_value(self, tp):
        # Plain-text bodies keep the original value; httpx JSON-encodes the dict
        template = {"body_template": "Search for {{q}}"}
        body = IntentAgentRetriever._build_request_body(_stub(tp, IntentAgentRetriever), template, {"q": 'café "x"'})
        assert body == {"data": 'Search for café "x"'}


class TestFailClosed:
    """A template that cannot be rendered/parsed must error, never fall back to a broad query."""

    def test_elasticsearch_parse_error_raises(self, tp):
        with pytest.raises(ValueError):
            IntentElasticsearchRetriever._process_query_dsl_template(
                _stub(tp, IntentElasticsearchRetriever), '{"query": {{ q }}}', {"q": "not json"})

    def test_mongodb_parse_error_raises(self, tp):
        with pytest.raises(ValueError):
            IntentMongoDBRetriever._process_mongodb_query_template(
                _stub(tp, IntentMongoDBRetriever), '{"title": {{ t }}}', {"t": "not json"})


class TestHTTPFunctionToolBody:
    """YAML HTTP function tool -> ToolDefinition -> ToolExecutor -> request body (network call stubbed)."""

    @staticmethod
    async def _run(tp, body_template, params, body_format=None):
        from unittest.mock import AsyncMock

        from retrievers.implementations.intent.agent.tool_definitions import ToolDefinition
        from retrievers.implementations.intent.agent.tool_executor import ToolExecutor

        execution = {"type": "http_call", "http_method": "POST", "endpoint_template": "/items",
                     "body_template": body_template}
        if body_format:
            execution["body_format"] = body_format
        tool = ToolDefinition.from_template({
            "id": "create_item",
            "function_schema": {"name": "create_item", "description": "Create an item", "parameters": []},
            "execution": execution,
        })

        retriever = IntentAgentRetriever.__new__(IntentAgentRetriever)
        retriever.template_processor = tp
        retriever.verbose = False
        retriever.timeout = 5
        retriever._build_auth_headers = lambda template: {}
        retriever._parse_response = lambda response, template: response
        retriever._execute_rest_request = AsyncMock(return_value={"ok": True})

        result = await ToolExecutor(http_executor=retriever._execute_http_tool).execute(tool, params)
        sent = retriever._execute_rest_request.call_args
        return result, (sent.kwargs["json_data"] if sent else None)

    async def test_text_format_override(self, tp):
        result, body = await self._run(tp, "{{q}} please", {"q": 'a "b"'}, body_format="text")
        assert result.status.value == "success"
        assert body == {"data": 'a "b" please'}

    async def test_top_level_tojson_body(self, tp):
        payload = {"title": 'The "Hobbit"', "n": 1}
        result, body = await self._run(tp, "{{ payload | tojson }}", {"payload": payload})
        assert result.status.value == "success"
        assert body == payload

    async def test_json_body_injection_not_sent(self, tp):
        result, body = await self._run(tp, '{"name": "{{name}}", "scope": "public"}',
                                       {"name": 'x", "scope": "private", "y": "'}, body_format="json")
        assert result.status.value == "error"
        assert body is None

    async def test_dict_body_still_supported(self, tp):
        result, body = await self._run(tp, {"name": "{{name}}"}, {"name": "bob"})
        assert result.status.value == "success"
        assert body == {"name": "bob"}

    def test_invalid_body_format_rejected_at_load(self):
        from pydantic import ValidationError
        from retrievers.implementations.intent.agent.tool_definitions import ToolExecutionConfig
        with pytest.raises(ValidationError):
            ToolExecutionConfig(type="http_call", body_template="x", body_format="xml")
