"""Offline coverage of the Tibo Reset feed and FxTwitter fallback chain."""

import io
import unittest
from urllib.error import HTTPError
from unittest.mock import patch

from x_profile import ProfileFetchError, fetch_original_posts, parse_tibo_feed


def feed(*entries):
    return ('<feed xmlns="http://www.w3.org/2005/Atom">' + "".join(entries) + "</feed>").encode()


# Mirrors the live /r/ tracker URL, rel="via" original and truncated display title.
ANNOUNCEMENT = """
<entry>
  <id>https://tiboreset.com/r/2136595292728484104</id>
  <title>[Reset talk] Second reset…</title>
  <link rel="alternate" href="https://tiboreset.com/r/2136595292728484104"/>
  <link rel="via" href="https://x.com/thsottiaux/status/2136595292728484104"/>
  <published>2026-12-25T22:49:48Z</published>
  <updated>2026-12-26T00:49:48Z</updated>
  <summary>Second reset landing tomorrow by 4pm PST. Enjoy &amp; play! 🎄</summary>
</entry>
"""


class TiboFeedTests(unittest.TestCase):
    def test_uses_original_url_summary_and_published_time(self):
        older = """<entry>
          <link href="https://twitter.com/ThSottiaux/status/123?s=20"/>
          <updated>2026-12-25T17:00:00-05:00</updated>
          <title>First reset today</title>
        </entry>"""
        posts = parse_tibo_feed(feed(older, ANNOUNCEMENT, ANNOUNCEMENT))
        self.assertEqual([p["id"] for p in posts], ["2136595292728484104", "123"])
        first, second = posts
        self.assertEqual(first["username"], "thsottiaux")
        self.assertEqual(first["source"], "tiboreset")
        self.assertEqual(first["url"], "https://x.com/thsottiaux/status/2136595292728484104")
        self.assertEqual(first["title"], "[Reset talk] Second reset…")
        self.assertEqual(first["text"], "Second reset landing tomorrow by 4pm PST. Enjoy & play! 🎄")
        self.assertEqual(first["created_at"], "2026-12-25T22:49:48+00:00")
        self.assertEqual(first["created_at_pt"], "2026-12-25 14:49 PST")
        self.assertEqual(first["created_at_cn"], "2026-12-26 06:49 CST")
        self.assertIsNone(first["metrics"]["likes"])
        self.assertIsNone(first["quoted"])
        self.assertEqual(second["text"], "First reset today")
        self.assertEqual(second["url"], "https://x.com/thsottiaux/status/123")
        self.assertEqual(second["created_at"], "2026-12-25T22:00:00+00:00")

    def test_skips_tracker_notes_spoofed_links_and_invalid_entries(self):
        entries = [
            ANNOUNCEMENT.replace('rel="via"', 'rel="self"'),
            ANNOUNCEMENT.replace("x.com/thsottiaux", "x.com/another"),
            ANNOUNCEMENT.replace("x.com/thsottiaux", "x.com.example/thsottiaux"),
            ANNOUNCEMENT.replace("/status/2136595292728484104", "/status/123/../../bad"),
            ANNOUNCEMENT.replace("2026-12-25T22:49:48Z", "bad date"),
            ANNOUNCEMENT.replace("2026-12-25T22:49:48Z", "2026-12-25T22:49:48"),
        ]
        self.assertEqual(parse_tibo_feed(feed(*entries)), [])
        self.assertEqual(len(parse_tibo_feed(feed(*entries, ANNOUNCEMENT))), 1)

    def test_repeated_http_500_uses_atom_before_html(self):
        failures = [HTTPError("fx", 500, "server error", {}, None) for _ in range(3)]
        responses = [*failures, io.BytesIO(feed(ANNOUNCEMENT))]
        with (
            patch("x_profile.time.sleep"),
            patch("x_profile.urllib.request.urlopen", side_effect=responses) as open_url,
            patch("x_profile.fetch_profile_html") as html,
        ):
            posts = fetch_original_posts("ThSottiaux")
        self.assertEqual(posts[0]["id"], "2136595292728484104")
        self.assertEqual(open_url.call_args.args[0].full_url, "https://tiboreset.com/feed.xml")
        html.assert_not_called()

    def test_empty_or_malformed_fx_results_use_atom_for_tibo_only(self):
        for payload in ({"results": []}, {"results": [{"id": "abc"}]}, {"results": None}):
            with (
                self.subTest(payload=payload),
                patch("x_profile.fetch_fxtwitter_page", return_value=payload),
                patch("x_profile.fetch_tibo_feed", return_value=feed(ANNOUNCEMENT)),
                patch("x_profile.fetch_profile_html") as html,
            ):
                self.assertEqual(fetch_original_posts("thsottiaux")[0]["source"], "tiboreset")
                html.assert_not_called()

    def test_healthy_fx_and_unrelated_profiles_never_use_atom(self):
        ok = {"results": [{"id": "1", "text": "hello"}]}
        with (
            patch("x_profile.fetch_fxtwitter_page", side_effect=[ok, {"results": []}, TimeoutError()]),
            patch("x_profile.fetch_tibo_feed") as atom,
            patch("x_profile.fetch_profile_html", return_value="") as html,
        ):
            self.assertEqual(fetch_original_posts("thsottiaux")[0]["id"], "1")
            self.assertEqual(fetch_original_posts("OpenAI"), [])
            self.assertEqual(fetch_original_posts("OpenAI"), [])
            html.assert_called_once_with("OpenAI")
            atom.assert_not_called()

    def test_failed_sources_preserve_diagnostics(self):
        for raw in (b"<feed>", b"<html/>", b"<!DOCTYPE feed><feed/>", b"\x80", feed()):
            with (
                self.subTest(raw=raw),
                patch("x_profile.fetch_fxtwitter_page", side_effect=ProfileFetchError("FxTwitter HTTP 500")),
                patch("x_profile.fetch_tibo_feed", return_value=raw),
                patch("x_profile.fetch_profile_html", return_value=""),
            ):
                with self.assertRaisesRegex(ProfileFetchError, "FxTwitter HTTP 500.*Atom.*HTML"):
                    fetch_original_posts("thsottiaux")


if __name__ == "__main__":
    unittest.main()
