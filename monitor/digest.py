"""Print posts recorded by check.py in the recent window."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVENTS_PATH = ROOT / "data" / "events.jsonl"
OFFERS_PATH = ROOT / "data" / "open-offers.json"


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


def load_events(hours: float, now: datetime | None = None) -> list[dict]:
    if not EVENTS_PATH.exists():
        return []
    anchor = now or datetime.now(timezone.utc)
    cutoff = anchor - timedelta(hours=hours)
    events: list[dict] = []
    for lineno, line in enumerate(EVENTS_PATH.read_text(encoding="utf-8").splitlines(), start=1):
        raw = line.strip()
        if not raw:
            continue
        try:
            event = json.loads(raw)
        except json.JSONDecodeError as exc:
            print(f"skipping malformed event line {lineno}: {exc}", file=sys.stderr)
            continue
        if not isinstance(event, dict):
            continue
        when = _parse_iso(event.get("created_at") or event.get("seen_at"))
        if when is None:
            continue
        if when >= cutoff:
            events.append(event)
    events.sort(key=lambda event: event.get("created_at") or event.get("seen_at") or "", reverse=True)
    return events


def load_open_offers(now: datetime) -> list[dict]:
    if not OFFERS_PATH.exists():
        return []
    offers = json.loads(OFFERS_PATH.read_text(encoding="utf-8"))
    if not isinstance(offers, list):
        return []
    open_offers = []
    for offer in offers:
        if not isinstance(offer, dict):
            continue
        expires = _parse_iso(offer.get("expires_at"))
        if expires is None or expires >= now:
            open_offers.append(offer)
    return open_offers


def main() -> None:
    parser = argparse.ArgumentParser(description="Show recently recorded quota posts")
    parser.add_argument("--hours", type=float, default=36)
    args = parser.parse_args()
    now = datetime.now(timezone.utc)
    payload = {
        "hours": args.hours,
        "generated_at": now.isoformat(),
        "open_offers": load_open_offers(now),
        "events": load_events(args.hours, now=now),
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
