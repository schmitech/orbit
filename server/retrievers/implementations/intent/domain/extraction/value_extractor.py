"""
Value extractor for applying patterns and parsing user input
"""

import re
import logging
from typing import Any, Optional
from datetime import date, datetime
from decimal import Decimal
from ...domain import DomainConfig

logger = logging.getLogger(__name__)


class ValueExtractor:
    """Extracts values from user queries using patterns"""

    def __init__(self, domain_config: DomainConfig, patterns: dict[str, re.Pattern], domain_strategy=None):
        """Initialize value extractor with patterns and optional domain strategy"""
        self.domain_config = domain_config
        self.patterns = patterns
        self.domain_strategy = domain_strategy
        # Compiled "term: value" / "term is value" context patterns, cached per
        # term since terms come from static domain-config field names/synonyms
        # and are reused across every query (see _extract_from_context).
        self._context_pattern_cache: dict[str, list[re.Pattern]] = {}

    def extract_value(self, user_query: str, entity_name: str, field_name: str,
                      data_type: str) -> Optional[Any]:
        """Extract a value for a specific field from the query"""
        pattern_key = f"{entity_name}.{field_name}"

        # Try specific pattern extraction first
        if pattern_key in self.patterns:
            value = self._extract_with_pattern(user_query, self.patterns[pattern_key], data_type)
            if value is not None:
                return value

        # Try range extraction for numeric fields
        if data_type in ['integer', 'decimal']:
            range_value = self._extract_range(user_query, entity_name, field_name, data_type)
            if range_value:
                return range_value

        if self.domain_strategy and entity_name and field_name:
            param_context = self._build_field_param_context(entity_name, field_name, data_type)
            value = self.domain_strategy.extract_domain_parameters(
                user_query,
                param_context,
                self.domain_config
            )
            if value is not None:
                return value

        # Try context-based extraction
        return self._extract_from_context(user_query, entity_name, field_name, data_type)

    def _extract_with_pattern(self, text: str, pattern: re.Pattern, data_type: str) -> Optional[Any]:
        """Extract value using a specific pattern"""
        match = pattern.search(text)
        if match:
            # Get the last group (usually the value)
            value_str = match.groups()[-1] if match.groups() else match.group(0)
            return self._parse_value(value_str, data_type)
        return None

    def _build_field_param_context(self, entity_name: str, field_name: str, data_type: str) -> dict[str, Any]:
        """Build a template-like parameter definition for an entity field"""
        param_context = {
            'name': field_name,
            'entity': entity_name,
            'field': field_name,
            'type': data_type,
            'data_type': data_type,
        }

        field_config = self.domain_config.get_field(entity_name, field_name)
        if field_config:
            if field_config.semantic_type and 'semantic_type' not in param_context:
                param_context['semantic_type'] = field_config.semantic_type
            if field_config.extraction_hints and 'extraction_hints' not in param_context:
                param_context['extraction_hints'] = field_config.extraction_hints
        return param_context

    def _extract_range(self, user_query: str, entity_name: str, field_name: str,
                       data_type: str) -> Optional[dict[str, Any]]:
        """Extract range values for numeric fields"""
        range_pattern_key = f"{entity_name}.{field_name}_range"
        if range_pattern_key not in self.patterns:
            return None

        pattern = self.patterns[range_pattern_key]
        match = pattern.search(user_query)

        if match and len(match.groups()) >= 2:
            min_val = self._parse_value(match.group(1), data_type)
            max_val = self._parse_value(match.group(2), data_type)

            if min_val is not None and max_val is not None:
                return {'min': min_val, 'max': max_val}

        return None

    def _extract_from_context(self, user_query: str, entity_name: str, field_name: str,
                               data_type: str) -> Optional[Any]:
        """Extract value from context using field synonyms and context clues"""
        field = self.domain_config.get_field(entity_name, field_name)
        if not field:
            return None

        # Get field synonyms
        field_synonyms = self.domain_config.get_field_synonyms(field_name)
        search_terms = [field_name] + field_synonyms

        for term in search_terms:
            compiled_patterns = self._context_pattern_cache.get(term)
            if compiled_patterns is None:
                # Look for patterns like "field_name: value" or "field_name = value"
                compiled_patterns = [
                    re.compile(rf"{term}\s*[:=]\s*([^\s,]+)", re.IGNORECASE),
                    re.compile(rf"{term}\s+(?:is|equals?|of)\s+([^\s,]+)", re.IGNORECASE),
                ]
                self._context_pattern_cache[term] = compiled_patterns

            for pattern in compiled_patterns:
                match = pattern.search(user_query)
                if match:
                    value_str = match.group(1)
                    value = self._parse_value(value_str, data_type)
                    if value is not None:
                        return value

        return None

    def _parse_value(self, value_str: str, data_type: str) -> Optional[Any]:
        """Parse a string value into the appropriate data type"""
        if not value_str:
            return None

        try:
            if data_type == "integer":
                # Remove currency symbols and commas
                clean_str = value_str.replace('$', '').replace(',', '').strip()
                return int(clean_str)

            elif data_type == "decimal":
                # Remove currency symbols and commas
                clean_str = value_str.replace('$', '').replace(',', '').strip()
                return float(clean_str)

            elif data_type == "date":
                return self._parse_date(value_str)

            elif data_type == "boolean":
                return self._parse_boolean(value_str)

            else:  # string or other types
                return value_str.strip()

        except (ValueError, TypeError) as e:
            logger.debug("Failed to parse %r as %s: %s", value_str, data_type, e)
            return None

    def _parse_date(self, date_str: str, day_first: bool | None = None) -> Optional[str]:
        """Parse date string into ISO format.

        Uses domain config date_format preference to disambiguate US vs European formats,
        unless day_first says which one to try first.
        """
        if day_first is None:
            day_first = self.domain_config.date_format == 'european'

        if day_first:
            date_formats = [
                "%Y-%m-%d",  # ISO format (unambiguous)
                "%d/%m/%Y",  # European format
                "%d-%m-%Y",  # Alternative European
                "%m/%d/%Y",  # US format (fallback)
                "%m-%d-%Y",  # Alternative US
            ]
        else:
            date_formats = [
                "%Y-%m-%d",  # ISO format (unambiguous)
                "%m/%d/%Y",  # US format
                "%m-%d-%Y",  # Alternative US
                "%d/%m/%Y",  # European format (fallback)
                "%d-%m-%Y",  # Alternative European
            ]

        for fmt in date_formats:
            try:
                dt = datetime.strptime(date_str, fmt)
                # Not strftime: on Linux its %Y does not zero-pad years below 1000
                return dt.date().isoformat()
            except ValueError:
                continue

        return None

    def _is_day_first(self, numeric_dates: list[str]) -> bool:
        """Pick one day/month order for all the numeric dates of a query.

        The configured order applies unless a date is only valid in the other one.
        """
        day_first = self.domain_config.date_format == 'european'
        for text in numeric_dates:
            if text[2] not in '/-':  # ISO
                continue
            first, second = int(text[:2]), int(text[3:5])
            month, day = (second, first) if day_first else (first, second)
            if month > 12 and self._make_date(int(text[6:]), day, month):
                return not day_first
        return day_first

    _MONTHS = ('jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec')

    _DATE_START_WORDS = frozenset({'start', 'begin', 'from', 'since', 'after'})
    _DATE_END_WORDS = frozenset({'end', 'to', 'until', 'before', 'through'})

    _DATE_PATTERN = re.compile(
        r'\b(?:'
        r'(?P<numeric>\d{4}-\d{2}-\d{2}|\d{2}/\d{2}/\d{4}|\d{2}-\d{2}-\d{4})'
        r'|(?P<month>Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?'
        r'|Sept?(?:ember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?'
        r'\s+(?P<day>\d{1,2})(?:st|nd|rd|th)?\b(?:,?\s*(?P<year>\d{4})\b(?!-\d))?'
        r')',
        re.IGNORECASE,
    )

    # The text between the two dates of a range; "and" only counts after "between"
    _RANGE_JOINER = re.compile(r'\s*(?:to|through|until|till|-|–|—)\s*', re.IGNORECASE)
    _RANGE_AND = re.compile(r'\s*and\s*', re.IGNORECASE)
    _BETWEEN = re.compile(r'\bbetween\s*$', re.IGNORECASE)

    def _find_dates(self, user_query: str) -> tuple[list[str], tuple[str, str] | None]:
        """Find the dates written in the query, in order, in ISO format where possible.

        Also returns the first two dates joined as a range ("X to Y", "between X and Y"), if any.

        In "January 1 and March 31, 2024" the year is written once, so a date without
        a year takes it from its neighbour. A date whose year is not in the query is
        returned as written.
        """
        matches = list(self._DATE_PATTERN.finditer(user_query))
        day_first = self._is_day_first([match['numeric'] for match in matches if match['numeric']])
        found: list[date | None] = []
        for match in matches:
            if match['numeric']:
                iso = self._parse_date(match['numeric'], day_first)
                found.append(date.fromisoformat(iso) if iso else None)
            else:
                found.append(self._month_date(match, int(match['year'])) if match['year'] else None)

        def borrow_year(i: int, neighbour: int) -> None:
            """Fill date i from the year of the date next to it, if that one is resolved."""
            other = found[neighbour]
            if not lacks_year[i] or found[i] or not other:
                return
            month_day, other_month_day = self._month_day(matches[i]), (other.month, other.day)
            # "December 15 to January 10, 2024" starts in the year before
            if neighbour > i:
                year = other.year - (month_day > other_month_day)
            else:
                year = other.year + (month_day < other_month_day)
            found[i] = self._month_date(matches[i], year)

        lacks_year = [not match['numeric'] and not match['year'] for match in matches]
        start = self._find_range(user_query, matches)
        if start is not None and lacks_year[start] != lacks_year[start + 1]:
            # One end of the range has a year: the other end takes it from there or nowhere
            borrow_year(start, start + 1)
            borrow_year(start + 1, start)
            lacks_year[start] = lacks_year[start + 1] = False

        # Otherwise take it from the date after, else from the date before. Each pass runs
        # towards the dates still missing one, so a year carries across several dates.
        for i in reversed(range(len(matches) - 1)):
            borrow_year(i, i + 1)
        for i in range(1, len(matches)):
            borrow_year(i, i - 1)

        dates = [
            value.isoformat() if value else match.group(0).strip()
            for match, value in zip(matches, found, strict=True)
        ]

        return dates, None if start is None else (dates[start], dates[start + 1])

    @classmethod
    def _find_range(cls, user_query: str, matches: list[re.Match]) -> int | None:
        """Index of the first date that is joined to the next one as a range."""
        for i in range(len(matches) - 1):
            joiner = user_query[matches[i].end():matches[i + 1].start()]
            if cls._RANGE_JOINER.fullmatch(joiner) or (
                cls._RANGE_AND.fullmatch(joiner) and cls._BETWEEN.search(user_query[:matches[i].start()])
            ):
                return i
        return None

    @classmethod
    def _month_day(cls, match: re.Match) -> tuple[int, int]:
        """Month and day numbers of a month-name match."""
        return cls._MONTHS.index(match['month'][:3].lower()) + 1, int(match['day'])

    @classmethod
    def _month_date(cls, match: re.Match, year: int) -> date | None:
        """Build a date from a month-name match, or None if it is not a real date."""
        return cls._make_date(year, *cls._month_day(match))

    @staticmethod
    def _make_date(year: int, month: int, day: int) -> date | None:
        """Build a date, or None if it is not a real one."""
        try:
            return date(year, month, day)
        except ValueError:
            return None

    _SCALES = {
        '': 1, 'k': 1_000, 'thousand': 1_000, 'm': 1_000_000, 'million': 1_000_000,
        'b': 1_000_000_000, 'bn': 1_000_000_000, 'billion': 1_000_000_000,
    }

    _OVER = r'above|over|more\s+than|exceed(?:s|ed)?|greater\s+than'
    # A year, unless it is written as money, or a date: "2024", "2024-03-31", "07-2025", "7/25"
    _DATE_LIKE = (
        r'(?:(?:19|20)\d{2}\b(?!\s*(?:dollars?|usd)\b)|\d+/\d|\d{1,2}-\d{1,2}-\d|\d{1,2}-(?:19|20)\d{2}\b)'
    )
    _UNDER = r'below|under|less\s+than|no\s+more\s+than|up\s+to'

    # What can follow a limit such as "over 500" that does not count something, unlike "over 500 reviews"
    _LIMIT_ENDS = re.compile(
        r'\s*(?:$|[^\w\s]|(?:and|or|but|plus|with|without|including|excluding|having|that|which|where|who'
        r'|in|on|at|by|for|from|to|since|during|before|after|between)\b)',
        re.IGNORECASE,
    )

    # Parameters that a range written as money can fill. "total" and "value" are too common
    # in descriptions ("total votes") to count there, so they only count in a name.
    _MONEY_WORDS = (
        r'amount|price|cost|salary|salaries|wage|pay|payment|compensation|earnings|income|bonus|revenue|sales|profit'
        r'|budget|spend|spent|spending|fee|charge|discount|balance|monetary|money|currency|dollar|usd'
    )
    _MONEY_PARAM = re.compile(rf'\$|(?<![a-z])(?:{_MONEY_WORDS})s?(?![a-z])', re.IGNORECASE)
    _MONEY_NAME = re.compile(r'(?<![a-z])(?:total|value)s?(?![a-z])', re.IGNORECASE)

    @staticmethod
    def _amount_pattern(name: str = 'amount', signed_by: str = '') -> str:
        """Regex for an amount such as "$1,000.50", "$50k" or "2 million", in groups called after name.

        A lowercase "m" only means million after a money sign: "10m" may be metres or minutes.
        The sign may be on an earlier amount, named by signed_by: "$5m to 10m".
        """
        letter = r'(?:k|(?-i:M))'
        if signed_by:
            letter = rf'(?({signed_by}_sign)[kmb]|{letter})'
        return (
            rf'(?P<{name}_sign>\$\s*)?(?P<{name}>\d+(?:,\d{{3}})*(?:\.\d+)?)'
            rf'(?:(?P<{name}_scale>(?({name}_sign)\s*[kmb]|{letter})|\s*(?:thousand|million|billion|bn))\b)?'
        )

    def _scale_of(self, match: re.Match, name: str) -> int:
        """Multiplier written after an amount, 1 if there is none."""
        return self._SCALES[(match[f'{name}_scale'] or '').strip().lower()]

    def _read_amount(self, match: re.Match, name: str = 'amount', scale: int | None = None) -> float:
        """Value of an amount matched by _amount_pattern."""
        # Decimal, because 1.005 * 1000 is not 1005 in floating point
        return float(Decimal(match[name].replace(',', '')) * (scale or self._scale_of(match, name)))

    def _has_other_limit(self, user_query: str, amount_range: re.Match) -> bool:
        """Whether the query limits the amount itself, so that the range is about something else.

        "over 500 with shipping of $5 to $10" does; "rated above 4, priced $50 to $200" does not.
        """
        amount = self._amount_pattern()
        limits = (
            rf'\b(?:{self._OVER}|{self._UNDER})\s+{amount}\b(?!\s*days?)(?P<unit>\s*(?:dollars?|usd)\b)?',
            rf'(?=\$){amount}\s*and\s+(?:up|above|over)\b(?P<unit>)',
        )
        for limit in limits:
            for match in re.finditer(limit, user_query, re.IGNORECASE):
                comes_first = match.start() < amount_range.start()
                is_larger = self._read_amount(match) > self._read_amount(amount_range, 'high')
                if match['amount_sign'] or match['unit']:
                    if comes_first or is_larger:
                        return True
                # Not written as money, so it must not count something else: "over 1k reviews"
                elif comes_first and is_larger and self._LIMIT_ENDS.match(user_query, match.end()):
                    return True
        return False

    def _find_amount_range(self, user_query: str, money_param: bool) -> tuple[tuple[float, float] | None, str]:
        """Find "between X and Y", or "X to Y" / "X - Y" when it is written as money.

        Also returns the query to search for single amounts: a range that is about something
        else than the parameter is taken out, so that its bounds are not read as limits.
        """
        low, high = self._amount_pattern('low'), self._amount_pattern('high', signed_by='low')
        match = re.search(rf'between\s+{low}\s+and\s+{high}', user_query, re.IGNORECASE)

        is_money, is_readable = True, True
        if match:
            after = user_query[match.end():]
            is_money = bool(
                match['low_sign'] or match['high_sign'] or re.match(r'\s*(?:dollars?|usd)\b', after, re.IGNORECASE)
            )
            # A unit that was not read, as in "$5m and $10mm", would leave the bounds out of proportion
            is_readable = not (is_money and re.match(r'[a-z]', after, re.IGNORECASE))
        else:
            joined = rf'{low}\s*(?:to|-|–|—)\s*{high}\b(?!\s*days?|[-/.,]\d)'
            match = (
                re.search(rf'(?=\$){joined}', user_query, re.IGNORECASE)
                or re.search(rf'(?<![\w.,/-]){joined}\s*(?:dollars?|usd)\b', user_query, re.IGNORECASE)
            )
            # "refunds of $500 to 2 customers"
            if match and not match['high_sign'] and self._read_amount(match, 'high') < self._read_amount(match, 'low'):
                match = None
        if not match:
            return None, user_query

        if not is_readable or (self._has_other_limit(user_query, match) if money_param else is_money):
            return None, f'{user_query[:match.start()]} ; {user_query[match.end():]}'

        # In "$50 to $200k" the scale is written once, for both
        scale = None
        if not match['low_scale'] and self._read_amount(match, 'low', 1) < self._read_amount(match, 'high', 1):
            scale = self._scale_of(match, 'high')
        return (self._read_amount(match, 'low', scale), self._read_amount(match, 'high')), user_query

    def _parse_boolean(self, value_str: str) -> Optional[bool]:
        """Parse boolean values"""
        value_lower = value_str.lower().strip()
        if value_lower in ['true', 'yes', '1', 'active', 'enabled']:
            return True
        elif value_lower in ['false', 'no', '0', 'inactive', 'disabled']:
            return False
        return None

    def extract_all_values(self, user_query: str) -> dict[str, Any]:
        """Extract all possible values from the query"""
        extracted = {}

        for entity_name, entity in self.domain_config.entities.items():
            for field_name, field in entity.fields.items():
                if field.searchable or field.filterable:
                    value = self.extract_value(
                        user_query, entity_name, field_name, field.data_type
                    )
                    if value is not None:
                        key = f"{entity_name}.{field_name}"
                        extracted[key] = value

        return extracted

    def extract_template_parameter(self, user_query: str, param: dict) -> Optional[Any]:
        """
        Extract a template parameter - delegates to domain strategy when available.
        Falls back to generic extraction for common patterns.
        """
        # First try domain strategy if available
        if self.domain_strategy:
            value = self.domain_strategy.extract_domain_parameters(
                user_query, param, self.domain_config
            )
            if value is not None:
                return value

        # Fall back to generic extraction for common types
        return self._extract_generic_parameter(user_query, param)

    def _extract_generic_parameter(self, user_query: str, param: dict) -> Optional[Any]:
        """Generic parameter extraction for common types without domain-specific logic"""
        param_name = param.get('name', '')
        param_type = param.get('type') or param.get('data_type', 'string')
        semantic_type = str(param.get('semantic_type', '') or '').lower()
        param_context = " ".join(
            str(part).lower()
            for part in (
                param_name,
                param.get('description', ''),
                semantic_type,
            )
            if part
        )

        if param_type in {'integer', 'int'}:
            year_value = self._extract_year_parameter(user_query, param_context)
            if year_value is not None:
                return year_value

            # For day-count parameters (e.g. days_back, inactive_days), try relative-time
            # phrases before raw numbers. Use 'days' (plural) to avoid false positives on
            # parameters like periods_back, set_back, since_date, or duration_periods.
            if 'days' in param_name.lower():
                time_value = self._extract_relative_time_days(user_query)
                if time_value is not None:
                    return time_value

            numeric_value = self._extract_numeric_parameter(user_query, param_name)
            if numeric_value is not None:
                return numeric_value

        # Handle decimal/monetary parameters with directional awareness
        if param_type in {'decimal', 'float', 'number'}:
            param_lower = param_name.lower()
            is_min = any(kw in param_lower for kw in {'min', 'from', 'above', 'over', 'start', 'lower', 'floor', 'minimum'})
            is_max = any(kw in param_lower for kw in {'max', 'below', 'under', 'end', 'upper', 'ceil', 'ceiling', 'maximum'})
            amount = self._amount_pattern()

            # Range — first for min, second for max
            is_money = bool(self._MONEY_PARAM.search(param_context) or self._MONEY_NAME.search(param_name))
            amount_range, single_amounts = self._find_amount_range(user_query, is_money)
            if amount_range and (is_min or is_max):
                return amount_range[0] if is_min else amount_range[1]

            patterns = []

            # Lower-bound directional patterns
            if is_min:
                patterns += [
                    # In "from 2024 over $500" the date is not the amount, so it only counts if nothing else does
                    rf'(?:{self._OVER}|from(?!\s+{self._DATE_LIKE}))\s+{amount}\b(?!\s*days?)',
                    rf'(?=\$){amount}\s*(?:and\s+(?:up|above|over))',
                    rf'from\s+{amount}\b(?!\s*days?)',
                ]

            # Upper-bound directional patterns
            if is_max:
                patterns.append(rf'(?:{self._UNDER})\s+{amount}\b(?!\s*days?)')

            # Generic fallback: only for required params or params with no clear direction
            # (avoids filling optional min/max with a stray amount from an unrelated clause)
            if param.get('required', False) or not (is_min or is_max):
                patterns += [
                    rf'(?=\$){amount}',
                    rf'{amount}\s*(?:dollars?|usd)',
                ]

            for pattern in patterns:
                match = re.search(pattern, single_amounts, re.IGNORECASE)
                if match:
                    return self._read_amount(match)

            return None

        # Handle date parameters
        if param_type == 'date':
            dates, date_range = self._find_dates(user_query)
            if dates:
                # Bounds come from the range if there is one, else from the first and last
                # date; every other parameter takes the first
                first, last = date_range or (dates[0], dates[-1])
                name_words = param_name.lower().split('_')
                if not self._DATE_END_WORDS.isdisjoint(name_words):
                    return last
                return first if not self._DATE_START_WORDS.isdisjoint(name_words) else dates[0]

        # Handle enum/status parameters
        if param_type == 'enum' and 'allowed_values' in param:
            allowed = param['allowed_values']
            for value in allowed:
                if value.lower() in user_query.lower():
                    return value

        # Handle generic string parameters
        if param_type == 'string':
            # For emails
            if 'email' in param_name.lower():
                email_pattern = r'\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b'
                match = re.search(email_pattern, user_query)
                if match:
                    return match.group(0)

            # For location parameters (intersection, neighbourhood, hundred_block, street, block, address)
            location_keywords = {'intersection', 'neighbourhood', 'neighborhood', 'hundred_block',
                                 'street', 'block', 'address', 'location', 'area', 'ward', 'division'}
            if param_name.lower() in location_keywords or any(kw in param_name.lower() for kw in location_keywords):
                value = self._extract_location_parameter(user_query, param_name)
                if value is not None:
                    return value

            # For type/category parameters (crime_type, occurrence_type, offence_category, etc.)
            type_keywords = {'type', 'category', 'group', 'offence', 'offense'}
            if any(kw in param_name.lower() for kw in type_keywords):
                value = self._extract_type_parameter(user_query, param)
                if value is not None:
                    return value

            # For names (this is a simple heuristic)
            if 'name' in param_name.lower():
                # Look for quoted names or proper nouns
                quoted_pattern = r'"([^"]+)"'
                match = re.search(quoted_pattern, user_query)
                if match:
                    return match.group(1)

                # Look for capitalized words that might be names
                # This is very basic and would need improvement
                name_pattern = r'\b([A-Z][a-z]+(?:\s+[A-Z][a-z]+)+)\b'
                match = re.search(name_pattern, user_query)
                if match:
                    return match.group(1)

        return None

    # Common English stop words and function words that should never be extracted
    # as parameter values. Domain-agnostic — no city names, crime terms, etc.
    _STOP_WORDS = frozenset({
        'a', 'an', 'the', 'it', 'its', 'this', 'that', 'these', 'those',
        'is', 'are', 'was', 'were', 'be', 'been', 'being',
        'have', 'has', 'had', 'do', 'does', 'did',
        'will', 'would', 'shall', 'should', 'may', 'might', 'can', 'could',
        'here', 'there', 'where', 'when', 'how', 'what', 'which', 'who',
        'and', 'or', 'but', 'not', 'no', 'yes',
        'i', 'me', 'my', 'we', 'us', 'you', 'your', 'he', 'she', 'they', 'them',
        'all', 'some', 'any', 'each', 'every', 'both', 'most', 'many',
        'data', 'show', 'tell', 'give', 'get', 'find', 'list',
    })

    def _extract_location_parameter(self, user_query: str, param_name: str) -> Optional[str]:
        """Extract a location/place value from the query.

        Domain-agnostic — works for any location-like parameter (intersection, neighbourhood,
        region, campus, facility, etc.). Uses preposition patterns and proper-noun heuristics.
        """
        # Try quoted values first — always highest priority
        quoted = re.search(r'"([^"]+)"', user_query)
        if quoted:
            return quoted.group(1)

        # For area/region-like params, try "in <ProperNoun>" pattern first.
        # This catches "in the West End", "in Kitsilano", "in Building A", etc.
        area_keywords = {'neighbourhood', 'neighborhood', 'area', 'ward', 'region',
                         'district', 'zone', 'campus', 'facility', 'site', 'borough'}
        if any(kw in param_name.lower() for kw in area_keywords):
            # "in <Location>" — stops before year refs, punctuation, or clause boundaries
            in_pattern = (
                r'\bin\s+(?:the\s+)?'
                r'([A-Z][\w\s-]*?)'
                r'(?:\s+(?:in|from|since|during)\s+\d{4}|[?!.]'
                r'|\s+(?:over|this|last|getting|between)|$)'
            )
            match = re.search(in_pattern, user_query)
            if match:
                value = match.group(1).strip().rstrip(',')
                if len(value) >= 2 and value.lower() not in self._STOP_WORDS:
                    return value

            # "Is <ProperNoun> safe/getting/improving/worse?" — subject-position extraction
            subject_pattern = (
                r'\b(?:Is|Are|Has|Does|Did|Will)\s+'
                r'(?:the\s+)?([A-Z][\w\s-]+?)'
                r'\s+(?:safe|dangerous|getting|improving|worse|better|growing|declining|increasing|decreasing)'
            )
            match = re.search(subject_pattern, user_query)
            if match:
                value = match.group(1).strip().rstrip(',')
                if len(value) >= 2 and value.lower() not in self._STOP_WORDS:
                    return value

        # Preposition-based extraction — captures value after spatial/relational prepositions.
        # Stops before year references, clause boundaries, or punctuation.
        # Word boundary \b prevents matching inside words (e.g., "at" inside "What").
        prep_pattern = (
            r'\b(?:on|at|near|around|for|about|along)\s+'
            r'((?:the\s+)?[A-Za-z0-9][\w\s/&\'-]*?)'
            r'(?:\s+(?:in|from|since|during|between|for|this|last|over)\s+(?:\d{4}|the)|[?!.]|$)'
        )
        match = re.search(prep_pattern, user_query, re.IGNORECASE)
        if match:
            value = match.group(1).strip().rstrip(',')
            if len(value) >= 2 and value.lower() not in self._STOP_WORDS:
                return value

        return None

    def _extract_type_parameter(self, user_query: str, param: dict) -> Optional[str]:
        """Extract a categorical/type value from the query.

        Domain-agnostic — works for any type/category parameter. First tries to match
        example values from the parameter's description, then falls back to preposition
        patterns like 'for <value>', 'about <value>'.
        """
        # Try quoted values first
        quoted = re.search(r'"([^"]+)"', user_query)
        if quoted:
            return quoted.group(1)

        # Extract example values from parameter description if available.
        # Parses examples from patterns like "e.g., Value1, Value2" or "such as Value1, Value2"
        description = param.get('description', '')
        eg_match = re.search(r'(?:e\.g\.,?\s*|such as\s+|like\s+)(.+?)(?:\)|$)', description, re.IGNORECASE)
        if eg_match:
            examples = [ex.strip().strip('"\'') for ex in eg_match.group(1).split(',')]
            # Sort by length descending to match longer phrases first
            examples.sort(key=len, reverse=True)
            query_lower = user_query.lower()
            for example in examples:
                if example.strip() and example.lower() in query_lower:
                    return example

        # Try preposition-based extraction as fallback
        prep_pattern = (
            r'\b(?:for|about|of|track|tracking)\s+'
            r'((?:the\s+)?[A-Za-z][\w\s/$&\'-]*?)'
            r'(?:\s+(?:in|from|since|during|between|over|per|by)\s+|\s+trends?|[?!.]|$)'
        )
        match = re.search(prep_pattern, user_query, re.IGNORECASE)
        if match:
            value = match.group(1).strip().rstrip(',')
            if len(value) >= 3 and value.lower() not in self._STOP_WORDS:
                return value

        return None

    def _extract_relative_time_days(self, user_query: str) -> Optional[int]:
        """Map relative time phrases to a number of days."""
        # Explicit numeric patterns first: "last 5 days", "past 3 weeks", "within 2 months"
        numeric_patterns = [
            (r'(?:last|past|previous|within)\s+(\d+)\s+days?', 1),
            (r'(\d+)\s+days?\s+(?:ago|back)', 1),
            (r'(?:last|past|previous|within)\s+(\d+)\s+weeks?', 7),
            (r'(\d+)\s+weeks?\s+(?:ago|back)', 7),
            (r'(?:last|past|previous|within)\s+(\d+)\s+months?', 30),
            (r'(\d+)\s+months?\s+(?:ago|back)', 30),
        ]
        for pattern, multiplier in numeric_patterns:
            match = re.search(pattern, user_query, re.IGNORECASE)
            if match:
                return int(match.group(1)) * multiplier

        # Named period phrases
        phrase_map = [
            ('today', 1),
            ('yesterday', 1),
            ('this week', 7),
            ('last week', 7),
            ('past week', 7),
            ('this month', 30),
            ('last month', 30),
            ('past month', 30),
            ('this quarter', 90),
            ('last quarter', 90),
            ('past quarter', 90),
            ('this year', 365),
            ('last year', 365),
            ('past year', 365),
        ]
        query_lower = user_query.lower()
        for phrase, days in phrase_map:
            if phrase in query_lower:
                return days

        return None

    def _extract_year_parameter(self, user_query: str, param_context: str) -> Optional[int]:
        """Extract a 4-digit year for year-like integer parameters.

        Handles multi-year queries (e.g., "compare 2023 vs 2024") by assigning the
        appropriate year based on the parameter name — 'previous_year' gets the earlier
        year, 'year' gets the later year. When only one year is mentioned and the param
        is a 'previous/prior/baseline' variant, returns year - 1.
        """
        year_keywords = {
            "year",                   # English
            "annee", "année",         # French
            "ano",                    # Portuguese
            "año",                    # Spanish
            "jahr",                   # German
            "anno",                   # Italian
            "jaar",                   # Dutch
            "rok",                    # Polish / Czech
            "год", "god",             # Russian (cyrillic + transliterated)
            "år",                     # Swedish / Norwegian / Danish
            "vuosi",                  # Finnish
            "yıl",                    # Turkish
            "éve",                    # Hungarian
        }
        if not any(kw in param_context for kw in year_keywords):
            return None

        query_lower = user_query.lower()
        current_year = datetime.now().year

        # Determine if this parameter represents a "previous" or "baseline" year.
        # Check only the param name (first token of context), not the description,
        # to avoid false matches on words like "compare" in descriptions.
        param_name_part = param_context.split()[0] if param_context else ''
        previous_name_keywords = {'previous', 'prior', 'last', 'baseline', 'earlier', 'old', 'start', 'from'}
        is_previous_param = any(kw in param_name_part for kw in previous_name_keywords)

        # Check for relative year phrases
        relative_years = {
            "this year": current_year,
            "current year": current_year,
            "last year": current_year - 1,
            "previous year": current_year - 1,
            "next year": current_year + 1,
        }

        for phrase, year in relative_years.items():
            if phrase in query_lower:
                if is_previous_param and phrase in ("this year", "current year"):
                    # "this year" for a previous_year param → return prior year
                    return year - 1
                return year

        # Find all explicit years in the query
        explicit_years = re.findall(r"\b(19\d{2}|20\d{2}|21\d{2})\b", user_query)
        if explicit_years:
            years = sorted(set(int(y) for y in explicit_years))

            if len(years) >= 2:
                # Multiple years mentioned — assign based on param role
                return years[0] if is_previous_param else years[-1]
            else:
                # Single year mentioned
                year = years[0]
                if is_previous_param:
                    # For a "previous_year" param with only one year in query,
                    # return year - 1 so it doesn't duplicate the primary year
                    return year - 1
                return year

        return None

    def _extract_numeric_parameter(self, user_query: str, param_name: str) -> Optional[int]:
        """Extract a labeled integer value for generic numeric parameters."""
        if not param_name:
            return None

        escaped_name = re.escape(param_name.replace("_", " "))
        patterns = [
            rf"\b{escaped_name}\b\s*[:=]?\s*(-?\d+)\b",
            rf"\b{escaped_name}\b\s+(?:is|equals?|of)\s+(-?\d+)\b",
            r"\b(?:top|limit|first|last)\s+(-?\d+)\b" if param_name.lower() in {"limit", "top_n", "count", "size"} else None,
        ]

        for pattern in patterns:
            if not pattern:
                continue
            match = re.search(pattern, user_query, re.IGNORECASE)
            if match:
                try:
                    return int(match.group(1))
                except (TypeError, ValueError):
                    continue

        return None
