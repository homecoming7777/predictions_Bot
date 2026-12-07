"""
Upcoming-gameweek feed.

Writes feed/upcoming.json with the matches of a gameweek exactly as they
are on the website (Premier League + Other Leagues). The workflow then
publishes it to the `predictions-feed` branch, where an outside reader
(e.g. a scheduled AI task that sends prediction suggestions) can see when
a new gameweek is ready, without logging in to the site.

Only public match data is written (teams, competition, kickoff,
deadline). Never raises.

`bot/publish_feed.py` merges in `matches_changed_at`, the time the set
of matches last changed, so a reader can tell when a gameweek is new.
"""

from datetime import datetime, timezone
from pathlib import Path
import json

from bot.espn_results import site_kickoff_utc


FEED_PATH = Path("feed") / "upcoming.json"


def _deadline_for(gameweek, result):
    """Site deadline of `gameweek` from the monitor data, or None."""

    try:
        gw = (result.get("monitor") or {}).get("gameweek") or {}
        if gw.get("gameweek") is not None and int(gw["gameweek"]) == int(gameweek):
            return gw.get("deadline")
    except (TypeError, ValueError):
        pass
    return None


def build_feed(matches, gameweek, site_tz, deadline=None, now=None):
    now = now or datetime.now(timezone.utc)
    rows = []

    for m in matches:
        kickoff = site_kickoff_utc(m, site_tz)
        rows.append(
            {
                "match_id": m.get("id"),
                "home_team": m.get("home_team"),
                "away_team": m.get("away_team"),
                "competition": m.get("competition") or "Premier League",
                "kickoff_site_time": m.get("match_date"),
                "kickoff_utc": kickoff.isoformat() if kickoff else None,
                "has_result": (
                    m.get("home_score") is not None
                    and m.get("away_score") is not None
                ),
            }
        )

    rows.sort(key=lambda r: (r["kickoff_utc"] or "", str(r["match_id"])))

    kickoffs = [r["kickoff_utc"] for r in rows if r["kickoff_utc"]]
    first_kickoff = min(kickoffs) if kickoffs else None

    started = any(r["has_result"] for r in rows) or bool(
        first_kickoff
        and datetime.fromisoformat(first_kickoff) <= now
    )

    return {
        "gameweek": int(gameweek),
        "site_timezone": site_tz,
        "deadline_site_time": deadline,
        "first_kickoff_utc": first_kickoff,
        "match_count": len(rows),
        "premier_league_count": sum(
            1 for r in rows
            if (r["competition"] or "").strip().casefold() == "premier league"
        ),
        "started": started,
        "matches": rows,
    }


def write_upcoming_feed(site, config, gameweek, result, path=FEED_PATH):
    """Read the gameweek's matches from the site, save and return the feed."""

    if gameweek is None:
        return None

    try:
        response = site.api("matches", gameweek)
        matches = response.get("matches", []) or []
        if not matches:
            return None

        feed = build_feed(
            matches,
            gameweek,
            config.site_timezone,
            deadline=_deadline_for(gameweek, result),
        )

        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(feed, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        result["upcoming_feed"] = {
            "gameweek": feed["gameweek"],
            "matches": feed["match_count"],
            "started": feed["started"],
        }
        return feed
    except Exception as exc:
        result["upcoming_feed"] = {"error": f"{type(exc).__name__}: {exc}"}
        return None
