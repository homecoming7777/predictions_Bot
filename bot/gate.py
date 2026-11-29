"""
Run gate - decides whether the full bot should run now.

Runs every 15 minutes on GitHub Actions in a few seconds (standard
library only, no browser, no site login). The full bot then runs only:

1. right after a match on the website ends
   (kickoff + MATCH_END_MINUTES, for RUN_WINDOW_MINUTES), and
2. once every hour as a safety run (deadline emails, next-gameweek
   import, and matches that finished late or were not found yet), and
3. whenever there is no match schedule yet.

The schedule file (state/match_schedule.json) is written by the full
bot at the end of every run with the kickoff times (UTC) of the
current gameweek's matches that still have no result.

Usage:
    python3 bot/gate.py [schedule_path]

Writes `run=true|false` and `reason=...` to $GITHUB_OUTPUT when set.
"""

from datetime import datetime, timedelta, timezone
import json
import os
import sys


MATCH_END_MINUTES = 120       # 90' + half-time + stoppage + provider delay
RUN_WINDOW_MINUTES = 20       # gate runs every 15 min -> at least one hit
SAFETY_RUN_MINUTE_MAX = 14    # first gate slot of each hour runs the bot

DEFAULT_PATH = os.path.join("state", "match_schedule.json")


def _parse(value):
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def decide(schedule, now):
    """
    Returns (run: bool, reason: str).
    `schedule` is the parsed JSON dict, or None when there is no file.
    """

    if schedule is None:
        return True, "no match schedule yet"

    if now.minute <= SAFETY_RUN_MINUTE_MAX:
        return True, "hourly safety run"

    end_after = timedelta(minutes=MATCH_END_MINUTES)
    window = timedelta(minutes=RUN_WINDOW_MINUTES)

    for match in schedule.get("pending_matches") or []:
        kickoff = _parse(match.get("kickoff_utc"))

        if kickoff is None:
            continue

        ends = kickoff + end_after

        if ends <= now < ends + window:
            return True, (
                f"match ended: {match.get('home_team')} vs "
                f"{match.get('away_team')}"
            )

    return False, "no match has just ended"


def load(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    path = argv[0] if argv else DEFAULT_PATH

    now = datetime.now(timezone.utc)
    run, reason = decide(load(path), now)

    print(f"[gate] {now:%Y-%m-%d %H:%M} UTC -> run={str(run).lower()} ({reason})")

    out = os.getenv("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as fh:
            fh.write(f"run={str(run).lower()}\n")
            fh.write(f"reason={reason}\n")

    return 0


if __name__ == "__main__":
    sys.exit(main())
