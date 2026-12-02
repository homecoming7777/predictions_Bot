"""
Run gate - decides whether the full bot should run now.

Runs on GitHub Actions in a few seconds (standard
library only, no browser, no site login). The full bot then runs only:

1. when a match on the website has ended (kickoff + MATCH_END_MINUTES)
   and still has no result, and
2. when the last full run is about an hour old (safety run: deadline
   emails, next-gameweek import), and
3. whenever there is no match schedule yet.

`--sleep` prints how many seconds the chain waiter should wait before
starting the next run (next match end, retry, or at most one hour).

The schedule file (state/match_schedule.json) is written by the full
bot at the end of every run with the kickoff times (UTC) of the
current gameweek's matches that still have no result.

Usage:
    python3 bot/gate.py [schedule_path]
    python3 bot/gate.py --sleep [schedule_path]

Writes `run=true|false` and `reason=...` to $GITHUB_OUTPUT when set.
"""

from datetime import datetime, timedelta, timezone
import json
import os
import sys


MATCH_END_MINUTES = 120       # 90' + half-time + stoppage + provider delay
SAFETY_RUN_MINUTES = 55       # run at least about once an hour
RETRY_MINUTES = 20            # match over but result not published yet
MAX_SLEEP_MINUTES = 60
MIN_SLEEP_SECONDS = 60

DEFAULT_PATH = os.path.join("state", "match_schedule.json")


def _parse(value):
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _match_ends(schedule):
    end_after = timedelta(minutes=MATCH_END_MINUTES)
    ends = []
    for match in (schedule or {}).get("pending_matches") or []:
        kickoff = _parse(match.get("kickoff_utc"))
        if kickoff is not None:
            ends.append((kickoff + end_after, match))
    return sorted(ends, key=lambda item: item[0])


def decide(schedule, now):
    """
    Returns (run: bool, reason: str).
    `schedule` is the parsed JSON dict, or None when there is no file.

    Robust to skipped scheduled runs: any match that has ended and still
    has no result makes the bot run, however late this check happens.
    """

    if schedule is None:
        return True, "no match schedule yet"

    for ends, match in _match_ends(schedule):
        if ends <= now:
            return True, (
                f"match ended without result: {match.get('home_team')} vs "
                f"{match.get('away_team')}"
            )

    written = _parse(schedule.get("written_at"))

    if written is None or now - written >= timedelta(minutes=SAFETY_RUN_MINUTES):
        return True, "hourly safety run"

    return False, "no match has ended since the last run"


def sleep_seconds(schedule, now):
    """
    How long the chain waiter should wait before starting the next run:
    - a match is over but its result is still missing -> retry in 20 min;
    - otherwise wake up when the next match ends;
    - never more than 60 min (hourly safety run), never under 1 min.
    """

    wait = timedelta(minutes=MAX_SLEEP_MINUTES)

    for ends, _ in _match_ends(schedule):
        if ends <= now:
            wait = min(wait, timedelta(minutes=RETRY_MINUTES))
        else:
            wait = min(wait, ends - now)

    return max(MIN_SLEEP_SECONDS, int(wait.total_seconds()))


def load(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)

    want_sleep = "--sleep" in argv
    argv = [a for a in argv if a != "--sleep"]
    path = argv[0] if argv else DEFAULT_PATH

    now = datetime.now(timezone.utc)

    if want_sleep:
        seconds = sleep_seconds(load(path), now)
        print(seconds)
        return 0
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
