"""Regression tests for intent-domain parameter extraction."""

import os
import re
import sys
import unittest.mock
from datetime import datetime
from unittest.mock import AsyncMock

import pytest

# Ensure the server directory is in the path for imports
_server_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _server_dir not in sys.path:
    sys.path.insert(0, _server_dir)

from retrievers.implementations.intent.domain import DomainConfig
from retrievers.implementations.intent.domain.extraction import DomainParameterExtractor, ValueExtractor
from retrievers.implementations.intent.domain.extraction.pattern_builder import PatternBuilder
from retrievers.implementations.intent.domain.extraction.validator import Validator
from retrievers.implementations.intent.domain.response.formatters import ResponseFormatter
from retrievers.implementations.intent.domain_strategies.generic import GenericDomainStrategy


def test_value_extractor_picks_explicit_year_for_integer_param():
    domain_config = DomainConfig({})
    strategy = GenericDomainStrategy(domain_config)
    extractor = ValueExtractor(domain_config, patterns={}, domain_strategy=strategy)

    value = extractor.extract_template_parameter(
        "Are weekends more dangerous in Edmonton in 2024?",
        {
            "name": "year",
            "type": "integer",
            "description": "Year to analyze",
            "default": 2025,
        },
    )

    assert value == 2024


def test_extract_from_context_caches_compiled_patterns():
    """
    `_extract_from_context`'s "field: value" / "field is value" patterns are
    compiled once per term and cached, not recompiled on every call (Phase 5
    of docs/roadmap/retrievers-implementations-cleanup.md).
    """
    domain_config = DomainConfig({
        "entities": {"incident": {}},
        "fields": {"incident": {"severity": {"type": "string"}}},
    })
    extractor = ValueExtractor(domain_config, patterns={}, domain_strategy=GenericDomainStrategy(domain_config))

    original_compile = re.compile
    compile_calls = []

    def _counting_compile(pattern, *args, **kwargs):
        compile_calls.append(pattern)
        return original_compile(pattern, *args, **kwargs)

    with unittest.mock.patch(
        "retrievers.implementations.intent.domain.extraction.value_extractor.re.compile",
        side_effect=_counting_compile,
    ):
        first = extractor._extract_from_context("severity: high", "incident", "severity", "string")
        second = extractor._extract_from_context("severity: high", "incident", "severity", "string")
        third = extractor._extract_from_context("severity is high", "incident", "severity", "string")

    assert first == "high"
    assert second == "high"
    assert third == "high"
    # Only the first call should have compiled anything; the second and third
    # (same term "severity") reuse the cached compiled patterns.
    assert len(compile_calls) == 2  # the two context-pattern variants, compiled once


@pytest.mark.asyncio
async def test_domain_parameter_extractor_prefers_explicit_year_over_default():
    domain_config = DomainConfig({})
    inference_client = AsyncMock()
    strategy = GenericDomainStrategy(domain_config)
    extractor = DomainParameterExtractor(inference_client, domain_config, strategy)

    template = {
        "description": "Compare weekend vs weekday occurrence rates by category",
        "parameters": [
            {
                "name": "year",
                "type": "integer",
                "description": "Year to analyze",
                "required": False,
                "default": 2025,
            }
        ],
    }

    parameters = await extractor.extract_parameters(
        "Are weekends more dangerous in Edmonton in 2024?",
        template,
    )

    assert parameters == {"year": 2024}


def test_email_patterns_reject_pipe_in_tld():
    domain_config = DomainConfig({
        "entities": {
            "user": {"display_name": "User"},
        },
        "fields": {
            "user": {
                "email": {
                    "data_type": "string",
                    "filterable": True,
                },
            },
        },
    })

    validator = Validator(domain_config)
    assert validator._is_valid_email("person@example.com")
    assert not validator._is_valid_email("person@example.g|")

    patterns = PatternBuilder(domain_config).build_patterns()
    assert patterns["user.email"].search("email person@example.com")
    assert not patterns["user.email"].search("email person@example.g|")

    strategy = GenericDomainStrategy(domain_config)
    assert strategy._extract_email("contact person@example.com", {}) == "person@example.com"
    assert strategy._extract_email("contact person@example.g|", {}) is None


def test_validator_accepts_negative_integer_strings():
    validator = Validator(DomainConfig({}))

    assert validator._validate_type("-5", "integer")
    assert validator._validate_type("5", "integer")
    assert not validator._validate_type("-", "integer")


def test_validator_skips_invalid_configured_pattern(caplog):
    domain_config = DomainConfig({
        "entities": {
            "ticket": {"display_name": "Ticket"},
        },
        "fields": {
            "ticket": {
                "code": {
                    "data_type": "string",
                    "validation_rules": {"pattern": "["},
                },
            },
        },
    })
    validator = Validator(domain_config)

    is_valid, error = validator.validate("ABC-123", "ticket", "code")

    assert is_valid is True
    assert error is None
    assert "Invalid validation pattern for code skipped" in caplog.text


def test_response_formatter_percentage_ratio():
    domain_config = DomainConfig({
        "entities": {
            "metric": {"display_name": "Metric"},
        },
        "fields": {
            "metric": {
                "conversion_rate": {
                    "data_type": "decimal",
                    "display_format": "percentage_ratio",
                },
            },
        },
    })
    formatter = ResponseFormatter(domain_config, GenericDomainStrategy(domain_config))

    assert formatter.format_results([{"conversion_rate": 0.425}], {}) == [
        {"conversion_rate": "42.5%"}
    ]


def test_generic_date_range_requires_date_like_values():
    strategy = GenericDomainStrategy(DomainConfig({}))

    assert strategy._extract_date_range("orders from the East Side to the West Side", {}) is None


def _extract_dates(query, *names, config=None):
    domain_config = DomainConfig(config)
    extractor = ValueExtractor(domain_config, patterns={}, domain_strategy=GenericDomainStrategy(domain_config))
    return tuple(
        extractor.extract_template_parameter(query, {"name": name, "type": "date", "required": True})
        for name in names
    )


@pytest.mark.parametrize("names", [("start_date", "end_date"), ("date_start", "date_end"), ("from_date", "to_date")])
@pytest.mark.parametrize("query, expected", [
    ("Show me sales between 2024-01-01 and 2024-03-31", ("2024-01-01", "2024-03-31")),
    ("Show me sales from 01/01/2024 to 03/31/2024", ("2024-01-01", "2024-03-31")),
    # First nl_example of the shipped sales_date_range template
    ("Show me sales between January 1 and March 31, 2024", ("2024-01-01", "2024-03-31")),
    ("Sales from Jan 5th, 2023 to Sept 2nd, 2024", ("2023-01-05", "2024-09-02")),
    ("Sales from December 15 to January 10, 2024", ("2023-12-15", "2024-01-10")),
    ("Sales from January 1, 2024 to 2024-03-31", ("2024-01-01", "2024-03-31")),
    ("Sales from January 1, 2024 to March 31", ("2024-01-01", "2024-03-31")),
])
def test_date_range_binds_each_bound_to_its_own_date(names, query, expected):
    assert _extract_dates(query, *names) == expected


def test_single_date_fills_both_bounds_and_plain_date_params():
    query = "Show me sales on March 5, 2024"
    assert _extract_dates(query, "start_date", "end_date", "sale_date") == ("2024-03-05",) * 3


def test_plain_date_param_takes_the_first_date():
    assert _extract_dates("Orders on 2024-01-01, compare with 2024-03-31", "order_date") == ("2024-01-01",)


def test_words_that_start_like_a_month_are_not_dates():
    query = "Sales from 2024-01-01 to 2024-03-31 for Market 12"
    assert _extract_dates(query, "start_date", "end_date") == ("2024-01-01", "2024-03-31")
    assert _extract_dates("Sales for Market 12", "start_date") == (None,)


@pytest.mark.parametrize("query, expected", [
    # One day-first date makes every numeric date in the query day-first
    ("Sales from 15/03/2024 to 05/04/2024", ("2024-03-15", "2024-04-05")),
    ("Sales from 05-03-2024 to 15-04-2024", ("2024-03-05", "2024-04-15")),
    # An impossible date says nothing about the order of the others
    ("Sales from 05/04/2024 to 99/99/2024", ("2024-05-04", "99/99/2024")),
    ("Sales from 05/04/2024 to 31/02/2024", ("2024-05-04", "31/02/2024")),
    # Each of these has only one valid reading, so both are resolved
    ("Sales from 15/03/2024 to 04/25/2024", ("2024-03-15", "2024-04-25")),
    # Ambiguous dates stay month-first by default
    ("Sales from 05/04/2024 to 06/04/2024", ("2024-05-04", "2024-06-04")),
])
def test_numeric_dates_in_one_query_share_a_format(query, expected):
    assert _extract_dates(query, "start_date", "end_date") == expected


@pytest.mark.parametrize("query, expected", [
    ("Sales from 05/04/2024 to 06/04/2024", ("2024-04-05", "2024-04-06")),
    ("Sales from 03/04/2024 to 03/25/2024", ("2024-03-04", "2024-03-25")),
])
def test_domain_config_date_format_sets_the_preferred_order(query, expected):
    assert _extract_dates(query, "start_date", "end_date", config={"date_format": "european"}) == expected


@pytest.mark.parametrize("query, expected", [
    ("Sales for the March 8 campaign from 2024-04-01 to 2024-04-30", ("2024-04-01", "2024-04-30")),
    ("Sales from 2024-01-01 to 2024-03-31 compared with 2023-01-01", ("2024-01-01", "2024-03-31")),
    ("For the 2024-03-08 launch, sales between April 1 and April 30, 2024", ("2024-04-01", "2024-04-30")),
    # "and" without "between" is a list, not a range
    ("Compare 2024-01-01, 2024-02-01 and 2024-03-01", ("2024-01-01", "2024-03-01")),
])
def test_dates_outside_the_range_do_not_replace_its_bounds(query, expected):
    assert _extract_dates(query, "start_date", "end_date") == expected


def test_early_years_parse_where_strftime_does_not_pad_them():
    """glibc's strftime writes year 1 as '1', which date.fromisoformat rejects."""
    class GlibcDatetime(datetime):
        def strftime(self, fmt):
            return super().strftime(fmt.replace("%Y", str(self.year)))

    with unittest.mock.patch(
        "retrievers.implementations.intent.domain.extraction.value_extractor.datetime", GlibcDatetime
    ):
        assert _extract_dates("Show records with date 0001-01-01", "record_date") == ("0001-01-01",)


@pytest.mark.parametrize("query, expected", [
    ("Sales from December 1, 2023 to February 29", ("2023-12-01", "2024-02-29")),
    ("Sales from February 29 to January 10, 2025", ("2024-02-29", "2025-01-10")),
    ("Compare January 1, 2024, February 1 and March 1", ("2024-01-01", "2024-03-01")),
    # The other end of the range decides the year, not an unrelated date
    ("Sales from January 1, 2024 to March 31 compared with 2023-12-01", ("2024-01-01", "2024-03-31")),
    ("Sales from January 1, 2023 to February 29 compared with 2024-12-01", ("2023-01-01", "February 29")),
    ("For the 2024-01-05 launch, sales from February 29 to March 31, 2025", ("February 29", "2025-03-31")),
    # Not a real date, and the range does not cross a year: do not widen it to 2024
    ("Sales from February 29 to March 31, 2025", ("February 29", "2025-03-31")),
])
def test_dates_without_a_year_borrow_the_right_one(query, expected):
    assert _extract_dates(query, "start_date", "end_date") == expected


def _extract_amounts(query, *names, required=True, param_type="decimal"):
    domain_config = DomainConfig({})
    extractor = ValueExtractor(domain_config, patterns={}, domain_strategy=GenericDomainStrategy(domain_config))
    return tuple(
        extractor.extract_template_parameter(query, {"name": name, "type": param_type, "required": required})
        for name in names
    )


@pytest.mark.parametrize("required", [True, False])
@pytest.mark.parametrize("query, expected", [
    # nl_examples of the shipped find_orders_between_amounts template
    ("Show orders between $100 and $500", (100, 500)),
    ("Find orders from $50 to $200", (50, 200)),
    ("Show me orders in the range of $100 to $300", (100, 300)),
    ("Orders of $50 to 200", (50, 200)),
    ("Orders of 50 to 200 dollars", (50, 200)),
    ("Orders of $50-$200", (50, 200)),
    ("Orders from $1,000 to $2,500.50.", (1000, 2500.5)),
    ("Orders from $50 to $200 between 2024-01-01 and 2024-03-31", (50, 200)),
    ("Orders between $50k and $200k", (50_000, 200_000)),
    ("Orders from $500 to $5k", (500, 5_000)),
    # The scale is written once, for both amounts
    ("Orders from $50 to $200k", (50_000, 200_000)),
    ("Orders between $1 and $5 million", (1_000_000, 5_000_000)),
    # Bounds stay as written, like a reversed date range
    ("Orders between $500 and $100", (500, 100)),
    ("Orders from $200 to $50", (200, 50)),
])
def test_amount_range_binds_each_bound_to_its_own_amount(required, query, expected):
    assert _extract_amounts(query, "min_amount", "max_amount", required=required) == expected


@pytest.mark.parametrize("query, expected", [
    ("Orders over $50k", (50_000, None)),
    ("Orders over $50K from last month", (50_000, None)),
    ("Orders over $1.5M", (1_500_000, None)),
    ("Orders over $1.125m", (1_125_000, None)),
    ("Orders over $1.005k", (1_005, None)),
    ("Orders of $20 thousand and up", (20_000, None)),
    ("Orders under $2 million", (None, 2_000_000)),
    ("Employees earning over 80k", (80_000, None)),
    # Units that only start like a scale
    ("Routes over 5 km", (5, None)),
    ("Calls over 10 min", (10, None)),
    ("Ropes over 10m", (None, None)),
    ("Ropes between 5 and 10m", (5, 10)),
    ("Routes between 5 and 10km", (5, 10)),
])
def test_amounts_are_read_with_their_scale(query, expected):
    assert _extract_amounts(query, "min_amount", "max_amount", required=False) == expected


def test_scale_applies_without_a_direction():
    assert _extract_amounts("Who earns $45k?", "salary") == (45_000,)
    assert _extract_amounts("Who earns 45k dollars?", "salary") == (45_000,)


@pytest.mark.parametrize("query, expected", [
    ("Orders from 2024 over $500", (500, None)),
    ("Orders from 25/07/2025 over $1000", (1000, None)),
    ("Orders over $500 from last month", (500, None)),
    ("Orders from 2000", (2000, None)),
    ("Top 5 orders over $100", (100, None)),
    ("Orders over 30 days old", (None, None)),
    ("Orders over $500 to 2 customers", (500, None)),
    ("Refunds of $500 to 2 customers", (None, None)),
    ("Orders of $500 to 2024-03-31", (None, None)),
    ("Fees of $20 - 30 days overdue", (None, None)),
    ("Orders on 2024-07-20 - 500 dollars", (None, None)),
    ("Orders over $1000 with shipping of $5 to $10", (1000, None)),
    ("Movies from 2010 to 2020", (2010, None)),
    ("Orders from last month", (None, None)),
])
def test_numbers_that_are_not_an_amount_range_do_not_become_one(query, expected):
    assert _extract_amounts(query, "min_amount", "max_amount", required=False) == expected


@pytest.mark.parametrize("query, expected", [
    ("Orders over 500 with shipping of $5 to $10", (500, None)),
    ("Orders under 500 dollars with shipping of $5 to $10", (None, 500)),
    ("Employees earning over 80k with a bonus of $5 to $10", (80_000, None)),
    ("Orders of $100 and up with a discount of $5 to $10", (100, None)),
    ("Orders over 500 with shipping between $5 and $10", (500, None)),
    ("Orders over $500 with a rating between 3 and 5", (500, None)),
    ("Shipping from $5 to $10 on orders over $500", (500, None)),
    # These limits are about something else, so the range still counts
    ("Orders between $100 and $500 with shipping over $10", (100, 500)),
    ("Orders from $100 to $500 with shipping over $10", (100, 500)),
    ("Products priced $50 to $200 with over 1k reviews", (50, 200)),
    ("Products with over 1k reviews priced $50 to $200", (50, 200)),
    ("Products with over 500 reviews priced between $50 and $200", (50, 200)),
    ("Employees over 30 earning $20 to $25", (20, 25)),
    ("Products priced $50 to $200 rated above 4", (50, 200)),
    ("Products rated above 4 priced $50 to $200", (50, 200)),
    ("Orders from $50 to $200 over 2 years", (50, 200)),
])
def test_side_range_does_not_replace_the_limit(query, expected):
    assert _extract_amounts(query, "min_amount", "max_amount", required=False) == expected


@pytest.mark.parametrize("query, expected", [
    ("Orders between $5m and 10m", (5_000_000, 10_000_000)),
    ("Orders between $5 and 10m", (5_000_000, 10_000_000)),
    ("Orders from $5m to 10m", (5_000_000, 10_000_000)),
    ("Companies with revenue between $500 million and $2 billion", (500_000_000, 2_000_000_000)),
    ("Companies with revenue from $1bn to $2.5B", (1_000_000_000, 2_500_000_000)),
    ("Orders from $500k to $1.5 M", (500_000, 1_500_000)),
    ("Companies worth over $2 billion", (2_000_000_000, None)),
    # A unit that cannot be read means no range, not a wrong one
    ("Orders between $5m and $10mm", (None, None)),
])
def test_both_ends_of_a_range_are_read_with_their_scale(query, expected):
    assert _extract_amounts(query, "min_amount", "max_amount", required=False) == expected


@pytest.mark.parametrize("query, names, expected", [
    ("Products priced $50 to $200 rated above 4", ("min_price", "max_price", "min_rating", "max_rating"),
     (50, 200, 4, None)),
    ("Products priced from $50 to $200 rated above 4", ("min_price", "max_price", "min_rating", "max_rating"),
     (50, 200, 4, None)),
    ("Products priced from 50 to 200 dollars rated above 4", ("min_price", "min_rating"), (50, 4)),
    ("Products priced from $50 to $200", ("min_rating", "rating"), (None, None)),
    ("Staff earning between $50k and $90k", ("min_salary", "max_salary", "min_tenure_years"), (50_000, 90_000, None)),
    ("Orders between 50 and 200 dollars", ("order_total_min", "max_weight"), (50, None)),
    ("Movies rated between 3 and 5", ("min_rating", "max_rating"), (3, 5)),
])
def test_money_range_only_fills_money_params(query, names, expected):
    assert _extract_amounts(query, *names, required=False) == expected


def test_required_params_do_not_take_an_amount_from_a_range_about_something_else():
    assert _extract_amounts("Products priced from $50 to $200", "min_rating") == (None,)
    assert _extract_amounts("Orders over 500 with shipping of $5 to $10", "min_amount", "max_amount") == (500, None)


def test_param_description_can_mark_it_as_money():
    extractor = ValueExtractor(DomainConfig({}), patterns={})
    param = {"name": "lower_bound", "type": "decimal", "description": "Lowest price in USD"}
    assert extractor.extract_template_parameter("Products from $50 to $200", param) == 50


@pytest.mark.parametrize("query, expected", [
    ("Salaries from 2000 dollars for employees over 30", 2000),
    ("Movies rated from 3-5 with over 100 reviews", 3),
    ("Orders from 2024 over 500", 500),
    ("Orders from 2024-03-31 over 500", 500),
    ("Orders from 07/2025 over $500", 500),
    ("Orders from 7/25 over $500", 500),
])
def test_only_dates_after_from_give_way_to_a_later_limit(query, expected):
    assert _extract_amounts(query, "min_amount", required=False) == (expected,)


def test_amount_range_does_not_fill_integer_params():
    query = "Top 5 orders from $50 to $200"
    assert _extract_amounts(query, "limit", "quantity", param_type="integer") == (5, None)


@pytest.mark.asyncio
async def test_amount_range_reaches_the_template_without_the_llm():
    inference_client = AsyncMock()
    domain_config = DomainConfig({})
    extractor = DomainParameterExtractor(inference_client, domain_config, GenericDomainStrategy(domain_config))
    template = {
        "description": "Find orders between two specific amounts",
        "parameters": [{"name": name, "type": "decimal", "required": True} for name in ("min_amount", "max_amount")],
    }

    parameters = await extractor.extract_parameters("Find orders from $50 to $200", template)

    assert parameters == {"min_amount": 50, "max_amount": 200}
    assert not inference_client.mock_calls
