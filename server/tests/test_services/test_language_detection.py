"""
Language Detection Unit Tests

Comprehensive tests to ensure language detection accuracy across multiple languages,
scripts, and edge cases. These tests verify that user prompts are correctly identified
so LLMs will respond in the corresponding language.

Run with:
    cd server && pytest tests/test_language_detection.py -v
    OR from project root:
    pytest server/tests/test_language_detection.py -v
"""

import pytest
from unittest.mock import MagicMock, AsyncMock
from typing import Any, Optional

from inference.pipeline.base import ProcessingContext
from inference.pipeline.steps.language_detection import (
    BackendResult,
    ConversationPrior,
    DetectionResult,
    LANGDETECT_AVAILABLE,
    LANGID_AVAILABLE,
    LanguageDetectionStep,
    PYCLD2_AVAILABLE,
    normalize_language_code,
)


@pytest.fixture(scope="session", autouse=True)
def require_any_backend():
    if not any([LANGDETECT_AVAILABLE, LANGID_AVAILABLE, PYCLD2_AVAILABLE]):
        pytest.skip("No language detection backend installed; install langdetect, langid, or pycld2")


class MockContainer:
    """Mock service container for testing."""

    def __init__(self, config: Optional[dict[str, Any]] = None):
        self._services = {}
        self._config = config or self._default_config()

    def _default_config(self) -> dict[str, Any]:
        return {
            'language_detection': {
                'enabled': True,
                'backends': ['langdetect', 'langid', 'pycld2'],
                'enable_stickiness': False,  # Production default; stickiness tests enable it
                'ambiguous_response_language': 'en',
                'backend_timeout': 10.0,
                'mixed_language': {'min_span_letters': 5, 'min_span_coverage': 0.1},
                'use_chat_history_prior': True,  # No chat_history_service is registered
            },
            'general': {'verbose': False}
        }

    def get(self, key: str) -> Any:
        if key == 'config':
            return self._config
        return self._services.get(key)

    def get_or_none(self, key: str) -> Optional[Any]:
        if key == 'config':
            return self._config
        return self._services.get(key)

    def has(self, key: str) -> bool:
        return key in self._services or key == 'config'

    def register(self, key: str, service: Any):
        self._services[key] = service


def create_context(message: str, session_id: Optional[str] = None) -> ProcessingContext:
    """Create a ProcessingContext for testing."""
    ctx = ProcessingContext(
        message=message,
        adapter_name="test-adapter",
        session_id=session_id
    )
    return ctx


class TestLanguageCodeNormalization:
    """Tests for language code normalization."""

    def test_iso_639_1_passthrough(self):
        """Standard 2-letter codes should pass through."""
        assert normalize_language_code('en') == 'en'
        assert normalize_language_code('es') == 'es'
        assert normalize_language_code('fr') == 'fr'
        assert normalize_language_code('zh') == 'zh'

    def test_iso_639_3_to_iso_639_1(self):
        """3-letter codes should be normalized to 2-letter."""
        assert normalize_language_code('eng') == 'en'
        assert normalize_language_code('spa') == 'es'
        assert normalize_language_code('fra') == 'fr'
        assert normalize_language_code('zho') == 'zh'
        assert normalize_language_code('jpn') == 'ja'
        assert normalize_language_code('kor') == 'ko'

    def test_chinese_variants(self):
        """Chinese variant codes should normalize to 'zh'."""
        assert normalize_language_code('zh-cn') == 'zh'
        assert normalize_language_code('zh-tw') == 'zh'
        assert normalize_language_code('zh-hant') == 'zh'
        assert normalize_language_code('zh-hans') == 'zh'

    def test_case_insensitive(self):
        """Normalization should be case-insensitive."""
        assert normalize_language_code('EN') == 'en'
        assert normalize_language_code('Es') == 'es'
        assert normalize_language_code('ZH-CN') == 'zh'

    def test_unknown_codes(self):
        """Unsupported or malformed codes become unknown, never a truncated guess."""
        assert normalize_language_code('unknown-lang') == 'unknown'
        assert normalize_language_code('xyz') == 'unknown'
        assert normalize_language_code('123') == 'unknown'
        assert normalize_language_code('e') == 'unknown'
        assert normalize_language_code('und') == 'unknown'
        assert normalize_language_code('') == 'unknown'
        assert normalize_language_code(None) == 'unknown'

    def test_legacy_and_backend_specific_codes(self):
        assert normalize_language_code('iw') == 'he'   # CLD2 still emits iw
        assert normalize_language_code('ji') == 'yi'
        assert normalize_language_code('in') == 'id'
        assert normalize_language_code('fil') == 'tl'  # not 'fi' (Finnish)
        assert normalize_language_code('nb') == 'no'
        assert normalize_language_code('nn') == 'no'

    def test_bcp47_tags_keep_base_language(self):
        assert normalize_language_code('zh-Hant') == 'zh'
        assert normalize_language_code('zh-Hans-CN') == 'zh'
        assert normalize_language_code('pt-BR') == 'pt'
        assert normalize_language_code('pt_BR') == 'pt'
        assert normalize_language_code('sr-Latn') == 'sr'
        assert normalize_language_code('es-419') == 'es'
        assert normalize_language_code('en-US-x-twain') == 'en'
        assert normalize_language_code('de-CH-1996') == 'de'

    @pytest.mark.parametrize("tag", [
        'en--US', 'en-@', 'en-abcdefghi', 'en-', '-en', 'en US', 'en-US-', 'en-x', 'zh-hans--cn',
    ])
    def test_malformed_bcp47_tags_are_unknown(self, tag):
        """A valid primary subtag does not rescue a malformed tag."""
        assert normalize_language_code(tag) == 'unknown'

    def test_iso_639_2_and_3_codes_validated(self):
        assert normalize_language_code('fre') == 'fr'   # bibliographic
        assert normalize_language_code('ger') == 'de'
        assert normalize_language_code('ceb') == 'ceb'  # no 639-1 code exists
        assert normalize_language_code('kaz') == 'kk'


class TestScriptDetection:
    """Tests for script-based language detection."""

    @pytest.fixture
    def detector(self):
        container = MockContainer()
        return LanguageDetectionStep(container)

    # East Asian Scripts
    def test_han_only_is_ambiguous_between_chinese_and_japanese(self, detector):
        """Han without kana can be kanji-only Japanese, so the script stage doesn't decide."""
        result = detector._detect_by_script("你好世界")
        assert result.language == 'unknown'
        assert set(result.raw_results['candidates']) == {'zh', 'ja'}

    def test_japanese_hiragana(self, detector):
        """Japanese hiragana should be detected."""
        result = detector._detect_by_script("こんにちは")
        assert result.language == 'ja'
        assert result.confidence >= 0.9

    def test_japanese_katakana(self, detector):
        """Japanese katakana should be detected."""
        result = detector._detect_by_script("コンピューター")
        assert result.language == 'ja'
        assert result.confidence >= 0.9

    def test_korean_detection(self, detector):
        """Korean hangul should be detected."""
        result = detector._detect_by_script("안녕하세요")
        assert result.language == 'ko'
        assert result.confidence >= 0.9

    # Shared scripts: the script stage narrows candidates, backends choose
    @pytest.mark.parametrize("text,script_candidates", [
        ("مرحبا بالعالم", {'ar', 'fa', 'ur'}),
        ("שלום עולם", {'he', 'yi'}),
        ("नमस्ते दुनिया", {'hi', 'mr', 'ne'}),
        ("হ্যালো বিশ্ব", {'bn', 'as'}),
        ("Привет мир", {'ru', 'uk', 'bg', 'sr'}),
    ])
    def test_shared_script_does_not_select_a_language(self, detector, text, script_candidates):
        result = detector._detect_by_script(text)
        assert result.language == 'unknown'
        assert script_candidates <= set(result.raw_results['candidates'])

    @pytest.mark.asyncio
    @pytest.mark.parametrize("text,expected", [
        ("مرحبا بالعالم", 'ar'),
        ("שלום עולם", 'he'),
        ("नमस्ते दुनिया", 'hi'),
        ("হ্যালো বিশ্ব", 'bn'),
    ])
    async def test_shared_script_resolved_by_backends(self, detector, text, expected):
        result = await detector._detect_language_ensemble_async(text)
        assert result.language == expected
        assert result.method == 'calibrated_ensemble'

    def test_persian_letters_rule_out_arabic(self, detector):
        """Persian letters (shared with Urdu/Pashto) exclude Arabic without selecting Persian."""
        text = "سلام چطوری"
        candidates = detector._narrow_candidates(text, detector._script_evidence(text))
        assert 'ar' not in candidates
        assert {'fa', 'ur', 'ps'} <= candidates

    def test_urdu_and_pashto_letters_narrow_further(self, detector):
        urdu, pashto = "میرا آرڈر کہاں ہے؟", "ته څنګه یې؟"
        assert detector._narrow_candidates(urdu, detector._script_evidence(urdu)) == {'ur'}
        assert detector._narrow_candidates(pashto, detector._script_evidence(pashto)) == {'ps'}

    def test_plain_arabic_text_is_not_narrowed_to_arabic(self, detector):
        text = "مرحبا بالعالم"
        candidates = detector._narrow_candidates(text, detector._script_evidence(text))
        assert {'ar', 'fa', 'ur', 'ps'} <= candidates

    @pytest.mark.asyncio
    @pytest.mark.parametrize("text", ["да", "न", "ب", "ש", "中"])
    async def test_single_shared_script_character_is_never_high_confidence(self, detector, text):
        result = await detector._detect_language_ensemble_async(text)
        assert result.abstained
        assert result.confidence < 0.9

    def test_bengali_detection(self, detector):
        """Bengali script narrows to Bengali/Assamese rather than selecting Bengali."""
        result = detector._detect_by_script("হ্যালো বিশ্ব")
        assert set(result.raw_results['candidates']) == {'bn', 'as'}

    def test_tamil_detection(self, detector):
        """Tamil script should be detected."""
        result = detector._detect_by_script("வணக்கம் உலகம்")
        assert result.language == 'ta'
        assert result.confidence >= 0.9

    # Southeast Asian Scripts
    def test_thai_detection(self, detector):
        """Thai script should be detected."""
        result = detector._detect_by_script("สวัสดีครับ")
        assert result.language == 'th'
        assert result.confidence >= 0.9

    # European Scripts
    def test_greek_detection(self, detector):
        """Greek script should be detected."""
        result = detector._detect_by_script("Γειά σου κόσμε")
        assert result.language == 'el'
        assert result.confidence >= 0.9

    def test_cyrillic_detection(self, detector):
        """Cyrillic is shared by many languages; the script stage only narrows them."""
        result = detector._detect_by_script("Привет мир")
        assert result.language == 'unknown'
        assert {'ru', 'uk', 'bg', 'sr', 'mk', 'be', 'kk'} <= set(result.raw_results['candidates'])

    # Other Scripts
    def test_georgian_detection(self, detector):
        """Georgian script should be detected."""
        result = detector._detect_by_script("გამარჯობა")
        assert result.language == 'ka'
        assert result.confidence >= 0.9

    def test_armenian_detection(self, detector):
        """Armenian script should be detected."""
        result = detector._detect_by_script("Բարեւ Ձեզ")
        assert result.language == 'hy'
        assert result.confidence >= 0.9


class TestLatinLanguagePatterns:
    """Tests for Latin script language pattern detection."""

    @pytest.fixture
    def detector(self):
        container = MockContainer()
        return LanguageDetectionStep(container)

    def test_spanish_markers(self, detector):
        """Spanish with distinctive markers should be detected."""
        result = detector._detect_by_script("¿Cómo estás? ¡Hola!")
        assert result.language == 'es'
        assert result.confidence >= 0.5  # Pattern detection gives moderate confidence

    def test_portuguese_markers(self, detector):
        """Portuguese with distinctive markers should be detected."""
        result = detector._detect_by_script("Obrigado, você está bem?")
        assert result.language == 'pt'
        assert result.confidence >= 0.5  # Pattern detection gives moderate confidence

    def test_german_markers(self, detector):
        """German with distinctive markers should be detected."""
        result = detector._detect_by_script("Ich möchte auch eine Frage stellen, bitte.")
        assert result.language == 'de'
        assert result.confidence >= 0.5  # Pattern detection gives moderate confidence

    def test_polish_markers(self, detector):
        """Polish with distinctive diacritics should be detected."""
        result = detector._detect_by_script("Dziękuję bardzo, proszę")
        assert result.language == 'pl'
        assert result.confidence >= 0.7

    def test_turkish_markers(self, detector):
        """Turkish with distinctive characters should be detected."""
        result = detector._detect_by_script("Teşekkür ederim, lütfen")
        assert result.language == 'tr'
        assert result.confidence >= 0.7

    def test_vietnamese_diacritics(self, detector):
        """Vietnamese with tone marks should be detected with high confidence."""
        result = detector._detect_by_script("Cảm ơn bạn rất nhiều")
        assert result.language == 'vi'
        assert result.confidence >= 0.7  # Good but not perfect for short text


class TestEnglishDetection:
    """Tests for English language detection and ASCII bias handling."""

    @pytest.fixture
    def detector(self):
        container = MockContainer()
        return LanguageDetectionStep(container)

    @pytest.mark.asyncio
    async def test_english_question_heuristic(self, detector):
        """Short English questions should be detected correctly."""
        # These are the problematic cases that used to be misclassified
        test_cases = [
            "How do I export code?",
            "What is the best way to do this?",
            "Can you help me please?",
            "Where should I put this file?",
            "Why does this happen?",
            "Thanks for your help!",
        ]

        for text in test_cases:
            result = await detector._detect_language_ensemble_async(text)
            assert result.language == 'en', f"Failed for: {text}"
            assert result.confidence >= 0.7, f"Low confidence for: {text}"

    @pytest.mark.asyncio
    async def test_english_not_misclassified_as_portuguese(self, detector):
        """English should not be misclassified as Portuguese."""
        # This was a known issue
        result = await detector._detect_language_ensemble_async("How do I export code?")
        assert result.language == 'en'
        assert result.language != 'pt'

    @pytest.mark.asyncio
    async def test_english_not_misclassified_as_spanish(self, detector):
        """Pure ASCII English should not be misclassified as Spanish."""
        result = await detector._detect_language_ensemble_async("What is your name?")
        assert result.language == 'en'
        assert result.language != 'es'

    @pytest.mark.xfail(
        reason="All three backends read this query as French; the ASCII-English heuristic that "
               "masked it was removed in Phase 3 because it added high-confidence errors on the "
               "benchmark. Re-measure once benchmark v2 has English search queries.",
        strict=True,
    )
    @pytest.mark.asyncio
    async def test_english_search_query_not_misclassified_as_french(self, detector):
        """Short English search-style queries should remain English."""
        result = await detector._detect_language_ensemble_async("Car crime statistics Vancouver")
        assert result.language == 'en'
        assert result.language != 'fr'


class TestMultiLanguageScenarios:
    """Tests for multi-language and edge case scenarios."""

    @pytest.fixture
    def detector(self):
        container = MockContainer()
        return LanguageDetectionStep(container)

    @pytest.mark.asyncio
    async def test_short_text_cjk(self, detector):
        """Short unique-script text is still detected; short Han-only text abstains."""
        assert (await detector._detect_language_ensemble_async("네")).language == 'ko'
        assert (await detector._detect_language_ensemble_async("はい")).language == 'ja'
        assert (await detector._detect_language_ensemble_async("你好")).abstained

    @pytest.mark.asyncio
    async def test_empty_text(self, detector):
        """Empty text abstains instead of becoming the response fallback language."""
        result = await detector._detect_language_ensemble_async("")
        assert result.language == 'unknown'
        assert result.method == 'abstained'
        assert result.raw_results['reason'] == 'no_letters'

    @pytest.mark.asyncio
    async def test_whitespace_only(self, detector):
        """Whitespace-only text abstains."""
        result = await detector._detect_language_ensemble_async("   \n\t  ")
        assert result.language == 'unknown'

    @pytest.mark.asyncio
    async def test_disabled_direct_process_uses_defaults(self):
        """Direct process calls should not fail when language detection is disabled."""
        container = MockContainer(config={
            'language_detection': {'enabled': False},
            'general': {'verbose': False},
        })
        detector = LanguageDetectionStep(container)
        context = create_context("Hello")

        result = await detector.process(context)

        assert result.detected_language == 'unknown'
        assert result.language_detection_meta['method'] == 'abstained'
        assert result.language_detection_meta['raw_results']['reason'] == 'all_backends_failed'

    @pytest.mark.asyncio
    async def test_code_removal(self, detector):
        """Code blocks should be removed before detection."""
        text = "```python\nprint('hello')\n```\nBonjour, comment ça va?"
        result = await detector._detect_language_ensemble_async(text)
        # Should detect French, not be confused by code
        assert result.language == 'fr'

    @pytest.mark.asyncio
    async def test_url_removal(self, detector):
        """URLs should be removed before detection."""
        # Use more distinctive French to overcome ASCII bias
        text = "Visitez https://example.com/page pour plus d'informations. Merci beaucoup! C'est très bien."
        result = await detector._detect_language_ensemble_async(text)
        assert result.language == 'fr'


class TestLanguageStickiness:
    """Tests for language stickiness across messages."""

    @pytest.fixture
    def detector(self):
        container = MockContainer()
        return LanguageDetectionStep(container)

    @pytest.mark.asyncio
    async def test_stickiness_with_previous_language(self, detector):
        """Ambiguous text should prefer previous language."""
        # First detect Spanish with very strong markers (no English words)
        result1 = await detector._detect_language_ensemble_async(
            "¡Buenos días! ¿Cómo te llamas? Me llamo María. Mucho gusto."
        )
        assert result1.language == 'es'

        # Ambiguous short text should stick to Spanish
        result2 = await detector._detect_language_ensemble_async(
            "OK",  # Ambiguous
            prior=ConversationPrior({'es': 1.0}, source='session_cache')
        )
        assert result2.language == 'es', "Stickiness should prevent flip to English for ambiguous 'OK'"

    @pytest.mark.asyncio
    async def test_stickiness_override_with_strong_signal(self, detector):
        """Strong language signal should override stickiness."""
        # Previous was English, but strong French signal
        result = await detector._detect_language_ensemble_async(
            "Bonjour, comment allez-vous aujourd'hui?",
            prior=ConversationPrior({'en': 1.0}, source='session_cache')
        )
        assert result.language == 'fr'


class TestRealWorldPrompts:
    """Tests with real-world prompts to ensure LLM responds in correct language."""

    @pytest.fixture
    def detector(self):
        container = MockContainer()
        return LanguageDetectionStep(container)

    @pytest.mark.asyncio
    async def test_english_programming_question(self, detector):
        """Programming questions in English should be detected correctly."""
        prompts = [
            "How do I create a REST API in Python?",
            "What's the difference between let and const in JavaScript?",
            "Can you explain how async/await works?",
            "Please help me debug this code",
            "Why is my function returning undefined?",
        ]
        for prompt in prompts:
            result = await detector._detect_language_ensemble_async(prompt)
            assert result.language == 'en', f"Failed for: {prompt}"

    @pytest.mark.asyncio
    async def test_spanish_questions(self, detector):
        """Spanish questions should be detected correctly."""
        # Use prompts with more Spanish words than English technical terms
        prompts = [
            "¿Cómo puedo aprender a programar? Necesito ayuda con esto.",
            "¿Cuál es la diferencia entre estas dos cosas? Gracias por explicar.",
            "¿Me puedes ayudar con este problema? Muchas gracias por tu tiempo y paciencia.",
        ]
        for prompt in prompts:
            result = await detector._detect_language_ensemble_async(prompt)
            assert result.language == 'es', f"Failed for: {prompt}"

    @pytest.mark.asyncio
    async def test_french_questions(self, detector):
        """French questions should be detected correctly."""
        prompts = [
            "Comment puis-je créer une API en Python?",
            "Qu'est-ce que c'est le machine learning?",
            "Pouvez-vous m'expliquer cette erreur?",
        ]
        for prompt in prompts:
            result = await detector._detect_language_ensemble_async(prompt)
            assert result.language == 'fr', f"Failed for: {prompt}"

    @pytest.mark.asyncio
    async def test_german_questions(self, detector):
        """German questions should be detected correctly."""
        prompts = [
            "Wie kann ich eine REST API erstellen?",
            "Was ist der Unterschied zwischen let und const?",
            "Können Sie mir bei diesem Problem helfen?",
        ]
        for prompt in prompts:
            result = await detector._detect_language_ensemble_async(prompt)
            assert result.language == 'de', f"Failed for: {prompt}"

    @pytest.mark.asyncio
    async def test_chinese_questions(self, detector):
        """Chinese questions should be detected correctly."""
        prompts = [
            "机器学习是什么?",
            "请帮我解释这个错误",
        ]
        for prompt in prompts:
            result = await detector._detect_language_ensemble_async(prompt)
            assert result.language == 'zh', f"Failed for: {prompt}"

        # More Latin code identifiers than Han letters: backends split, so
        # abstaining is acceptable, but a wrong language is not.
        result = await detector._detect_language_ensemble_async("如何用Python创建REST API?")
        assert result.language in ('zh', 'unknown')

    @pytest.mark.asyncio
    async def test_japanese_questions(self, detector):
        """Japanese questions should be detected correctly."""
        # Use text with clear hiragana/katakana to ensure Japanese detection
        prompts = [
            "このプログラムはどうやって使いますか?",  # Clear hiragana
            "関数の使い方を教えてください",  # Clear hiragana
            "エラーの原因を説明できますか?",  # Katakana + hiragana
        ]
        for prompt in prompts:
            result = await detector._detect_language_ensemble_async(prompt)
            assert result.language == 'ja', f"Failed for: {prompt}"

    @pytest.mark.asyncio
    async def test_korean_questions(self, detector):
        """Korean questions should be detected correctly."""
        prompts = [
            "Python으로 REST API를 어떻게 만들 수 있나요?",
            "이 코드에서 오류가 발생하는 이유를 설명해 주세요",
            "함수의 사용법을 알려주세요",
        ]
        for prompt in prompts:
            result = await detector._detect_language_ensemble_async(prompt)
            assert result.language == 'ko', f"Failed for: {prompt}"


class TestDetectionResult:
    """Tests for DetectionResult dataclass."""

    def test_language_normalization_on_creation(self):
        """Language code should be normalized when creating DetectionResult."""
        result = DetectionResult(
            language='eng',
            confidence=0.9,
            method='test'
        )
        assert result.language == 'en'

    def test_chinese_variant_normalization(self):
        """Chinese variants should be normalized."""
        result = DetectionResult(
            language='zh-cn',
            confidence=0.9,
            method='test'
        )
        assert result.language == 'zh'


class TestTextCleaning:
    """Tests for text cleaning before detection."""

    @pytest.fixture
    def detector(self):
        container = MockContainer()
        return LanguageDetectionStep(container)

    def test_url_removal(self, detector):
        """URLs should be removed from text."""
        text = "Visit https://example.com for more info"
        cleaned = detector._clean_text_for_detection(text)
        assert "https://" not in cleaned
        assert "example.com" not in cleaned

    def test_email_removal(self, detector):
        """Emails should be removed from text."""
        text = "Contact me at user@example.com please"
        cleaned = detector._clean_text_for_detection(text)
        assert "@" not in cleaned

    @pytest.mark.parametrize("text,expected", [
        ("请总结https://example.com/a的主要内容", "请总结 的主要内容"),
        ("请发邮件到test@example.com询问价格", "请发邮件到 询问价格"),
        ("https://example.com/aこのページを要約して", "このページを要約して"),
        ("ดูที่www.example.com/xแล้วสรุป", "ดูที่ แล้วสรุป"),
        ("https://ru.wikipedia.org/wiki/Москва what is this", "what is this"),
        ("https://ja.wikipedia.org/wiki/東京都", ""),
        ("https://ja.wikipedia.org/wiki/第2次世界大戦/概要#背景 what is this", "what is this"),
        ("https://example.com/search?q=東京&lang=ja what is this", "what is this"),
        ("https://日本語.jp/案内 what is this", "what is this"),
        ("请看https://zh.wikipedia.org/wiki/北京，然后总结", "请看 ，然后总结"),
    ])
    def test_url_and_email_removal_keeps_adjacent_unspaced_text(self, detector, text, expected):
        assert detector._clean_text_for_detection(text) == expected

    def test_code_fence_removal(self, detector):
        """Code fences should be removed."""
        text = "Here's the code:\n```python\nprint('hello')\n```\nDone!"
        cleaned = detector._clean_text_for_detection(text)
        assert "```" not in cleaned
        assert "print" not in cleaned

    def test_inline_code_removal(self, detector):
        """Inline code should be removed."""
        text = "Use the `print()` function"
        cleaned = detector._clean_text_for_detection(text)
        assert "`" not in cleaned


class TestPipelineIntegration:
    """Tests for integration with the pipeline."""

    @pytest.fixture
    def detector(self):
        container = MockContainer()
        return LanguageDetectionStep(container)

    def test_should_execute_when_enabled(self, detector):
        """Step should execute when enabled and message exists."""
        context = create_context("Hello world")
        assert detector.should_execute(context) is True

    def test_should_not_execute_when_blocked(self, detector):
        """Step should not execute when context is blocked."""
        context = create_context("Hello world")
        context.is_blocked = True
        assert detector.should_execute(context) is False

    def test_should_not_execute_when_empty_message(self, detector):
        """Step should not execute when message is empty."""
        context = create_context("")
        assert detector.should_execute(context) is False

    @pytest.mark.asyncio
    async def test_process_sets_detected_language(self, detector):
        """Process should set detected_language on context."""
        # Use strong French markers to ensure detection
        context = create_context("Bonjour, comment allez-vous? C'est très bien, merci beaucoup!")
        result = await detector.process(context)
        assert result.detected_language == 'fr'

    @pytest.mark.asyncio
    async def test_process_sets_metadata(self, detector):
        """Process should set language detection metadata."""
        context = create_context("Hello, how are you?")
        result = await detector.process(context)
        assert 'last_detected_language' in result.metadata
        assert 'last_detected_language_confidence' in result.metadata
        assert hasattr(result, 'language_detection_meta')


class TestAccuracyBenchmark:
    """
    Accuracy benchmark tests with diverse language samples.

    These tests use longer, more realistic text samples to verify
    detection accuracy across many languages.
    """

    @pytest.fixture
    def detector(self):
        container = MockContainer()
        return LanguageDetectionStep(container)

    # Comprehensive test data with expected languages
    # Using samples with clear language markers to ensure accurate detection
    LANGUAGE_SAMPLES = {
        'en': [
            "The quick brown fox jumps over the lazy dog.",
            "How can I help you today? Please let me know if you have any questions.",
            "Machine learning is a subset of artificial intelligence.",
        ],
        'es': [
            "El rápido zorro marrón salta sobre el perro perezoso. ¡Qué interesante!",
            "¿Cómo puedo ayudarte hoy? Por favor, déjame saber si tienes preguntas. Gracias.",
            "El aprendizaje automático es un subconjunto de la inteligencia artificial. ¿Entiendes?",
        ],
        'fr': [
            "Le renard brun rapide saute par-dessus le chien paresseux. C'est amusant!",
            "Comment puis-je vous aider aujourd'hui? N'hésitez pas à me poser des questions. Merci beaucoup.",
            "L'apprentissage automatique est un sous-ensemble de l'intelligence artificielle. Qu'est-ce que c'est?",
        ],
        'de': [
            "Der schnelle braune Fuchs springt über den faulen Hund. Das ist schön!",
            "Wie kann ich Ihnen heute helfen? Bitte lassen Sie mich wissen, wenn Sie Fragen haben. Danke.",
            "Maschinelles Lernen ist ein Teilbereich der künstlichen Intelligenz. Verstehen Sie?",
        ],
        'it': [
            "La volpe marrone veloce salta sopra il cane pigro. Che bello! Grazie mille.",
            "Come posso aiutarti oggi? Per favore fammi sapere se hai domande. Prego.",
            "L'apprendimento automatico è un sottoinsieme dell'intelligenza artificiale. Capito?",
        ],
        'pt': [
            "A rápida raposa marrom pula sobre o cachorro preguiçoso. Que legal! Obrigado.",
            "Como posso ajudá-lo hoje? Por favor, me avise se você tiver perguntas. Muito obrigado.",
            "O aprendizado de máquina é um subconjunto da inteligência artificial. Você entende?",
        ],
        'zh': [
            "敏捷的棕色狐狸跳过懒狗。",
            "今天我能帮你什么忙?如果你有任何问题,请告诉我。",
            "机器学习是人工智能的一个子集。",
        ],
        'ja': [
            "素早い茶色のキツネは怠惰な犬を飛び越えます。これはとても面白いですね。",
            "今日はどのようにお手伝いできますか?ご質問があればお知らせください。ありがとうございます。",
            "機械学習は人工知能のサブセットです。わかりますか?",
        ],
        'ko': [
            "빠른 갈색 여우가 게으른 개를 뛰어넘습니다.",
            "오늘 어떻게 도와드릴까요? 질문이 있으시면 알려주세요.",
            "머신러닝은 인공지능의 하위 분야입니다.",
        ],
        'ru': [
            "Быстрая коричневая лиса прыгает через ленивую собаку.",
            "Как я могу помочь вам сегодня? Пожалуйста, дайте знать, если у вас есть вопросы.",
            "Машинное обучение является подмножеством искусственного интеллекта.",
        ],
        'ar': [
            "الثعلب البني السريع يقفز فوق الكلب الكسول.",
            "كيف يمكنني مساعدتك اليوم؟ يرجى إخباري إذا كان لديك أي أسئلة.",
            "التعلم الآلي هو مجموعة فرعية من الذكاء الاصطناعي.",
        ],
        'hi': [
            "तेज भूरी लोमड़ी आलसी कुत्ते के ऊपर से कूदती है।",
            "आज मैं आपकी कैसे मदद कर सकता हूं? कृपया मुझे बताएं अगर आपके कोई प्रश्न हैं।",
            "मशीन लर्निंग कृत्रिम बुद्धिमत्ता का एक उपसमूह है।",
        ],
        'th': [
            "สุนัขจิ้งจอกสีน้ำตาลตัวเร็วกระโดดข้ามสุนัขขี้เกียจ",
            "วันนี้ฉันช่วยอะไรคุณได้บ้าง กรุณาแจ้งให้ฉันทราบหากคุณมีคำถาม",
            "การเรียนรู้ของเครื่องเป็นส่วนย่อยของปัญญาประดิษฐ์",
        ],
    }

    @pytest.mark.asyncio
    async def test_accuracy_all_languages(self, detector):
        """Test detection accuracy across all supported languages."""
        results = {}
        failures = []

        for expected_lang, samples in self.LANGUAGE_SAMPLES.items():
            correct = 0
            for sample in samples:
                result = await detector._detect_language_ensemble_async(sample)
                if result.language == expected_lang:
                    correct += 1
                else:
                    failures.append({
                        'expected': expected_lang,
                        'detected': result.language,
                        'confidence': result.confidence,
                        'text': sample[:50] + '...'
                    })

            accuracy = correct / len(samples)
            results[expected_lang] = accuracy

        # Report failures for debugging
        if failures:
            print("\n=== Detection Failures ===")
            for f in failures:
                print(f"Expected: {f['expected']}, Got: {f['detected']} "
                      f"(conf: {f['confidence']:.2f}) - {f['text']}")

        unambiguous_script_langs = {'zh', 'ja', 'ko', 'ar', 'hi', 'th', 'ru'}
        for lang, accuracy in results.items():
            floor = 1.0 if lang in unambiguous_script_langs else 0.66
            assert accuracy >= floor, f"Language {lang} has only {accuracy*100:.0f}% accuracy"

        # Most languages should have 100% accuracy
        high_accuracy_count = sum(1 for acc in results.values() if acc >= 1.0)
        assert high_accuracy_count >= len(results) * 0.7, \
            f"Only {high_accuracy_count}/{len(results)} languages have 100% accuracy"


# =============================================================================
# Tests for Bug Fixes (December 2024)
# =============================================================================

class TestRedisServiceIntegration:
    """Tests for Redis service integration (Fix #1: Redis stickiness)."""

    @pytest.fixture
    def mock_redis_service(self):
        """Create a mock Redis service."""
        redis_service = MagicMock()
        redis_service.enabled = True
        redis_service.get_json = AsyncMock(return_value=None)
        redis_service.store_json = AsyncMock(return_value=True)
        return redis_service

    @pytest.fixture
    def detector_with_redis(self, mock_redis_service):
        """Create a detector with Redis service registered."""
        container = MockContainer()
        container._config['language_detection']['enable_stickiness'] = True
        container.register('cache_service', mock_redis_service)
        return LanguageDetectionStep(container), mock_redis_service

    @pytest.mark.asyncio
    async def test_session_language_saved_to_redis(self, detector_with_redis):
        """Language detection should save results to Redis when available."""
        detector, redis_mock = detector_with_redis
        context = create_context("Hello world", session_id="test-session-123")

        result = DetectionResult(language='en', confidence=0.9, method='test')
        await detector._save_session_language(context, result)

        # Verify Redis was called with correct parameters (store_json, not set_json)
        redis_mock.store_json.assert_called_once()
        call_args = redis_mock.store_json.call_args
        assert call_args[0][0] == "lang_detect:test-session-123"
        assert call_args[0][1]['language'] == 'en'
        assert call_args[0][1]['confidence'] == 0.9
        assert call_args[1]['ttl'] == 3600

    @pytest.mark.asyncio
    async def test_session_language_key_encodes_redis_pattern_chars(self, detector_with_redis):
        """Session IDs should be encoded before being embedded in Redis keys."""
        detector, redis_mock = detector_with_redis
        context = create_context("Hello world", session_id="tenant:a*[b]")

        result = DetectionResult(language='en', confidence=0.9, method='test')
        await detector._save_session_language(context, result)

        redis_mock.store_json.assert_called_once()
        assert redis_mock.store_json.call_args[0][0] == "lang_detect:tenant%3Aa%2A%5Bb%5D"

    @pytest.mark.asyncio
    async def test_session_language_retrieved_from_redis(self, detector_with_redis):
        """Language detection should retrieve previous language from Redis."""
        detector, redis_mock = detector_with_redis
        redis_mock.get_json = AsyncMock(return_value={
            'language': 'es',
            'confidence': 0.85,
            'method': 'ensemble_voting'
        })

        context = create_context("OK", session_id="test-session-123")
        prior = await detector._get_conversation_prior(context)

        assert prior == ConversationPrior({'es': 1.0}, source='session_cache')
        redis_mock.get_json.assert_called_once_with("lang_detect:test-session-123")

    @pytest.mark.asyncio
    async def test_no_prior_when_redis_unavailable(self):
        """Without a cache service there is no session prior (and no error)."""
        detector = LanguageDetectionStep(MockContainer())
        context = create_context("OK", session_id="test-session-123")
        assert await detector._get_conversation_prior(context) is None

    @pytest.mark.asyncio
    async def test_no_session_id_skips_redis(self, detector_with_redis):
        """Should not access Redis when session_id is None."""
        detector, redis_mock = detector_with_redis
        context = create_context("Hello", session_id=None)

        await detector._get_conversation_prior(context)
        redis_mock.get_json.assert_not_called()


class TestMixedLanguageMetadataExposure:
    """Tests for mixed-language metadata exposure (Fix #2)."""

    @pytest.fixture
    def detector(self):
        container = MockContainer()
        return LanguageDetectionStep(container)

    @pytest.mark.asyncio
    async def test_backend_disagreement_is_not_mixed_language(self, detector):
        """Only detected spans mark a message mixed; stale disagreement fields are ignored."""
        detector._detect_language_ensemble_async = AsyncMock(return_value=DetectionResult(
            language='en',
            confidence=0.6,
            method='calibrated_ensemble',
            raw_results={
                'mixed_language_detected': True,
                'secondary_language': 'es',
                'secondary_confidence': 0.35
            },
            accepted=True,
        ))

        context = create_context("Hello amigo como estas")
        await detector.process(context)

        assert context.language_detection_meta['mixed_language_detected'] is False
        assert context.language_detection_meta['secondary_language'] is None
        assert context.language_detection_meta['spans'] == []

    @pytest.mark.asyncio
    async def test_non_mixed_language_sets_flag_false(self, detector):
        """Non-mixed language detection should set mixed_language_detected to False."""
        detector._detect_language_ensemble_async = AsyncMock(return_value=DetectionResult(
            language='en',
            confidence=0.95,
            method='ensemble_voting',
            raw_results={}
        ))

        context = create_context("Hello world, how are you today?")
        await detector.process(context)

        assert context.language_detection_meta['mixed_language_detected'] is False
        assert context.language_detection_meta['secondary_language'] is None
        assert context.language_detection_meta['secondary_confidence'] is None

    @pytest.mark.asyncio
    async def test_stale_secondary_language_cleared(self, detector):
        """Secondary language fields should be cleared when detection is not mixed."""
        detector._detect_language_ensemble_async = AsyncMock(return_value=DetectionResult(
            language='en',
            confidence=0.95,
            method='ensemble_voting',
            raw_results={}
        ))

        context = create_context("Hello world, how are you today?")

        # Simulate previous turn having mixed language
        context.language_detection_meta = {
            'mixed_language_detected': True,
            'secondary_language': 'es',
            'secondary_confidence': 0.35
        }

        await detector.process(context)

        # Verify stale values are cleared
        assert context.language_detection_meta['mixed_language_detected'] is False
        assert context.language_detection_meta['secondary_language'] is None
        assert context.language_detection_meta['secondary_confidence'] is None


class TestConfidenceCalculation:
    """Tests for confidence calculation (Fix #3: retrieval boost threshold)."""

    @pytest.fixture
    def detector(self):
        container = MockContainer()
        return LanguageDetectionStep(container)

    @pytest.mark.asyncio
    async def test_confidence_as_proportion_of_votes(self, detector):
        """Confidence should be calculated as proportion of total votes."""
        # Test with clear English text - should get high confidence
        result = await detector._detect_language_ensemble_async(
            "How do I install the software on my computer?"
        )

        # With the new calculation (best_score / total_votes),
        # unanimous detection should give high confidence
        assert result.confidence >= 0.7, \
            f"Expected confidence >= 0.7, got {result.confidence}"

    @pytest.mark.asyncio
    async def test_confidence_exceeds_retrieval_threshold(self, detector):
        """Confidence should realistically exceed the default 0.7 retrieval threshold."""
        # Test with unambiguous text in different languages
        test_cases = [
            ("What is the weather like today?", 'en'),
            ("你好，今天天气怎么样？", 'zh'),
            ("こんにちは、今日の天気はどうですか？", 'ja'),
            ("Bonjour, quel temps fait-il aujourd'hui?", 'fr'),
            ("¿Cuál es el clima hoy? Necesito saber antes de salir.", 'es'),
        ]

        high_confidence_count = 0
        for text, expected_lang in test_cases:
            result = await detector._detect_language_ensemble_async(text)
            if result.confidence >= 0.7:
                high_confidence_count += 1

        # At least 60% of unambiguous texts should exceed the threshold
        assert high_confidence_count >= 3, \
            f"Only {high_confidence_count}/5 texts exceeded 0.7 confidence threshold"

    @pytest.mark.asyncio
    async def test_margin_calculation_uses_proportions(self, detector):
        """Margin should be calculated using confidence proportions."""
        # This test verifies the margin is computed correctly
        # by checking that ambiguous text triggers stickiness

        # First detect clear English
        await detector._detect_language_ensemble_async(
            "Please help me with this problem."
        )

        # Now detect something ambiguous with previous language set
        result2 = await detector._detect_language_ensemble_async(
            "OK",
            prior=ConversationPrior({'en': 1.0}, source='session_cache')
        )

        # If margin calculation works correctly, short ambiguous text
        # should trigger stickiness and return English
        assert result2.language == 'en', \
            "Short ambiguous text should stick to previous language"


class TestRetrievalBoostIntegration:
    """Integration tests for retrieval boost with fixed confidence."""

    @pytest.fixture
    def detector(self):
        container = MockContainer()
        return LanguageDetectionStep(container)

    @pytest.mark.asyncio
    async def test_clear_language_activates_boost(self, detector):
        """Clear language detection should produce confidence high enough for boost."""
        # Use text that should be clearly identifiable
        clear_texts = [
            "I need help setting up my development environment",
            "Please explain how the authentication system works",
            "What are the best practices for error handling?",
        ]

        for text in clear_texts:
            result = await detector._detect_language_ensemble_async(text)

            # The fix ensures confidence is calculated as proportion of votes
            # so clear English text should have confidence >= 0.7
            if result.language == 'en':
                assert result.confidence >= 0.7, \
                    f"Clear English text '{text[:30]}...' got confidence {result.confidence}, expected >= 0.7"


class TestGermanFalsePositiveRegression:
    """Regression tests: English text must not be misclassified as German."""

    @pytest.fixture
    def detector(self):
        container = MockContainer()
        return LanguageDetectionStep(container)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("text", [
        "Tell me about the data structure",
        "Show me the dashboard statistics",
        "What is the current status?",
        "Can you list all the items?",
        "How do I configure this setting?",
    ])
    async def test_english_not_detected_as_german(self, detector, text):
        result = detector._detect_by_script(text)
        assert result.language != 'de', \
            f"English text '{text}' was misclassified as German (method={result.method})"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("text", [
        "Tell me about the data structure",
        "Show me the dashboard statistics",
        "What is the current status?",
    ])
    async def test_english_ensemble_not_german(self, detector, text):
        result = await detector._detect_language_ensemble_async(text)
        assert result.language != 'de', \
            f"English text '{text}' ensemble-detected as German (method={result.method})"


class TestFrenchDetectionRegression:
    """Regression tests: French text must be detected correctly and not overridden."""

    @pytest.fixture
    def detector(self):
        container = MockContainer()
        return LanguageDetectionStep(container)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("text", [
        "Qui es-tu?",
        "Est-ce que tu parles français?",
        "Quel temps fait-il?",
        "Donne-moi des informations",
        "Comment faire pour exporter?",
        "Pourquoi ce résultat?",
        "Bonjour, pouvez-vous m'aider?",
    ])
    async def test_french_simple_questions_detected(self, detector, text):
        result = await detector._detect_language_ensemble_async(text)
        assert result.language == 'fr', \
            f"French text '{text}' detected as '{result.language}' instead of 'fr' (method={result.method})"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("text", [
        "Quel temps fait-il?",
        "Donne-moi des informations",
        "Pourquoi ce résultat?",
    ])
    async def test_french_not_overridden_to_english(self, detector, text):
        result = await detector._detect_language_ensemble_async(text)
        assert result.language != 'en', \
            f"French text '{text}' was overridden to English (method={result.method})"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("text,expected", [
        ("What does 'je suis' mean in English?", 'en'),
        ("How do you pronounce pourquoi?", 'en'),
        ("Translate est-ce que to German please", 'en'),
        ("Quel es el horario de la tienda?", 'es'),
    ])
    async def test_quoted_french_phrase_does_not_decide(self, detector, text, expected):
        result = await detector._detect_language_ensemble_async(text)
        assert result.language == expected


# Run tests with: pytest server/tests/test_language_detection.py -v
if __name__ == "__main__":
    pytest.main([__file__, "-v"])


class TestUnicodePreprocessing:
    """Phase 1.1: NFC normalization and letter-based evidence."""

    @pytest.fixture
    def detector(self):
        return LanguageDetectionStep(MockContainer())

    def test_cleaning_normalizes_to_nfc(self, detector):
        decomposed = "café où"
        assert detector._clean_text_for_detection(decomposed) == "café où"

    @pytest.mark.asyncio
    async def test_decomposed_diacritics_detect_like_composed(self, detector):
        composed = "¿Dónde está mi pedido? Necesito ayuda urgente."
        import unicodedata
        decomposed = unicodedata.normalize('NFD', composed)
        assert decomposed != composed
        a = await detector._detect_language_ensemble_async(composed)
        b = await detector._detect_language_ensemble_async(decomposed)
        assert (a.language, a.method) == (b.language, b.method)

    def test_only_script_letters_count_as_evidence(self, detector):
        assert detector._script_evidence("👍 12345 !!! ... $49.99").letters == 0
        # The prolonged-sound mark is Common script, not kana evidence
        evidence = detector._script_evidence("コンピューター")
        assert evidence.counts == {'Japanese': 5}

    def test_dominant_script_does_not_depend_on_order(self, detector):
        a = detector._script_evidence("ok привет мир")
        b = detector._script_evidence("привет мир ok")
        assert a.dominant == b.dominant == 'Cyrillic'
        assert a.coverage == b.coverage

    def test_kana_makes_han_letters_japanese_evidence(self, detector):
        evidence = detector._script_evidence("関数の使い方")
        assert evidence.dominant == 'Japanese'
        assert evidence.coverage == 1.0

    @pytest.mark.asyncio
    @pytest.mark.parametrize("text", [
        "第一季度收入增长，使用这个平台，产品名为カメラ",
        "这家店叫做优の良品，请问营业时间是几点？",
        "请把さようなら翻译成中文",
        "请问「カメラ」是什么意思？",
        "请问はい是什么意思？",
        "请问もしもし怎么翻译成中文",
        "优の良品和鲜の味哪家店更好",
    ])
    async def test_chinese_quoting_kana_is_chinese(self, detector, text):
        result = await detector._detect_language_ensemble_async(text)
        assert result.language == 'zh'

    @pytest.mark.asyncio
    @pytest.mark.parametrize("text", [
        "東京都庁の場所",
        "第三四半期決算の概要説明資料",
        "髙橋様の予約確認",  # 髙 is only in cp932
        "草彅剛の出演作品",  # 彅 is only in cp932
        "「谢谢」は日本語でどういう意味ですか",
        "「谢谢」の意味は？",
        "“谢谢你们”の意味は？",
        "谢谢の意味は？",
        "谢谢你们の発音",
        "谢谢你们を日本語に翻訳",
        "谢谢你们って何",
    ])
    async def test_japanese_with_little_kana_or_quoted_chinese_is_japanese(self, detector, text):
        result = await detector._detect_language_ensemble_async(text)
        assert result.language == 'ja'

    @pytest.mark.asyncio
    async def test_unicode_url_alone_uses_the_conversation_prior(self, detector):
        prior = ConversationPrior({'en': 1.0}, source='chat_history')
        text = "https://ja.wikipedia.org/wiki/東京都"
        assert (await detector._detect_language_ensemble_async(text)).abstained
        assert (await detector._detect_language_ensemble_async(text, prior=prior)).language == 'en'

    @pytest.mark.asyncio
    async def test_unicode_url_is_not_a_language_span(self, detector):
        text = "Please summarize this page for me: https://ja.wikipedia.org/wiki/東京都庁舎の歴史"
        primary = await detector._detect_language_ensemble_async(text)
        assert primary.language == 'en'
        assert {s['language'] for s in await detector._detect_spans(text, primary)} <= {'en'}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("text", ["👍", "🙂🙂", "12345", "???", "...", "2024-05-01", "$49.99",
                                      "https://example.com/docs", "user@example.com", "```\nprint(1)\n```"])
    async def test_no_letters_abstains_without_calling_backends(self, detector, text):
        detector._run_backend_with_timeout = AsyncMock(side_effect=AssertionError("backend called"))
        result = await detector._detect_language_ensemble_async(text)
        assert result.abstained
        assert result.raw_results['reason'] == 'no_letters'


class TestShortAndAmbiguousText:
    """Phase 1.3: low-evidence text abstains or uses a trustworthy prior."""

    @pytest.fixture
    def detector(self):
        return LanguageDetectionStep(MockContainer())

    @pytest.mark.asyncio
    @pytest.mark.parametrize("text", ["sí", "да", "ça", "OK", "no", "ja", "API", "USA"])
    async def test_low_evidence_text_abstains(self, detector, text):
        result = await detector._detect_language_ensemble_async(text)
        assert result.abstained
        assert result.raw_results['reason'] == 'low_evidence'

    @pytest.mark.asyncio
    @pytest.mark.parametrize("text,expected", [("네", 'ko'), ("はい", 'ja'), ("ขอบคุณ", 'th'), ("Γειά", 'el')])
    async def test_unique_script_short_text_is_detected(self, detector, text, expected):
        result = await detector._detect_language_ensemble_async(text)
        assert result.language == expected
        assert result.method == 'script_detection'

    @pytest.mark.asyncio
    async def test_short_text_uses_sticky_previous_language(self, detector):
        # MockContainer enables stickiness
        result = await detector._detect_language_ensemble_async(
            "sí", prior=ConversationPrior({'es': 1.0}, source='session_cache')
        )
        assert result.language == 'es'
        assert result.method == 'sticky_previous'

    @pytest.mark.asyncio
    async def test_short_text_uses_chat_history_prior_without_high_confidence(self):
        container = MockContainer()
        container._config['language_detection']['enable_stickiness'] = False
        detector = LanguageDetectionStep(container)
        result = await detector._detect_language_ensemble_async(
            "OK", prior=ConversationPrior({'fr': 1.0}, source='chat_history')
        )
        assert result.language == 'fr'
        assert result.method == 'chat_history_prior'
        # Below retrieval_min_confidence: a prior must not re-rank documents
        assert result.confidence < 0.7

    @pytest.mark.asyncio
    async def test_weak_mixed_prior_is_not_used(self):
        container = MockContainer()
        container._config['language_detection']['enable_stickiness'] = False
        detector = LanguageDetectionStep(container)
        result = await detector._detect_language_ensemble_async(
            "OK", prior=ConversationPrior({'fr': 0.45, 'en': 0.45, 'de': 0.1}, source='chat_history')
        )
        assert result.abstained

    @pytest.mark.asyncio
    async def test_min_letters_is_configurable(self):
        container = MockContainer()
        container._config['language_detection']['min_letters'] = 2
        detector = LanguageDetectionStep(container)
        detector._run_backend_with_timeout = AsyncMock(return_value=None)
        result = await detector._detect_language_ensemble_async("sí")
        # Backends were consulted (they returned nothing), rather than a low-evidence abstention
        assert result.raw_results['reason'] == 'all_backends_failed'


class TestUnknownIsSeparateFromFallback:
    """Phase 1.5: abstention is an explicit outcome and is never stored as evidence."""

    @pytest.fixture
    def cache_service(self):
        service = MagicMock()
        service.enabled = True
        service.get_json = AsyncMock(return_value=None)
        service.store_json = AsyncMock(return_value=True)
        return service

    @pytest.fixture
    def detector(self, cache_service):
        container = MockContainer()
        container._config['language_detection']['enable_stickiness'] = True
        container.register('cache_service', cache_service)
        return LanguageDetectionStep(container)

    @pytest.mark.asyncio
    async def test_process_exposes_abstention(self, detector, cache_service):
        context = create_context("👍", session_id="s1")
        await detector.process(context)
        assert context.detected_language == 'unknown'
        assert context.language_detection_meta['abstained'] is True
        assert 'last_detected_language' not in context.metadata
        assert 'last_detected_language_confidence' not in context.metadata
        cache_service.store_json.assert_not_called()

    @pytest.mark.asyncio
    async def test_prior_derived_result_is_not_stored_as_evidence(self, detector, cache_service):
        context = create_context("sí", session_id="s1")
        cache_service.get_json = AsyncMock(
            return_value={'language': 'es', 'confidence': 0.95, 'method': 'ensemble_voting'}
        )
        await detector.process(context)
        assert context.detected_language == 'es'
        assert context.language_detection_meta['method'] == 'sticky_previous'
        cache_service.store_json.assert_not_called()

    @pytest.mark.asyncio
    async def test_detected_result_is_stored(self, detector, cache_service):
        context = create_context("¿Dónde está mi pedido? Necesito ayuda, por favor.", session_id="s1")
        await detector.process(context)
        assert context.detected_language == 'es'
        assert context.language_detection_meta['abstained'] is False
        assert context.metadata['last_detected_language'] == 'es'
        cache_service.store_json.assert_called_once()

    @pytest.mark.asyncio
    async def test_below_threshold_ascii_text_abstains_instead_of_english(self):
        detector = LanguageDetectionStep(MockContainer())
        detector._run_backend_with_timeout = AsyncMock(side_effect=[
            BackendResult('langdetect', {'de': 0.5}, 'probability'),
            BackendResult('langid', {'nl': 0.5}, 'softmax_top_k'),
            BackendResult('pycld2', {'fr': 0.5}, 'text_percent'),
        ])
        result = await detector._detect_language_ensemble_async("zorgvuldig afgestemd plan")
        assert result.abstained
        assert result.raw_results['reason'] == 'below_threshold'

    @pytest.mark.asyncio
    async def test_backend_unknown_answer_is_not_a_vote(self):
        detector = LanguageDetectionStep(MockContainer())
        detector._run_backend_with_timeout = AsyncMock(return_value=BackendResult('pycld2', {}, 'text_percent'))
        result = await detector._detect_language_ensemble_async("zorgvuldig afgestemd plan")
        assert result.abstained
        assert result.raw_results['reason'] == 'all_backends_failed'

    @pytest.mark.asyncio
    async def test_process_error_abstains(self, detector):
        detector._detect_language_ensemble_async = AsyncMock(side_effect=RuntimeError("boom"))
        context = create_context("Hello world")
        await detector.process(context)
        assert context.detected_language == 'unknown'
        assert context.language_detection_meta['abstained'] is True
