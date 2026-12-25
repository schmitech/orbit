"""
Utility functions for text processing
"""

import hashlib
import re
import warnings

# Suppress ftfy deprecation warnings before importing ftfy
warnings.filterwarnings("ignore", message=".*fix_entities.*", category=DeprecationWarning)

try:
    import ftfy
    import markdown
    import nh3
    from unidecode import unidecode  # noqa: F401
    TEXT_LIBS_AVAILABLE = True
except ImportError:
    TEXT_LIBS_AVAILABLE = False


def fix_text_formatting(text: str) -> str:
    """Fix common text formatting issues from LLM responses using proper text processing libraries"""
    if not text:
        return text
    
    if TEXT_LIBS_AVAILABLE:
        # Use professional text processing libraries
        text = normalize_text_with_libraries(text)
    else:
        # Fallback to the regex markdown fixes
        text = normalize_text_basic(text)
    
    return text

def normalize_text_with_libraries(text: str) -> str:
    """
    Normalize text using professional libraries for robust text processing.
    
    Uses:
    - ftfy: Fixes text encoding issues, mojibake, and common text corruption
    - unidecode: Handles unicode normalization
    - markdown + nh3: Handles markdown formatting and sanitization
    """
    try:
        # Step 1: Fix text encoding issues, mojibake, and spacing problems
        # ftfy is excellent at fixing common text formatting issues including:
        # - Spacing around punctuation
        # - Currency symbol formatting
        # - Number-word boundaries
        # - Unicode normalization
        # - Text corruption from encoding issues
        text = ftfy.fix_text(text)
        
        # Step 2: Normalize whitespace and clean up
        text = ftfy.fix_text_segment(
            text,
            # Fix spacing issues (using new parameter name)
            unescape_html=True,  # Changed from fix_entities=True
            # Remove control characters
            remove_terminal_escapes=True,
            # Normalize line breaks
            fix_line_breaks=True,
            # Fix character encoding
            fix_character_width=True,
            # Normalize quotes and dashes
            fix_surrogates=True
        )
        
        # Step 3: Handle any remaining unicode issues with unidecode if needed
        # (Only for extreme cases - ftfy usually handles this)
        # Uncomment if you need ASCII-only output:
        # text = unidecode(text)
        
        # Step 4: Apply markdown cleaning
        text = clean_markdown_response(text)
        
        return text
        
    except Exception as e:  # noqa: BLE001 - third-party text-normalization library boundary, falls back to basic processing
        # If library processing fails, fall back to basic processing
        import logging
        logging.getLogger(__name__).warning(f"Text normalization failed, using fallback: {e}")
        return normalize_text_basic(text)

def normalize_text_basic(text: str) -> str:
    """Basic text normalization using regex (fallback when libraries unavailable)

    Only the markdown fixes run here. Line breaks have to stay, and a space added
    after punctuation would break "3.14", "10:30" and "example.com".
    """
    return _fix_markdown_syntax(text)

def clean_markdown_response(text: str) -> str:
    """Clean and standardize markdown formatting using proper libraries"""
    if not TEXT_LIBS_AVAILABLE or not text:
        return text
    
    # Clean up common markdown formatting issues
    text = _fix_markdown_syntax(text)
    
    # Validate that the markdown is well-formed by parsing and reconstructing
    try:
        # Parse markdown to HTML and back to ensure proper structure
        md = markdown.Markdown()
        html = md.convert(text)
        
        # Clean HTML with nh3 to ensure safety
        allowed_tags = {
            'p', 'br', 'strong', 'em', 'code', 'pre', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6',
            'ul', 'ol', 'li', 'blockquote', 'a', 'img', 'table', 'thead', 'tbody', 'tr', 'th', 'td'
        }
        allowed_attributes = {
            'a': {'href', 'title'},
            'img': {'src', 'alt', 'title'},
        }
        clean_html = nh3.clean(html, tags=allowed_tags, attributes=allowed_attributes)
        
        # If HTML was cleaned significantly, return the original text
        if len(clean_html) < len(html) * 0.8:
            return text
            
    except Exception:  # noqa: BLE001 - third-party markdown/nh3 library boundary, falls back to unclean text
        # If markdown processing fails, return the text with basic cleanup
        return text
    
    return text

# A fenced block that is already valid Markdown: the fence is on a line of its own
# (it may be indented, or follow a list or quote marker), and so is the closing one.
# A block with no closing fence, as in a truncated reply, runs to the end of the text.
_VALID_FENCED_BLOCK = (
    r'^[ \t]*(?:(?:[-+*>]|\d+[.)])[ \t]*)*'
    r'(?P<fence>(?P<char>[`~])(?P=char){2,})[ \t]*[^\s`~]*[ \t]*\n'
    r'(?:(?!.*(?P=fence)[ \t]*$).*\n)*?'
    r'(?:[ \t>]*(?P=fence)(?P=char)*[ \t]*$|(?!.*(?P=fence)[ \t]*$).*\Z)'
)
# Any other pair of fences, such as "```python x = 1```", still needs its newlines.
_LOOSE_FENCED_BLOCK = r'```(?P<lang>\w*)[ \t]*\n?(?P<code>(?s:.*?))```'
_CODE_FENCE_RE = re.compile(f'{_VALID_FENCED_BLOCK}|{_LOOSE_FENCED_BLOCK}', re.MULTILINE)

_CODE_SPAN = r'(?<!`)(?P<ticks>`+)(?!`)(?P<span>.+?)(?<!`)(?P=ticks)(?!`)'
_CODE_SPAN_RE = re.compile(_CODE_SPAN)

# Markers with a space inside both ends, like "** bold **", one pattern per marker.
# The opening one must not touch the word before it, nor the closing one the word
# after it: in "**a** and **b**" the middle two markers belong to different words.
# Chinese and Japanese put no spaces between words, so their characters may follow.
_CJK = r'\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff'
_PADDED_EMPHASIS_RES = [
    re.compile(
        rf'{_CODE_SPAN}|(?<![^\s(\[{{])(?P<marker>{re.escape(marker)})[ \t]+'
        rf'(?P<text>(?:`[^`]*`|[^`|{marker[0]}])+?)[ \t]+(?P=marker)(?![^\W{_CJK}]|{re.escape(marker[0])})'
    )
    for marker in ('**', '*', '__', '_')
]
_PADDED_LINK_TEXT_RE = re.compile(rf'{_CODE_SPAN}|\[[ \t]+(?P<text>[^\s\]](?:[^\]]*[^\s\]])?)[ \t]+\]')

# Quote and list markers at the start of a line, where "* " is a bullet
_LINE_PREFIX_RE = re.compile(r'[ \t]*(?:>[ \t]*|(?:[-+*]|\d+[.)])[ \t]+)*')
# Next to a number or a single letter, "*" is a multiplication sign ("2 * 3 * 4")
_OPERAND_RE = re.compile(r'[.,/%]*\d[\d.,/%]*|[^\W\d_]')
# When the closing marker touches a Chinese or Japanese character ("说明 * 字 *表示"),
# single ones are words; when it doesn't ("长 * 宽 * 高"), they may be operands
_CJK_RE = re.compile(f'[{_CJK}]')
_NON_CJK_OPERAND_RE = re.compile(rf'(?!{_CJK_RE.pattern})(?:{_OPERAND_RE.pattern})')


def _fix_markdown_syntax(text: str) -> str:
    """Fix common markdown syntax issues.

    Fenced code blocks that are valid Markdown are left as they are, and the
    others only get their fences normalized; the prose fixes below must not
    rewrite code (``a * b * c`` became ``a *b* c``).
    """
    parts = []
    last = 0
    for m in _CODE_FENCE_RE.finditer(text):
        parts.append(_fix_markdown_prose(text[last:m.start()]))
        if m.group('fence'):
            parts.append(m.group(0))
        else:
            # Ensure proper newlines around the fence, without adding a blank line
            # before the closing one or dropping the first line's indentation.
            parts.append(f"```{m.group('lang')}\n{m.group('code').strip(chr(10))}\n```")
        last = m.end()
    parts.append(_fix_markdown_prose(text[last:]))

    # Remove leading/trailing whitespace from the entire text
    return ''.join(parts).strip()


def _fix_markdown_prose(text: str) -> str:
    """The markdown fixes for text outside fenced code blocks."""
    # Fix list formatting - ensure a space after a list marker glued to a word
    # ("-item" -> "- item"). Only before a letter: "*" also opens bold/italic
    # ("**Note:**", "*word*"), and "---", "-5" and "3.14" are not list items.
    text = re.sub(r'^(\s*[-+])(?=[^\W\d_])', r'\1 ', text, flags=re.MULTILINE)
    text = re.sub(r'^(\s*\d+\.)(?=[^\W\d_])', r'\1 ', text, flags=re.MULTILINE)

    # Fix heading formatting - ensure space after hash symbols. A single "#" also
    # starts "#1" and a line of hashtags ("#AI #OpenSource"), which are not headings.
    text = re.sub(r'^(#{2,6}|#(?!\d|.*\s#\w))(?=[^\s#])', r'\1 ', text, flags=re.MULTILINE)

    # Fix inline code, bold/italic and links - remove extra spaces inside markers
    text = '\n'.join(_fix_inline_spacing(line) for line in text.split('\n'))

    # Clean up excessive whitespace while preserving intentional formatting
    # Remove trailing spaces at end of lines, except two or more before another
    # line of text, which are a line break in Markdown
    text = re.sub(r'(?<! )(?! {2,}\n[ \t]*\S) +$', '', text, flags=re.MULTILINE)

    # Normalize multiple blank lines to maximum of 2
    text = re.sub(r'\n\s*\n\s*\n+', '\n\n', text)

    return text


def _fix_inline_spacing(line: str) -> str:
    """Remove the extra spaces inside inline markers, one line at a time."""
    prefix = _LINE_PREFIX_RE.match(line).group(0)
    line = line[len(prefix):]

    line = _CODE_SPAN_RE.sub(_tighten_code_span, line)
    for pattern in _PADDED_EMPHASIS_RES:
        line = pattern.sub(_tighten_emphasis, line)
    line = _PADDED_LINK_TEXT_RE.sub(lambda m: m.group(0) if m.group('ticks') else f"[{m.group('text')}]", line)

    return prefix + line


def _tighten_code_span(m: re.Match) -> str:
    code = m.group('span')
    stripped = code.strip()
    # "`` `x` ``" and "` `` `" need their spaces, and a span of only spaces is meant that way
    if len(m.group('ticks')) > 1 or not stripped or not (code[0].isspace() and code[-1].isspace()):
        return m.group(0)
    if stripped[0] == '`' or stripped[-1] == '`':
        return m.group(0)
    return f'`{stripped}`'


def _tighten_emphasis(m: re.Match) -> str:
    if m.group('ticks'):
        return m.group(0)
    marker, text = m.group('marker'), m.group('text')
    if len(marker) == 1:
        word_before = m.string[:m.start()].rsplit(None, 1)[-1:]
        word_after = m.string[m.end():].split(None, 1)[:1]
        operand_re = _NON_CJK_OPERAND_RE if _CJK_RE.match(m.string, m.end()) else _OPERAND_RE
        if any(operand_re.fullmatch(word.strip('()[]=')) for word in (*word_before, text, *word_after)):
            return m.group(0)
    return f"{marker}{text}{marker}"


def sanitize_error_message(message: str) -> str:
    """Sanitize error messages to remove sensitive information"""
    # List of patterns to look for
    sensitive_patterns = [
        (r'password=([^&\s]+)', 'password=[REDACTED]'),
        (r'apiKey=([^&\s]+)', 'apiKey=[REDACTED]'),
        (r'api_key=([^&\s]+)', 'api_key=[REDACTED]'),
        (r'accessToken=([^&\s]+)', 'accessToken=[REDACTED]'),
        (r'access_token=([^&\s]+)', 'access_token=[REDACTED]'),
        (r'Bearer\s+[A-Za-z0-9\-._~+/]+=*', 'Bearer [REDACTED]'),
        (r'Basic\s+[A-Za-z0-9\-._~+/]+=*', 'Basic [REDACTED]'),
        # Auth patterns for URLs
        (r'https?://[^:]+:[^@]+@', 'https://[USER]:[REDACTED]@'),
        # Connection strings
        (r'mongodb(\+srv)?://[^:]+:[^@]+@', 'mongodb$1://[USER]:[REDACTED]@'),
        (r'postgres://[^:]+:[^@]+@', 'postgres://[USER]:[REDACTED]@'),
        # IP addresses - don't redact these as they're needed for debugging
        # but redact any sensitive path info
        (r'/home/[^/]+', '/home/[USER]'),
        # AWS keys pattern
        (r'AKIA[0-9A-Z]{16}', '[AWS_KEY_ID]'),
        (r'AWS_SECRET_ACCESS_KEY[=:]\s*[A-Za-z0-9/+]{40}', 'AWS_SECRET_ACCESS_KEY=[REDACTED]'),
    ]
    
    sanitized = message
    for pattern, replacement in sensitive_patterns:
        sanitized = re.sub(pattern, replacement, sanitized)
    
    return sanitized


def mask_api_key(
    api_key: str,
    show_last: bool = False,
    num_chars: int = 4,
    prefix: str = "...",
    show_both: bool = False,
) -> str:
    """
    Mask an API key for secure logging.

    Args:
        api_key: The API key to mask
        show_last: If True, show the last num_chars of the key, otherwise show the first num_chars.
            Ignored when show_both is True.
        num_chars: Number of characters to show
        prefix: String used in place of the masked characters, and as the fallback
            when the key is missing or too short to mask
        show_both: If True, show both the first and last num_chars plus the key's
            length (e.g. "Bear...k123 (len=41)") — enough to confirm a value against
            a known-good copy (same value, same length) without ever logging it in
            full. Values too short to mask both ends are fully masked instead
            (an empty string masks to itself, "", rather than falling back to
            "None" — an empty value is meaningfully different from a missing one
            for a header being masked for display).

    Returns:
        A masked version of the API key
    """
    if show_both:
        # Unlike the other modes, an empty string is a valid (if degenerate)
        # value to mask here, not a "missing key" sentinel — the caller
        # (header masking) needs "" to stay "" rather than become "None".
        if api_key is None:
            return "None" if prefix == "..." else prefix
        if len(api_key) <= num_chars * 2 + 2:
            return "*" * len(api_key)
        return f"{api_key[:num_chars]}{prefix}{api_key[-num_chars:]} (len={len(api_key)})"

    if not api_key:
        return "None" if prefix == "..." else prefix

    if len(api_key) <= num_chars:
        return "****" if prefix == "..." else prefix

    if show_last:
        return f"{prefix}{api_key[-num_chars:]}"
    else:
        return f"{api_key[:num_chars]}{prefix}"


def hash_api_key(api_key: str) -> str | None:
    """
    Derive a stable, non-reversible fingerprint of an API key.

    Used to bind stored records to the key that created them so ownership can be
    checked without persisting the key itself. Unlike mask_api_key(), the full key
    contributes to the output, so two distinct keys cannot collide in practice.

    Args:
        api_key: The API key to fingerprint

    Returns:
        Hex-encoded SHA-256 digest, or None if no key was supplied
    """
    if not api_key:
        return None

    return hashlib.sha256(api_key.encode('utf-8')).hexdigest()


def simple_fix_text(text: str) -> str:
    """Apply minimal text fixes to a chunk (focused on beginning of chunk only)"""
    # Only fix beginning of chunk if needed - for connecting to previous chunk
    if text and text[0].isalnum() and not text[0].isupper():
        # This might be continuing a sentence, so no changes needed
        return text
    elif text and text[0].isupper() and len(text) > 1:
        # This could be a new sentence, might need a space
        return " " + text if text[0].isupper() else text
    return text