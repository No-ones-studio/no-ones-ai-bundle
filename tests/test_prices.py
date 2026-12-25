import json
import unittest

from notostack.prices import PriceError, TokenCounts, load_prices, parse_prices, resolve_model, response_cost

TABLE = load_prices()
OPUS_5_5 = "claude-opus-5-5"
OPUS_5 = "claude-opus-5"
HAIKU_5_5 = "claude-haiku-5-5"


def counts(**fields):
    return TokenCounts(**fields)


class ResolveTests(unittest.TestCase):
    def test_exact_id_resolves(self):
        self.assertEqual(resolve_model(TABLE, OPUS_5).id, OPUS_5)

    def test_longest_id_wins_over_a_shorter_family_prefix(self):
        self.assertEqual(resolve_model(TABLE, "claude-opus-5-5").id, OPUS_5_5)
        self.assertEqual(resolve_model(TABLE, "claude-opus-5").id, OPUS_5)

    def test_date_and_bracket_suffixes_match_their_base(self):
        self.assertEqual(resolve_model(TABLE, "claude-opus-5-5-20261201").id, OPUS_5_5)
        self.assertEqual(resolve_model(TABLE, "claude-opus-5-5[1m]").id, OPUS_5_5)
        self.assertEqual(resolve_model(TABLE, "claude-haiku-4-5-20251001").id, "claude-haiku-4-5")

    def test_other_suffixes_do_not_match(self):
        self.assertIsNone(resolve_model(TABLE, "claude-opus-5-1"))  # a minor version we do not price
        self.assertIsNone(resolve_model(TABLE, "claude-opus-50"))
        self.assertIsNone(resolve_model(TABLE, "unknown"))

    def test_aliases_resolve_to_current_models(self):
        self.assertEqual(resolve_model(TABLE, "opus").id, "claude-opus-5-6")
        self.assertEqual(resolve_model(TABLE, "sonnet").id, "claude-sonnet-5-6")
        self.assertEqual(resolve_model(TABLE, "haiku").id, HAIKU_5_5)


class CostTests(unittest.TestCase):
    def test_list_price_per_million_tokens(self):
        cost = response_cost(TABLE, OPUS_5, counts(input=1_000_000, output=1_000_000))
        self.assertAlmostEqual(cost, 5.0 + 25.0)  # claude-opus-5 input 5, output 25

    def test_cache_writes_split_by_ttl_and_reads(self):
        cost = response_cost(TABLE, OPUS_5, counts(cache_write_5m=1_000_000, cache_write_1h=1_000_000,
                                                    cache_read=1_000_000))
        self.assertAlmostEqual(cost, 6.25 + 10.0 + 0.50)

    def test_alias_costs_like_its_current_model(self):
        tokens = counts(input=2_000, output=500)
        self.assertEqual(response_cost(TABLE, "opus", tokens), response_cost(TABLE, OPUS_5_5, tokens))

    def test_a_response_without_tokens_costs_nothing_whatever_its_model(self):
        """Claude Code writes a "<synthetic>" message for its own errors; it must not make a total unknown."""
        self.assertEqual(response_cost(TABLE, "<synthetic>", TokenCounts()), 0.0)

    def test_unknown_model_has_no_cost(self):
        self.assertIsNone(response_cost(TABLE, "mystery-model", counts(input=10)))

    def test_haiku_prices_each_response_by_its_own_prompt_size(self):
        small = counts(input=100_000, output=1_000)  # prompt 100,000: up to the first tier
        large = counts(input=100_001, output=1_000)  # prompt 100,001: second tier
        self.assertAlmostEqual(response_cost(TABLE, HAIKU_5_5, small), 0.1 * 0.1 + 0.5 * 0.001)
        self.assertAlmostEqual(response_cost(TABLE, HAIKU_5_5, large), 0.5 * 0.100001 + 2.5 * 0.001)

    def test_haiku_prompt_includes_cache_reads_and_writes(self):
        # prompt = 50,000 + 49,999 + 1 = 100,000 tokens, so the first (cheaper) tier applies
        cost = response_cost(TABLE, HAIKU_5_5, counts(input=50_000, cache_read=49_999, cache_write_5m=1))
        self.assertAlmostEqual(cost, (50_000 * 0.10 + 49_999 * 0.01 + 1 * 0.125) / 1_000_000)

    def test_prompt_tokens_sums_input_and_cache_fields(self):
        tokens = counts(input=1, output=99, cache_write_5m=2, cache_write_1h=3, cache_read=4)
        self.assertEqual(tokens.prompt_tokens, 10)


class ParsePricesTests(unittest.TestCase):
    def test_bundled_file_carries_source_and_date(self):
        self.assertEqual(TABLE.source, "https://platform.claude.com/docs/en/about-claude/pricing")
        self.assertEqual(TABLE.as_of, "2026-12-25")

    def test_malformed_file_is_rejected(self):
        bad = {"source": "x", "as_of": "y", "aliases": {}, "models": {"m": {"input": 1}}}
        with self.assertRaises(PriceError):
            parse_prices(json.dumps(bad))

    def test_not_json_is_rejected(self):
        with self.assertRaises(PriceError):
            parse_prices("{")

    def test_each_structural_mistake_is_rejected(self):
        rate = {"input": 1, "cache_write_5m": 1, "cache_write_1h": 1, "cache_read": 1, "output": 1}
        base = {"source": "s", "as_of": "d", "aliases": {}, "models": {"m": rate}}

        def tiered(tier):
            return {**base, "models": {"m": {"prompt_tiers": [tier]}}}

        cases = {
            "top level is a list": [],
            "models is not an object": {**base, "models": []},
            "aliases is not an object": {**base, "aliases": []},
            "source is empty": {**base, "source": ""},
            "model entry is not an object": {**base, "models": {"m": 3}},
            "rate is negative": {**base, "models": {"m": {**rate, "input": -1}}},
            "rate is a bool": {**base, "models": {"m": {**rate, "output": True}}},
            "rate field missing": {**base, "models": {"m": {"input": 1}}},
            "prompt_tiers is empty": {**base, "models": {"m": {"prompt_tiers": []}}},
            "prompt tier is not an object": {**base, "models": {"m": {"prompt_tiers": [3]}}},
            "tier limit is zero": tiered({**rate, "up_to_prompt_tokens": 0}),
            "tier limit is a string": tiered({**rate, "up_to_prompt_tokens": "9"}),
            "last tier is bounded": tiered({**rate, "up_to_prompt_tokens": 5}),
            "alias points nowhere": {**base, "aliases": {"x": "nope"}},
            "alias target is not a string": {**base, "aliases": {"x": 1}},
        }
        for label, document in cases.items():
            with self.subTest(label):
                with self.assertRaises(PriceError):
                    parse_prices(json.dumps(document))

    def test_valid_tiered_entry_parses(self):
        rate = {"input": 1, "cache_write_5m": 1, "cache_write_1h": 1, "cache_read": 1, "output": 1}
        document = {"source": "s", "as_of": "d", "aliases": {"x": "m"},
                    "models": {"m": {"prompt_tiers": [{**rate, "up_to_prompt_tokens": 10}, rate]}}}
        table = parse_prices(json.dumps(document))
        self.assertEqual(len(table.models["m"].tiers), 2)
        self.assertEqual(resolve_model(table, "x").id, "m")
