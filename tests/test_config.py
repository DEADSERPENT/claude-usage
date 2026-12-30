import pytest
from config import (calc_cost, calc_cost_with_pricing, get_pricing_for_model,
                    is_priced_model, normalize_model_id, PRICING)


class TestCalcCost:
    def test_zero_tokens(self):
        assert calc_cost("claude-sonnet-4-6", 0, 0, 0, 0) == 0.0

    def test_one_million_input_sonnet(self):
        cost = calc_cost("claude-sonnet-4-6", 1_000_000, 0, 0, 0)
        assert cost == pytest.approx(PRICING["claude-sonnet-4-6"]["input"])

    def test_one_million_output_opus(self):
        cost = calc_cost("claude-opus-4-6", 0, 1_000_000, 0, 0)
        assert cost == pytest.approx(PRICING["claude-opus-4-6"]["output"])

    def test_cache_read_haiku(self):
        cost = calc_cost("claude-haiku-4-5", 0, 0, 1_000_000, 0)
        assert cost == pytest.approx(PRICING["claude-haiku-4-5"]["cache_read"])

    def test_cache_creation_sonnet(self):
        cost = calc_cost("claude-sonnet-4-6", 0, 0, 0, 1_000_000)
        assert cost == pytest.approx(PRICING["claude-sonnet-4-6"]["cache_write"])

    def test_combined_tokens(self):
        inp, out, cr, cc = 100_000, 50_000, 10_000, 5_000
        p = PRICING["claude-sonnet-4-6"]
        expected = (
            inp * p["input"] / 1_000_000
            + out * p["output"] / 1_000_000
            + cr * p["cache_read"] / 1_000_000
            + cc * p["cache_write"] / 1_000_000
        )
        assert calc_cost("claude-sonnet-4-6", inp, out, cr, cc) == pytest.approx(expected)

    def test_unknown_model_uses_default(self):
        cost_default = calc_cost("default", 100_000, 50_000, 0, 0)
        cost_unknown = calc_cost("completely-unknown-model-xyz", 100_000, 50_000, 0, 0)
        assert cost_default == pytest.approx(cost_unknown)

    def test_none_model_uses_default(self):
        cost_none = calc_cost(None, 100_000, 0, 0, 0)
        cost_default = calc_cost("default", 100_000, 0, 0, 0)
        assert cost_none == pytest.approx(cost_default)

    def test_all_models_priced(self):
        for model in PRICING:
            cost = calc_cost(model, 1_000_000, 1_000_000, 0, 0)
            assert cost > 0, f"Zero cost for model {model}"


class TestGetPricingForModel:
    def test_exact_match(self):
        for key in PRICING:
            assert get_pricing_for_model(key) == PRICING[key]

    def test_prefix_match(self):
        p = get_pricing_for_model("claude-opus-4-6-20251001")
        assert p == PRICING["claude-opus-4-6"]

    def test_fuzzy_opus(self):
        p = get_pricing_for_model("my-custom-opus-model")
        assert p == PRICING.get("claude-opus-5-6")

    def test_fuzzy_sonnet(self):
        p = get_pricing_for_model("fast-sonnet-variant")
        assert p == PRICING.get("claude-sonnet-5-6")

    def test_fuzzy_haiku(self):
        p = get_pricing_for_model("haiku-custom")
        assert p == PRICING.get("claude-haiku-5-5")

    def test_none_returns_default(self):
        assert get_pricing_for_model(None) == PRICING["default"]

    def test_empty_string_returns_default(self):
        assert get_pricing_for_model("") == PRICING["default"]

    def test_completely_unknown_returns_default(self):
        assert get_pricing_for_model("gpt-4-turbo") == PRICING["default"]

    def test_result_has_required_keys(self):
        for model in list(PRICING) + ["unknown-model"]:
            p = get_pricing_for_model(model)
            assert "input" in p
            assert "output" in p
            assert "cache_read" in p
            assert "cache_write" in p


class TestOfficialPrices:
    """Spot checks against https://platform.claude.com/docs/en/about-claude/pricing."""

    @pytest.mark.parametrize("model,inp,out,write5m,write1h,read", [
        ("claude-opus-5-6",   4.00, 20.00, 5.00,  8.00, 0.20),
        ("claude-opus-4-6",   5.00, 25.00, 6.25, 10.00, 0.50),
        ("claude-opus-4-1",  15.00, 75.00, 18.75, 30.00, 1.50),
        ("claude-sonnet-5-6", 2.00, 10.00, 2.50,  4.00, 0.10),
        ("claude-sonnet-4-5", 3.00, 15.00, 3.75,  6.00, 0.30),
        ("claude-haiku-4-5",  1.00,  5.00, 1.25,  2.00, 0.10),
        ("claude-haiku-5-5",  0.10,  0.50, 0.125, 0.20, 0.01),
        ("claude-fable-5-2",  8.00, 40.00, 10.00, 16.00, 0.20),
    ])
    def test_rates(self, model, inp, out, write5m, write1h, read):
        p = PRICING[model]
        assert p["input"] == pytest.approx(inp)
        assert p["output"] == pytest.approx(out)
        assert p["cache_write"] == pytest.approx(write5m)
        assert p["cache_write_1h"] == pytest.approx(write1h)
        assert p["cache_read"] == pytest.approx(read)

    def test_no_made_up_models(self):
        assert "claude-haiku-4-6" not in PRICING


class TestNormalization:
    @pytest.mark.parametrize("raw,expected", [
        ("claude-sonnet-4-5-20250929", "claude-sonnet-4-5"),
        ("claude-opus-4-5@20251101", "claude-opus-4-5"),
        ("claude-opus-4-6[1m]", "claude-opus-4-6"),
        ("us.anthropic.claude-sonnet-4-5-20250929-v1:0", "claude-sonnet-4-5"),
        ("anthropic.claude-opus-5-5", "claude-opus-5-5"),
        ("claude-3-7-sonnet-latest", "claude-3-7-sonnet"),
    ])
    def test_normalize(self, raw, expected):
        assert normalize_model_id(raw) == expected

    def test_dated_opus_4_is_not_opus_4_6(self):
        assert get_pricing_for_model("claude-opus-4-20250514") == PRICING["claude-opus-4"]

    def test_unknown_version_does_not_match_older_key(self):
        # claude-opus-4-9 must not be priced as claude-opus-4 ($15/$75)
        assert get_pricing_for_model("claude-opus-4-9") == PRICING["claude-opus-5-6"]

    def test_is_priced_model(self):
        assert is_priced_model("claude-opus-4-7")
        assert is_priced_model("claude-sonnet-5-6")
        assert not is_priced_model("<synthetic>")
        assert not is_priced_model(None)


class TestOneHourCache:
    def test_one_hour_writes_cost_double_input(self):
        cost = calc_cost("claude-sonnet-4-6", 0, 0, 0, 1_000_000, cache_creation_1h=1_000_000)
        assert cost == pytest.approx(6.00)

    def test_mixed_ttl(self):
        cost = calc_cost("claude-sonnet-4-6", 0, 0, 0, 2_000_000, cache_creation_1h=1_000_000)
        assert cost == pytest.approx(3.75 + 6.00)

    def test_1h_never_exceeds_total(self):
        cost = calc_cost("claude-sonnet-4-6", 0, 0, 0, 100, cache_creation_1h=10_000)
        assert cost == pytest.approx(100 * 6.00 / 1e6)

    def test_simulator_uses_same_lookup(self):
        custom = {"claude-sonnet-4-6": {"input": 1, "output": 1, "cache_read": 0, "cache_write": 0}}
        assert calc_cost_with_pricing(custom, "claude-sonnet-4-6-20260101",
                                      1_000_000, 0, 0, 0) == pytest.approx(1.0)


class TestLocalTime:
    def test_to_local_converts_utc(self, monkeypatch):
        import time
        from config import to_local
        monkeypatch.setenv("TZ", "Asia/Kolkata")
        time.tzset()
        try:
            assert to_local("2026-06-01T20:00:00.000Z") == "2026-06-02 01:30"
            assert to_local("2026-06-01T20:00:00", "%Y-%m-%d") == "2026-06-02"
            assert to_local(None) == ""
        finally:
            monkeypatch.delenv("TZ")
            time.tzset()


class TestUpdaterVersion:
    def test_numeric_compare(self):
        from updater import is_newer
        assert is_newer("1.0.10", "1.0.9")
        assert not is_newer("1.0.2", "1.0.10")
        assert not is_newer("v1.0.3", "1.0.3")

    def test_version_matches_pyproject(self):
        import re
        from pathlib import Path
        from updater import CURRENT_VERSION
        text = (Path(__file__).parent.parent / "pyproject.toml").read_text()
        assert re.search(r'^version = "([^"]+)"', text, re.M).group(1) == CURRENT_VERSION
