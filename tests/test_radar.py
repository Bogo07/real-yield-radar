import json
import tempfile
import unittest
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import radar  # noqa: E402


class TestRealYieldRadar(unittest.TestCase):
    def test_filters_out_empty_apy_and_low_tvl(self) -> None:
        pools = [
            {
                "pool": "good-1",
                "project": "aave-v3",
                "chain": "Ethereum",
                "symbol": "USDC",
                "tvlUsd": 50_000_000,
                "apyBase": 4.5,
                "apyReward": 0.5,
                "apy": 5.0,
                "ilRisk": "no",
                "stablecoin": True,
            },
            {
                "pool": "bad-inflation",
                "project": "junk-farm",
                "chain": "Arbitrum",
                "symbol": "JUNK",
                "tvlUsd": 50_000_000,
                "apyBase": 0.5,
                "apyReward": 90.0,
                "apy": 90.5,
                "ilRisk": "no",
                "stablecoin": False,
            },
            {
                "pool": "bad-low-tvl",
                "project": "tiny-pool",
                "chain": "Base",
                "symbol": "USDC",
                "tvlUsd": 500_000,
                "apyBase": 5.0,
                "apyReward": 0.0,
                "apy": 5.0,
                "ilRisk": "no",
                "stablecoin": True,
            },
        ]
        filters = {
            "min_tvl_usd": 10_000_000,
            "min_apy_pct": 1.5,
            "max_apy_pct": 35.0,
            "min_base_share_ratio": 0.65,
            "allowed_il_risk": ["no"],
            "top_n": 10,
        }
        filtered = radar.filter_opportunities(pools, filters)
        self.assertEqual(len(filtered), 1)
        self.assertEqual(filtered[0]["pool_id"], "good-1")
        self.assertEqual(filtered[0]["base_share_pct"], 90.0)

    def test_offline_pipeline_generates_artifacts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cfg = (ROOT / "config.json").read_text(encoding="utf-8")
            (tmp_path / "config.json").write_text(cfg, encoding="utf-8")
            result = radar.run_pipeline(tmp_path, offline_sample=True, send_telegram=False)
            self.assertEqual(result["count"], 3)
            self.assertTrue((tmp_path / "dist" / "index.html").exists())
            self.assertTrue((tmp_path / "dist" / "feed.xml").exists())
            self.assertTrue((tmp_path / "dist" / "data" / "weekly_report.csv").exists())
            data = json.loads(
                (tmp_path / "dist" / "data" / "opportunities.json").read_text(encoding="utf-8")
            )
            self.assertEqual(data["count"], 3)


if __name__ == "__main__":
    unittest.main()
