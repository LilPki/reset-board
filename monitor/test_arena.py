"""Offline unit tests for monitor/arena_refresh.py."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

MONITOR_DIR = Path(__file__).resolve().parent
if str(MONITOR_DIR) not in sys.path:
    sys.path.insert(0, str(MONITOR_DIR))

import arena_refresh as arena


def _sample_row(
    *,
    rank: int,
    model_name: str,
    org: str = "openai",
    lic: str = "Proprietary",
    rating: float = 1500.0,
    votes: int = 2000,
    pub: str = "2026-12-24",
) -> dict:
    return {
        "row": {
            "rank": rank,
            "model_name": model_name,
            "organization": org,
            "license": lic,
            "rating": rating,
            "rating_lower": rating - 8.2,
            "rating_upper": rating + 8.4,
            "vote_count": votes,
            "category": "overall",
            "leaderboard_publish_date": pub,
        }
    }


class ArenaRefreshTests(unittest.TestCase):
    def test_parse_rows_open_weight_and_org_normalization(self):
        rows = [
            _sample_row(rank=2, model_name="DeepSeek-V4", org="deepseek", lic="MIT", rating=1492.44),
            _sample_row(rank=1, model_name="GPT-6.3 Astra (Max)", org="openai", lic="Proprietary", rating=1547.51),
            _sample_row(rank=3, model_name="Qwen-Next", org="alibaba", lic="Apache 2.0", rating=1480.0),
        ]
        entries, pub = arena.parse_hf_rows(rows)
        self.assertEqual(pub, "2026-12-24")
        self.assertEqual([e["model_name"] for e in entries], ["GPT-6.3 Astra (Max)", "DeepSeek-V4", "Qwen-Next"])
        self.assertFalse(entries[0]["open_weight"])
        self.assertTrue(entries[1]["open_weight"])
        self.assertTrue(entries[2]["open_weight"])
        self.assertEqual(entries[1]["org_name"], "DeepSeek")
        self.assertEqual(entries[2]["org_name"], "Qwen")
        self.assertAlmostEqual(entries[0]["ci_margin"], 8.4, places=1)

    def test_parse_agent_score_rows(self):
        agent_rows = [
            {
                "row": {
                    "rank": 4,
                    "model_name": "Claude Opus 5.6 (High)",
                    "organization": "anthropic",
                    "license": "Proprietary",
                    "score": 0.265004,
                    "score_ci_lower": 0.241,
                    "score_ci_upper": 0.289,
                    "session_count": 14200,
                    "category": "overall",
                    "leaderboard_publish_date": "2026-12-23",
                }
            }
        ]
        entries, pub = arena.parse_hf_rows(agent_rows)
        self.assertEqual(pub, "2026-12-23")
        self.assertEqual(entries[0]["model_name"], "Claude Opus 5.6 (High)")
        self.assertEqual(entries[0]["rating"], 26.5)
        self.assertEqual(entries[0]["ci_margin"], 2.4)
        self.assertEqual(entries[0]["votes"], 14200)

    def test_clean_model_display_name_and_org_display(self):
        self.assertEqual(arena.clean_model_display_name("DeepSeek-V4.1-Flash-20261214 (Max)"), "DeepSeek-V4.1-Flash (Max)")
        self.assertEqual(arena.clean_model_display_name("Claude Opus 4.5 (High, 32K, 20251101)"), "Claude Opus 4.5 (High, 32K)")
        self.assertEqual(arena.clean_model_display_name("Qwen3.8-Max (0902)"), "Qwen3.8-Max")
        self.assertEqual(arena.clean_model_display_name("Seed-2.2-turbo"), "Seed-2.2-Turbo")
        self.assertEqual(arena.normalize_org("microsoft-ai"), ("microsoft-ai", "Microsoft AI"))

    def test_compute_highlights_deduplicates_top_cards(self):
        entries = [
            {"rank": 1, "model_name": "GPT-6.3 Astra (Max)", "org_id": "openai", "org_name": "OpenAI", "icon": "avatars/OpenAI.jpg", "rating": 1547.5, "ci_margin": 9.9, "open_weight": False, "license": "Proprietary", "rank_delta": 0, "is_new": False},
            {"rank": 2, "model_name": "Gemini 4 Carbon (High)", "org_id": "google", "org_name": "Google", "icon": "avatars/GoogleDeepMind.jpg", "rating": 1539.1, "ci_margin": 6.4, "open_weight": False, "license": "Proprietary", "rank_delta": 0, "is_new": False},
            {"rank": 7, "model_name": "Muse Wonder (Max)", "org_id": "meta", "org_name": "Meta", "icon": "avatars/AIatMeta.png", "rating": 1506.7, "ci_margin": 5.1, "open_weight": False, "license": "Proprietary", "rank_delta": 2, "is_new": False},
            {"rank": 15, "model_name": "MiMo-V2.6-Pro", "org_id": "xiaomi", "org_name": "Xiaomi", "icon": "avatars/Xiaomi.jpg", "rating": 1492.4, "ci_margin": 9.5, "open_weight": True, "license": "MIT", "rank_delta": 1, "is_new": False},
        ]
        cats = [
            {"id": "overall", "entries": entries},
            {"id": "coding", "entries": entries},
            {"id": "vision", "entries": entries},
        ]
        hi = arena.compute_highlights(cats)
        names = [hi[k]["model_name"] for k in ("overall_top", "challenger_top", "open_weight_top", "mover_top")]
        self.assertEqual(len(set(names)), 4)
        self.assertEqual(hi["challenger_top"]["role"], "runner_up")
        self.assertAlmostEqual(hi["challenger_top"]["gap_to_top"], -8.4, places=1)
        self.assertEqual(hi["mover_top"]["model_name"], "Muse Wonder (Max)")
        self.assertEqual(hi["mover_top"]["role"], "top_climber")

    def test_apply_rank_deltas_and_new_entries(self):
        history = {"version": 1, "categories": {}}
        prev_entries, _ = arena.parse_hf_rows(
            [
                _sample_row(rank=1, model_name="Model A", rating=1510.0, pub="2026-12-20"),
                _sample_row(rank=2, model_name="Model B", rating=1500.0, pub="2026-12-20"),
            ]
        )
        arena.record_history_snapshot(history, "overall", "2026-12-20", prev_entries)

        curr_entries, _ = arena.parse_hf_rows(
            [
                _sample_row(rank=1, model_name="Model B", rating=1520.5, pub="2026-12-24"),
                _sample_row(rank=2, model_name="Model C", rating=1515.0, pub="2026-12-24"),
                _sample_row(rank=3, model_name="Model A", rating=1508.0, pub="2026-12-24"),
            ]
        )
        compared_to = arena.apply_rank_deltas(curr_entries, history, "overall", "2026-12-24")
        self.assertEqual(compared_to, "2026-12-20")
        by_name = {e["model_name"]: e for e in curr_entries}
        self.assertEqual(by_name["Model B"]["rank_delta"], 1)
        self.assertEqual(by_name["Model B"]["rating_delta"], 20.5)
        self.assertFalse(by_name["Model B"]["is_new"])
        self.assertTrue(by_name["Model C"]["is_new"])
        self.assertIsNone(by_name["Model C"]["rank_delta"])
        self.assertEqual(by_name["Model A"]["rank_delta"], -2)
        self.assertEqual(by_name["Model A"]["rating_delta"], -2.0)

    def test_refresh_offline_and_network_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "data").mkdir()
            (root / "web" / "avatars").mkdir(parents=True)
            (root / "web" / "avatars" / "OpenAI.jpg").write_bytes(b"\xff\xd8\xff\xe0" + b"0" * 20)

            now = datetime(2026, 12, 27, 7, 0, tzinfo=timezone.utc)
            sample_entries, _ = arena.parse_hf_rows(
                [
                    _sample_row(rank=1, model_name="GPT-6.3 Astra (Max)", org="openai", lic="Proprietary", rating=1547.5),
                    _sample_row(rank=2, model_name="DeepSeek-V4", org="deepseek", lic="MIT", rating=1498.2),
                ]
            )
            with (
                patch.object(arena, "fetch_dataset_meta", return_value={"last_modified": "2026-12-25T04:03:00Z", "sha": "abc"}),
                patch.object(arena, "fetch_category_latest", return_value=(sample_entries, "2026-12-24", 400)),
                patch.object(arena, "fetch_previous_publish_date", return_value="2026-12-20"),
                patch.object(
                    arena,
                    "fetch_category_snapshot_for_date",
                    return_value=[
                        {**sample_entries[0], "rank": 2, "rating": 1540.0},
                        {**sample_entries[1], "rank": 1, "rating": 1500.0},
                    ],
                ),
                patch.object(arena, "_download_avatar", return_value=None),
            ):
                res = arena.refresh_arena(root=root, force=True, now=now)

            self.assertEqual(res["status"], "refreshed")
            self.assertEqual(res["publish_date"], "2026-12-24")
            out = json.loads((root / "web" / "arena.json").read_text(encoding="utf-8"))
            self.assertEqual(out["highlights"]["overall_top"]["model_name"], "GPT-6.3 Astra (Max)")
            self.assertEqual(out["highlights"]["overall_top"]["icon"], "avatars/OpenAI.jpg")
            self.assertEqual(out["highlights"]["overall_top"]["rank_delta"], 1)
            self.assertEqual(out["highlights"]["open_weight_top"]["model_name"], "DeepSeek-V4")

            # Within freshness window, uses cache without network calls.
            with patch.object(arena, "fetch_category_latest", side_effect=AssertionError("should use cache")):
                cached_res = arena.refresh_arena(root=root, max_age_hours=6.0, now=now + timedelta(hours=1))
            self.assertEqual(cached_res["status"], "cached")

            # Offline mode works deterministically.
            offline_res = arena.refresh_arena(root=root, offline=True, now=now + timedelta(hours=12))
            self.assertEqual(offline_res["status"], "cached")

            # Network failure degrades gracefully to stale fallback.
            with (
                patch.object(arena, "fetch_dataset_meta", return_value={"last_modified": None, "sha": None}),
                patch.object(arena, "fetch_category_latest", side_effect=arena.ArenaFetchError("timeout")),
            ):
                fb = arena.refresh_arena(root=root, force=True, now=now + timedelta(hours=12))
            self.assertEqual(fb["status"], "fallback")
            self.assertTrue(fb["stale"])
            stale_out = json.loads((root / "web" / "arena.json").read_text(encoding="utf-8"))
            self.assertTrue(stale_out["stale"])
            self.assertIn("timeout", stale_out["error"])


if __name__ == "__main__":
    unittest.main()
