"""Tests for server.services.pricing_service.PricingService."""

import pytest

from services.pricing_service import PricingService


def make_config(providers, media=None):
    pricing = {
        "currency": "USD",
        "updated": "2026-01-01",
        "providers": providers,
    }
    if media is not None:
        pricing["media"] = media
    return {"pricing": pricing}


@pytest.mark.unit
class TestPricingServiceResolve:
    def test_exact_match(self):
        svc = PricingService(make_config({
            "openai": {"gpt-4o-mini": {"input_per_1m": 0.15, "output_per_1m": 0.60}},
        }))
        rate = svc.resolve("openai", "gpt-4o-mini")
        assert rate.input_per_1m == 0.15
        assert rate.output_per_1m == 0.60

    def test_longest_glob_wins_over_shorter_glob(self):
        svc = PricingService(make_config({
            "openai": {
                "gpt-4o-mini*": {"input_per_1m": 0.15, "output_per_1m": 0.60},
                "gpt-4o*": {"input_per_1m": 2.50, "output_per_1m": 10.00},
            },
        }))
        rate = svc.resolve("openai", "gpt-4o-mini-2024-07-18")
        assert rate.input_per_1m == 0.15

    def test_versioned_suffix_matches_glob(self):
        svc = PricingService(make_config({
            "anthropic": {"claude-sonnet-4*": {"input_per_1m": 3.0, "output_per_1m": 15.0}},
        }))
        rate = svc.resolve("anthropic", "claude-sonnet-4-6-20250929")
        assert rate.input_per_1m == 3.0

    def test_provider_wildcard_default(self):
        svc = PricingService(make_config({
            "groq": {"*": {"input_per_1m": 0.05, "output_per_1m": 0.08}},
        }))
        rate = svc.resolve("groq", "llama-3.1-8b-instant")
        assert rate.input_per_1m == 0.05

    def test_unknown_provider_returns_none(self):
        svc = PricingService(make_config({"openai": {"*": {"input_per_1m": 1, "output_per_1m": 1}}}))
        assert svc.resolve("nonexistent", "some-model") is None

    def test_unknown_model_no_wildcard_returns_none(self):
        svc = PricingService(make_config({
            "openai": {"gpt-4o-mini": {"input_per_1m": 0.15, "output_per_1m": 0.60}},
        }))
        assert svc.resolve("openai", "gpt-9000") is None


@pytest.mark.unit
class TestPricingServiceEstimate:
    def test_arithmetic(self):
        svc = PricingService(make_config({
            "openai": {"gpt-4o-mini": {"input_per_1m": 0.15, "output_per_1m": 0.60}},
        }))
        estimate = svc.estimate("openai", "gpt-4o-mini", prompt_tokens=1_500_000, completion_tokens=0)
        assert estimate.cost_usd == pytest.approx(0.225)
        assert estimate.pricing_source == "exact"

    def test_miss_returns_none_not_zero(self):
        svc = PricingService(make_config({
            "openai": {"gpt-4o-mini": {"input_per_1m": 0.15, "output_per_1m": 0.60}},
        }))
        estimate = svc.estimate("openai", "totally-unknown-model", prompt_tokens=1000, completion_tokens=1000)
        assert estimate.cost_usd is None
        assert estimate.pricing_source == "unpriced"

    def test_explicit_zero_rate_is_local_zero_not_unpriced(self):
        svc = PricingService(make_config({
            "ollama": {"*": {"input_per_1m": 0.0, "output_per_1m": 0.0}},
        }))
        estimate = svc.estimate("ollama", "llama3", prompt_tokens=1000, completion_tokens=1000)
        assert estimate.cost_usd == 0.0
        assert estimate.pricing_source == "local_zero"

    def test_unknown_provider_returns_unpriced(self):
        svc = PricingService(make_config({}))
        estimate = svc.estimate("mystery", "model", prompt_tokens=100, completion_tokens=100)
        assert estimate.cost_usd is None
        assert estimate.pricing_source == "unpriced"

    def test_pattern_source_label(self):
        svc = PricingService(make_config({
            "anthropic": {"claude-sonnet-4*": {"input_per_1m": 3.0, "output_per_1m": 15.0}},
        }))
        estimate = svc.estimate("anthropic", "claude-sonnet-4-6", prompt_tokens=1000, completion_tokens=1000)
        assert estimate.pricing_source == "pattern"

    def test_provider_default_source_label(self):
        svc = PricingService(make_config({
            "groq": {"*": {"input_per_1m": 0.05, "output_per_1m": 0.08}},
        }))
        estimate = svc.estimate("groq", "some-new-model", prompt_tokens=1000, completion_tokens=1000)
        assert estimate.pricing_source == "provider_default"

    def test_provider_default_label_only_when_default_actually_matched(self):
        """A provider with BOTH specific patterns and a "*" fallback must label
        an unmatched model provider_default (the "*" match), not pattern —
        the source must reflect which rule actually produced the rate, not
        merely that some pattern exists somewhere on the provider."""
        svc = PricingService(make_config({
            "openai": {
                "gpt-4o-mini*": {"input_per_1m": 0.15, "output_per_1m": 0.60},
                "*": {"input_per_1m": 1.0, "output_per_1m": 2.0},
            },
        }))
        estimate = svc.estimate("openai", "some-unlisted-model", prompt_tokens=1000, completion_tokens=1000)
        assert estimate.pricing_source == "provider_default"
        assert estimate.input_rate_per_1m == 1.0


@pytest.mark.unit
class TestPricingServiceAudioTiering:
    def test_audio_tokens_priced_at_audio_tier(self):
        svc = PricingService(make_config({
            "openai": {"gpt-realtime-2.1*": {
                "input_per_1m": 4.0, "output_per_1m": 16.0,
                "audio_input_per_1m": 32.0, "audio_output_per_1m": 64.0,
            }},
        }))
        estimate = svc.estimate(
            "openai", "gpt-realtime-2.1",
            prompt_tokens=1_000_000, completion_tokens=1_000_000,
            audio_prompt_tokens=1_000_000, audio_completion_tokens=1_000_000,
        )
        # text: 4 + 16 = 20; audio: 32 + 64 = 96; total 116
        assert estimate.cost_usd == pytest.approx(116.0)
        assert estimate.pricing_source == "pattern"

    def test_audio_tokens_without_audio_rate_are_unpriced(self):
        """A model with a text rate but no configured audio tier must not
        silently fold audio tokens into the text rate — audio is billed far
        higher, so a wrong number is worse than a flagged gap."""
        svc = PricingService(make_config({
            "openai": {"gpt-4o-mini": {"input_per_1m": 0.15, "output_per_1m": 0.60}},
        }))
        estimate = svc.estimate(
            "openai", "gpt-4o-mini",
            prompt_tokens=1000, completion_tokens=1000,
            audio_prompt_tokens=1000, audio_completion_tokens=1000,
        )
        assert estimate.cost_usd is None
        assert estimate.pricing_source == "unpriced"

    def test_no_audio_tokens_unaffected_by_missing_audio_rate(self):
        """A model with no audio tier configured must still price normally
        when the call has no audio tokens at all."""
        svc = PricingService(make_config({
            "openai": {"gpt-4o-mini": {"input_per_1m": 0.15, "output_per_1m": 0.60}},
        }))
        estimate = svc.estimate("openai", "gpt-4o-mini", prompt_tokens=1_000_000, completion_tokens=0)
        assert estimate.cost_usd == pytest.approx(0.15)
        assert estimate.pricing_source == "exact"


@pytest.mark.unit
class TestPricingServiceCachedPromptTokens:
    def test_cached_tokens_priced_at_discount_when_configured(self):
        svc = PricingService(make_config({
            "anthropic": {"claude-sonnet*": {
                "input_per_1m": 3.0, "output_per_1m": 15.0, "cached_input_per_1m": 0.3,
            }},
        }))
        estimate = svc.estimate(
            "anthropic", "claude-sonnet-5",
            prompt_tokens=1_000_000, completion_tokens=0,
            cached_prompt_tokens=900_000,
        )
        # 100k uncached @ 3.0 + 900k cached @ 0.3 = 0.3 + 0.27
        assert estimate.cost_usd == pytest.approx(0.57)

    def test_cached_tokens_fall_back_to_full_rate_when_no_discount_configured(self):
        svc = PricingService(make_config({
            "xai": {"grok-4*": {"input_per_1m": 3.0, "output_per_1m": 15.0}},
        }))
        estimate = svc.estimate(
            "xai", "grok-4",
            prompt_tokens=1_000_000, completion_tokens=0,
            cached_prompt_tokens=900_000,
        )
        assert estimate.cost_usd == pytest.approx(3.0)

    def test_no_cached_tokens_unaffected_by_configured_discount(self):
        svc = PricingService(make_config({
            "anthropic": {"claude-sonnet*": {
                "input_per_1m": 3.0, "output_per_1m": 15.0, "cached_input_per_1m": 0.3,
            }},
        }))
        estimate = svc.estimate("anthropic", "claude-sonnet-5", prompt_tokens=1_000_000, completion_tokens=0)
        assert estimate.cost_usd == pytest.approx(3.0)


@pytest.mark.unit
class TestPricingServiceMedia:
    def test_media_arithmetic(self):
        svc = PricingService(make_config({}, media={
            "openai": {"dall-e-3*": {"unit": "images", "per_unit": 0.04}},
        }))
        estimate = svc.estimate_media("openai", "dall-e-3", "images", 3)
        assert estimate.cost_usd == pytest.approx(0.12)
        assert estimate.pricing_source == "pattern"
        assert estimate.unit == "images"

    def test_media_unit_mismatch_is_unpriced(self):
        """A resolved rate for a different unit than what was actually
        reported (a configuration mistake) must not silently price the
        wrong quantity against the wrong rate."""
        svc = PricingService(make_config({}, media={
            "openai": {"dall-e-3*": {"unit": "images", "per_unit": 0.04}},
        }))
        estimate = svc.estimate_media("openai", "dall-e-3", "seconds", 3)
        assert estimate.cost_usd is None
        assert estimate.pricing_source == "unpriced"

    def test_media_unknown_model_is_unpriced_not_zero(self):
        svc = PricingService(make_config({}, media={
            "openai": {"dall-e-3*": {"unit": "images", "per_unit": 0.04}},
        }))
        estimate = svc.estimate_media("openai", "totally-unknown-model", "images", 1)
        assert estimate.cost_usd is None
        assert estimate.pricing_source == "unpriced"

    def test_media_local_zero_provider_default_ignores_unit(self):
        """A local provider's bare "*" fallback may omit `unit` entirely
        (it can serve several media categories under one provider name) —
        the unit-mismatch guard must not apply to it."""
        svc = PricingService(make_config({}, media={
            "ollama": {"*": {"per_unit": 0.0}},
        }))
        estimate = svc.estimate_media("ollama", "llava", "images", 5)
        assert estimate.cost_usd == 0.0
        assert estimate.pricing_source == "local_zero"
        assert estimate.unit == "images"

    def test_media_pattern_local_zero_still_enforces_unit(self):
        """Unlike the provider-"*" catch-all, an explicit pattern/exact media
        rate that declares a unit must still guard against a mismatch, even
        when priced at $0."""
        svc = PricingService(make_config({}, media={
            "ollama": {"llava*": {"unit": "images", "per_unit": 0.0}},
        }))
        estimate = svc.estimate_media("ollama", "llava", "seconds", 5)
        assert estimate.cost_usd is None
        assert estimate.pricing_source == "unpriced"


# OpenAI's published gpt-realtime-2.1 rates (developers.openai.com/api/docs/pricing),
# USD per 1M: text 4.00 / cached 0.40 / out 16.00; audio 32.00 / cached 0.40 / out 64.00.
_REALTIME_RATES = {
    "openai": {"gpt-realtime-2.1*": {
        "input_per_1m": 4.00, "output_per_1m": 16.00,
        "audio_input_per_1m": 32.00, "audio_output_per_1m": 64.00,
        "cached_input_per_1m": 0.40, "cached_audio_input_per_1m": 0.40,
    }},
}


@pytest.mark.unit
class TestPricingServiceRealtimeCachedAudio:
    """
    OpenAI Realtime resends the whole conversation each turn and serves the
    repeated prefix from an automatic prompt cache, reporting it as a *subset*
    of the input counts under input_token_details.cached_tokens_details
    (text_tokens / audio_tokens). Cached audio is billed at a steep discount
    ($0.40 vs $32.00 per 1M for gpt-realtime-2.1), so pricing those repeated audio
    tokens at the full rate overstates cost.

    Rates below are OpenAI's published gpt-realtime-2.1 rates
    (developers.openai.com/api/docs/pricing): text 4.00 / cached 0.40 / out
    16.00; audio 32.00 / cached 0.40 / out 64.00 (USD per 1M).
    All expected costs are computed by hand, not read from the code.
    """

    # Documented usage block, OpenAI community forum 2024-12-18:
    # input text 313 (256 cached), audio 476 (384 cached); output text 9, audio 23.
    def test_documented_block_prices_cached_text_and_audio_at_discount(self):
        svc = PricingService(make_config(_REALTIME_RATES))
        est = svc.estimate(
            "openai", "gpt-realtime-2.1", 313, 9,
            audio_prompt_tokens=476, audio_completion_tokens=23,
            cached_prompt_tokens=256, cached_audio_prompt_tokens=384,
        )
        # text : (313-256)*4 + 256*0.40      = 228.0   + 102.4  = 330.4   e-6
        # audio: (476-384)*32 + 384*0.40     = 2944.0  + 153.6  = 3097.6  e-6
        # out  : 9*16 + 23*64                = 144.0   + 1472.0 = 1616.0  e-6
        # total                                                 = 5044.0  e-6
        assert est.cost_usd == pytest.approx(0.005044)

    def test_no_cache_details_prices_full_rate_the_old_way(self):
        """With no cached split (older turns / cache miss) the full rate still
        stands — this is the pre-fix figure the realtime path produced."""
        svc = PricingService(make_config(_REALTIME_RATES))
        est = svc.estimate(
            "openai", "gpt-realtime-2.1", 313, 9,
            audio_prompt_tokens=476, audio_completion_tokens=23,
        )
        # 313*4 + 476*32 + 9*16 + 23*64 = 1252 + 15232 + 144 + 1472 = 18100 e-6
        assert est.cost_usd == pytest.approx(0.0181)

    def test_cached_text_only_still_bills_audio_in_full(self):
        """When only text caches, audio stays at full price — the overcharge
        shrinks to this block's ~5% text-only lower bound, not to zero."""
        svc = PricingService(make_config(_REALTIME_RATES))
        est = svc.estimate(
            "openai", "gpt-realtime-2.1", 313, 9,
            audio_prompt_tokens=476, audio_completion_tokens=23,
            cached_prompt_tokens=256,
        )
        # (313-256)*4 + 256*0.40 + 476*32 + 9*16 + 23*64
        #  = 228 + 102.4 + 15232 + 144 + 1472 = 17178.4 e-6
        assert est.cost_usd == pytest.approx(0.017178)

    def test_cached_audio_without_configured_rate_stays_full_price(self):
        """No cached_audio_input_per_1m configured -> cached audio is priced at
        the full audio rate (the table's own rule for text), NOT as free and
        NOT as unpriced; the tokens are still real input."""
        rate = {"openai": {"gpt-realtime-2.1*": {
            "input_per_1m": 4.00, "output_per_1m": 16.00,
            "audio_input_per_1m": 32.00, "audio_output_per_1m": 64.00,
            "cached_input_per_1m": 0.40,  # text cache only, no audio cache rate
        }}}
        svc = PricingService(make_config(rate))
        est = svc.estimate(
            "openai", "gpt-realtime-2.1", 313, 9,
            audio_prompt_tokens=476, audio_completion_tokens=23,
            cached_prompt_tokens=256, cached_audio_prompt_tokens=384,
        )
        # Same as text-only case: 17178.4 e-6 (cached audio folded back to full rate)
        assert est.cost_usd == pytest.approx(0.017178)


@pytest.mark.unit
class TestShippedRealtimePricingConfig:
    """Guards the shipped gpt-realtime-2.1 entries: both pricing files must carry
    cached input rates for text and audio, and must agree."""

    import os as _os
    _CONFIG = _os.path.join(_os.path.dirname(__file__), "..", "..", "..", "config", "pricing.yaml")
    _INSTALL = _os.path.join(
        _os.path.dirname(__file__), "..", "..", "..", "install", "default-config", "pricing.yaml"
    )

    @staticmethod
    def _realtime_rate(path, model="gpt-realtime-2.1"):
        import yaml
        with open(path) as f:
            cfg = yaml.safe_load(f)
        svc = PricingService(cfg)
        return svc.resolve("openai", model)

    def test_shipped_config_has_cached_realtime_rates(self):
        rate = self._realtime_rate(self._CONFIG)
        assert rate.cached_input_per_1m == 0.40
        assert rate.cached_audio_input_per_1m == 0.40

    def test_install_default_matches_shipped_config(self):
        a = self._realtime_rate(self._CONFIG)
        b = self._realtime_rate(self._INSTALL)
        assert (a.input_per_1m, a.output_per_1m, a.audio_input_per_1m,
                a.audio_output_per_1m, a.cached_input_per_1m, a.cached_audio_input_per_1m) == \
               (b.input_per_1m, b.output_per_1m, b.audio_input_per_1m,
                b.audio_output_per_1m, b.cached_input_per_1m, b.cached_audio_input_per_1m)

    @pytest.mark.parametrize("model,mini", [
        ("gpt-realtime", False),
        ("gpt-realtime-2.1", False),
        ("gpt-realtime-2.1-2026-01-01", False),
        ("gpt-realtime-translate", False),
        ("gpt-realtime-mini", True),
        ("gpt-realtime-2.1-mini", True),
        ("gpt-realtime-2.1-mini-2026-01-01", True),
    ])
    def test_only_mini_models_get_the_mini_rates(self, model, mini):
        from dataclasses import astuple
        # Input, output, audio input, audio output, cached input, cached audio input.
        expected = (0.60, 2.40, 10.00, 20.00, 0.06, 0.30) if mini else (4.00, 16.00, 32.00, 64.00, 0.40, 0.40)
        assert astuple(self._realtime_rate(self._CONFIG, model)) == expected
        assert astuple(self._realtime_rate(self._INSTALL, model)) == expected


@pytest.mark.unit
class TestShippedClaudePricing:
    """Guards the shipped Claude rates, which differ between versions of a family.
    Expected values are from platform.claude.com/docs/en/about-claude/pricing."""

    @pytest.mark.parametrize("path", [
        TestShippedRealtimePricingConfig._CONFIG,
        TestShippedRealtimePricingConfig._INSTALL,
    ], ids=["config", "install"])
    @pytest.mark.parametrize("model,expected", [
        # Input, output, cached input.
        ("claude-fable-5", (10.00, 50.00, 1.00)),
        ("claude-fable-5-1", (10.00, 50.00, 0.25)),
        ("claude-fable-5-2", (8.00, 40.00, 0.20)),
        ("claude-opus-4-5-20251101", (5.00, 25.00, 0.50)),
        ("claude-opus-4-8", (5.00, 25.00, 0.50)),
        ("claude-opus-5", (5.00, 25.00, 0.50)),
        ("claude-opus-5-5", (4.00, 20.00, 0.20)),
        ("claude-opus-5-6", (4.00, 20.00, 0.20)),
        ("claude-sonnet-4-6", (3.00, 15.00, 0.30)),
        ("claude-sonnet-5", (2.00, 10.00, 0.20)),
        ("claude-sonnet-5-5", (2.00, 10.00, 0.10)),
        ("claude-sonnet-5-6", (2.00, 10.00, 0.10)),
        ("claude-haiku-4-5-20251001", (1.00, 5.00, 0.10)),
        ("claude-haiku-5-5", (0.10, 0.50, 0.01)),
    ])
    def test_each_model_gets_its_published_rate(self, path, model, expected):
        import yaml
        with open(path) as f:
            rate = PricingService(yaml.safe_load(f)).resolve("anthropic", model)
        assert (rate.input_per_1m, rate.output_per_1m, rate.cached_input_per_1m) == expected
