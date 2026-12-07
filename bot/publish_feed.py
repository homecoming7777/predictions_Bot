"""
Merge a fresh feed/upcoming.json with the copy already published on the
`predictions-feed` branch.

Adds `matches_changed_at`: kept from the published copy while the
gameweek and its set of matches (teams + competition) stay the same, set
to now when they change. Kickoff-time edits alone don't count as a
change, so readers aren't re-notified for them.

Usage:
    python3 bot/publish_feed.py NEW_FEED PUBLISHED_FEED OUT_FEED

Standard library only. Prints "changed" or "unchanged".
"""

from datetime import datetime, timezone
import json
import sys


def _load(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def match_set(feed):
    return (
        (feed or {}).get("gameweek"),
        sorted(
            (
                str(m.get("home_team") or ""),
                str(m.get("away_team") or ""),
                str(m.get("competition") or ""),
            )
            for m in (feed or {}).get("matches") or []
        ),
    )


def merge(new, old, now=None):
    now = now or datetime.now(timezone.utc)
    merged = dict(new)
    if old and match_set(old) == match_set(new) and old.get("matches_changed_at"):
        merged["matches_changed_at"] = old["matches_changed_at"]
    else:
        merged["matches_changed_at"] = now.isoformat(timespec="seconds")
    return merged


def main(argv):
    new_path, old_path, out_path = argv[1:4]
    new = _load(new_path)
    if new is None:
        print("unchanged")
        return 0
    old = _load(old_path)
    merged = merge(new, old)
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(merged, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    print("changed" if merged != old else "unchanged")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
