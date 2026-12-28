#!/usr/bin/env python3
"""Export sanitized, compact static feeds for the Reset-Board WeChat Mini Program.

Reads Reset-Board's generated web/status.json and web/arena.json (plus optional
data/arena-history.json), strips URLs, local paths, grey-market/sensitive terms,
and non-quota chatter, then writes:
  1. miniprogram/data/feed.json           (upload to static HTTPS host)
  2. miniprogram/data/fallback-feed.js    (bundled offline snapshot for zero-error cold start)
"""

from __future__ import annotations

import argparse
import json
import re
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any

CST = timezone(timedelta(hours=8))

MODEL_ORDER = ["codex", "claude", "antigravity", "grok"]

CATEGORY_META = {
    "overall": {"shortLabel": "综合总榜", "sceneHint": "全能日常主力（去注水 Style Control）"},
    "coding": {"shortLabel": "编程 Coding", "sceneHint": "写代码 / 重构 / 修 Bug"},
    "agent": {"shortLabel": "Agent 智能体", "sceneHint": "多步工具调用 / 自主工程闭环"},
    "webdev": {"shortLabel": "Web 开发", "sceneHint": "前端页面 / 全栈原型"},
    "hard_prompts": {"shortLabel": "高难推理", "sceneHint": "复杂架构 / 数学与硬核推理"},
    "vision": {"shortLabel": "视觉 Vision", "sceneHint": "多模态看图 / UI 还原"},
}

LIGHTWEIGHT_RE = re.compile(
    r"(?:^|[\s\-_/(])(flash|mini|haiku|nano|lite|fast)(?:$|[\s\-_/)])",
    re.IGNORECASE,
)

COST_EFFECTIVE_FAMILY_RE = re.compile(
    r"(?:^|[\s\-_/(])(deepseek|qwen|glm|kimi|llama|mistral|gemma)(?:$|[\s\-_/)])",
    re.IGNORECASE,
)

LEVEL_LABELS = {
    "reset": "额度重置",
    "alert": "额度动态",
    "promo": "官方福利",
    "watch": "官方动态",
    "launch": "更新动态",
    "incident": "限流/波动",
    "signal": "官方动态",
}

SENSITIVE_PATTERNS = (
    re.compile(r"/Users/[^\s\"']+"),
    re.compile(r"sk-[A-Za-z0-9_-]{12,}"),
    re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
)

URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
GREY_TERMS_RE = re.compile(
    r"(白嫖|羊毛|薅|翻墙|VPN|梯子|科学上网|代理|推特|Twitter|代充|拼车|资讯)",
    re.IGNORECASE,
)
AGY_RE = re.compile(r"\bAGY\b")
BANKED_RESET_RE = re.compile(r"\bbanked\s+reset\b", re.IGNORECASE)

SIGNAL_NOISE_RE = re.compile(
    r"(cyber\s+defenders|daybreak|merry\s+christmas\s+chubby|generate\s+sound|animation\s+work|localized\s+to\s+\d+\s+languages|deploy\s+their\s+apps)",
    re.IGNORECASE,
)

SIGNAL_QUOTA_RE = re.compile(
    r"(\b(?:reset|resets|resetting|quota|2x|double[ds]?|usage|limits?|fast\s+mode|credits?|holiday\s+(?:surprise|reset|promo))\b|back\s+to\s+100%|翻倍|重置|额度|福利|用量)",
    re.IGNORECASE,
)


def sanitize_text(value: Any, max_len: int = 260) -> str:
    if not isinstance(value, str):
        return ""
    text = value.replace("\r\n", "\n").replace("\r", "\n").strip()
    text = URL_RE.sub("", text)
    for pat in SENSITIVE_PATTERNS:
        text = pat.sub("[已脱敏]", text)
    text = AGY_RE.sub("Antigravity", text)
    text = BANKED_RESET_RE.sub("预存额度重置", text)
    text = GREY_TERMS_RE.sub("", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"\n[ \t]+", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) > max_len:
        text = text[: max_len - 1].rstrip() + "…"
    return text


def format_cst(iso_str: str | None) -> str:
    if not iso_str:
        return datetime.now(CST).strftime("%Y-%m-%d %H:%M")
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        return dt.astimezone(CST).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return str(iso_str)[:16]


def clean_model_display_name(name: str) -> str:
    cleaned = sanitize_text(name, 80)
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned


def is_value_pick(entry: dict[str, Any]) -> bool:
    if entry.get("open_weight"):
        return True
    name_l = str(entry.get("model_name", "")).lower()
    return bool(LIGHTWEIGHT_RE.search(name_l) or COST_EFFECTIVE_FAMILY_RE.search(name_l))


def infer_value_tag(entry: dict[str, Any]) -> str:
    if entry.get("open_weight"):
        return "开源可自部署"
    name_l = str(entry.get("model_name", "")).lower()
    if LIGHTWEIGHT_RE.search(name_l):
        return "轻量高性价比"
    if COST_EFFECTIVE_FAMILY_RE.search(name_l):
        return "高性价比梯队"
    return "旗舰主力"


def build_models(status: dict[str, Any]) -> list[dict[str, Any]]:
    raw_models = status.get("models") or []
    by_id = {m.get("id"): m for m in raw_models if isinstance(m, dict)}
    ordered_ids = [mid for mid in MODEL_ORDER if mid in by_id] + [
        m.get("id") for m in raw_models if isinstance(m, dict) and m.get("id") not in MODEL_ORDER
    ]
    out: list[dict[str, Any]] = []
    for mid in ordered_ids:
        m = by_id[mid]
        forecast = m.get("forecast") or {}
        next_on = forecast.get("mark_on") or forecast.get("next_on") or ""
        out.append(
            {
                "id": str(mid),
                "name": sanitize_text(m.get("name") or mid, 40),
                "summary": sanitize_text(m.get("summary") or "", 140),
                "activePerk": bool(m.get("active_perk")),
                "resets": int(m.get("resets") or 0),
                "gap": sanitize_text(m.get("gap") or "-", 24),
                "probability": int(m.get("probability") or 0),
                "window": sanitize_text(m.get("window") or "-", 24),
                "lastReset": sanitize_text(forecast.get("last") or "-", 24),
                "nextHint": sanitize_text(next_on, 24),
                "overdue": bool(forecast.get("overdue")),
            }
        )
    return out


def build_offers(status: dict[str, Any]) -> list[dict[str, Any]]:
    offers: list[dict[str, Any]] = []
    for item in status.get("offers") or []:
        if not isinstance(item, dict):
            continue
        title = sanitize_text(item.get("title") or item.get("ends_title") or "官方限时福利", 80)
        detail = sanitize_text(item.get("detail") or item.get("text") or "", 220)
        product = sanitize_text(item.get("product") or item.get("org") or "AI 平台", 40)
        org = sanitize_text(item.get("org") or product, 40)
        due = sanitize_text(item.get("due") or item.get("expires_label") or "", 60)
        action = sanitize_text(item.get("action") or "查看活动", 24)
        if "申请已截止" in detail:
            action = "已开通生效中"
        expires_at = sanitize_text(item.get("expires_at") or item.get("ends_at") or item.get("due_at") or "", 40)
        expires_label = sanitize_text(item.get("expires_label") or due, 80)
        copy_text = (
            f"【{product} · {title}】\n"
            f"状态：{action}\n"
            f"截止：{expires_label or due}\n"
            f"要点：{detail}\n"
            f"（来自 Reset-Board 重置雷达）"
        )
        offers.append(
            {
                "id": str(item.get("id") or f"offer-{len(offers)+1}"),
                "org": org,
                "product": product,
                "model": str(item.get("model") or "other"),
                "title": title,
                "detail": detail,
                "action": action,
                "due": due,
                "expiresAt": expires_at,
                "expiresLabel": expires_label,
                "copyText": copy_text,
            }
        )
    return offers


def build_signals(status: dict[str, Any], limit: int = 18) -> list[dict[str, Any]]:
    signals: list[dict[str, Any]] = []
    for item in status.get("signals") or []:
        if not isinstance(item, dict):
            continue
        raw_text = str(item.get("text") or "")
        raw_reason = str(item.get("reason") or "")
        if SIGNAL_NOISE_RE.search(raw_text) or SIGNAL_NOISE_RE.search(raw_reason):
            continue
        # Only keep items whose body genuinely conveys quota/reset/promo/2x signals
        if not SIGNAL_QUOTA_RE.search(raw_text):
            continue

        text = sanitize_text(raw_text, 180)
        if not text:
            continue
        level = str(item.get("level") or "signal").lower()
        level_label = LEVEL_LABELS.get(level, "官方动态")
        org = sanitize_text(item.get("org") or item.get("name") or "官方", 32)
        model = str(item.get("model") or "other")
        reason = sanitize_text(raw_reason, 60)
        time_label = sanitize_text(item.get("created_at_cn") or format_cst(item.get("created_at")), 40)
        copy_text = f"【{org} · {level_label}】({time_label})\n{text}\n（来自 Reset-Board 重置雷达）"
        signals.append(
            {
                "id": str(item.get("id") or f"sig-{len(signals)+1}"),
                "org": org,
                "model": model,
                "level": level,
                "levelLabel": level_label,
                "reason": reason,
                "summary": text,
                "timeLabel": time_label,
                "copyText": copy_text,
            }
        )
        if len(signals) >= limit:
            break
    return signals


def build_arena(arena: dict[str, Any], history: dict[str, Any] | None) -> dict[str, Any]:
    categories_out: list[dict[str, Any]] = []
    history_cats = (history or {}).get("categories") if isinstance(history, dict) else {}

    for cat in arena.get("categories") or []:
        if not isinstance(cat, dict):
            continue
        cid = str(cat.get("id") or "overall")
        meta = CATEGORY_META.get(cid, {"shortLabel": cat.get("label") or cid, "sceneHint": ""})
        entries_out: list[dict[str, Any]] = []
        seen_names: set[str] = set()
        for entry in cat.get("entries") or []:
            if not isinstance(entry, dict):
                continue
            model_name = clean_model_display_name(entry.get("model_name") or "")
            if not model_name:
                continue
            dedup_key = model_name.lower()
            if dedup_key in seen_names:
                continue
            seen_names.add(dedup_key)

            rating = round(float(entry.get("rating") or 0), 1)
            ci_margin = round(float(entry.get("ci_margin") or 0), 1)
            rank_delta = entry.get("rank_delta")
            rating_delta = entry.get("rating_delta")
            entries_out.append(
                {
                    "rank": int(entry.get("rank") or len(entries_out) + 1),
                    "modelName": model_name,
                    "orgId": str(entry.get("org_id") or "other").lower(),
                    "orgName": sanitize_text(entry.get("org_name") or "Other", 28),
                    "rating": rating,
                    "ciMargin": ci_margin,
                    "votes": int(entry.get("votes") or 0),
                    "rankDelta": int(rank_delta) if isinstance(rank_delta, (int, float)) else None,
                    "ratingDelta": round(float(rating_delta), 1) if isinstance(rating_delta, (int, float)) else None,
                    "openWeight": bool(entry.get("open_weight")),
                    "license": sanitize_text(entry.get("license") or "Proprietary", 28),
                    "isNew": bool(entry.get("is_new")),
                    "valuePick": is_value_pick(entry),
                    "valueTag": infer_value_tag(entry),
                }
            )

        movers = []
        for e in entries_out:
            if e["rankDelta"] is not None and e["rankDelta"] != 0:
                movers.append(
                    {
                        "modelName": e["modelName"],
                        "orgName": e["orgName"],
                        "rank": e["rank"],
                        "rankDelta": e["rankDelta"],
                        "ratingDelta": e["ratingDelta"],
                        "rating": e["rating"],
                    }
                )
        movers.sort(key=lambda x: (-abs(x["rankDelta"]), x["rank"]))

        snapshots_count = 0
        if isinstance(history_cats, dict) and isinstance(history_cats.get(cid), list):
            snapshots_count = len(history_cats.get(cid))

        categories_out.append(
            {
                "id": cid,
                "label": sanitize_text(cat.get("label") or meta["shortLabel"], 24),
                "shortLabel": meta["shortLabel"],
                "sceneHint": meta["sceneHint"],
                "publishDate": sanitize_text(cat.get("publish_date") or arena.get("publish_date") or "", 20),
                "comparedTo": sanitize_text(cat.get("compared_to") or "", 20),
                "totalModels": int(cat.get("total_models") or len(entries_out)),
                "historySnapshots": snapshots_count,
                "movers": movers[:6],
                "entries": entries_out,
            }
        )

    highlights_raw = arena.get("highlights") or {}
    highlights: dict[str, Any] = {}
    for key in ("overall_top", "coding_top", "webdev_top", "open_weight_top", "vision_top", "challenger_top"):
        h = highlights_raw.get(key)
        if isinstance(h, dict):
            highlights[key] = {
                "modelName": clean_model_display_name(h.get("model_name") or ""),
                "orgName": sanitize_text(h.get("org_name") or "", 28),
                "orgId": str(h.get("org_id") or "other").lower(),
                "rating": round(float(h.get("rating") or 0), 1),
                "rank": int(h.get("rank") or 1),
            }

    return {
        "publishDate": sanitize_text(arena.get("publish_date") or "", 20),
        "sourceName": sanitize_text((arena.get("source") or {}).get("name_zh") or "Chatbot Arena 盲测榜单", 40),
        "categories": categories_out,
        "highlights": highlights,
    }


def export_feed(status_path: Path, arena_path: Path, history_path: Path | None) -> dict[str, Any]:
    status = json.loads(status_path.read_text(encoding="utf-8"))
    arena = json.loads(arena_path.read_text(encoding="utf-8"))
    history = None
    if history_path and history_path.exists():
        try:
            history = json.loads(history_path.read_text(encoding="utf-8"))
        except Exception:
            history = None

    checked_at = status.get("last_success_at") or status.get("checked_at") or datetime.now(timezone.utc).isoformat()
    feed = {
        "schemaVersion": 1,
        "meta": {
            "appName": "重置雷达",
            "updatedAt": checked_at,
            "updatedLabel": format_cst(checked_at),
            "historyFrom": sanitize_text(status.get("history_from") or "", 20),
            "historyTo": sanitize_text(status.get("history_to") or "", 20),
            "arenaPublishDate": sanitize_text(arena.get("publish_date") or "", 20),
            "sourceNote": "数据源自公开官方公告与 LMArena 公开盲测集，纯只读效率看板",
        },
        "models": build_models(status),
        "offers": build_offers(status),
        "signals": build_signals(status),
        "arena": build_arena(arena, history),
    }
    return feed


def main() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    default_mp_data = repo_root.parent / "miniprogram" / "data"

    parser = argparse.ArgumentParser(description="Export static JSON/JS feed for Reset-Board WeChat Mini Program.")
    parser.add_argument("--status", type=Path, default=repo_root / "web" / "status.json")
    parser.add_argument("--arena", type=Path, default=repo_root / "web" / "arena.json")
    parser.add_argument("--history", type=Path, default=repo_root / "data" / "arena-history.json")
    parser.add_argument("--out-json", type=Path, default=default_mp_data / "feed.json")
    parser.add_argument("--out-js", type=Path, default=default_mp_data / "fallback-feed.js")
    args = parser.parse_args()

    feed = export_feed(args.status, args.arena, args.history)

    args.out_json.parent.mkdir(parents=True, exist_ok=True)
    args.out_js.parent.mkdir(parents=True, exist_ok=True)

    json_str = json.dumps(feed, ensure_ascii=False, separators=(",", ":"))
    pretty_json = json.dumps(feed, ensure_ascii=False, indent=2) + "\n"
    args.out_json.write_text(pretty_json, encoding="utf-8")

    js_content = (
        "// Auto-generated by reset-board/scripts/export_miniprogram_feed.py\n"
        "// Bundled offline snapshot for instant cold-start and zero-network review safety.\n"
        f"module.exports = {json_str};\n"
    )
    args.out_js.write_text(js_content, encoding="utf-8")

    # Automatically mirror fresh offline snapshots into standalone split Mini-Program packages if present
    for sibling_name in ("miniprogram-reset", "miniprogram-arena"):
        sibling_data = repo_root.parent / sibling_name / "data"
        if sibling_data.parent.is_dir():
            sibling_data.mkdir(parents=True, exist_ok=True)
            (sibling_data / "feed.json").write_text(pretty_json, encoding="utf-8")
            (sibling_data / "fallback-feed.js").write_text(js_content, encoding="utf-8")

    total_entries = sum(len(c["entries"]) for c in feed["arena"]["categories"])
    print(
        f"[export_miniprogram_feed] OK | models={len(feed['models'])} offers={len(feed['offers'])} "
        f"signals={len(feed['signals'])} categories={len(feed['arena']['categories'])} "
        f"arena_entries={total_entries} | json={len(pretty_json.encode('utf-8'))}B js={len(js_content.encode('utf-8'))}B"
    )


if __name__ == "__main__":
    main()
