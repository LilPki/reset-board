"""Read recent original posts from a public X profile.

Try FxTwitter first, then the Tibo Reset Atom feed for @thsottiaux, then
logged-out X profile HTML. Does not log in, post, or use private endpoints.
Post text is returned as data.
"""

from __future__ import annotations

import email.utils
import html
import http.client
import json
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import Optional
from zoneinfo import ZoneInfo

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36"
)
VALID_USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{1,30}$")
TRANSIENT_HTTP_CODES = {429, 500, 502, 503, 504}
TIBO_FEED_URL = "https://tiboreset.com/feed.xml"
ATOM = "{http://www.w3.org/2005/Atom}"
TIBO_STATUS = re.compile(
    r"https?://(?:www\.)?(?:x|twitter)\.com/thsottiaux/status/([0-9]{1,20})/?(?:[?#].*)?",
    re.IGNORECASE,
)

try:
    PT = ZoneInfo("America/Los_Angeles")
    CN = ZoneInfo("Asia/Shanghai")
except Exception:  # pragma: no cover - tzdata missing
    PT = timezone.utc
    CN = timezone.utc


class ProfileFetchError(RuntimeError):
    pass


def _unescape_js_string(source: str, quote_index: int) -> str:
    if quote_index < 0 or quote_index >= len(source) or source[quote_index] != '"':
        raise ValueError("expected a JS string opening quote")
    out: list[str] = []
    escaped = False
    index = quote_index + 1
    while index < len(source):
        char = source[index]
        if escaped:
            if char == "u" and index + 4 < len(source):
                hex_part = source[index + 1 : index + 5]
                try:
                    code = int(hex_part, 16)
                except ValueError as exc:
                    raise ValueError(f"invalid unicode escape \\u{hex_part}") from exc
                if 0xD800 <= code <= 0xDBFF and index + 10 < len(source) and source[index + 5 : index + 7] == "\\u":
                    low_hex = source[index + 7 : index + 11]
                    try:
                        low = int(low_hex, 16)
                    except ValueError:
                        low = -1
                    if 0xDC00 <= low <= 0xDFFF:
                        combined = 0x10000 + ((code - 0xD800) << 10) + (low - 0xDC00)
                        out.append(chr(combined))
                        index += 11
                        escaped = False
                        continue
                if 0xD800 <= code <= 0xDFFF:
                    out.append("\ufffd")
                else:
                    out.append(chr(code))
                index += 5
                escaped = False
                continue
            out.append(
                {
                    "n": "\n",
                    "t": "\t",
                    "r": "\r",
                    '"': '"',
                    "\\": "\\",
                    "/": "/",
                    "b": "\b",
                    "f": "\f",
                }.get(char, char)
            )
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == '"':
            return "".join(out)
        else:
            out.append(char)
        index += 1
    raise ValueError("unterminated JS string")


def _opening_quote(source: str, needle_at: int) -> int:
    quote = source.rfind('"', 0, needle_at)
    while quote >= 0:
        backslashes = 0
        pos = quote - 1
        while pos >= 0 and source[pos] == "\\":
            backslashes += 1
            pos -= 1
        if backslashes % 2 == 0:
            return quote
        quote = source.rfind('"', 0, quote)
    return -1


def extract_payloads(page: str) -> list[dict]:
    payloads: list[dict] = []
    seen_quotes: set[int] = set()
    needle = "user_result_by_screen_name"
    start = 0
    while True:
        found = page.find(needle, start)
        if found < 0:
            break
        start = found + len(needle)
        quote = _opening_quote(page, found)
        if quote < 0 or quote in seen_quotes:
            continue
        seen_quotes.add(quote)
        try:
            decoded = _unescape_js_string(page, quote)
        except ValueError:
            continue
        body = decoded[decoded.find("{") :] if "{" in decoded else decoded
        try:
            payload, _ = json.JSONDecoder().raw_decode(body)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            payloads.append(payload)
    return payloads


def _unwrap_tweet(result: Optional[dict]) -> Optional[dict]:
    if not isinstance(result, dict):
        return None
    if result.get("__typename") == "TweetWithVisibilityResults" and isinstance(
        result.get("tweet"), dict
    ):
        return result["tweet"]
    if result.get("__typename") in {"Tweet", "NoteTweet"} or "details" in result:
        return result
    return None


def _screen_name(result: dict) -> Optional[str]:
    try:
        return result["core"]["user_results"]["result"]["core"]["screen_name"]
    except (KeyError, TypeError):
        return None


def _display_name(result: dict) -> Optional[str]:
    try:
        return result["core"]["user_results"]["result"]["core"]["name"]
    except (KeyError, TypeError):
        return None


def _text(result: dict) -> str:
    details = result.get("details") if isinstance(result.get("details"), dict) else {}
    short = details.get("full_text") or ""
    note = result.get("note_tweet") if isinstance(result.get("note_tweet"), dict) else {}
    note_results = note.get("note_tweet_results") if isinstance(note.get("note_tweet_results"), dict) else {}
    note_result = note_results.get("result")
    long = note_result.get("text") if isinstance(note_result, dict) else None
    text = long if isinstance(long, str) and len(long) > len(short) else short
    return html.unescape(text).strip()


def _created_at(result: dict) -> Optional[datetime]:
    details = result.get("details") if isinstance(result.get("details"), dict) else {}
    raw = details.get("created_at_ms")
    if raw is None:
        return None
    try:
        return datetime.fromtimestamp(int(raw) / 1000, tz=timezone.utc)
    except (TypeError, ValueError, OSError):
        return None


def _counts(result: dict) -> dict:
    counts = result.get("counts") if isinstance(result.get("counts"), dict) else {}

    def num(key: str) -> Optional[int]:
        value = counts.get(key)
        return int(value) if isinstance(value, int) and not isinstance(value, bool) else None

    return {
        "replies": num("reply_count"),
        "reposts": num("retweet_count"),
        "likes": num("favorite_count"),
        "quotes": num("quote_count"),
    }


def _quoted(result: dict) -> Optional[dict]:
    quoted = result.get("quoted_tweet_results")
    if not isinstance(quoted, dict):
        return None
    inner = _unwrap_tweet(quoted.get("result"))
    if not inner:
        return None
    username = _screen_name(inner)
    safe_user = username if (username and VALID_USERNAME_RE.match(username)) else None
    post_id = str(inner.get("rest_id") or quoted.get("rest_id") or "")
    if not post_id or not post_id.isdigit():
        return None
    return {
        "id": post_id,
        "username": safe_user,
        "name": _display_name(inner),
        "text": _text(inner),
        "url": f"https://x.com/{safe_user}/status/{post_id}" if safe_user else f"https://x.com/i/status/{post_id}",
    }


def _post_from_entry(entry: dict) -> Optional[dict]:
    content = entry.get("content") if isinstance(entry.get("content"), dict) else {}
    inner = content.get("content") if isinstance(content.get("content"), dict) else content
    tweet_results = inner.get("tweet_results") if isinstance(inner.get("tweet_results"), dict) else {}
    result = _unwrap_tweet(tweet_results.get("result"))
    if not result:
        return None
    post_id = str(result.get("rest_id") or tweet_results.get("rest_id") or "")
    if not post_id or not post_id.isdigit():
        return None
    created = _created_at(result)
    username = _screen_name(result)
    safe_user = username if (username and VALID_USERNAME_RE.match(username)) else None
    text = _text(result)
    if not text:
        return None
    return {
        "id": post_id,
        "username": safe_user,
        "name": _display_name(result),
        "text": text,
        "created_at": created.isoformat() if created else None,
        "created_at_pt": created.astimezone(PT).strftime("%Y-%m-%d %H:%M %Z") if created else None,
        "created_at_cn": created.astimezone(CN).strftime("%Y-%m-%d %H:%M %Z") if created else None,
        "url": f"https://x.com/{safe_user}/status/{post_id}" if safe_user else f"https://x.com/i/status/{post_id}",
        "metrics": _counts(result),
        "quoted": _quoted(result),
    }


def _iter_entries(node) -> list[dict]:
    found: list[dict] = []

    def walk(value) -> None:
        if isinstance(value, dict):
            entries = value.get("entries")
            if isinstance(entries, list):
                for entry in entries:
                    if isinstance(entry, dict) and str(entry.get("entry_id", "")).startswith("tweet-"):
                        found.append(entry)
            for child in value.values():
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)

    walk(node)
    return found


def parse_profile_html(page: str, username: str) -> list[dict]:
    posts: list[dict] = []
    seen: set[str] = set()
    expected = username.lower()
    for payload in extract_payloads(page):
        for entry in _iter_entries(payload):
            post = _post_from_entry(entry)
            if not post or post["id"] in seen:
                continue
            author = (post.get("username") or "").lower()
            if author and author != expected:
                continue
            seen.add(post["id"])
            posts.append(post)
    posts.sort(key=lambda post: post.get("created_at") or "", reverse=True)
    return posts


def fetch_profile_html(username: str, timeout: float = 25) -> str:
    if not username or not VALID_USERNAME_RE.match(username):
        raise ProfileFetchError(f"invalid X username: {username!r}")
    url = f"https://x.com/{username}"
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml",
            "Accept-Language": "en-US,en;q=0.9",
        },
    )
    last_error: Optional[Exception] = None
    for attempt in range(2):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                page = response.read().decode("utf-8", "replace")
            if "user_result_by_screen_name" not in page:
                title_start = page.find("<title>")
                title_end = page.find("</title>", title_start + 7) if title_start >= 0 else -1
                title = page[title_start + 7 : title_end] if title_start >= 0 and title_end >= 0 else ""
                raise ProfileFetchError(
                    f"profile HTML had no timeline (title={title.strip()[:120] or 'unknown'})"
                )
            return page
        except ProfileFetchError:
            raise
        except urllib.error.HTTPError as error:
            last_error = error
            if error.code not in {429, 500, 502, 503} or attempt == 1:
                raise ProfileFetchError(f"HTTP {error.code} for @{username}") from error
            time.sleep(2)
        except (urllib.error.URLError, TimeoutError, http.client.HTTPException, OSError) as error:
            last_error = error
            reason = getattr(error, "reason", error)
            if attempt == 1:
                raise ProfileFetchError(f"network error for @{username}: {reason}") from error
            time.sleep(2)
    raise ProfileFetchError(f"failed to fetch @{username}: {last_error}")


def _fxtwitter_created_at(item: dict) -> Optional[datetime]:
    ts = item.get("created_timestamp")
    if isinstance(ts, (int, float)) and not isinstance(ts, bool):
        try:
            return datetime.fromtimestamp(float(ts), tz=timezone.utc)
        except (ValueError, OSError, OverflowError):
            pass
    raw = item.get("created_at")
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = email.utils.parsedate_to_datetime(raw.strip())
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone.utc)
        except (TypeError, ValueError):
            pass
    return None


def _fxtwitter_text(item: dict) -> str:
    raw_obj = item.get("raw_text")
    raw_text = raw_obj.get("text") if isinstance(raw_obj, dict) else None
    text = item.get("text")
    chosen = raw_text if isinstance(raw_text, str) and len(raw_text) > len(text if isinstance(text, str) else "") else (text if isinstance(text, str) else "")
    return html.unescape(chosen).strip()


def _fxtwitter_int(value) -> Optional[int]:
    return int(value) if isinstance(value, int) and not isinstance(value, bool) else None


def _fxtwitter_quoted(item: dict) -> Optional[dict]:
    quote = item.get("quote")
    if not isinstance(quote, dict):
        return None
    post_id = str(quote.get("id") or "")
    if not post_id or not post_id.isdigit():
        return None
    author = quote.get("author") if isinstance(quote.get("author"), dict) else {}
    username = author.get("screen_name")
    safe_user = username if (isinstance(username, str) and VALID_USERNAME_RE.match(username)) else None
    return {
        "id": post_id,
        "username": safe_user,
        "name": author.get("name") if isinstance(author.get("name"), str) else None,
        "text": _fxtwitter_text(quote),
        "url": f"https://x.com/{safe_user}/status/{post_id}" if safe_user else f"https://x.com/i/status/{post_id}",
    }


def parse_fxtwitter_statuses(payload: dict, username: str) -> list[dict]:
    """Parse FxTwitter v2 `/2/profile/{username}/statuses` JSON into post dicts."""
    if not isinstance(payload, dict):
        raise ProfileFetchError(f"invalid FxTwitter payload for @{username}")
    results = payload.get("results")
    if not isinstance(results, list):
        raise ProfileFetchError(f"FxTwitter payload missing results list for @{username}")
    expected = username.lower()
    posts: list[dict] = []
    seen: set[str] = set()
    for item in results:
        if not isinstance(item, dict):
            continue
        if item.get("reposted_by"):
            continue
        replying_to = item.get("replying_to")
        reply_user = None
        if isinstance(replying_to, str):
            reply_user = replying_to
        elif isinstance(replying_to, dict):
            raw_reply_user = replying_to.get("screen_name")
            reply_user = raw_reply_user if isinstance(raw_reply_user, str) else None
        if reply_user and reply_user.lower() != expected:
            continue
        post_id = str(item.get("id") or "")
        if not post_id or not post_id.isdigit() or post_id in seen:
            continue
        author = item.get("author") if isinstance(item.get("author"), dict) else {}
        screen_name = author.get("screen_name")
        if isinstance(screen_name, str) and screen_name and screen_name.lower() != expected:
            continue
        safe_user = screen_name if (isinstance(screen_name, str) and VALID_USERNAME_RE.match(screen_name)) else None
        text = _fxtwitter_text(item)
        if not text:
            continue
        created = _fxtwitter_created_at(item)
        seen.add(post_id)
        posts.append(
            {
                "id": post_id,
                "username": safe_user,
                "name": author.get("name") if isinstance(author.get("name"), str) else None,
                "text": text,
                "created_at": created.isoformat() if created else None,
                "created_at_pt": created.astimezone(PT).strftime("%Y-%m-%d %H:%M %Z") if created else None,
                "created_at_cn": created.astimezone(CN).strftime("%Y-%m-%d %H:%M %Z") if created else None,
                "url": f"https://x.com/{safe_user}/status/{post_id}" if safe_user else f"https://x.com/i/status/{post_id}",
                "metrics": {
                    "replies": _fxtwitter_int(item.get("replies")),
                    "reposts": _fxtwitter_int(item.get("reposts")),
                    "likes": _fxtwitter_int(item.get("likes")),
                    "quotes": _fxtwitter_int(item.get("quotes")),
                },
                "quoted": _fxtwitter_quoted(item),
            }
        )
    posts.sort(key=lambda post: post.get("created_at") or "", reverse=True)
    return posts


def fetch_fxtwitter_page(
    username: str,
    *,
    count: int = 20,
    cursor: str | None = None,
    timeout: float = 25,
) -> dict:
    if not username or not VALID_USERNAME_RE.match(username):
        raise ProfileFetchError(f"invalid X username: {username!r}")
    query = {"count": str(max(1, min(100, count)))}
    if cursor:
        query["cursor"] = cursor
    url = f"https://api.fxtwitter.com/2/profile/{username}/statuses?{urllib.parse.urlencode(query)}"
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        },
    )
    last_error: Optional[Exception] = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read().decode("utf-8", "replace")
            payload = json.loads(raw)
            if not isinstance(payload, dict) or "results" not in payload:
                raise ProfileFetchError(f"FxTwitter returned unexpected schema for @{username}")
            return payload
        except ProfileFetchError:
            raise
        except json.JSONDecodeError as error:
            last_error = error
            if attempt == 2:
                raise ProfileFetchError(f"FxTwitter invalid JSON for @{username}: {error}") from error
            time.sleep(0.8 * (attempt + 1))
        except urllib.error.HTTPError as error:
            last_error = error
            if error.code not in TRANSIENT_HTTP_CODES or attempt == 2:
                raise ProfileFetchError(f"FxTwitter HTTP {error.code} for @{username}") from error
            time.sleep(1.0 * (attempt + 1))
        except (urllib.error.URLError, ssl.SSLError, TimeoutError, http.client.HTTPException, OSError) as error:
            last_error = error
            reason = getattr(error, "reason", error)
            if attempt == 2:
                raise ProfileFetchError(f"FxTwitter network error for @{username}: {reason}") from error
            time.sleep(0.8 * (attempt + 1))
    raise ProfileFetchError(f"failed to fetch FxTwitter @{username}: {last_error}")


def fetch_tibo_feed(timeout: float = 15) -> bytes:
    request = urllib.request.Request(
        TIBO_FEED_URL,
        headers={"User-Agent": USER_AGENT, "Accept": "application/atom+xml,application/xml"},
    )
    limit = 1024 * 1024
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read(limit + 1)
    except urllib.error.HTTPError as error:
        raise ProfileFetchError(f"HTTP {error.code}") from error
    except (http.client.HTTPException, OSError) as error:
        raise ProfileFetchError(f"network error: {error}") from error
    if len(raw) > limit:
        raise ProfileFetchError("feed exceeds 1 MiB")
    return raw


def _tibo_post_id(entry: ET.Element) -> str | None:
    # The site's /r/ IDs also occur on its own monitoring notes. Only a
    # direct Tibo status URL establishes that this entry represents a post.
    urls = [
        link.get("href", "")
        for link in entry.findall(ATOM + "link")
        if link.get("rel", "alternate") in {"via", "alternate"}
    ]
    urls.append(entry.findtext(ATOM + "id", ""))
    for url in urls:
        match = TIBO_STATUS.fullmatch(url.strip())
        if match:
            return match.group(1)
    return None


def parse_tibo_feed(raw: bytes | str) -> list[dict]:
    """Read the Tibo Reset Atom feed without treating tracker notes as tweets."""
    try:
        xml = raw.decode("utf-8-sig") if isinstance(raw, bytes) else raw
        if "<!DOCTYPE" in xml:
            raise ProfileFetchError("unexpected XML doctype")
        feed = ET.fromstring(xml)
    except (ET.ParseError, ValueError) as error:
        raise ProfileFetchError(f"invalid XML: {error}") from error
    if feed.tag != ATOM + "feed":
        raise ProfileFetchError("expected an Atom feed")

    posts: dict[str, dict] = {}
    for entry in feed.findall(ATOM + "entry"):
        post_id = _tibo_post_id(entry)
        if not post_id or post_id in posts:
            continue
        title = entry.findtext(ATOM + "title", "").strip()
        # Titles add editorial labels such as "[Reset talk]" and can be truncated.
        text = (
            entry.findtext(ATOM + "summary", "").strip()
            or entry.findtext(ATOM + "content", "").strip()
            or re.sub(r"^\[(?:Reset|Reset talk|Banked|Note)\]\s*", "", title)
        )
        if not text:
            continue
        published = entry.findtext(ATOM + "published") or entry.findtext(ATOM + "updated", "")
        try:
            created = datetime.fromisoformat(published.strip().replace("Z", "+00:00"))
            if created.tzinfo is None:
                continue
            created = created.astimezone(timezone.utc)
            pt = created.astimezone(PT)
            cn = created.astimezone(CN)
        except (ValueError, OverflowError):
            continue
        posts[post_id] = {
            "id": post_id,
            "username": "thsottiaux",
            "name": "Tibo",
            "source": "tiboreset",
            "title": title,
            "text": text,
            "created_at": created.isoformat(),
            "created_at_pt": pt.strftime("%Y-%m-%d %H:%M %Z"),
            "created_at_cn": cn.strftime("%Y-%m-%d %H:%M %Z"),
            "url": f"https://x.com/thsottiaux/status/{post_id}",
            "metrics": _counts({}),
            "quoted": None,
        }
    return sorted(posts.values(), key=lambda post: post["created_at"], reverse=True)


def fetch_original_posts(username: str) -> list[dict]:
    is_tibo = (username or "").lower() == "thsottiaux"
    errors: list[str] = []
    try:
        payload = fetch_fxtwitter_page(username)
        posts = parse_fxtwitter_statuses(payload, username)
        if posts or not is_tibo:
            return posts
        errors.append("FxTwitter returned no usable posts")
    except (ProfileFetchError, OSError) as error:
        if not username or not VALID_USERNAME_RE.match(username):
            raise
        errors.append(str(error))
    if is_tibo:
        try:
            posts = parse_tibo_feed(fetch_tibo_feed())
            if posts:
                return posts
            errors.append("Tibo Reset Atom returned no usable posts")
        except (ProfileFetchError, OSError) as error:
            errors.append(f"Tibo Reset Atom failed: {error}")
    try:
        page = fetch_profile_html(username)
        posts = parse_profile_html(page, username)
        if not posts and is_tibo:
            raise ProfileFetchError("no usable posts")
        return posts
    except (ProfileFetchError, OSError) as html_error:
        errors.append(f"HTML fallback failed: {html_error}")
        raise ProfileFetchError("; ".join(errors)) from html_error
