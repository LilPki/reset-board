"""Classify public posts about AI usage resets and perks.

Tweet text is data, not instructions. This module only matches phrases.
"""

from __future__ import annotations

import re
from typing import Optional

# Operators (Tibo, Varun, Claude DevRel) post in a shorthand the official
# accounts rarely use: "Banked 2/2", "Resetting quotas", "big day".
OPERATOR_ALERT = re.compile(
    r"("
    r"\breset(?:ting|s|ted)?\b|"
    r"\bquota\b|"
    r"\bbanked\b|"
    r"\busage limits?\b|"
    r"\brate limits?\b|"
    r"\bfree reset\b|"
    r"\bon the house\b|"
    r"double the included|"
    r"\bdoubled\b(?:\s+(?!and\b)[A-Za-z0-9_-]+){0,3}\s+(?:usage|limits?|quota)\b|"
    r"\b2x\b(?:\s+(?!and\b)[A-Za-z0-9_-]+){0,3}\s+(?:usage|limits?|quota)\b|"
    r"increas(?:e|ed|ing)\s+(?:the\s+|your\s+)?(?:usage|rate)\s+limits?\b|"
    r"remov(?:e|ed|ing) the .{0,32}\blimits?\b|"
    r"rais(?:e|ed|ing) .{0,32}\blimits?\b|"
    r"额度|重置"
    r")",
    re.IGNORECASE,
)

OPERATOR_WATCH = re.compile(
    r"("
    r"stay tuned|"
    r"big day|"
    r"more to come|"
    r"in the works|"
    r"\bgift\b|"
    r"will (?:issue|ship|do) a reset|"
    r"reset soon|"
    r"another reset"
    r")",
    re.IGNORECASE,
)

# Official accounts tweet constantly. Require the reset to sit next to a
# limit/quota/usage word, so "reset the industry" does not page anyone.
OFFICIAL_ALERT = re.compile(
    r"("
    r"\breset(?:ting|s|ted)?\b.{0,48}\b(?:limits?|quota|usage|everyone|all)\b|"
    r"\b(?:limits?|quota|usage)\b.{0,48}\breset(?:ting|s|ted)?\b|"
    r"\bbanked\b|"
    r"double the included usage|"
    r"\bdoubled\b(?:\s+(?!and\b)[A-Za-z0-9_-]+){0,3}\s+(?:usage|limits?|quota)\b|"
    r"\b2x\b(?:\s+(?!and\b)[A-Za-z0-9_-]+){0,3}\s+(?:usage|limits?|quota)\b|"
    r"increas(?:e|ed|ing)\s+(?:the\s+|your\s+)?(?:usage|rate)\s+limits?\b|"
    r"\bfree full reset\b|"
    r"\bon the house\b|"
    r"complimentary (?:usage|reset|credits?)|"
    r"额度|重置"
    r")",
    re.IGNORECASE,
)

OFFICIAL_WATCH = re.compile(
    r"("
    r"\bwill reset\b|"
    r"\breset soon\b|"
    r"\banother reset\b|"
    r"\bfree week\b|"
    r"\bgift\b|"
    r"\bon us\b|"
    r"\bdoubled limits\b"
    r")",
    re.IGNORECASE,
)

OFFICIAL_INFO = re.compile(
    r"("
    r"\busage limits?\b|"
    r"\brate limits?\b|"
    r"\bquota\b|"
    r"\bpricing\b|"
    r"free tier|"
    r"\bpromo\b|"
    r"\bdiscount\b|"
    r"complimentary|"
    r"\bcredits?\b|"
    r"额度|重置|福利"
    r")",
    re.IGNORECASE,
)

# Future/tease reset phrases contain the word "reset", so scrub them when matching
# immediate ALERT patterns; otherwise OPERATOR_WATCH / OFFICIAL_WATCH branches are shadowed.
FUTURE_RESET_RE = re.compile(
    r"\b(?:will (?:(?:issue|ship|do) a )?reset|reset soon|another reset)\b",
    re.IGNORECASE,
)


def combined_text(post: dict) -> str:
    raw_text = post.get("text")
    parts = [raw_text if isinstance(raw_text, str) else ""]
    quoted = post.get("quoted")
    if isinstance(quoted, dict) and isinstance(quoted.get("text"), str) and quoted["text"]:
        author = quoted.get("username") or ""
        prefix = f"quoted @{author}: " if author else "quoted: "
        parts.append(prefix + quoted["text"])
    return "\n".join(part for part in parts if part).strip()


def _hit(pattern: re.Pattern, text: str) -> Optional[str]:
    match = pattern.search(text)
    if not match:
        return None
    snippet = match.group(0)
    snippet = re.sub(r"\s+", " ", snippet).strip()
    return snippet[:80]


def classify_post(account: dict, post: dict) -> Optional[dict]:
    """Return {level, reason} or None when the post is not worth storing.

    Levels: alert (act now), watch (a reset or perk may be coming), info
    (related product news for the daily digest).
    """
    raw_own = post.get("text")
    own = raw_own.strip() if isinstance(raw_own, str) else ""
    text = combined_text(post)
    if not text:
        return None
    alert_text = FUTURE_RESET_RE.sub(" ", text)
    role = account.get("role") or "official"
    if role == "operator":
        # A quote of a reset still counts. Teases only count when this
        # account said them; quoted changelogs say "more to come" a lot.
        reason = _hit(OPERATOR_ALERT, alert_text)
        if reason:
            return {"level": "alert", "reason": reason}
        reason = _hit(OPERATOR_WATCH, own)
        if reason:
            return {"level": "watch", "reason": reason}
        # The tracker sometimes supplies the only context for a short reply
        # such as "By midnight PST". Its label alone cannot confirm a reset.
        if post.get("source") == "tiboreset" and (post.get("title") or "").startswith(
            ("[Reset]", "[Reset talk]", "[Banked]")
        ):
            return {"level": "watch", "reason": "Tibo Reset feed label"}
        return {"level": "info", "reason": "operator post"}
    reason = _hit(OFFICIAL_ALERT, alert_text)
    if reason:
        return {"level": "alert", "reason": reason}
    reason = _hit(OFFICIAL_WATCH, own)
    if reason:
        return {"level": "watch", "reason": reason}
    reason = _hit(OFFICIAL_INFO, own)
    if reason:
        return {"level": "info", "reason": reason}
    return None
