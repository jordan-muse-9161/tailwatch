#!/usr/bin/env python3
"""Automated tests — fully offline (mocked HTTP), run with:
    python3 -m unittest discover -s tests -v
"""
import json
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import agent  # noqa: E402


def fake_coin(**overrides):
    coin = {
        "id": "testcoin", "symbol": "tst", "name": "Test Coin",
        "platforms": {"solana": "TestMint1111111111111111111111111111111111"},
        "market_data": {
            "current_price": {"usd": 1.0},
            "market_cap": {"usd": 50_000_000},
            "fully_diluted_valuation": {"usd": 60_000_000},
            "total_volume": {"usd": 5_000_000},
            "price_change_percentage_24h": 3.0,
            "price_change_percentage_7d": 5.0,
        },
        "tickers": [
            {"converted_volume": {"usd": 900_000},
             "bid_ask_spread_percentage": 0.1, "trust_score": "green"},
            {"converted_volume": {"usd": 100_000},
             "bid_ask_spread_percentage": 0.4, "trust_score": "yellow"},
        ] * 5,
    }
    coin.update(overrides)
    return coin


class TestSnapshotParsing(unittest.TestCase):
    def test_parses_coingecko_fields(self):
        snap = agent.snapshot_from_coingecko(fake_coin(), [1.0] * 20)
        self.assertEqual(snap.symbol, "TST")
        self.assertEqual(snap.mint, "TestMint1111111111111111111111111111111111")
        self.assertEqual(snap.venues, 10)
        self.assertAlmostEqual(snap.best_spread_pct, 0.1)
        self.assertAlmostEqual(snap.green_trust_share, 0.9)
        self.assertIsNotNone(snap.volatility_7d_pct)

    def test_missing_fields_degrade_not_crash(self):
        snap = agent.snapshot_from_coingecko({"id": "x"}, None)
        verdict = agent.assess(snap)
        self.assertGreater(verdict.score, 50)  # unknown = risky
        self.assertTrue(verdict.alerts)


class TestRiskEngine(unittest.TestCase):
    def test_healthy_token_scores_low(self):
        snap = agent.snapshot_from_coingecko(fake_coin(), [1.0, 1.01] * 20)
        snap.top10_holder_share = 0.15
        verdict = agent.assess(snap)
        self.assertLess(verdict.score, 30)
        self.assertEqual(verdict.band, "LOW")

    def test_microcap_with_mint_authority_scores_extreme(self):
        coin = fake_coin()
        coin["market_data"].update({
            "market_cap": {"usd": 200_000},
            "fully_diluted_valuation": {"usd": 5_000_000},
            "total_volume": {"usd": 500},
            "price_change_percentage_24h": 85.0,
        })
        coin["tickers"] = [{"converted_volume": {"usd": 500},
                            "bid_ask_spread_percentage": 6.0,
                            "trust_score": "red"}]
        snap = agent.snapshot_from_coingecko(coin, [1, 2, 0.5, 3, 0.2] * 6)
        snap.mint_authority = "SomeAuthority"
        snap.freeze_authority = "SomeAuthority"
        snap.top10_holder_share = 0.8
        verdict = agent.assess(snap)
        self.assertGreaterEqual(verdict.score, 70)
        self.assertEqual(verdict.band, "EXTREME")
        self.assertEqual(verdict.action, "Avoid")
        joined = " ".join(verdict.alerts)
        self.assertIn("Mint authority", joined)
        self.assertIn("Freeze authority", joined)

    def test_score_equals_sum_of_explained_factors(self):
        snap = agent.load_demo_snapshot()
        verdict = agent.assess(snap)
        self.assertAlmostEqual(
            verdict.score, sum(f.points for f in verdict.factors), places=1)
        self.assertEqual(sum(f.max_points for f in verdict.factors), 100)


class TestClientsWithMockedHttp(unittest.TestCase):
    def test_coingecko_key_goes_in_header_not_url(self):
        seen = {}

        def fake_fetch(url, headers=None, payload=None, timeout=20):
            seen["url"], seen["headers"] = url, headers
            return fake_coin()

        cg = agent.CoinGeckoClient(api_key="TESTKEY-not-real", fetch=fake_fetch)
        cg.coin_by_solana_mint("SomeMint")
        self.assertNotIn("TESTKEY-not-real", seen["url"])
        self.assertEqual(seen["headers"].get("x-cg-demo-api-key"),
                         "TESTKEY-not-real")

    def test_solana_rpc_parsing(self):
        def fake_fetch(url, headers=None, payload=None, timeout=20):
            method = payload["method"]
            if method == "getAccountInfo":
                return {"result": {"value": {"owner": "Tokenkeg", "data": {
                    "parsed": {"info": {"mintAuthority": None,
                                        "freezeAuthority": "Frz",
                                        "decimals": 6,
                                        "isInitialized": True}}}}}}
            if method == "getTokenSupply":
                return {"result": {"value": {"uiAmount": 1000.0}}}
            if method == "getTokenLargestAccounts":
                return {"result": {"value": [
                    {"address": "A", "uiAmount": 300.0},
                    {"address": "B", "uiAmount": 200.0}]}}
            raise AssertionError(method)

        snap = agent.snapshot_from_coingecko(fake_coin(), None)
        snap = agent.enrich_with_solana(
            snap, agent.SolanaClient(fetch=fake_fetch))
        self.assertIsNone(snap.mint_authority)
        self.assertEqual(snap.freeze_authority, "Frz")
        self.assertAlmostEqual(snap.top10_holder_share, 0.5)

    def test_solana_failure_degrades_gracefully(self):
        def boom(url, headers=None, payload=None, timeout=20):
            raise OSError("network down")

        snap = agent.snapshot_from_coingecko(fake_coin(), None)
        snap = agent.enrich_with_solana(
            snap, agent.SolanaClient(fetch=boom))  # must not raise
        self.assertIsNone(snap.top10_holder_share)


class TestDemoAndFallback(unittest.TestCase):
    def test_demo_is_labelled_everywhere(self):
        snap, verdict, note = agent.analyze(demo=True)
        self.assertEqual(snap.source, "demo")
        self.assertIn("DEMO DATA", note)
        self.assertIn("DEMO DATA", agent.text_report(snap, verdict, note))
        self.assertIn("DEMO DATA", agent.html_report(snap, verdict, note))
        self.assertIn("CoinGecko", agent.html_report(snap, verdict, note))

    def test_live_failure_falls_back_to_labelled_demo(self):
        class DeadCG:
            api_key = None

            def coin_by_solana_mint(self, mint):
                raise OSError("down")

        snap, _, note = agent.analyze(mint="Whatever", cg=DeadCG(),
                                      solana=agent.SolanaClient())
        self.assertEqual(snap.source, "demo")
        self.assertIn("DEMO DATA", note)
        self.assertIn("live fetch failed", note)

    def test_no_real_key_in_repo_files(self):
        root = Path(__file__).resolve().parent.parent
        env_key = os.environ.get("COINGECKO_API_KEY")
        if not env_key:
            self.skipTest("no key in env to check against")
        for path in root.rglob("*"):
            if path.is_file() and path.suffix in {".py", ".md", ".json", ".txt"}:
                self.assertNotIn(env_key, path.read_text(errors="ignore"),
                                 f"key leaked into {path}")


class TestWatchLoop(unittest.TestCase):
    def test_alerts_on_risk_jump(self):
        scores = iter([40.0, 55.0])

        def fake_analyze(mint=None, demo=False):
            snap = agent.load_demo_snapshot()
            verdict = agent.assess(snap)
            verdict.score = next(scores)
            return snap, verdict, "test"

        lines = []
        events = agent.watch(["MintA"], interval_s=0, rounds=2,
                             analyze_fn=fake_analyze,
                             sleep=lambda s: None, out=lines.append)
        self.assertEqual(len(events), 1)
        self.assertTrue(any("ALERT" in line for line in lines))


class TestJsonOutput(unittest.TestCase):
    def test_json_roundtrip(self):
        snap, verdict, note = agent.analyze(demo=True)
        data = json.loads(agent.to_json(snap, verdict, note))
        self.assertEqual(data["snapshot"]["source"], "demo")
        self.assertIn("score", data["verdict"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
