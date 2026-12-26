"""
Value extractor for applying patterns and parsing user input
"""

import re
import logging
from typing import Any, Optional
from datetime import date, datetime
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

    def _parse_date(self, date_str: str) -> Optional[str]:
        """Parse date string into ISO format.

        Uses domain config date_format preference to disambiguate US vs European formats.
        """
        # Check domain config for preferred date format
        date_format_preference = getattr(self.domain_config, 'date_format', 'us')

        if date_format_preference == 'european':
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
                return dt.strftime("%Y-%m-%d")
            except ValueError:
                continue

        return None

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

    def _find_dates(self, user_query: str) -> list[str]:
        """Find the dates written in the query, in order, in ISO format where possible.

        In "January 1 and March 31, 2024" the year is written once, so a date without
        a year takes it from its neighbour. A date whose year is not in the query is
        returned as written.
        """
        matches = list(self._DATE_PATTERN.finditer(user_query))
        found: list[date | None] = []
        for match in matches:
            if match['numeric']:
                iso = self._parse_date(match['numeric'])
                found.append(date.fromisoformat(iso) if iso else None)
            else:
                found.append(self._month_date(match, match['year']))

        # Backwards, so that each date sees the resolved year of the one after it
        for i in reversed(range(len(matches))):
            match = matches[i]
            if match['numeric'] or match['year']:
                continue
            following = found[i + 1] if i + 1 < len(found) else None
            previous = found[i - 1] if i > 0 else None
            if following:
                value = self._month_date(match, following.year)
                # "December 15 to January 10, 2024" starts in the year before
                if value and value > following:
                    value = self._month_date(match, following.year - 1)
                found[i] = value
            elif previous:
                value = self._month_date(match, previous.year)
                if value and value < previous:
                    value = self._month_date(match, previous.year + 1)
                found[i] = value

        return [
            value.isoformat() if value else match.group(0).strip()
            for match, value in zip(matches, found, strict=True)
        ]

    @staticmethod
    def _month_date(match: re.Match, year: Any) -> date | None:
        """Build a date from a month-name match, or None if it is not a real date."""
        if not year:
            return None
        try:
            return datetime.strptime(f"{match['month'][:3]} {match['day']} {year}", "%b %d %Y").date()
        except ValueError:
            return None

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
            _NUM = r'\d+(?:,\d{3})*(?:\.\d{1,2})?'

            def _parse_amount(s: str) -> Optional[float]:
                try:
                    return float(s.replace(',', ''))
                except (ValueError, TypeError):
                    return None

            # Range "between X and Y" — pick first for min, second for max
            range_m = re.search(
                rf'between\s+\$?\s*({_NUM})\s+and\s+\$?\s*({_NUM})',
                user_query, re.IGNORECASE,
            )
            if range_m:
                if is_min:
                    return _parse_amount(range_m.group(1))
                if is_max:
                    return _parse_amount(range_m.group(2))

            # Lower-bound directional patterns
            if is_min:
                for pat in [
                    rf'(?:above|over|more\s+than|exceed(?:s|ed)?|greater\s+than|from)\s+\$?\s*({_NUM})\b(?!\s*days?)',
                    rf'\$\s*({_NUM})\s*(?:and\s+(?:up|above|over))',
                ]:
                    m = re.search(pat, user_query, re.IGNORECASE)
                    if m:
                        v = _parse_amount(m.group(1))
                        if v is not None:
                            return v

            # Upper-bound directional patterns
            if is_max:
                for pat in [
                    rf'(?:below|under|less\s+than|no\s+more\s+than|up\s+to)\s+\$?\s*({_NUM})\b(?!\s*days?)',
                ]:
                    m = re.search(pat, user_query, re.IGNORECASE)
                    if m:
                        v = _parse_amount(m.group(1))
                        if v is not None:
                            return v

            # Generic fallback: only for required params or params with no clear direction
            # (avoids filling optional min/max with a stray amount from an unrelated clause)
            if param.get('required', False) or not (is_min or is_max):
                for pat in [
                    rf'\$\s*({_NUM})',
                    rf'({_NUM})\s*(?:dollars?|usd)',
                ]:
                    m = re.search(pat, user_query, re.IGNORECASE)
                    if m:
                        v = _parse_amount(m.group(1))
                        if v is not None:
                            return v

            return None

        # Handle date parameters
        if param_type == 'date':
            dates = self._find_dates(user_query)
            if dates:
                # In a range the end bound is the last date; every other parameter takes the first
                is_end = not self._DATE_END_WORDS.isdisjoint(param_name.lower().split('_'))
                return dates[-1] if is_end else dates[0]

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
