"""
football-data.org results provider - for "Other Leagues" matches.

Official, documented API with a free tier (needs a free API key):
    https://www.football-data.org/  ->  "Get your free API key"

Free tier covers: Champions League (CL), LaLiga (PD), Serie A (SA),
Bundesliga (BL1), Ligue 1 (FL1), Eredivisie (DED), Primeira Liga (PPL),
Championship (ELC), Premier League (PL), Euro (EC), World Cup (WC),
Brasileirão (BSA). Rate limit: 10 requests/minute.

Set the key in the FOOTBALL_DATA_API_TOKEN environment variable /
GitHub secret. Without it this provider is simply skipped.

Same safety rules as the other providers:
- only FINISHED matches decided in regular time are usable;
- extra time / penalties -> "needs_manual_entry";
- both teams must match (home->home, away->away), kickoff within the
  tolerance window, exactly one candidate.
"""

from datetime import datetime, timedelta, timezone
import time

import requests

from .espn_results import (
    KICKOFF_TOLERANCE_HOURS,
    _norm,
    names_match,
    site_kickoff_utc,
)


BASE_URL = "https://api.football-data.org/v4"

FREE_COMPETITIONS = [
    "CL", "PD", "SA", "BL1", "FL1", "DED", "PPL", "ELC", "PL", "EC", "WC", "BSA",
]

COMPETITION_CODES = {
    "premier league": ["PL"],
    "epl": ["PL"],
    "champions league": ["CL"],
    "uefa champions league": ["CL"],
    "ucl": ["CL"],
    "laliga": ["PD"],
    "la liga": ["PD"],
    "liga": ["PD"],
    "serie a": ["SA"],
    "seria a": ["SA"],
    "bundesliga": ["BL1"],
    "ligue 1": ["FL1"],
    "ligue1": ["FL1"],
    "eredivisie": ["DED"],
    "primeira liga": ["PPL"],
    "liga portugal": ["PPL"],
    "championship": ["ELC"],
    "euro": ["EC"],
    "world cup": ["WC"],
}


POSTPONED_STATUSES = {"POSTPONED", "SUSPENDED", "CANCELLED", "CANCELED"}


def codes_for_competition(competition):
    return COMPETITION_CODES.get(_norm(competition)) or list(FREE_COMPETITIONS)


def _parse_utc(value):
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _as_team(team):
    team = team or {}
    return {
        "displayName": team.get("name"),
        "shortDisplayName": team.get("shortName"),
        "name": team.get("shortName") or team.get("name"),
    }


def match_to_result(fd_match):
    status = str(fd_match.get("status") or "").upper()
    score = fd_match.get("score") or {}
    duration = str(score.get("duration") or "REGULAR").upper()

    base = {
        "provider": "football_data",
        "provider_fixture_id": fd_match.get("id"),
        "football_data_status": status or None,
    }

    if status in POSTPONED_STATUSES:
        return {**base, "status": "postponed", "reason": f"football_data_{status.lower()}"}

    if status != "FINISHED":
        return {**base, "status": "pending", "reason": "football_data_not_finished"}

    if duration != "REGULAR":
        return {
            **base,
            "status": "needs_manual_entry",
            "reason": "decided_after_extra_time_or_penalties",
        }

    full_time = score.get("fullTime") or {}

    try:
        home_score = int(full_time.get("home"))
        away_score = int(full_time.get("away"))
    except (TypeError, ValueError):
        return {**base, "status": "pending", "reason": "football_data_final_without_score"}

    return {
        **base,
        "status": "final",
        "home_team": (fd_match.get("homeTeam") or {}).get("name"),
        "away_team": (fd_match.get("awayTeam") or {}).get("name"),
        "home_score": home_score,
        "away_score": away_score,
    }


class FootballDataClient:
    def __init__(self, token, session=None, sleep=None):
        token = (token or "").strip()
        if not token:
            raise ValueError("FOOTBALL_DATA_API_TOKEN is empty.")

        self.session = session or requests.Session()
        self.session.headers.update(
            {
                "X-Auth-Token": token,
                "Accept": "application/json",
                "User-Agent": "FPL-Fixture-Bot/1.0",
            }
        )
        self._cache = {}
        self._sleep = sleep or time.sleep

    def _get(self, path, params=None):
        """GET with one polite retry when the 10 requests/minute limit hits."""

        for attempt in range(2):
            response = self.session.get(
                f"{BASE_URL}{path}", params=params or {}, timeout=30
            )

            if response.status_code == 429 and attempt == 0:
                try:
                    wait = int(response.headers.get("X-RequestCounter-Reset") or 60)
                except ValueError:
                    wait = 60
                self._sleep(min(max(wait, 1), 65))
                continue

            response.raise_for_status()
            return response.json()

        response.raise_for_status()
        return {}

    def matches(self, start_date, end_date, competitions=None):
        """
        Matches between two dates (inclusive), one request, cached per
        run. Defaults to every free-tier competition.
        """

        codes = ",".join(competitions or FREE_COMPETITIONS)
        key = (start_date.isoformat(), end_date.isoformat(), codes)

        if key in self._cache:
            return self._cache[key]

        payload = self._get(
            "/matches",
            {
                "dateFrom": start_date.isoformat(),
                "dateTo": end_date.isoformat(),
                "competitions": codes,
            },
        )

        data = payload.get("matches") if isinstance(payload, dict) else None

        if not isinstance(data, list):
            data = []

        self._cache[key] = data

        return data

    def standings(self, code):
        """{team_id: league position} for a competition (cached)."""

        key = ("standings", code)

        if key in self._cache:
            return self._cache[key]

        payload = self._get(f"/competitions/{code}/standings")

        positions = {}

        for block in (payload or {}).get("standings") or []:
            if str(block.get("type") or "TOTAL").upper() != "TOTAL":
                continue
            for row in block.get("table") or []:
                team_id = (row.get("team") or {}).get("id")
                if team_id is not None and row.get("position") is not None:
                    positions.setdefault(int(team_id), int(row["position"]))

        self._cache[key] = positions

        return positions


_CLIENTS = {}


def get_client(token):
    """One shared client per run, so caches and rate limits are shared."""

    token = (token or "").strip()

    if token not in _CLIENTS:
        _CLIENTS[token] = FootballDataClient(token)

    return _CLIENTS[token]


def find_fd_match(client, match, site_tz):
    """
    The football-data.org match for a site match (any status).
    Returns (fd_match | None, error_reason | None).
    """

    kickoff = site_kickoff_utc(match, site_tz)

    if kickoff is None:
        return None, "invalid_match_date"

    start = (kickoff - timedelta(days=1)).date()
    end = (kickoff + timedelta(days=1)).date()

    allowed_codes = set(codes_for_competition(match.get("competition")))
    tolerance = timedelta(hours=KICKOFF_TOLERANCE_HOURS)

    candidates = {}

    for fd_match in client.matches(start, end):
        if not isinstance(fd_match, dict):
            continue

        code = str((fd_match.get("competition") or {}).get("code") or "").upper()

        if code and code not in allowed_codes:
            continue

        when = _parse_utc(fd_match.get("utcDate"))

        if when is None or abs(when - kickoff) > tolerance:
            continue

        if not names_match(match.get("home_team"), _as_team(fd_match.get("homeTeam"))):
            continue

        if not names_match(match.get("away_team"), _as_team(fd_match.get("awayTeam"))):
            continue

        candidates[str(fd_match.get("id"))] = fd_match

    if not candidates:
        return None, None

    if len(candidates) > 1:
        return None, "multiple_matching_matches"

    return next(iter(candidates.values())), None


def find_result_for_match(client, match, site_tz):
    fd_match, error = find_fd_match(client, match, site_tz)

    if error == "invalid_match_date":
        return {"provider": "football_data", "status": "error", "reason": error}

    if error == "multiple_matching_matches":
        return {"provider": "football_data", "status": "ambiguous", "reason": error}

    if fd_match is None:
        return None

    result = match_to_result(fd_match)
    result["competition_code"] = (fd_match.get("competition") or {}).get("code")
    result["utc_date"] = fd_match.get("utcDate")

    return result
