"""Build the static snapshot the dashboard reads. Tweet text is copied as data."""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import sys
import tempfile
import time
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
WEB = Path(__file__).resolve().parent
OUT = WEB / "status.json"
FEED_OUT = WEB / "feed.json"
AVATAR_DIR = WEB / "avatars"
CN_TZ = ZoneInfo("Asia/Shanghai")
URL_STRIP_RE = re.compile(r"https?://\S+", re.IGNORECASE)
BANKED_RESET_RE = re.compile(r"\bbanked\s+reset\b", re.IGNORECASE)
FORBIDDEN_MP_RE = re.compile(r"(?:资讯|白嫖|羊毛|薅|翻墙|VPN|梯子|科学上网|推特|Twitter|代充|拼车)", re.IGNORECASE)
VALUE_MODEL_RE = re.compile(r"\b(?:flash|mini|haiku|turbo|nano|lite|helium|small|instant)\b", re.IGNORECASE)
MP_CATEGORY_META = {
    "overall": ("综合总榜", "全能日常主力"),
    "coding": ("编程 Coding", "写代码 / 重构 / 修 Bug"),
    "webdev": ("Web 开发", "前端页面 / 全栈原型"),
    "hard_prompts": ("高难推理", "复杂架构 / 数学与硬核推理"),
    "vision": ("视觉 Vision", "多模态看图 / UI 还原"),
}
MP_MODEL_ORDER = {"codex": 0, "claude": 1, "antigravity": 2, "grok": 3}
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
IMAGE_RE = re.compile(
    r"https://pbs\.twimg\.com/profile_images/[A-Za-z0-9_]+/[A-Za-z0-9_-]+_400x400\.(?:jpg|png|webp)"
)
VALID_USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{1,30}$")
PT = ZoneInfo("America/Los_Angeles")
MODELS = (
    {
        "id": "claude",
        "name": "Claude",
        "users": {"ClaudeDevs", "claudeai", "AnthropicAI", "lydiahallie", "alexalbert__", "bcherny"},
    },
    {
        "id": "codex",
        "name": "Codex / ChatGPT",
        "users": {"thsottiaux", "OpenAI", "sama", "gdb"},
    },
    {
        "id": "antigravity",
        "name": "Antigravity",
        "users": {"_mohansolo", "antigravity", "GoogleDeepMind"},
    },
    {
        "id": "grok",
        "name": "Grok",
        "users": {"grok", "elonmusk", "bot", "SpaceXSI", "xai"},
    },
)
USER_MODEL = {user: model["id"] for model in MODELS for user in model["users"]}
USER_MODEL_LOWER = {user.lower(): model_id for user, model_id in USER_MODEL.items()}
ICON_USER = {
    "claude": "claudeai",
    "codex": "OpenAI",
    "antigravity": "antigravity",
    "grok": "grok",
}


def _fsync_dir(directory: Path) -> None:
    try:
        dir_fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        pass


def _atomic_write_bytes(path: Path, data: bytes, *, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if mode is not None:
        target_mode = mode
    elif path.exists():
        target_mode = stat.S_IMODE(path.stat().st_mode)
    else:
        target_mode = 0o644
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    fd_owned = False
    try:
        with os.fdopen(fd, "wb") as handle:
            fd_owned = True
            handle.write(data)
            handle.flush()
            os.fchmod(handle.fileno(), target_mode)
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
        _fsync_dir(path.parent)
    except BaseException:
        if not fd_owned:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _atomic_write_text(path: Path, text: str, *, mode: int | None = None) -> None:
    data = text.encode("utf-8")
    _atomic_write_bytes(path, data, mode=mode)


def _atomic_write_json(path: Path, payload: object, *, mode: int | None = 0o644) -> None:
    rendered = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    _atomic_write_text(path, rendered, mode=mode)


def _parse_iso(raw: str | None) -> datetime | None:
    if not raw:
        return None
    normalized = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
    try:
        when = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when


def filter_active_offers(offers: list[dict], now: datetime) -> list[dict]:
    active: list[dict] = []
    for offer in offers:
        expires = _parse_iso(offer.get("expires_at"))
        if expires is None or expires >= now:
            active.append(offer)
    return active


def _median_days(ordered: list[int]) -> int:
    mid = len(ordered) // 2
    if len(ordered) % 2 == 1:
        return ordered[mid]
    return round((ordered[mid - 1] + ordered[mid]) / 2)


def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def load_events(events_path: Path | None = None) -> list[dict]:
    path = events_path if events_path is not None else (ROOT / "data" / "events.jsonl")
    if not path.exists():
        return []
    events: list[dict] = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        raw = line.strip()
        if not raw:
            continue
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            print(f"skipping malformed event line {lineno}: {exc}", file=sys.stderr)
            continue
        if isinstance(parsed, dict):
            events.append(parsed)
    return events


def usernames_in(payload: dict) -> list[str]:
    found: list[str] = []

    def add(name: str | None) -> None:
        if name and name not in found:
            found.append(name)

    for offer in payload["offers"]:
        add(offer.get("username"))
    for event in payload["signals"]:
        add(event.get("username"))
        quoted = event.get("quoted") or {}
        add(quoted.get("username"))
    for row in payload.get("models") or []:
        add(row.get("icon_user"))
    return found


def _is_valid_image_bytes(data: bytes) -> bool:
    if len(data) < 12:
        return False
    if data.startswith(b"\xff\xd8\xff"):
        return True
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return True
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return True
    return False


def _avatar_candidates_from_fxtwitter(username: str) -> list[str]:
    request = urllib.request.Request(
        f"https://api.fxtwitter.com/2/profile/{username}",
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        payload = json.loads(response.read().decode("utf-8", "replace"))
    user = payload.get("user") if isinstance(payload, dict) else None
    raw_url = user.get("avatar_url") if isinstance(user, dict) else None
    if not isinstance(raw_url, str) or not raw_url.startswith("https://pbs.twimg.com/profile_images/"):
        return []
    upgraded = re.sub(r"_(?:normal|bigger|mini|200x200)\.(jpg|png|webp)$", r"_400x400.\1", raw_url)
    candidates = [upgraded]
    if raw_url != upgraded:
        candidates.append(raw_url)
    return candidates


def download_avatar(username: str) -> str | None:
    if not username or not VALID_USERNAME_RE.match(username):
        return None
    candidates: list[str] = []
    try:
        candidates.extend(_avatar_candidates_from_fxtwitter(username))
    except Exception:
        pass
    if not candidates:
        request = urllib.request.Request(
            f"https://x.com/{username}",
            headers={"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"},
        )
        with urllib.request.urlopen(request, timeout=25) as response:
            page = response.read().decode("utf-8", "replace")
        match = IMAGE_RE.search(page)
        if not match:
            return None
        candidates.append(match.group(0))
    for image_url in candidates:
        suffix_match = re.search(r"\.(jpg|png|webp)(?:\?|$)", image_url, re.IGNORECASE)
        if not suffix_match:
            continue
        suffix = suffix_match.group(1).lower()
        relative = f"avatars/{username}.{suffix}"
        target = WEB / relative
        try:
            image_request = urllib.request.Request(image_url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(image_request, timeout=25) as response:
                image_bytes = response.read()
        except Exception:
            continue
        if not _is_valid_image_bytes(image_bytes):
            continue
        _atomic_write_bytes(target, image_bytes, mode=0o644)
        return relative
    return None


def attach_avatars(payload: dict, offline: bool = False) -> None:
    saved: dict[str, str] = {}
    for index, username in enumerate(usernames_in(payload)):
        path = None
        if not offline:
            if index:
                time.sleep(0.3)
            try:
                path = download_avatar(username)
            except Exception as error:
                print(f"avatar @{username}: {error}")
        if not path:
            path = existing_avatar(username)
        if path:
            saved[username.lower()] = path
            print(f"avatar @{username} -> {path}")
    for offer in payload["offers"]:
        key = (offer.get("username") or "").lower()
        if key in saved:
            offer["avatar"] = saved[key]
    for event in payload["signals"]:
        key = (event.get("username") or "").lower()
        if key in saved:
            event["avatar"] = saved[key]
        quoted = event.get("quoted") or {}
        qkey = (quoted.get("username") or "").lower()
        if qkey in saved:
            quoted["avatar"] = saved[qkey]
    icons = {}
    for row in payload.get("models") or []:
        path = saved.get((row.get("icon_user") or "").lower())
        if path:
            row["icon"] = path
            icons[row["id"]] = path
    payload["icons"] = icons


def _valid_iso_day(raw: str | None) -> str | None:
    if not raw or not isinstance(raw, str) or len(raw) < 10:
        return None
    candidate = raw[:10]
    try:
        return date.fromisoformat(candidate).isoformat()
    except ValueError:
        return None


def local_day(value: str | None) -> str | None:
    if not value or not isinstance(value, str):
        return None
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        when = datetime.fromisoformat(normalized)
    except ValueError:
        return _valid_iso_day(value)
    if when.tzinfo is None:
        when = when.replace(tzinfo=PT)
    return when.astimezone(PT).date().isoformat()


def window_label(events: list[dict]) -> str | None:
    hours = []
    for event in events:
        raw = event.get("created_at")
        if not raw or not isinstance(raw, str):
            continue
        normalized = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
        try:
            when = datetime.fromisoformat(normalized)
        except ValueError:
            continue
        if when.tzinfo is None:
            when = when.replace(tzinfo=PT)
        hours.append(when.astimezone(PT).hour)
    if not hours:
        return None
    return f"{min(hours):02d}:00–{max(hours):02d}:00"


def existing_avatar(username: str) -> str | None:
    if not username or not VALID_USERNAME_RE.match(username):
        return None
    for suffix in ("jpg", "png", "webp"):
        relative = f"avatars/{username}.{suffix}"
        if (WEB / relative).exists():
            return relative
    return None


def add_event(marks: dict, day: str | None, event: dict) -> None:
    valid_day = _valid_iso_day(day)
    if not valid_day:
        return
    entry = marks.setdefault(valid_day, {"kinds": [], "models": [], "events": []})
    kind = event.get("kind") or "reset"
    model_id = event.get("model") or ""
    if kind not in entry["kinds"]:
        entry["kinds"].append(kind)
    if model_id and model_id not in entry["models"]:
        entry["models"].append(model_id)
    entry["events"].append(
        {
            "model": model_id,
            "kind": kind,
            "cause": event.get("cause") or "gift",
            "title": event.get("title") or "",
            "title_en": event.get("title_en") or event.get("title") or "",
            "url": event.get("url") or "",
            "at": event.get("at") or "",
        }
    )


def forecast_for(reset_days: list[str], today) -> dict | None:
    if len(reset_days) < 2:
        return None
    dates = [datetime.fromisoformat(day).date() for day in reset_days]
    gaps = [(later - earlier).days for earlier, later in zip(dates, dates[1:])]
    ordered = sorted(gaps)
    median = _median_days(ordered)
    last = dates[-1]
    next_on = last + timedelta(days=median)
    calm = sorted(gap for gap in gaps if gap > 2)
    calm_days = _median_days(calm) if calm else None
    calm_on = last + timedelta(days=calm_days) if calm_days is not None else None
    skewed = sum(1 for gap in gaps if gap <= 2) >= len(gaps) / 2
    mark_on = None
    if skewed and calm_on and calm_on >= today:
        mark_on = calm_on.isoformat()
    elif not skewed and next_on >= today:
        mark_on = next_on.isoformat()
    return {
        "last": last.isoformat(),
        "median": median,
        "next_on": next_on.isoformat(),
        "overdue": next_on < today,
        "skewed": skewed,
        "calm_days": calm_days,
        "calm_on": calm_on.isoformat() if calm_on else None,
        "calm_overdue": bool(calm_on and calm_on < today),
        "mark_on": mark_on,
    }


def assign_models(payload: dict) -> None:
    for offer in payload["offers"]:
        offer["model"] = offer.get("model") or USER_MODEL_LOWER.get((offer.get("username") or "").lower())
    for event in payload["signals"]:
        event["model"] = USER_MODEL_LOWER.get((event.get("username") or "").lower())


def _offer_due_closed(offer: dict, now: datetime | None) -> bool:
    due_at = _parse_iso(offer.get("due_at"))
    ends_day = _valid_iso_day((offer.get("ends_on") or "").strip()) or local_day(offer.get("ends_at"))
    return bool(now and due_at and due_at < now and ends_day)


def _model_summary(offers: list[dict], reset_days: list[str], now: datetime | None = None) -> tuple[str, str]:
    if offers:
        open_first = [o for o in offers if not _offer_due_closed(o, now)]
        top = open_first[0] if open_first else offers[0]
        title = (top.get("title") or top.get("product") or "").strip()
        title_en = (top.get("title_en") or "").strip()
        due_at = _parse_iso(top.get("due_at"))
        ends_day = _valid_iso_day((top.get("ends_on") or "").strip()) or local_day(top.get("ends_at"))
        due_closed = bool(now and due_at and due_at < now and ends_day)
        if due_closed and ends_day:
            ends_date = date.fromisoformat(ends_day)
            product = (top.get("product") or top.get("org") or "").strip()
            return (
                f"{title}（申请已于截止日结束，已开通权益可用至 {ends_date.month}月{ends_date.day}日）。",
                f"{product} · Signup closed; active perk runs through {ends_date.strftime('%b')} {ends_date.day}.",
            )
        due = (top.get("due") or "").strip()
        due_en = (top.get("due_en") or due).strip()
        product = (top.get("product") or top.get("org") or "").strip()
        # Avoid repeating the same calendar date if title already mentions it.
        zh_parts = [title] if title else []
        if due and (not title or due.replace("用到 ", "") not in title):
            zh_parts.append(due)
        zh = "，".join(zh_parts) or "有待用福利"
        en_head = title_en or product
        en_parts = [en_head] if en_head else []
        if due_en and (not en_head or due_en.lower() not in en_head.lower()):
            en_parts.append(due_en)
        en = " · ".join(en_parts) or "One open perk"
        # If there is also a very recent reset (within 7 days), surface it alongside the perk.
        if reset_days and now:
            latest = datetime.fromisoformat(reset_days[-1]).date()
            today_pt = now.astimezone(PT).date()
            if 0 <= (today_pt - latest).days <= 7:
                zh += f"；最近全员重置 {latest.month}月{latest.day}日"
                en += f"; latest reset {latest.strftime('%b')} {latest.day}"
        if not zh.endswith("。"):
            zh += "。"
        if not en.endswith("."):
            en += "."
        return zh, en
    if reset_days:
        latest = datetime.fromisoformat(reset_days[-1]).date()
        en_month = latest.strftime("%b")
        return (
            f"当前没有待兑换福利，最近一次记录的重置是 {latest.month}月{latest.day}日。",
            f"No open perk. Latest recorded reset was {en_month} {latest.day}.",
        )
    return (
        "当前没有待兑换福利，当前统计窗口内暂无重置记录。",
        "No open perk or recorded reset in the current window.",
    )


def add_overview(payload: dict, events: list[dict], now: datetime | None = None) -> None:
    assign_models(payload)
    history = load_json(ROOT / "data" / "history.json")
    start = datetime.fromisoformat(history["from"]).date()
    end = datetime.fromisoformat(history["to"]).date()
    window_days = (end - start).days + 1
    today = (now or datetime.now(PT)).astimezone(PT).date()
    marks: dict[str, dict] = {}
    rows = []
    for model in MODELS:
        users_lower = {user.lower() for user in model["users"]}
        owned_posts = [event for event in events if (event.get("username") or "").lower() in users_lower]
        owned = [item for item in history["events"] if item.get("model") == model["id"]]
        reset_items = [item for item in owned if item.get("kind") in {"reset", "banked"}]
        reset_days = sorted({valid for item in reset_items if (valid := _valid_iso_day(item.get("date")))})
        window = window_label(owned_posts)
        offers = [offer for offer in payload["offers"] if offer.get("model") == model["id"]]
        for item in owned:
            add_event(
                marks,
                item.get("date"),
                {
                    "model": model["id"],
                    "kind": "reset" if item.get("kind") in {"reset", "banked"} else "perk",
                    "cause": item.get("cause") or "gift",
                    "title": item.get("title"),
                    "title_en": item.get("title_en"),
                    "url": item.get("url"),
                },
            )
        for offer in offers:
            due_day = _valid_iso_day(offer.get("due_on")) or local_day(offer.get("expires_at"))
            add_event(
                marks,
                due_day,
                {
                    "model": model["id"],
                    "kind": "due",
                    "cause": "due",
                    "title": " · ".join(part for part in (offer.get("title"), offer.get("due")) if part),
                    "title_en": offer.get("due_en") or offer.get("title") or "",
                    "url": offer.get("url"),
                    "at": offer.get("due_at") or "",
                },
            )
            ends_day = _valid_iso_day(offer.get("ends_on")) or local_day(offer.get("ends_at"))
            if ends_day and ends_day != due_day:
                product_label = (offer.get("product") or offer.get("title") or "福利").strip()
                product_label_en = (offer.get("product") or offer.get("org") or "Perk").strip()
                add_event(
                    marks,
                    ends_day,
                    {
                        "model": model["id"],
                        "kind": "due",
                        "cause": "due",
                        "title": (offer.get("ends_title") or "").strip() or f"{product_label} 到这天结束",
                        "title_en": (offer.get("ends_title_en") or "").strip() or f"{product_label_en} runs through this day",
                        "url": offer.get("url"),
                        "at": offer.get("ends_at") or "",
                    },
                )
        forecast = forecast_for(reset_days, today)
        if forecast and forecast.get("mark_on"):
            add_event(
                marks,
                forecast["mark_on"],
                {
                    "model": model["id"],
                    "kind": "guess",
                    "cause": "guess",
                    "title": "按中位间隔估计的下一次，不是已经发布的公告。",
                    "title_en": "Estimated from the median gap. Not an announced reset.",
                },
            )
        if forecast:
            median = forecast["median"]
            gap = f"{median} 天"
            gap_en = f"{median}d"
        else:
            gap = "样本不足"
            gap_en = "Too few"
        launch = sum(1 for item in reset_items if item.get("cause") == "launch")
        incident = sum(1 for item in reset_items if item.get("cause") == "incident")
        other = len(reset_items) - launch - incident
        probability = round(100 * len(reset_days) / window_days) if window_days > 0 else 0
        anchor_now = now or datetime.now(timezone.utc)
        summary, summary_en = _model_summary(offers, reset_days, now=anchor_now)
        active_perk = any(not _offer_due_closed(o, anchor_now) for o in offers)
        rows.append(
            {
                "id": model["id"],
                "name": model["name"],
                "icon_user": ICON_USER[model["id"]],
                "summary": summary,
                "summary_en": summary_en,
                "active_perk": active_perk,
                "resets": len(reset_days),
                "gap": gap,
                "gap_en": gap_en,
                "probability": probability,
                "launch": launch,
                "incident": incident,
                "other": other,
                "window": window or "—",
                "forecast": forecast,
            }
        )
    months = sorted({(int(day[:4]), int(day[5:7])) for day in marks})
    if not months:
        months = [(today.year, today.month)]
    payload["models"] = rows
    payload["history_from"] = start.isoformat()
    payload["history_to"] = end.isoformat()
    payload["calendar"] = {
        "months": [{"year": year, "month": month} for year, month in months],
        "marks": marks,
        "span_note": (
            f"概率是 {start.isoformat()} 至 {end.isoformat()}（共 {window_days} 天）里出现公开重置公告的天数占比，不是账户自动刷新的概率。"
            if window_days > 0
            else "概率是统计窗口里出现公开重置公告的天数占比，不是账户自动刷新的概率。"
        ),
        "span_note_en": (
            f"Probability is the share of days from {start.isoformat()} to {end.isoformat()} ({window_days} days) with a public reset post, not your account's automatic refresh."
            if window_days > 0
            else "Probability is the share of days in the tracked window with a public reset post, not your account's automatic refresh."
        ),
    }


def load_arena_summary() -> dict | None:
    arena_path = WEB / "arena.json"
    if not arena_path.exists():
        return None
    try:
        arena = load_json(arena_path)
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(arena, dict):
        return None
    source = arena.get("source") if isinstance(arena.get("source"), dict) else {}
    return {
        "publish_date": arena.get("publish_date"),
        "fetched_at": arena.get("fetched_at"),
        "stale": bool(arena.get("stale")),
        "source_url": source.get("url") or "https://lmarena.ai/leaderboard",
        "categories": len(arena.get("categories") or []),
        "highlights": arena.get("highlights") or {},
        "endpoint": "arena.json",
    }


def _sanitize_mp_text(raw: str | None, *, max_len: int = 0) -> str:
    text = (raw or "").strip()
    if not text:
        return ""
    text = URL_STRIP_RE.sub("", text)
    text = BANKED_RESET_RE.sub("预存额度重置", text)
    text = FORBIDDEN_MP_RE.sub("动态", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if max_len and len(text) > max_len:
        text = text[: max_len - 1].rstrip() + "…"
    return text


def build_miniprogram_feed(payload: dict, now: datetime) -> dict:
    """Build WeChat Mini-Program sanitized combined feed.json matching utils/feed.js."""
    arena_path = WEB / "arena.json"
    arena_raw = load_json(arena_path) if arena_path.exists() else {}
    if not isinstance(arena_raw, dict):
        arena_raw = {}
    history_path = ROOT / "data" / "arena-history.json"
    arena_hist = {}
    if history_path.exists():
        try:
            loaded_hist = load_json(history_path)
            if isinstance(loaded_hist, dict):
                arena_hist = loaded_hist.get("categories") or {}
        except (OSError, json.JSONDecodeError):
            arena_hist = {}

    updated_iso = payload.get("checked_at") or now.isoformat()
    updated_dt = _parse_iso(updated_iso) or now
    updated_label = updated_dt.astimezone(CN_TZ).strftime("%Y-%m-%d %H:%M")

    mp_models = []
    for row in sorted(payload.get("models") or [], key=lambda m: MP_MODEL_ORDER.get(m.get("id", ""), 99)):
        fc = row.get("forecast") or {}
        mp_models.append(
            {
                "id": row.get("id") or "",
                "name": row.get("name") or "",
                "summary": _sanitize_mp_text(row.get("summary")),
                "activePerk": bool(row.get("active_perk")),
                "resets": int(row.get("resets") or 0),
                "gap": row.get("gap") or "—",
                "probability": int(row.get("probability") or 0),
                "window": row.get("window") or "—",
                "lastReset": fc.get("last") or "",
                "nextHint": fc.get("mark_on") or fc.get("next_on") or "",
                "overdue": bool(fc.get("overdue")),
            }
        )

    mp_offers = []
    for offer in payload.get("offers") or []:
        detail = _sanitize_mp_text(offer.get("detail") or offer.get("title") or offer.get("text"))
        title = _sanitize_mp_text(offer.get("title") or offer.get("product"))
        due_closed = _offer_due_closed(offer, now)
        action = "已开通生效中" if (due_closed or "申请已截止" in detail) else _sanitize_mp_text(offer.get("action") or "生效中")
        expires_label = _sanitize_mp_text(offer.get("expires_label") or offer.get("due") or "")
        product = _sanitize_mp_text(offer.get("product") or offer.get("org") or "")
        copy_text = (
            f"【{product} · {title}】\n"
            f"状态：{action}\n"
            f"截止：{expires_label}\n"
            f"要点：{detail}\n"
            f"（来自 Reset-Board 重置雷达）"
        )
        mp_offers.append(
            {
                "id": str(offer.get("id") or ""),
                "org": _sanitize_mp_text(offer.get("org")),
                "product": product,
                "model": offer.get("model") or "",
                "title": title,
                "detail": detail,
                "action": action,
                "due": _sanitize_mp_text(offer.get("due")),
                "expiresAt": offer.get("expires_at") or "",
                "expiresLabel": expires_label,
                "copyText": copy_text,
            }
        )

    mp_signals = []
    for sig in (payload.get("signals") or [])[:18]:
        summary = _sanitize_mp_text(sig.get("text"), max_len=180)
        if not summary:
            continue
        org = _sanitize_mp_text(sig.get("org") or sig.get("name") or sig.get("username"))
        level = sig.get("level") or "alert"
        level_label = "预告关注" if level == "watch" else "额度动态"
        time_label = sig.get("created_at_cn") or ""
        if not time_label and sig.get("created_at"):
            dt = _parse_iso(sig.get("created_at"))
            if dt:
                time_label = dt.astimezone(CN_TZ).strftime("%Y-%m-%d %H:%M CST")
        mp_signals.append(
            {
                "id": str(sig.get("id") or ""),
                "org": org,
                "model": sig.get("model") or "",
                "level": level,
                "levelLabel": level_label,
                "reason": _sanitize_mp_text(sig.get("reason")),
                "summary": summary,
                "timeLabel": time_label,
                "copyText": f"【{org} · {level_label}】({time_label})\n{summary}\n（来自 Reset-Board 重置雷达）",
            }
        )

    mp_categories = []
    for cat in arena_raw.get("categories") or []:
        cid = cat.get("id") or ""
        short_label, scene_hint = MP_CATEGORY_META.get(cid, (cat.get("label") or cid, ""))
        seen_names: set[str] = set()
        mp_entries = []
        movers = []
        for entry in cat.get("entries") or []:
            mname = _sanitize_mp_text(entry.get("model_name"))
            if not mname:
                continue
            key = mname.lower()
            if key in seen_names:
                continue
            seen_names.add(key)
            open_w = bool(entry.get("open_weight"))
            is_carbon = "carbon" in key
            is_value = open_w or (not is_carbon and bool(VALUE_MODEL_RE.search(mname)))
            value_tag = "开源可自部署" if open_w else ("轻量高性价比" if is_value else "旗舰主力")
            mp_entry = {
                "rank": int(entry.get("rank") or len(mp_entries) + 1),
                "modelName": mname,
                "orgId": entry.get("org_id") or "",
                "orgName": _sanitize_mp_text(entry.get("org_name")),
                "rating": float(entry.get("rating") or 0.0),
                "ciMargin": float(entry.get("ci_margin") or 0.0),
                "votes": int(entry.get("votes") or 0),
                "rankDelta": entry.get("rank_delta"),
                "ratingDelta": entry.get("rating_delta"),
                "openWeight": open_w,
                "license": _sanitize_mp_text(entry.get("license") or "Proprietary"),
                "isNew": bool(entry.get("is_new")),
                "valuePick": is_value,
                "valueTag": value_tag,
            }
            mp_entries.append(mp_entry)
            rd = entry.get("rank_delta")
            if isinstance(rd, int) and rd != 0:
                movers.append(
                    {
                        "modelName": mname,
                        "orgName": mp_entry["orgName"],
                        "rank": mp_entry["rank"],
                        "rankDelta": rd,
                        "ratingDelta": float(entry.get("rating_delta") or 0.0),
                        "rating": mp_entry["rating"],
                    }
                )
        movers.sort(key=lambda m: (-abs(m["rankDelta"]), m["rank"]))
        cat_hist = arena_hist.get(cid) if isinstance(arena_hist, dict) else None
        mp_categories.append(
            {
                "id": cid,
                "label": _sanitize_mp_text(cat.get("label") or short_label),
                "shortLabel": short_label,
                "sceneHint": scene_hint,
                "publishDate": cat.get("publish_date") or "",
                "comparedTo": cat.get("compared_to") or "",
                "totalModels": int(cat.get("total_models") or len(mp_entries)),
                "historySnapshots": len(cat_hist) if isinstance(cat_hist, dict) else 0,
                "movers": movers[:6],
                "entries": mp_entries,
            }
        )

    mp_highlights = {}
    for hk, hv in (arena_raw.get("highlights") or {}).items():
        if isinstance(hv, dict) and hv.get("model_name"):
            mp_highlights[hk] = {
                "modelName": _sanitize_mp_text(hv.get("model_name")),
                "orgName": _sanitize_mp_text(hv.get("org_name")),
                "orgId": hv.get("org_id") or "",
                "rating": float(hv.get("rating") or 0.0),
                "rank": int(hv.get("rank") or 1),
            }

    return {
        "schemaVersion": 1,
        "meta": {
            "appName": "重置雷达",
            "updatedAt": updated_iso,
            "updatedLabel": updated_label,
            "historyFrom": payload.get("history_from") or "",
            "historyTo": payload.get("history_to") or "",
            "arenaPublishDate": arena_raw.get("publish_date") or "",
            "sourceNote": "数据源自公开官方公告与 LMArena 公开盲测集，纯只读效率看板",
        },
        "models": mp_models,
        "offers": mp_offers,
        "signals": mp_signals,
        "arena": {
            "publishDate": arena_raw.get("publish_date") or "",
            "sourceName": "LMArena 公开盲测榜",
            "categories": mp_categories,
            "highlights": mp_highlights,
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Build dashboard status.json")
    parser.add_argument("--offline", action="store_true", help="Reuse existing local avatars without network fetches")
    args = parser.parse_args()
    now = datetime.now(timezone.utc)
    latest = load_json(ROOT / "data" / "latest.json") if (ROOT / "data" / "latest.json").exists() else {}
    raw_offers = load_json(ROOT / "data" / "open-offers.json") if (ROOT / "data" / "open-offers.json").exists() else []
    offers = filter_active_offers(raw_offers, now)
    watchlist = load_json(ROOT / "monitor" / "watchlist.json")
    events = load_events()
    signals = [event for event in events if event.get("level") in {"alert", "watch"}]
    signals.sort(key=lambda event: event.get("created_at") or "", reverse=True)
    payload = {
        "checked_at": latest.get("checked_at"),
        "last_success_at": latest.get("last_success_at") or latest.get("checked_at"),
        "attempted_at": latest.get("attempted_at"),
        "all_failed": bool(latest.get("all_failed")),
        "errors": latest.get("errors") or [],
        "counts": latest.get("counts") or {},
        "offers": offers,
        "signals": signals,
        "info_count": sum(1 for event in events if event.get("level") == "info"),
        "accounts": watchlist.get("accounts") or [],
        "arena": load_arena_summary(),
    }
    add_overview(payload, events, now=now)
    attach_avatars(payload, offline=args.offline)
    _atomic_write_json(OUT, payload, mode=0o644)
    feed = build_miniprogram_feed(payload, now=now)
    _atomic_write_json(FEED_OUT, feed, mode=0o644)
    print(f"wrote {OUT} & {FEED_OUT} signals={len(signals)} offers={len(offers)}")


if __name__ == "__main__":
    main()
