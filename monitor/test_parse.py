import http.client
import json
import unittest
from unittest.mock import patch

from x_profile import (
    ProfileFetchError,
    _counts,
    _opening_quote,
    _text,
    _unescape_js_string,
    extract_payloads,
    fetch_original_posts,
    fetch_profile_html,
    parse_fxtwitter_statuses,
    parse_profile_html,
)


def page_with(payload: dict) -> str:
    import json

    encoded = json.dumps(payload).replace("\\", "\\\\").replace('"', '\\"')
    return f'<script>value:"{encoded}"</script>'


def tweet(post_id: str, username: str, text: str, created_at_ms: int) -> dict:
    return {
        "entry_id": f"tweet-{post_id}",
        "content": {
            "__typename": "TimelineTimelineItem",
            "content": {
                "__typename": "TimelineTweet",
                "tweet_results": {
                    "rest_id": post_id,
                    "result": {
                        "__typename": "Tweet",
                        "rest_id": post_id,
                        "core": {
                            "user_results": {
                                "result": {
                                    "core": {
                                        "name": "Tibo",
                                        "screen_name": username,
                                    }
                                }
                            }
                        },
                        "details": {
                            "full_text": text,
                            "created_at_ms": created_at_ms,
                        },
                        "counts": {
                            "reply_count": 1,
                            "retweet_count": 2,
                            "favorite_count": 3,
                            "quote_count": 4,
                        },
                    },
                },
            },
        },
    }


class ParseTests(unittest.TestCase):
    def test_reads_original_post_and_skips_other_authors(self):
        payload = {
            "data": {
                "user_result_by_screen_name": {
                    "result": {
                        "profile_user_originals_timeline": {
                            "timeline": {
                                "instructions": [
                                    {
                                        "entries": [
                                            tweet(
                                                "111",
                                                "thsottiaux",
                                                "Reset all for everyone &amp; enjoy",
                                                1795481006000,
                                            ),
                                            tweet(
                                                "222",
                                                "OpenAI",
                                                "This quoted author should not be a primary post",
                                                1795480000000,
                                            ),
                                        ]
                                    }
                                ]
                            }
                        }
                    }
                }
            }
        }
        posts = parse_profile_html(page_with(payload), "thsottiaux")
        self.assertEqual([post["id"] for post in posts], ["111"])
        self.assertEqual(posts[0]["text"], "Reset all for everyone & enjoy")
        self.assertIn("x.com/thsottiaux/status/111", posts[0]["url"])
        self.assertEqual(posts[0]["metrics"]["likes"], 3)
        self.assertTrue(posts[0]["created_at_pt"])
        self.assertTrue(posts[0]["created_at_cn"])

    def test_unescape_surrogate_pairs_and_bad_escapes(self):
        rocket = _unescape_js_string(r'"hi \uD83D\uDE80!"', 0)
        self.assertEqual(rocket, "hi \U0001f680!")
        rocket.encode("utf-8")
        lone = _unescape_js_string(r'"bad \uD83D end"', 0)
        self.assertEqual(lone, "bad \ufffd end")
        lone.encode("utf-8")
        with self.assertRaises(ValueError):
            _unescape_js_string(r'"oops \uZZZZ"', 0)

    def test_opening_quote_handles_escaped_backslash(self):
        sample = r'prefix \\"needle'
        needle = sample.index("needle")
        self.assertEqual(_opening_quote(sample, needle), sample.index('"'))

    def test_extract_payloads_trailing_garbage_and_bad_unicode(self):
        payload = {"data": {"user_result_by_screen_name": {"ok": True}}}
        encoded = json.dumps(payload).replace("\\", "\\\\").replace('"', '\\"')
        page = (
            r'<script>bad:"\uZZZZ user_result_by_screen_name"</script>'
            f'<script>ok:"{encoded};trailing"</script>'
        )
        parsed = extract_payloads(page)
        self.assertEqual(len(parsed), 1)
        self.assertTrue(parsed[0]["data"]["user_result_by_screen_name"]["ok"])

    def test_text_and_counts_defend_against_malformed_shapes(self):
        result = {
            "details": {"full_text": "hello"},
            "note_tweet": {"note_tweet_results": "not-a-dict"},
            "counts": {"favorite_count": True, "reply_count": 7},
        }
        self.assertEqual(_text(result), "hello")
        self.assertEqual(_counts(result)["likes"], None)
        self.assertEqual(_counts(result)["replies"], 7)

    def test_fetch_profile_html_handles_unclosed_title_and_transient_errors(self):
        class FakeResp:
            def __init__(self, body: bytes):
                self._body = body

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return self._body

        with patch("x_profile.urllib.request.urlopen", return_value=FakeResp(b"<html><title>Login")):
            with self.assertRaises(ProfileFetchError) as ctx:
                fetch_profile_html("thsottiaux")
            self.assertIn("title=unknown", str(ctx.exception))

        with patch("x_profile.time.sleep"), patch(
            "x_profile.urllib.request.urlopen",
            side_effect=[http.client.IncompleteRead(b"part"), TimeoutError("timed out")],
        ):
            with self.assertRaises(ProfileFetchError) as ctx:
                fetch_profile_html("thsottiaux")
            self.assertIn("network error", str(ctx.exception))

    def test_rejects_invalid_usernames_and_non_numeric_post_ids(self):
        with patch("x_profile.urllib.request.urlopen") as mocked:
            for bad in ("", "../etc/passwd", "user?foo=1", "user\r\nHost:evil", "a/b"):
                with self.assertRaises(ProfileFetchError):
                    fetch_profile_html(bad)
            mocked.assert_not_called()

        bad_id_entry = tweet("111/../../evil", "thsottiaux", "Resetting now", 1795481006000)
        bad_author_entry = tweet("333", "../evil", "Resetting now", 1795481006000)
        payload = {
            "data": {
                "user_result_by_screen_name": {
                    "entries": [bad_id_entry, bad_author_entry],
                }
            }
        }
        posts = parse_profile_html(page_with(payload), "thsottiaux")
        # Non-numeric tweet ID is dropped; untrusted screen_name fails validation so username=None & safe fallback URL used
        self.assertEqual([p["id"] for p in posts], ["333"])
        self.assertIsNone(posts[0]["username"])
        self.assertEqual(posts[0]["url"], "https://x.com/i/status/333")

    def test_parse_fxtwitter_statuses_filters_replies_reposts_and_keeps_self_threads(self):
        payload = {
            "code": 200,
            "results": [
                {
                    "id": "5001",
                    "text": "Resetting Gemini quota &amp; enjoy!",
                    "created_timestamp": 1798152684,
                    "author": {"screen_name": "_mohansolo", "name": "Varun Mohan"},
                    "replies": 10,
                    "reposts": 5,
                    "likes": 99,
                    "quotes": 2,
                    "replying_to": None,
                    "reposted_by": None,
                    "quote": {
                        "id": "4999",
                        "text": "Quoted context",
                        "author": {"screen_name": "antigravity", "name": "Antigravity"},
                    },
                },
                {
                    "id": "5002",
                    "text": "Self thread follow-up",
                    "created_timestamp": 1798152700,
                    "author": {"screen_name": "_mohansolo", "name": "Varun Mohan"},
                    "replying_to": {"screen_name": "_mohansolo", "status": "5001"},
                },
                {
                    "id": "5003",
                    "text": "Reply to someone else",
                    "created_timestamp": 1798152800,
                    "author": {"screen_name": "_mohansolo", "name": "Varun Mohan"},
                    "replying_to": {"screen_name": "someone_else", "status": "111"},
                },
                {
                    "id": "5004",
                    "text": "String reply to someone else",
                    "created_timestamp": 1798152900,
                    "author": {"screen_name": "_mohansolo", "name": "Varun Mohan"},
                    "replying_to": "other_user",
                },
                {
                    "id": "5005",
                    "text": "Retweet should be skipped",
                    "created_timestamp": 1798153000,
                    "author": {"screen_name": "_mohansolo", "name": "Varun Mohan"},
                    "reposted_by": {"screen_name": "_mohansolo"},
                },
                {
                    "id": "bad-id",
                    "text": "Invalid id",
                    "created_timestamp": 1798153100,
                    "author": {"screen_name": "_mohansolo", "name": "Varun Mohan"},
                },
            ],
        }
        posts = parse_fxtwitter_statuses(payload, "_mohansolo")
        self.assertEqual([p["id"] for p in posts], ["5002", "5001"])
        self.assertEqual(posts[1]["text"], "Resetting Gemini quota & enjoy!")
        self.assertEqual(posts[1]["url"], "https://x.com/_mohansolo/status/5001")
        self.assertEqual(posts[1]["quoted"]["username"], "antigravity")
        self.assertEqual(posts[1]["metrics"]["likes"], 99)

    def test_fetch_original_posts_falls_back_to_html_when_fxtwitter_and_atom_fail(self):
        fallback_post = [{"id": "777", "username": "thsottiaux", "text": "Fallback ok"}]
        with (
            patch("x_profile.fetch_fxtwitter_page", side_effect=ProfileFetchError("FxTwitter HTTP 500")),
            patch("x_profile.fetch_tibo_feed", side_effect=ProfileFetchError("HTTP 503")) as feed_mock,
            patch("x_profile.fetch_profile_html", return_value="<html></html>") as html_mock,
            patch("x_profile.parse_profile_html", return_value=fallback_post) as parse_mock,
        ):
            posts = fetch_original_posts("thsottiaux")
        self.assertEqual(posts, fallback_post)
        feed_mock.assert_called_once_with()
        html_mock.assert_called_once_with("thsottiaux")
        parse_mock.assert_called_once_with("<html></html>", "thsottiaux")


if __name__ == "__main__":
    unittest.main()
