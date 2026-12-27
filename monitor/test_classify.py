import unittest

from classify import classify_post


def account(role: str) -> dict:
    return {"username": "someone", "role": role}


def post(text: str, quoted: str | None = None) -> dict:
    payload = {"text": text}
    if quoted is not None:
        payload["quoted"] = {"username": "OpenAI", "text": quoted}
    return payload


class ClassifyTests(unittest.TestCase):
    def test_operator_reset_is_alert(self):
        verdict = classify_post(
            account("operator"),
            post("Resetting Gemini quotas for everyone on Antigravity"),
        )
        self.assertEqual(verdict["level"], "alert")

    def test_operator_banked_shorthand_is_alert(self):
        verdict = classify_post(account("operator"), post("Day 28/ Banked 2/2"))
        self.assertEqual(verdict["level"], "alert")

    def test_operator_tease_is_watch(self):
        verdict = classify_post(
            account("operator"),
            post("Today will be a big day for Antigravity users"),
        )
        self.assertEqual(verdict["level"], "watch")

    def test_operator_product_note_is_info(self):
        verdict = classify_post(
            account("operator"),
            post("Antigravity now has checklists for long running tasks"),
        )
        self.assertEqual(verdict["level"], "info")

    def test_official_usage_reset_is_alert(self):
        verdict = classify_post(
            account("official"),
            post("We've reset usage limits for all Grok Bot users. Enjoy!"),
        )
        self.assertEqual(verdict["level"], "alert")

    def test_official_unrelated_reset_is_not_alert(self):
        verdict = classify_post(
            account("official"),
            post("Time to reset the industry and build again"),
        )
        self.assertIsNone(verdict)

    def test_official_double_usage_is_alert(self):
        verdict = classify_post(
            account("official"),
            post("New workspaces get double the included usage through Dec 31."),
        )
        self.assertEqual(verdict["level"], "alert")

    def test_quoted_reset_counts(self):
        verdict = classify_post(
            account("operator"),
            post("One more thing about the buckets", quoted="Resetting Gemini quotas for everyone"),
        )
        self.assertEqual(verdict["level"], "alert")

    def test_preset_does_not_match_reset(self):
        verdict = classify_post(account("official"), post("A new preset for the editor"))
        self.assertIsNone(verdict)

    def test_watch_phrase_in_quote_only_is_info(self):
        verdict = classify_post(
            account("operator"),
            post("How is the desktop app feeling?", quoted="more to come next week"),
        )
        self.assertEqual(verdict["level"], "info")

    def test_pushing_the_limits_is_not_quota_news(self):
        verdict = classify_post(
            account("official"),
            post("Builders are pushing the limits in 3D"),
        )
        self.assertIsNone(verdict)

    def test_removing_session_limit_is_alert(self):
        verdict = classify_post(
            account("operator"),
            post("We're removing the 5-hour limit for verified Ultra accounts."),
        )
        self.assertEqual(verdict["level"], "alert")

    def test_official_on_us_word_boundaries(self):
        for text in (
            "Great adoption from production users this quarter.",
            "Lower latency for session usage across all regions.",
            "Built for Python users shipping fast.",
        ):
            self.assertIsNone(classify_post(account("official"), post(text)), text)
        verdict = classify_post(account("official"), post("This extra week is on us."))
        self.assertEqual(verdict["level"], "watch")

    def test_operator_past_tense_limit_changes(self):
        self.assertEqual(
            classify_post(account("operator"), post("We removed the 5-hour limit for Pro."))["level"],
            "alert",
        )
        self.assertEqual(
            classify_post(account("operator"), post("Just raised your weekly limits."))["level"],
            "alert",
        )

    def test_malformed_post_fields_do_not_crash(self):
        self.assertIsNone(classify_post(account("official"), {"text": None, "quoted": "bad"}))
        self.assertIsNone(classify_post(account("operator"), {"text": 123, "quoted": {"text": None}}))

    def test_operator_future_reset_watch_phrases_not_shadowed(self):
        for phrase in (
            "We will issue a reset once deployment finishes.",
            "We will ship a reset later tonight.",
            "Reset soon!",
            "Thinking about another reset this weekend.",
        ):
            verdict = classify_post(account("operator"), post(phrase))
            self.assertEqual(verdict["level"], "watch", phrase)
        mixed = classify_post(
            account("operator"),
            post("Resetting quotas now! Stay tuned for another reset soon."),
        )
        self.assertEqual(mixed["level"], "alert")

    def test_official_future_reset_watch_phrases_not_shadowed(self):
        for phrase in (
            "We will reset usage limits after maintenance.",
            "Reset soon for everyone!",
            "Another reset for all Pro users coming up.",
        ):
            verdict = classify_post(account("official"), post(phrase))
            self.assertEqual(verdict["level"], "watch", phrase)
        mixed = classify_post(
            account("official"),
            post("We have reset usage limits now — another reset coming next month."),
        )
        self.assertEqual(mixed["level"], "alert")

    def test_2x_usage_and_increasing_limits_match_without_subs_false_positive(self):
        self.assertEqual(
            classify_post(
                account("operator"),
                post("Happy holidays! We're giving you up to 2x usage until Jan 3, 4pm PT"),
            )["level"],
            "alert",
        )
        self.assertEqual(
            classify_post(
                account("official"),
                post("For the holidays, we're increasing usage limits up to 2x on eligible paid plans."),
            )["level"],
            "alert",
        )
        self.assertEqual(
            classify_post(
                account("official"),
                post("We've doubled weekly limits for all users through January 4."),
            )["level"],
            "alert",
        )
        quoted_subs = classify_post(
            account("operator"),
            post(
                "Very grateful to our new users!",
                quoted="Google AI Ultra paid subs have more than doubled and Gemini app usage is at all time highs.",
            ),
        )
        self.assertEqual(quoted_subs["level"], "info")


if __name__ == "__main__":
    unittest.main()
