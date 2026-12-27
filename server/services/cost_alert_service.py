"""
Cost Alert Service
==================

Compares the spend recorded in the audit log with the budgets in
config/notifications.yaml, for GET /admin/observability/budgets and for the
alerts of cost_alert_scheduler.py. No request is ever blocked.
"""

import logging
import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone, tzinfo
from decimal import Decimal, InvalidOperation
from itertools import pairwise
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from utils.config_utils import is_true_value

from services.notification_transports import WebhookSettings, bounded_number, parse_transport

logger = logging.getLogger(__name__)

PERIODS = ("day", "week", "month")
FILTERS = ("provider", "model", "adapter_name", "user_id", "api_key")
_SECTION_KEYS = {"enabled", "timezone", "evaluation_interval_seconds", "rules"}
_RULE_KEYS = {"id", "enabled", "period", "timezone", "budget_usd", "thresholds_percent", "filters", "transports"}
# A masked key as audit rows store it, or a key's id: an ObjectId or a UUID.
_API_KEY_FILTER = re.compile(r"\.{3}.{1,6}|[0-9a-f]{24}|[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")


@dataclass(frozen=True)
class CostBudget:
    id: str
    period: str
    timezone: str
    budget_usd: Decimal
    thresholds_percent: tuple[Decimal, ...]
    filters: dict[str, str]
    transports: tuple[str, ...] = ()


@dataclass(frozen=True)
class CostAlertConfig:
    """The active budgets, and the transports they use by id."""
    budgets: list[CostBudget]
    transports: dict[str, WebhookSettings]
    evaluation_interval_seconds: int


def _zone(name: str) -> tzinfo:
    # UTC must work on hosts without a time zone database.
    return timezone.utc if name == "UTC" else ZoneInfo(name)


def _check_keys(section: dict[str, Any], allowed: set[str], where: str) -> None:
    for key in section:
        if key not in allowed:
            raise ValueError(f"{where}: unknown setting '{key}'. Use: {', '.join(sorted(allowed))}.")


def _timezone_name(value: Any, where: str) -> str:
    try:
        if not isinstance(value, str) or not value:
            raise ValueError
        _zone(value)
    except (ZoneInfoNotFoundError, ValueError, OSError) as e:
        raise ValueError(f"{where}: timezone must be a known IANA name, e.g. America/New_York.") from e
    return value


def _positive(value: Any, where: str) -> Decimal:
    """A number above 0; text is accepted because ${VAR} always resolves to text."""
    try:
        number = Decimal("NaN" if isinstance(value, bool) else str(value).strip())
    except InvalidOperation:
        number = Decimal("NaN")
    if not number.is_finite() or number <= 0 or not 0 < float(number) < math.inf:
        raise ValueError(f"{where} must be a number above 0.")
    return number


def _parse_filters(value: Any, where: str) -> dict[str, str]:
    filters = {} if value is None else value
    if not isinstance(filters, dict):
        raise ValueError(f"{where}: filters must be a mapping, e.g. {{provider: openai}}.")
    for name, wanted in filters.items():
        # aggregate_usage ignores a filter it doesn't know, which would turn the
        # budget of one client into a budget over everybody's spend.
        if name not in FILTERS:
            raise ValueError(f"{where}: unknown filter '{name}'. Use: {', '.join(FILTERS)}.")
        if not isinstance(wanted, str) or not wanted.strip():
            raise ValueError(f"{where}: filter '{name}' must be non-empty text. Put numbers in quotes.")
        if name == "api_key" and not _API_KEY_FILTER.fullmatch(wanted):
            raise ValueError(
                f"{where}: filter 'api_key' must be the key's id, or its masked value (...abc123) "
                "if it has no id on the Costs tab, never the key itself."
            )
    return dict(filters)


def _parse_transport_ids(value: Any, where: str) -> tuple[str, ...]:
    ids = [] if value is None else value
    if not isinstance(ids, list) or not all(isinstance(name, str) for name in ids) or len(set(ids)) != len(ids):
        raise ValueError(f"{where}: transports must be a list of names, without repeats, e.g. [operations].")
    return tuple(ids)


def parse_cost_budgets(config: dict[str, Any]) -> list[CostBudget]:
    """Return only the active budgets of parse_cost_alerts."""
    return parse_cost_alerts(config).budgets


def parse_cost_alerts(config: dict[str, Any]) -> CostAlertConfig:
    """Return the active budgets and their transports: none when cost_alerts is absent or disabled.

    Raises ValueError, naming the rule or transport and the setting, when one is
    invalid. A transport that no active rule uses is not checked, so an example
    whose environment variables are not set does no harm.
    """
    off = CostAlertConfig([], {}, 60)
    section = config.get("cost_alerts")
    if section is None:
        return off
    if not isinstance(section, dict):
        raise ValueError("cost_alerts must be a mapping.")
    if not is_true_value(section.get("enabled", False)):
        return off

    _check_keys(section, _SECTION_KEYS, "cost_alerts")
    default_timezone = _timezone_name(section.get("timezone", "UTC"), "cost_alerts")
    interval = bounded_number(
        section.get("evaluation_interval_seconds", 60), "cost_alerts: evaluation_interval_seconds", 10, 86400, whole=True,
    )
    rules = section.get("rules") or []
    if not isinstance(rules, list):
        raise ValueError("cost_alerts: rules must be a list.")

    budgets: list[CostBudget] = []
    seen: set[str] = set()
    for position, rule in enumerate(rules, start=1):
        where = f"cost_alerts rule {position}"
        if not isinstance(rule, dict):
            raise ValueError(f"{where} must be a mapping.")
        rule_id = rule.get("id")
        if not isinstance(rule_id, str) or not rule_id.strip():
            raise ValueError(f"{where}: id must be non-empty text.")
        where = f"cost_alerts rule '{rule_id}'"
        if rule_id in seen:
            raise ValueError(f"{where}: this id is used more than once.")
        seen.add(rule_id)

        _check_keys(rule, _RULE_KEYS, where)
        if rule.get("period") not in PERIODS:
            raise ValueError(f"{where}: period must be one of: {', '.join(PERIODS)}.")
        thresholds = rule.get("thresholds_percent")
        if not isinstance(thresholds, list) or not thresholds:
            raise ValueError(f"{where}: thresholds_percent must be a list, e.g. [80, 100].")
        percents = tuple(_positive(value, f"{where}: every value in thresholds_percent") for value in thresholds)
        if any(low >= high for low, high in pairwise(percents)):
            raise ValueError(f"{where}: thresholds_percent must be ascending, without repeats.")

        budget = CostBudget(
            id=rule_id,
            period=rule["period"],
            timezone=_timezone_name(rule.get("timezone", default_timezone), where),
            budget_usd=_positive(rule.get("budget_usd"), f"{where}: budget_usd"),
            thresholds_percent=percents,
            filters=_parse_filters(rule.get("filters"), where),
            transports=_parse_transport_ids(rule.get("transports"), where),
        )
        if is_true_value(rule.get("enabled", True)):
            budgets.append(budget)

    used = dict.fromkeys(name for budget in budgets for name in budget.transports)
    return CostAlertConfig(budgets, {name: parse_transport(config, name) for name in used}, interval)


def period_bounds(period: str, zone: tzinfo, now: datetime) -> tuple[datetime, datetime]:
    """Start (inclusive) and end (exclusive), in UTC, of the calendar period around `now`.

    Both are midnights in `zone`, looked up one by one, so a day in which the
    clocks change is 23 or 25 hours long. Weeks start on Monday.
    """
    first = now.astimezone(zone).date()
    if period == "day":
        after = first + timedelta(days=1)
    elif period == "week":
        first -= timedelta(days=first.weekday())
        after = first + timedelta(days=7)
    else:
        first = first.replace(day=1)
        after = (first + timedelta(days=32)).replace(day=1)
    start, end = (datetime.combine(day, time.min, zone).astimezone(timezone.utc) for day in (first, after))
    return start, end


def budget_period(budget: CostBudget, moment: datetime) -> tuple[datetime, datetime]:
    return period_bounds(budget.period, _zone(budget.timezone), moment)


def _to_audit_time(moment: datetime) -> str:
    """`moment` the way audit rows store it: server-local time without a zone.

    astimezone() uses the server's offset at that moment, not today's.
    """
    return moment.astimezone().replace(tzinfo=None).isoformat()


def alert_payload(budget: dict[str, Any], evaluated_at: str) -> dict[str, Any]:
    """The message about a budget from CostAlertService.evaluate(), without the ids and
    threshold that AlertDeliveryStore.enqueue adds. Raise `version` when a field
    changes its meaning or is removed.
    """
    fields = (
        "period", "timezone", "period_start", "period_end", "filters", "budget_usd", "spend_usd", "percent_used",
        "thresholds_passed", "requests", "requests_without_price", "is_lower_bound",
    )
    return {
        "version": 1,
        "type": "cost_budget.threshold_passed",
        "rule_id": budget["id"],
        "evaluated_at": evaluated_at,
        **{name: budget[name] for name in fields},
    }


class CostAlertService:
    """Evaluates the configured budgets against the audit log."""

    def __init__(
        self,
        budgets: list[CostBudget],
        audit_service: Any,
        now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ):
        self.budgets = budgets
        self._audit_service = audit_service
        self._now = now

    async def evaluate(self) -> dict[str, Any]:
        """Return every budget with its spend in the current period.

        A budget whose spend can't be read has status "error" and no figures;
        the others are still answered.
        """
        now = self._now()
        return {
            "evaluated_at": now.isoformat(),
            "budgets": [await self.evaluate_budget(budget, now) for budget in self.budgets],
        }

    async def evaluate_budget(self, budget: CostBudget, moment: datetime) -> dict[str, Any]:
        """Return the budget with its spend in the period around `moment`."""
        zone = _zone(budget.timezone)
        start, end = budget_period(budget, moment)
        result: dict[str, Any] = {
            "id": budget.id,
            "period": budget.period,
            "timezone": budget.timezone,
            "period_start": start.astimezone(zone).isoformat(),
            "period_end": end.astimezone(zone).isoformat(),
            "filters": budget.filters,
            "budget_usd": float(budget.budget_usd),
            "thresholds_percent": [float(percent) for percent in budget.thresholds_percent],
            "status": "ok",
            "error": None,
            "spend_usd": None,
            "percent_used": None,
            "thresholds_passed": None,
            "requests": None,
            "requests_without_price": None,
            "is_lower_bound": None,
        }
        try:
            usage = await self._audit_service.aggregate_usage_strict(
                since=_to_audit_time(start), until=_to_audit_time(end),
                bucket="day", group_by="none", filters=budget.filters,
            )
            # Costs are stored with six decimals; rounding the sum the same way
            # removes float noise that differs between databases.
            spend = Decimal(str(round(usage["totals"]["cost_usd"], 6)))
            requests = int(usage["totals"]["requests"])
            without_price = int(usage["requests_without_price"])
        except Exception:
            logger.exception("Could not read the spend for cost budget '%s'", budget.id)
            result["status"] = "error"
            result["error"] = "The spend could not be read from the audit log. See the server log."
            return result

        percent = spend * 100 / budget.budget_usd
        result.update({
            "spend_usd": float(spend),
            # Rounded down, so 99.996 is not shown as 100 before the threshold is reached.
            "percent_used": math.floor(percent * 100) / 100,
            "thresholds_passed": [float(limit) for limit in budget.thresholds_percent if percent >= limit],
            "requests": requests,
            "requests_without_price": without_price,
            "is_lower_bound": without_price > 0,
        })
        return result
