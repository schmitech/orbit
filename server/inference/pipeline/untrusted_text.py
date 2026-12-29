"""Stops untrusted text from forging the tags ORBIT uses to mark up LLM prompts."""

import re


def _tag_start(*names: str) -> re.Pattern:
    """Match the "<" of an opening or closing tag with one of these names, in any case."""
    return re.compile(rf'<(?=\s*(?:/\s*)?(?:{"|".join(names)})(?:[\s/>]|\Z))', re.IGNORECASE)


_CONTEXT_TAG_START = _tag_start('context')
# Add a tag here when a prompt starts to use it as a trust boundary.
_PROMPT_TAG_START = _tag_start('context', 'web_result', 'tool_result', 'trusted_skill')


def neutralize_prompt_tags(text: str) -> str:
    """Replace the "<" of ORBIT's own prompt tags in untrusted text with "[".

    Other markup is left alone, and the length doesn't change, so character
    caps applied earlier still hold.
    """
    return _PROMPT_TAG_START.sub('[', text)


def neutralize_context_tags(text: str) -> str:
    """Like neutralize_prompt_tags, but only for <context>.

    For text that may already contain other ORBIT tags, such as the
    <web_result> blocks in formatted_context.
    """
    return _CONTEXT_TAG_START.sub('[', text)
