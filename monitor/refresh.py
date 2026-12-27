#!/usr/bin/env python3
"""Unified refresh and freshness validator for reset-board.

Runs monitor/check.py, rebuilds web/status.json, and checks data integrity
and freshness (expired offers, mismatched ends_at/expires_at, history window
bounds, corrupt JSONL, stale snapshots, and status.json drift).
"""

from __future__ import annotations

import argparse
import fcntl
import json
import subprocess
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
MONITOR_DIR = ROOT / "monitor"
DATA_DIR = ROOT / "data"
WEB_DIR = ROOT / "web"

PT = ZoneInfo("America/Los_Angeles")
VALID_MODELS = {"claude", "codex", "antigravity", "grok"}
VALID_HISTORY_KINDS = {"reset", "banked", "perk"}
VALID_CAUSES = {"launch", "incident", "gift"}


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


def _parse_day(raw: str | None) -> date | None:
    if not raw or not isinstance(raw, str):
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


def _load_json_checked(path: Path, errors: list[str]):
    if not path.exists():
        errors.append(f"missing file: {path.relative_to(ROOT) if path.is_relative_to(ROOT) else path}")
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        errors.append(f"invalid JSON in {path.name}: {exc}")
        return None


def validate_data(
    *,
    root: Path = ROOT,
    now: datetime | None = None,
    max_age_hours: float = 48.0,
    history_lag_days: int = 7,
) -> dict:
    """Validate all board data files and report errors + freshness warnings."""
    anchor = now or datetime.now(timezone.utc)
    today_pt = anchor.astimezone(PT).date()
    errors: list[str] = []
    warnings: list[str] = []

    watchlist = _load_json_checked(root / "monitor" / "watchlist.json", errors)
    history = _load_json_checked(root / "data" / "history.json", errors)
    offers = _load_json_checked(root / "data" / "open-offers.json", errors)
    latest = _load_json_checked(root / "data" / "latest.json", errors)
    state = _load_json_checked(root / "data" / "state.json", errors)
    status = _load_json_checked(root / "web" / "status.json", errors)

    if isinstance(watchlist, dict):
        accounts = watchlist.get("accounts")
        if not isinstance(accounts, list) or not accounts:
            errors.append("watchlist.json has no accounts")
    elif watchlist is not None:
        errors.append("watchlist.json root must be an object")

    hist_end: date | None = None
    if isinstance(history, dict):
        hist_start = _parse_day(history.get("from"))
        hist_end = _parse_day(history.get("to"))
        if not hist_start or not hist_end:
            errors.append("history.json has invalid from/to dates")
        elif hist_start > hist_end:
            errors.append(f"history.json from ({hist_start}) is after to ({hist_end})")
        else:
            lag = (today_pt - hist_end).days
            if lag > history_lag_days:
                warnings.append(f"history.json ends {hist_end.isoformat()} ({lag} days behind PT today {today_pt.isoformat()})")
        hist_events = history.get("events")
        if not isinstance(hist_events, list):
            errors.append("history.json events must be a list")
        else:
            for idx, item in enumerate(hist_events):
                if not isinstance(item, dict):
                    errors.append(f"history.json events[{idx}] is not an object")
                    continue
                ev_day = _parse_day(item.get("date"))
                if not ev_day:
                    errors.append(f"history.json events[{idx}] invalid date: {item.get('date')!r}")
                elif hist_start and hist_end and not (hist_start <= ev_day <= hist_end):
                    errors.append(
                        f"history.json events[{idx}] date {ev_day.isoformat()} outside window {hist_start}..{hist_end}"
                    )
                if item.get("model") not in VALID_MODELS:
                    errors.append(f"history.json events[{idx}] unknown model: {item.get('model')!r}")
                if item.get("kind") not in VALID_HISTORY_KINDS:
                    warnings.append(f"history.json events[{idx}] unusual kind: {item.get('kind')!r}")
                if item.get("cause") not in VALID_CAUSES:
                    warnings.append(f"history.json events[{idx}] unusual cause: {item.get('cause')!r}")
    elif history is not None:
        errors.append("history.json root must be an object")

    if isinstance(offers, list):
        for idx, offer in enumerate(offers):
            if not isinstance(offer, dict):
                errors.append(f"open-offers.json[{idx}] is not an object")
                continue
            oid = offer.get("id") or f"index-{idx}"
            expires = None
            if offer.get("expires_at"):
                expires = _parse_iso(offer.get("expires_at"))
                if expires is None:
                    errors.append(f"open-offers.json {oid} invalid expires_at: {offer.get('expires_at')!r}")
                elif expires < anchor:
                    warnings.append(f"open-offers.json {oid} is expired ({offer.get('expires_at')})")
            due_at = None
            if offer.get("due_at"):
                due_at = _parse_iso(offer.get("due_at"))
                if due_at is None:
                    errors.append(f"open-offers.json {oid} invalid due_at: {offer.get('due_at')!r}")
            ends_at = None
            if offer.get("ends_at"):
                ends_at = _parse_iso(offer.get("ends_at"))
                if ends_at is None:
                    errors.append(f"open-offers.json {oid} invalid ends_at: {offer.get('ends_at')!r}")
            if ends_at and expires and abs((ends_at - expires).total_seconds()) > 60:
                warnings.append(
                    f"open-offers.json {oid} expires_at ({offer.get('expires_at')}) differs from ends_at ({offer.get('ends_at')})"
                )
            for day_field in ("due_on", "ends_on"):
                if offer.get(day_field) and _parse_day(offer.get(day_field)) is None:
                    errors.append(f"open-offers.json {oid} invalid {day_field}: {offer.get(day_field)!r}")
    elif offers is not None:
        errors.append("open-offers.json root must be a list")

    events_path = root / "data" / "events.jsonl"
    events_count = 0
    latest_event_at: datetime | None = None
    seen_non_edited: set[str] = set()
    if events_path.exists():
        for lineno, line in enumerate(events_path.read_text(encoding="utf-8").splitlines(), start=1):
            raw = line.strip()
            if not raw:
                continue
            try:
                ev = json.loads(raw)
            except json.JSONDecodeError as exc:
                errors.append(f"events.jsonl line {lineno} invalid JSON: {exc}")
                continue
            if not isinstance(ev, dict):
                errors.append(f"events.jsonl line {lineno} must be an object")
                continue
            events_count += 1
            ev_id = str(ev.get("id") or "")
            if ev_id and not ev.get("edited"):
                if ev_id in seen_non_edited:
                    warnings.append(f"events.jsonl duplicate non-edited id: {ev_id}")
                seen_non_edited.add(ev_id)
            ts = _parse_iso(ev.get("created_at") or ev.get("seen_at"))
            if ts and (latest_event_at is None or ts > latest_event_at):
                latest_event_at = ts
    else:
        errors.append("missing file: data/events.jsonl")

    checked_iso: str | None = None
    if isinstance(latest, dict):
        if latest.get("all_failed"):
            errors.append("latest.json reports all_failed=true")
        src_errors = latest.get("errors") or []
        if src_errors:
            warnings.append(f"latest.json has {len(src_errors)} source error(s)")
        checked_iso = latest.get("last_success_at") or latest.get("checked_at")
        checked_dt = _parse_iso(checked_iso)
        if checked_dt is None:
            errors.append(f"latest.json missing/invalid checked_at: {checked_iso!r}")
        else:
            age_h = (anchor - checked_dt).total_seconds() / 3600
            if age_h > max_age_hours:
                warnings.append(f"latest.json is stale: {age_h:.1f}h old (limit {max_age_hours:.1f}h)")
    elif latest is not None:
        errors.append("latest.json root must be an object")

    if isinstance(state, dict):
        if not isinstance(state.get("seen"), dict):
            errors.append("state.json seen must be an object")
    elif state is not None:
        errors.append("state.json root must be an object")

    if isinstance(status, dict):
        status_checked = status.get("checked_at")
        if isinstance(latest, dict) and status_checked != latest.get("checked_at"):
            warnings.append(
                f"web/status.json checked_at ({status_checked}) differs from data/latest.json ({latest.get('checked_at')})"
            )
    elif status is not None:
        errors.append("web/status.json root must be an object")

    arena_path = root / "web" / "arena.json"
    arena_categories = 0
    arena_publish_date: str | None = None
    if arena_path.exists():
        arena = _load_json_checked(arena_path, errors)
        if isinstance(arena, dict):
            cats = arena.get("categories")
            if not isinstance(cats, list) or not cats:
                errors.append("web/arena.json has no categories")
            else:
                arena_categories = len(cats)
            arena_publish_date = arena.get("publish_date")
            if arena.get("stale"):
                warnings.append(f"web/arena.json is marked stale ({arena.get('error') or 'cached fallback'})")
            arena_fetched = _parse_iso(arena.get("fetched_at"))
            if arena_fetched is None:
                errors.append(f"web/arena.json missing/invalid fetched_at: {arena.get('fetched_at')!r}")
            else:
                arena_age_h = (anchor - arena_fetched).total_seconds() / 3600
                if arena_age_h > max_age_hours:
                    warnings.append(f"web/arena.json is stale: {arena_age_h:.1f}h old (limit {max_age_hours:.1f}h)")
        elif arena is not None:
            errors.append("web/arena.json root must be an object")

    return {
        "checked_at": anchor.isoformat(),
        "ok": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "stats": {
            "accounts": len((watchlist or {}).get("accounts") or []) if isinstance(watchlist, dict) else 0,
            "history_from": history.get("from") if isinstance(history, dict) else None,
            "history_to": hist_end.isoformat() if hist_end else None,
            "history_events": len((history or {}).get("events") or []) if isinstance(history, dict) else 0,
            "open_offers": len(offers) if isinstance(offers, list) else 0,
            "events_jsonl": events_count,
            "latest_event_at": latest_event_at.isoformat() if latest_event_at else None,
            "latest_checked_at": checked_iso,
            "arena_categories": arena_categories,
            "arena_publish_date": arena_publish_date,
        },
    }


def _run_build_status(*, offline: bool) -> dict:
    cmd = [sys.executable, str(WEB_DIR / "build_status.py")]
    if offline:
        cmd.append("--offline")
    proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"build_status.py failed (exit {proc.returncode}): {proc.stderr or proc.stdout}")
    return {"exit_code": proc.returncode, "output": (proc.stdout or "").strip()}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Refresh reset-board data and verify freshness")
    parser.add_argument("--validate-only", action="store_true", help="Only validate existing data files")
    parser.add_argument("--build-only", action="store_true", help="Rebuild web/status.json without polling")
    parser.add_argument("--offline", action="store_true", help="Do not fetch avatars or Arena from the network")
    parser.add_argument("--skip-arena", action="store_true", help="Skip LM Arena leaderboard refresh")
    parser.add_argument("--force-arena", action="store_true", help="Force immediate LM Arena leaderboard fetch")
    parser.add_argument("--arena-max-age-hours", type=float, default=12.0)
    parser.add_argument("--strict", action="store_true", help="Exit non-zero on freshness warnings too")
    parser.add_argument("--max-age-hours", type=float, default=48.0)
    parser.add_argument("--history-lag-days", type=int, default=7)
    args = parser.parse_args(argv)

    summary: dict = {"check": None, "arena": None, "build": None, "validation": None}
    exit_code = 0

    def _run_pipeline() -> None:
        nonlocal exit_code
        if not args.validate_only and not args.build_only:
            sys.path.insert(0, str(MONITOR_DIR))
            import check as check_mod

            report = check_mod.run_check()
            summary["check"] = {
                "checked_at": report.get("checked_at"),
                "attempted_at": report.get("attempted_at"),
                "all_failed": bool(report.get("all_failed")),
                "accounts_ok": len(report.get("counts") or {}),
                "errors": len(report.get("errors") or []),
                "new_alerts": len(report.get("new_alerts") or []),
                "new_watches": len(report.get("new_watches") or []),
                "new_info": len(report.get("new_info") or []),
            }
            if report.get("all_failed"):
                exit_code = 1

        if not args.validate_only and not args.skip_arena:
            sys.path.insert(0, str(MONITOR_DIR))
            import arena_refresh

            try:
                summary["arena"] = arena_refresh.refresh_arena(
                    root=ROOT,
                    offline=args.offline or args.build_only,
                    force=args.force_arena,
                    max_age_hours=args.arena_max_age_hours,
                )
            except Exception as exc:
                summary["arena"] = {"status": "error", "error": str(exc)}

        if not args.validate_only:
            summary["build"] = _run_build_status(offline=args.offline)
            mp_script = ROOT / "scripts" / "export_miniprogram_feed.py"
            if mp_script.exists():
                mp_proc = subprocess.run(
                    [sys.executable, str(mp_script)],
                    cwd=str(ROOT),
                    capture_output=True,
                    text=True,
                    check=False,
                )
                summary["miniprogram_feed"] = {
                    "exit_code": mp_proc.returncode,
                    "ok": mp_proc.returncode == 0,
                }

    if args.validate_only:
        _run_pipeline()
    else:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with (DATA_DIR / ".refresh.lock").open("a", encoding="utf-8") as lock_file:
            fcntl.flock(lock_file, fcntl.LOCK_EX)
            _run_pipeline()

    validation = validate_data(
        root=ROOT,
        max_age_hours=args.max_age_hours,
        history_lag_days=args.history_lag_days,
    )
    summary["validation"] = validation
    if not validation["ok"]:
        exit_code = 1
    if args.strict and validation["warnings"]:
        exit_code = 1

    json.dump(summary, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
