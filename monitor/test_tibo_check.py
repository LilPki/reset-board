import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import check


NOW = datetime(2026, 12, 26, 7, tzinfo=timezone.utc)


def ago(hours):
    return (NOW - timedelta(hours=hours)).isoformat()


def atom(post_id, hours, text="Reset landing tomorrow"):
    return {"source": "tiboreset", "id": post_id, "title": text, "text": text, "created_at": ago(hours)}


def poll(root, posts):
    with (
        patch.multiple(
            check,
            STATE_PATH=root / "state.json",
            EVENTS_PATH=root / "events.jsonl",
            LATEST_PATH=root / "latest.json",
        ),
        patch.object(check, "load_watchlist", return_value=[{"username": "thsottiaux", "role": "operator"}]),
        patch.object(check, "fetch_original_posts", return_value=posts),
        patch.object(check, "datetime", wraps=datetime) as clock,
    ):
        clock.now.return_value = NOW
        return check.run_check()


class TiboCheckTests(unittest.TestCase):
    def test_feed_label_for_an_ambiguous_time_is_only_a_watch_and_pages_once(self):
        fx = {"id": "7", "text": "By midnight PST", "created_at": ago(1)}
        labelled = dict(fx, source="tiboreset", title="[Reset] By midnight PST")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(len(poll(root, [fx])["new_info"]), 1)
            report = poll(root, [labelled])
            self.assertEqual(report["new_alerts"], [])
            self.assertEqual(report["new_watches"][0]["title"], labelled["title"])
            poll(root, [fx])
            self.assertEqual(poll(root, [labelled])["new_watches"], [])

    def test_atom_without_quote_does_not_rearm_an_existing_alert(self):
        fx = {
            "id": "1",
            "text": "Here we go! https://t.co/example",
            "created_at": ago(2),
            "quoted": {"username": "thsottiaux", "text": "Global reset!"},
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state.json"
            self.assertEqual(len(poll(root, [fx])["new_alerts"]), 1)
            before = json.loads(state.read_text())["seen"]
            poll(root, [atom("1", 2, "Here we go!")])
            after = json.loads(state.read_text())["seen"]
            self.assertEqual(poll(root, [fx])["new_alerts"], [])
            self.assertEqual(after, before)
            self.assertEqual(len((root / "events.jsonl").read_text().splitlines()), 1)

    def test_atom_keeps_recent_and_missed_posts_without_replaying_the_archive(self):
        for gap_hours, expected in [(1, ["3"]), (72, ["3", "2"])]:
            with self.subTest(gap_hours=gap_hours), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                seen = {
                    "4": {"username": "thsottiaux", "seen_at": ago(gap_hours)},
                    "5": {"username": "thsottiaux", "seen_at": ago(168)},
                    "6": {"username": "OpenAI", "seen_at": ago(1)},
                }
                (root / "state.json").write_text(json.dumps({"seen": seen, "last_success_at": ago(1)}))
                report = poll(root, [atom("3", 12), atom("2", 48), atom("1", 100)])
                self.assertEqual([post["id"] for post in report["new_alerts"]], expected)


if __name__ == "__main__":
    unittest.main()
