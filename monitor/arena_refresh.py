#!/usr/bin/env python3
"""Fetch and build the live daily LM Arena Leaderboard snapshot.

Primary source: official HuggingFace dataset `lmarena-ai/leaderboard-dataset`
via the public Datasets Server JSON API (zero third-party Python dependencies).

Maintains rolling daily history in `data/arena-history.json`, caches raw latest
snapshots in `data/arena-latest.json`, and publishes the static frontend /
Mini-Program API payload to `web/arena.json`.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import re
import stat
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
WEB_DIR = ROOT / "web"
AVATAR_DIR = WEB_DIR / "avatars"

LATEST_PATH = DATA_DIR / "arena-latest.json"
HISTORY_PATH = DATA_DIR / "arena-history.json"
OUT_PATH = WEB_DIR / "arena.json"

DATASET_ID = "lmarena-ai/leaderboard-dataset"
DATASET_META_URL = f"https://huggingface.co/api/datasets/{DATASET_ID}"
DATASET_PAGE_URL = f"https://huggingface.co/datasets/{DATASET_ID}"
PRIMARY_SITE_URL = "https://lmarena.ai/leaderboard"
HF_FILTER_URL = "https://datasets-server.huggingface.co/filter"

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36"
)
HISTORY_RETENTION_DAYS = 90
TOP_LIMIT = 80
PRIOR_LIMIT = 100

CATEGORIES = (
    {
        "id": "overall",
        "config": "text_style_control",
        "category": "overall",
        "label": "综合总榜",
        "label_en": "Overall",
    },
    {
        "id": "coding",
        "config": "text_style_control",
        "category": "coding",
        "label": "编程代码",
        "label_en": "Coding",
    },
    {
        "id": "agent",
        "config": "agent",
        "category": "overall",
        "label": "Agent 智能体",
        "label_en": "Agent",
    },
    {
        "id": "webdev",
        "config": "webdev",
        "category": "overall",
        "label": "Web 开发",
        "label_en": "WebDev",
    },
    {
        "id": "hard_prompts",
        "config": "text_style_control",
        "category": "hard_prompts",
        "label": "复杂推理",
        "label_en": "Hard Prompts",
    },
    {
        "id": "vision",
        "config": "vision_style_control",
        "category": "overall",
        "label": "视觉多模态",
        "label_en": "Vision",
    },
)

ORG_DISPLAY = {
    "openai": "OpenAI",
    "google": "Google",
    "anthropic": "Anthropic",
    "xai": "xAI",
    "deepseek": "DeepSeek",
    "alibaba": "Qwen",
    "zai": "Zhipu / Z.ai",
    "moonshot": "Moonshot",
    "meta": "Meta",
    "mistral": "Mistral",
    "minimax": "MiniMax",
    "tencent": "Tencent",
    "bytedance": "ByteDance",
    "baidu": "Baidu",
    "microsoft": "Microsoft",
    "microsoft-ai": "Microsoft AI",
    "nvidia": "NVIDIA",
    "cohere": "Cohere",
    "amazon": "Amazon",
    "stepfun": "StepFun",
    "xiaomi": "Xiaomi",
    "meituan": "Meituan",
    "allenai": "AllenAI",
    "reka-ai": "Reka",
    "ibm": "IBM",
    "zeroone-ai": "01.AI",
    "ant-group": "Ant Group",
    "inception-ai": "Inception",
    "upstage": "Upstage",
}

ORG_AVATAR_HANDLE = {
    "openai": "OpenAI",
    "anthropic": "claudeai",
    "google": "GoogleDeepMind",
    "xai": "grok",
    "deepseek": "deepseek_ai",
    "alibaba": "Alibaba_Qwen",
    "moonshot": "Kimi_Moonshot",
    "zai": "Zai_org",
    "meta": "AIatMeta",
    "mistral": "MistralAI",
    "minimax": "MiniMax__AI",
    "xiaomi": "Xiaomi",
    "microsoft": "MicrosoftAI",
    "microsoft-ai": "MicrosoftAI",
    "bytedance": "ByteDanceTalk",
    "nvidia": "NVIDIAAI",
    "cohere": "cohere",
}

ORG_AVATAR_FALLBACK = {
    "google": "antigravity",
}

ORG_GITHUB_FALLBACK = {
    "xiaomi": ("Xiaomi", "https://avatars.githubusercontent.com/u/208276378?v=4"),
    "bytedance": ("ByteDanceTalk", "https://avatars.githubusercontent.com/u/202897071?v=4"),
    "microsoft-ai": ("MicrosoftAI", "https://avatars.githubusercontent.com/u/6154722?v=4"),
    "microsoft": ("MicrosoftAI", "https://avatars.githubusercontent.com/u/6154722?v=4"),
}


class ArenaFetchError(RuntimeError):
    pass


def _fsync_dir(directory: Path) -> None:
    try:
        dir_fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        pass


def _atomic_write_bytes(path: Path, data: bytes, *, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    fd_owned = False
    try:
        with os.fdopen(fd, "wb") as handle:
            fd_owned = True
            handle.write(data)
            handle.flush()
            os.fchmod(handle.fileno(), mode)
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


def _atomic_write_json(path: Path, payload: object, *, mode: int = 0o644) -> None:
    rendered = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    _atomic_write_bytes(path, rendered.encode("utf-8"), mode=mode)


def _parse_iso(raw: str | None) -> datetime | None:
    if not raw or not isinstance(raw, str):
        return None
    normalized = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
    try:
        when = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when


def _http_get_json(url: str, *, timeout: float = 12.0, retries: int = 2) -> dict:
    request = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    last_error: Exception | None = None
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as error:
            last_error = error
            if error.code not in {429, 500, 502, 503, 504} or attempt == retries - 1:
                raise ArenaFetchError(f"HTTP {error.code} fetching {url}") from error
            time.sleep(0.8 * (attempt + 1))
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as error:
            last_error = error
            if attempt == retries - 1:
                raise ArenaFetchError(f"network/parse error fetching {url}: {error}") from error
            time.sleep(0.8 * (attempt + 1))
    raise ArenaFetchError(f"failed fetching {url}: {last_error}")


def normalize_org(org_raw: str | None) -> tuple[str, str]:
    slug = (org_raw or "").strip().lower()
    if not slug:
        return "other", "Other"
    if slug in ORG_DISPLAY:
        return slug, ORG_DISPLAY[slug]
    cleaned = " ".join(part.capitalize() for part in re.split(r"[-_\s]+", slug) if part)
    return slug, cleaned or slug


def is_open_weight(license_raw: str | None) -> bool:
    if not license_raw or not isinstance(license_raw, str):
        return False
    lowered = license_raw.strip().lower()
    if not lowered or "proprietary" in lowered or lowered in {"unknown", "closed", "commercial"}:
        return False
    return True


def _safe_float(val, digits: int = 1) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    if num != num:  # NaN
        return None
    return round(num, digits)


def _safe_int(val) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    if num != num:
        return None
    return int(round(num))


def clean_model_display_name(raw_name: str) -> str:
    """Strip noisy build-date suffixes while keeping model tier/variant legible."""
    name = (raw_name or "").strip()
    if not name:
        return ""
    # Remove trailing/embedded 8-digit build date inside parens like ", 20251101)" or "(20251101)"
    name = re.sub(r",\s*20\d{6}(?=\s*\))", "", name)
    name = re.sub(r"\s*\(\s*(?:20\d{6}|\d{4})\s*\)", "", name)
    # Remove hyphenated 8-digit build dates like "-20261214"
    name = re.sub(r"-20\d{6}\b", "", name)
    # Clean empty parentheses if any
    name = re.sub(r"\s*\(\s*\)", "", name)
    # Normalize "-turbo" casing
    name = re.sub(r"-turbo\b", "-Turbo", name)
    return re.sub(r"\s{2,}", " ", name).strip()


def parse_hf_rows(raw_rows: list[dict]) -> tuple[list[dict], str | None]:
    """Normalize HuggingFace rows into clean leaderboard entries."""
    entries: list[dict] = []
    seen_models: set[str] = set()
    publish_date: str | None = None
    for idx, wrapper in enumerate(raw_rows, start=1):
        row = wrapper.get("row") if isinstance(wrapper, dict) and isinstance(wrapper.get("row"), dict) else wrapper
        if not isinstance(row, dict):
            continue
        raw_name = str(row.get("model_name") or "").strip()
        if not raw_name or raw_name in seen_models:
            continue
        rating = _safe_float(row.get("rating"), 1)
        ci_lower = _safe_float(row.get("rating_lower"), 1)
        ci_upper = _safe_float(row.get("rating_upper"), 1)
        if rating is None and row.get("score") is not None:
            raw_score = _safe_float(row.get("score"), 4)
            if raw_score is not None:
                scale = 100.0 if 0.0 <= raw_score <= 1.5 else 1.0
                rating = round(raw_score * scale, 1)
                raw_lo = _safe_float(row.get("score_ci_lower"), 4)
                raw_hi = _safe_float(row.get("score_ci_upper"), 4)
                ci_lower = round(raw_lo * scale, 1) if raw_lo is not None else None
                ci_upper = round(raw_hi * scale, 1) if raw_hi is not None else None
        if rating is None:
            continue
        seen_models.add(raw_name)
        display_name = clean_model_display_name(raw_name) or raw_name
        ci_margin = None
        if ci_lower is not None and ci_upper is not None:
            ci_margin = round(max(rating - ci_lower, ci_upper - rating), 1)
        rank = _safe_int(row.get("rank")) or idx
        votes = (
            _safe_int(row.get("vote_count"))
            or _safe_int(row.get("session_count"))
            or _safe_int(row.get("observation_count"))
            or 0
        )
        org_id, org_name = normalize_org(row.get("organization"))
        lic = str(row.get("license") or "Proprietary").strip()
        pub = str(row.get("leaderboard_publish_date") or "").strip()
        if pub and (publish_date is None or pub > publish_date):
            publish_date = pub
        entries.append(
            {
                "rank": rank,
                "model_name": display_name,
                "raw_model_name": raw_name,
                "org_id": org_id,
                "org_name": org_name,
                "icon": "",
                "license": lic,
                "open_weight": is_open_weight(lic),
                "rating": rating,
                "ci_lower": ci_lower,
                "ci_upper": ci_upper,
                "ci_margin": ci_margin,
                "votes": votes,
                "rank_delta": None,
                "rating_delta": None,
                "is_new": False,
            }
        )
    entries.sort(key=lambda item: (item["rank"], -item["rating"], item["model_name"]))
    return entries, publish_date


def fetch_category_latest(config: str, category: str, *, limit: int = TOP_LIMIT) -> tuple[list[dict], str | None, int]:
    params = urllib.parse.urlencode(
        {
            "dataset": DATASET_ID,
            "config": config,
            "split": "latest",
            "where": f"\"category\"='{category}'",
            "orderby": '"rank" ASC',
            "offset": 0,
            "length": limit,
        }
    )
    payload = _http_get_json(f"{HF_FILTER_URL}?{params}")
    entries, publish_date = parse_hf_rows(payload.get("rows") or [])
    total = _safe_int(payload.get("num_rows_total")) or len(entries)
    return entries, publish_date, total


def fetch_previous_publish_date(config: str, current_date: str | None) -> str | None:
    """Find the most recent publish date strictly older than current_date in split=full."""
    if not current_date:
        return None
    base_params = {
        "dataset": DATASET_ID,
        "config": config,
        "split": "full",
        "where": "\"category\"='overall' AND \"rank\"=1",
    }
    head = _http_get_json(f"{HF_FILTER_URL}?{urllib.parse.urlencode({**base_params, 'offset': 0, 'length': 1})}")
    total = _safe_int(head.get("num_rows_total")) or 0
    if total < 2:
        return None
    tail = _http_get_json(
        f"{HF_FILTER_URL}?{urllib.parse.urlencode({**base_params, 'offset': max(0, total - 15), 'length': 15})}"
    )
    dates = sorted(
        {
            str(item.get("row", {}).get("leaderboard_publish_date") or "").strip()
            for item in (tail.get("rows") or [])
            if isinstance(item, dict)
        }
    )
    older = [d for d in dates if d and d < current_date]
    return older[-1] if older else None


def fetch_category_snapshot_for_date(config: str, category: str, publish_date: str, *, limit: int = PRIOR_LIMIT) -> list[dict]:
    params = urllib.parse.urlencode(
        {
            "dataset": DATASET_ID,
            "config": config,
            "split": "full",
            "where": f"\"category\"='{category}' AND \"leaderboard_publish_date\"='{publish_date}'",
            "orderby": '"rank" ASC',
            "offset": 0,
            "length": limit,
        }
    )
    payload = _http_get_json(f"{HF_FILTER_URL}?{params}")
    entries, _ = parse_hf_rows(payload.get("rows") or [])
    return entries


def fetch_dataset_meta() -> dict:
    try:
        meta = _http_get_json(DATASET_META_URL, timeout=15.0, retries=2)
        return {
            "last_modified": meta.get("lastModified"),
            "sha": meta.get("sha"),
        }
    except ArenaFetchError:
        return {"last_modified": None, "sha": None}


def load_history(path: Path = HISTORY_PATH) -> dict:
    if not path.exists():
        return {"version": 1, "categories": {}}
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(parsed, dict) and isinstance(parsed.get("categories"), dict):
            return parsed
    except (OSError, json.JSONDecodeError):
        pass
    return {"version": 1, "categories": {}}


def _compact_snapshot(entries: list[dict]) -> list[dict]:
    return [
        {
            "model_name": e.get("raw_model_name") or e["model_name"],
            "display_name": e["model_name"],
            "rank": e["rank"],
            "rating": e["rating"],
        }
        for e in entries
    ]


def record_history_snapshot(history: dict, cat_id: str, snapshot_date: str, entries: list[dict]) -> None:
    if not snapshot_date or not entries:
        return
    cat_map = history.setdefault("categories", {}).setdefault(cat_id, {})
    cat_map[snapshot_date] = _compact_snapshot(entries)
    dates = sorted(cat_map.keys())
    if len(dates) > HISTORY_RETENTION_DAYS:
        for old_date in dates[: len(dates) - HISTORY_RETENTION_DAYS]:
            cat_map.pop(old_date, None)


def apply_rank_deltas(entries: list[dict], history: dict, cat_id: str, current_date: str | None) -> str | None:
    """Compare current entries against the latest strictly older snapshot in history."""
    cat_map = (history.get("categories") or {}).get(cat_id) or {}
    dates = sorted(d for d in cat_map.keys() if not current_date or d < current_date)
    if not dates:
        return None
    prev_date = dates[-1]
    prev_rows = cat_map.get(prev_date) or []
    prev_by_name: dict[str, dict] = {}
    for row in prev_rows:
        if not isinstance(row, dict):
            continue
        raw = row.get("model_name")
        if raw:
            prev_by_name[raw] = row
            cleaned = clean_model_display_name(raw)
            if cleaned and cleaned not in prev_by_name:
                prev_by_name[cleaned] = row
        disp = row.get("display_name")
        if disp and disp not in prev_by_name:
            prev_by_name[disp] = row
    if not prev_by_name:
        return None
    for entry in entries:
        raw_key = entry.get("raw_model_name") or entry["model_name"]
        prev = prev_by_name.get(raw_key) or prev_by_name.get(entry["model_name"])
        if prev is None:
            entry["is_new"] = True
            entry["rank_delta"] = None
            entry["rating_delta"] = None
        else:
            entry["is_new"] = False
            prev_rank = _safe_int(prev.get("rank"))
            prev_rating = _safe_float(prev.get("rating"), 1)
            entry["rank_delta"] = (prev_rank - entry["rank"]) if prev_rank is not None else None
            entry["rating_delta"] = (
                round(entry["rating"] - prev_rating, 1)
                if prev_rating is not None and entry.get("rating") is not None
                else None
            )
    return prev_date


def _existing_avatar(username: str, web_dir: Path = WEB_DIR) -> str | None:
    if not username or not re.match(r"^[A-Za-z0-9_]{1,30}$", username):
        return None
    for suffix in ("jpg", "png", "webp"):
        rel = f"avatars/{username}.{suffix}"
        if (web_dir / rel).exists():
            return rel
    return None


def _is_valid_image(data: bytes) -> bool:
    if len(data) < 12:
        return False
    return (
        data.startswith(b"\xff\xd8\xff")
        or data.startswith(b"\x89PNG\r\n\x1a\n")
        or (data[:4] == b"RIFF" and data[8:12] == b"WEBP")
    )


def _download_avatar(username: str, web_dir: Path = WEB_DIR) -> str | None:
    if not username or not re.match(r"^[A-Za-z0-9_]{1,30}$", username):
        return None
    try:
        payload = _http_get_json(f"https://api.fxtwitter.com/2/profile/{username}", timeout=12.0, retries=1)
    except ArenaFetchError:
        return None
    user = payload.get("user") if isinstance(payload, dict) else None
    raw_url = user.get("avatar_url") if isinstance(user, dict) else None
    if not isinstance(raw_url, str) or not raw_url.startswith("https://pbs.twimg.com/profile_images/"):
        return None
    upgraded = re.sub(r"_(?:normal|bigger|mini|200x200)\.(jpg|png|webp)$", r"_400x400.\1", raw_url)
    for image_url in (upgraded, raw_url):
        m = re.search(r"\.(jpg|png|webp)(?:\?|$)", image_url, re.IGNORECASE)
        if not m:
            continue
        suffix = m.group(1).lower()
        rel = f"avatars/{username}.{suffix}"
        try:
            req = urllib.request.Request(image_url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=15.0) as resp:
                data = resp.read()
        except Exception:
            continue
        if _is_valid_image(data):
            _atomic_write_bytes(web_dir / rel, data, mode=0o644)
            return rel
    return None


def _download_image_direct(handle: str, image_url: str, web_dir: Path = WEB_DIR) -> str | None:
    if not handle or not re.match(r"^[A-Za-z0-9_]{1,30}$", handle):
        return None
    try:
        req = urllib.request.Request(image_url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=12.0) as resp:
            data = resp.read()
    except Exception:
        return None
    if not _is_valid_image(data):
        return None
    suffix = "png" if data.startswith(b"\x89PNG\r\n\x1a\n") else ("webp" if data[:4] == b"RIFF" else "jpg")
    rel = f"avatars/{handle}.{suffix}"
    _atomic_write_bytes(web_dir / rel, data, mode=0o644)
    return rel


def attach_org_icons(categories: list[dict], *, offline: bool = False, web_dir: Path = WEB_DIR) -> None:
    org_ids = sorted(
        {
            entry.get("org_id")
            for cat in categories
            for entry in (cat.get("entries") or [])
            if entry.get("org_id")
        }
    )
    resolved: dict[str, str] = {}
    missing_handles: list[tuple[str, str]] = []
    for org_id in org_ids:
        handle = ORG_AVATAR_HANDLE.get(org_id)
        icon = _existing_avatar(handle, web_dir) if handle else None
        if icon:
            resolved[org_id] = icon
        elif handle and not offline:
            missing_handles.append((org_id, handle))
        elif org_id in ORG_AVATAR_FALLBACK:
            fb = _existing_avatar(ORG_AVATAR_FALLBACK[org_id], web_dir)
            if fb:
                resolved[org_id] = fb

    if missing_handles:
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            futs = {pool.submit(_download_avatar, handle, web_dir): org_id for org_id, handle in missing_handles}
            for fut in concurrent.futures.as_completed(futs):
                org_id = futs[fut]
                try:
                    icon = fut.result()
                except Exception:
                    icon = None
                if not icon and org_id in ORG_GITHUB_FALLBACK:
                    gh_handle, gh_url = ORG_GITHUB_FALLBACK[org_id]
                    icon = _download_image_direct(gh_handle, gh_url, web_dir)
                if icon:
                    resolved[org_id] = icon
                elif org_id in ORG_AVATAR_FALLBACK:
                    fb = _existing_avatar(ORG_AVATAR_FALLBACK[org_id], web_dir)
                    if fb:
                        resolved[org_id] = fb

    for cat in categories:
        for entry in cat.get("entries") or []:
            icon = resolved.get(entry.get("org_id") or "")
            if icon:
                entry["icon"] = icon


def compute_highlights(categories: list[dict]) -> dict:
    by_id = {cat["id"]: cat for cat in categories}

    def format_card(cat_id: str, entry: dict, *, role: str | None = None, gap_to_top: float | None = None) -> dict:
        card = {
            "category": cat_id,
            "rank": entry["rank"],
            "model_name": entry["model_name"],
            "raw_model_name": entry.get("raw_model_name") or entry["model_name"],
            "org_id": entry["org_id"],
            "org_name": entry["org_name"],
            "icon": entry.get("icon") or "",
            "rating": entry["rating"],
            "ci_margin": entry.get("ci_margin"),
            "open_weight": bool(entry.get("open_weight")),
            "license": entry.get("license") or "",
            "rank_delta": entry.get("rank_delta"),
            "is_new": bool(entry.get("is_new")),
        }
        if role:
            card["role"] = role
        if gap_to_top is not None:
            card["gap_to_top"] = round(gap_to_top, 1)
        return card

    def pick(cat_id: str, *, open_only: bool = False, exclude: set[str] | None = None) -> dict | None:
        cat = by_id.get(cat_id)
        if not cat:
            return None
        skip = exclude or set()
        for entry in cat.get("entries") or []:
            if open_only and not entry.get("open_weight"):
                continue
            if entry["model_name"] in skip:
                continue
            return format_card(cat_id, entry)
        return None

    overall_top = pick("overall")
    coding_top = pick("coding")
    webdev_top = pick("webdev")
    open_weight_top = pick("overall", open_only=True)
    vision_top = pick("vision")

    used: set[str] = set()
    if overall_top:
        used.add(overall_top["model_name"])

    # Card #2: distinct challenger (coding #1 if distinct, else overall #2 runner-up)
    challenger_top = None
    if coding_top and coding_top["model_name"] not in used:
        challenger_top = {**coding_top, "role": "coding_top"}
    else:
        overall_entries = (by_id.get("overall") or {}).get("entries") or []
        top_score = overall_top["rating"] if overall_top else None
        for entry in overall_entries:
            if entry["model_name"] not in used:
                gap = (entry["rating"] - top_score) if top_score is not None else None
                challenger_top = format_card("overall", entry, role="runner_up", gap_to_top=gap)
                break
    if challenger_top:
        used.add(challenger_top["model_name"])
    if open_weight_top:
        used.add(open_weight_top["model_name"])

    # Card #4: top climber in overall not already shown, else distinct vision/webdev runner-up
    mover_top = None
    overall_entries = (by_id.get("overall") or {}).get("entries") or []
    climbers = [
        e for e in overall_entries
        if e["model_name"] not in used and isinstance(e.get("rank_delta"), int) and e["rank_delta"] > 0
    ]
    climbers.sort(key=lambda e: (-e["rank_delta"], e["rank"]))
    if climbers:
        mover_top = format_card("overall", climbers[0], role="top_climber")
    else:
        for cat_id, role in (("vision", "vision_top"), ("webdev", "webdev_top"), ("coding", "coding_top")):
            cand = pick(cat_id, exclude=used)
            if cand:
                mover_top = {**cand, "role": role}
                break

    return {
        "overall_top": overall_top,
        "challenger_top": challenger_top,
        "coding_top": coding_top,
        "webdev_top": webdev_top,
        "open_weight_top": open_weight_top,
        "mover_top": mover_top,
        "vision_top": vision_top,
    }


def is_cache_fresh(latest_path: Path, *, max_age_hours: float, now: datetime) -> bool:
    if max_age_hours <= 0 or not latest_path.exists():
        return False
    try:
        cached = json.loads(latest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    if not isinstance(cached, dict) or cached.get("stale") or cached.get("error"):
        return False
    if not (cached.get("categories") or []):
        return False
    fetched = _parse_iso(cached.get("fetched_at"))
    if fetched is None:
        return False
    age_h = (now - fetched).total_seconds() / 3600.0
    return 0 <= age_h < max_age_hours


def build_arena_payload(
    *,
    raw_categories: list[dict],
    history: dict,
    fetched_at: str,
    dataset_meta: dict,
    stale: bool = False,
    error: str | None = None,
    offline: bool = False,
    web_dir: Path = WEB_DIR,
) -> dict:
    built_categories: list[dict] = []
    publish_dates: list[str] = []
    for cat in raw_categories:
        cat_id = cat["id"]
        pub_date = cat.get("publish_date")
        if pub_date:
            publish_dates.append(pub_date)
        entries = [dict(e) for e in (cat.get("entries") or [])]
        compared_to = apply_rank_deltas(entries, history, cat_id, pub_date)
        built_categories.append(
            {
                "id": cat_id,
                "label": cat["label"],
                "label_en": cat["label_en"],
                "publish_date": pub_date,
                "compared_to": compared_to,
                "total_models": cat.get("total_models") or len(entries),
                "entries": entries,
            }
        )
    attach_org_icons(built_categories, offline=offline, web_dir=web_dir)
    latest_pub = max(publish_dates) if publish_dates else None
    return {
        "version": 1,
        "source": {
            "name": "LMArena Official Leaderboard",
            "name_zh": "LMArena 官方竞技场榜单",
            "url": PRIMARY_SITE_URL,
            "dataset_url": DATASET_PAGE_URL,
            "dataset_id": DATASET_ID,
            "dataset_last_modified": dataset_meta.get("last_modified"),
            "dataset_sha": dataset_meta.get("sha"),
        },
        "fetched_at": fetched_at,
        "publish_date": latest_pub,
        "stale": stale,
        "error": error,
        "categories": built_categories,
        "highlights": compute_highlights(built_categories),
    }


def refresh_arena(
    *,
    root: Path = ROOT,
    offline: bool = False,
    force: bool = False,
    max_age_hours: float = 12.0,
    now: datetime | None = None,
) -> dict:
    """Fetch live Arena leaderboard (with cache + offline fallback) and write outputs."""
    anchor = now or datetime.now(timezone.utc)
    data_dir = root / "data"
    web_dir = root / "web"
    latest_path = data_dir / "arena-latest.json"
    history_path = data_dir / "arena-history.json"
    out_path = web_dir / "arena.json"

    history = load_history(history_path)
    cached: dict | None = None
    if latest_path.exists():
        try:
            loaded = json.loads(latest_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and isinstance(loaded.get("categories"), list):
                cached = loaded
        except (OSError, json.JSONDecodeError):
            cached = None

    if offline or (not force and is_cache_fresh(latest_path, max_age_hours=max_age_hours, now=anchor)):
        if cached is not None:
            payload = build_arena_payload(
                raw_categories=cached["categories"],
                history=history,
                fetched_at=cached.get("fetched_at") or anchor.isoformat(),
                dataset_meta={
                    "last_modified": (cached.get("source") or {}).get("dataset_last_modified"),
                    "sha": (cached.get("source") or {}).get("dataset_sha"),
                },
                stale=bool(cached.get("stale")),
                error=cached.get("error"),
                offline=True,
                web_dir=web_dir,
            )
            _atomic_write_json(out_path, payload, mode=0o644)
            return {
                "status": "cached",
                "publish_date": payload.get("publish_date"),
                "fetched_at": payload.get("fetched_at"),
                "categories": len(payload.get("categories") or []),
                "stale": payload.get("stale"),
            }
        if offline:
            raise ArenaFetchError("offline mode requested but no cached data/arena-latest.json exists")

    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            meta_fut = pool.submit(fetch_dataset_meta)
            cat_futs = {
                spec["id"]: pool.submit(fetch_category_latest, spec["config"], spec["category"], limit=TOP_LIMIT)
                for spec in CATEGORIES
            }
            dataset_meta = meta_fut.result()
            fetched_latest: dict[str, tuple[list[dict], str | None, int]] = {}
            for spec in CATEGORIES:
                entries, pub_date, total = cat_futs[spec["id"]].result()
                if not entries:
                    raise ArenaFetchError(f"empty leaderboard returned for {spec['id']}")
                fetched_latest[spec["id"]] = (entries, pub_date, total)

            # Seed real previous official publish dates in parallel when history lacks a baseline.
            need_prior_specs: list[tuple[dict, str]] = []
            for spec in CATEGORIES:
                _, pub_date, _ = fetched_latest[spec["id"]]
                snapshot_date = pub_date or anchor.date().isoformat()
                cat_hist = (history.get("categories") or {}).get(spec["id"]) or {}
                if pub_date and not any(d < snapshot_date for d in cat_hist.keys()):
                    need_prior_specs.append((spec, pub_date))

            prior_dates: dict[tuple[str, str], str | None] = {}
            if need_prior_specs:
                unique_keys = sorted({(spec["config"], pub_date) for spec, pub_date in need_prior_specs})
                date_futs = {key: pool.submit(fetch_previous_publish_date, key[0], key[1]) for key in unique_keys}
                for key, fut in date_futs.items():
                    try:
                        prior_dates[key] = fut.result()
                    except ArenaFetchError:
                        prior_dates[key] = None
                snap_futs = {}
                for spec, pub_date in need_prior_specs:
                    prev_date = prior_dates.get((spec["config"], pub_date))
                    if prev_date:
                        snap_futs[(spec["id"], prev_date)] = pool.submit(
                            fetch_category_snapshot_for_date,
                            spec["config"],
                            spec["category"],
                            prev_date,
                            limit=PRIOR_LIMIT,
                        )
                for (cat_id, prev_date), fut in snap_futs.items():
                    try:
                        prev_entries = fut.result()
                    except ArenaFetchError:
                        prev_entries = []
                    if prev_entries:
                        record_history_snapshot(history, cat_id, prev_date, prev_entries)

        raw_categories: list[dict] = []
        for spec in CATEGORIES:
            entries, pub_date, total = fetched_latest[spec["id"]]
            snapshot_date = pub_date or anchor.date().isoformat()
            record_history_snapshot(history, spec["id"], snapshot_date, entries)
            raw_categories.append(
                {
                    "id": spec["id"],
                    "label": spec["label"],
                    "label_en": spec["label_en"],
                    "publish_date": pub_date,
                    "total_models": total,
                    "entries": entries,
                }
            )

        payload = build_arena_payload(
            raw_categories=raw_categories,
            history=history,
            fetched_at=anchor.isoformat(),
            dataset_meta=dataset_meta,
            stale=False,
            error=None,
            offline=False,
            web_dir=web_dir,
        )
        _atomic_write_json(history_path, history, mode=0o644)
        _atomic_write_json(latest_path, payload, mode=0o644)
        _atomic_write_json(out_path, payload, mode=0o644)
        return {
            "status": "refreshed",
            "publish_date": payload.get("publish_date"),
            "fetched_at": payload.get("fetched_at"),
            "categories": len(payload.get("categories") or []),
            "stale": False,
        }
    except ArenaFetchError as exc:
        if cached is not None:
            payload = build_arena_payload(
                raw_categories=cached["categories"],
                history=history,
                fetched_at=cached.get("fetched_at") or anchor.isoformat(),
                dataset_meta={
                    "last_modified": (cached.get("source") or {}).get("dataset_last_modified"),
                    "sha": (cached.get("source") or {}).get("dataset_sha"),
                },
                stale=True,
                error=str(exc),
                offline=True,
                web_dir=web_dir,
            )
            _atomic_write_json(latest_path, payload, mode=0o644)
            _atomic_write_json(out_path, payload, mode=0o644)
            return {
                "status": "fallback",
                "publish_date": payload.get("publish_date"),
                "fetched_at": payload.get("fetched_at"),
                "categories": len(payload.get("categories") or []),
                "stale": True,
                "error": str(exc),
            }
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Refresh LM Arena Leaderboard snapshot")
    parser.add_argument("--offline", action="store_true", help="Rebuild web/arena.json from local cache only")
    parser.add_argument("--force", action="store_true", help="Ignore freshness window and fetch now")
    parser.add_argument("--max-age-hours", type=float, default=12.0, help="Skip network if cache is newer than N hours")
    args = parser.parse_args(argv)
    try:
        result = refresh_arena(offline=args.offline, force=args.force, max_age_hours=args.max_age_hours)
    except ArenaFetchError as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
