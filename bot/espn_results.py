"""
ESPN results provider - used for "Other Leagues" matches.

FPL only knows Premier League fixtures, so Other Leagues matches
(Champions League, LaLiga, Serie A, Bundesliga, Ligue 1, ...) need a
different source. ESPN's public scoreboard API is free, needs no key,
and covers all of those competitions:

    https://site.api.espn.com/apis/site/v2/sports/soccer/<league>/scoreboard?dates=YYYYMMDD-YYYYMMDD

Safety rules (same spirit as results.py):

1. Only a match ESPN marks as completed at FULL TIME is usable.
2. Matches decided after extra time / penalties are NOT saved
   automatically (the 90-minute score is ambiguous) - they stay pending
   with reason "needs_manual_entry" so the admin enters them by hand.
3. Both teams must match (home->home, away->away), the kickoff must be
   within KICKOFF_TOLERANCE_HOURS of the site's kickoff, and exactly one
   ESPN event may match. Otherwise the match stays pending.
"""

from datetime import datetime, timedelta, timezone
import re
import unicodedata
from zoneinfo import ZoneInfo

import requests


BASE_URL = "https://site.api.espn.com/apis/site/v2/sports/soccer"

KICKOFF_TOLERANCE_HOURS = 36


# Site competition name (normalized with _norm) -> ESPN league slugs.
COMPETITION_SLUGS = {
    "premier league": ["eng.1"],
    "epl": ["eng.1"],
    "champions league": ["uefa.champions"],
    "uefa champions league": ["uefa.champions"],
    "ucl": ["uefa.champions"],
    "europa league": ["uefa.europa"],
    "uefa europa league": ["uefa.europa"],
    "uel": ["uefa.europa"],
    "conference league": ["uefa.europa.conf"],
    "uefa conference league": ["uefa.europa.conf"],
    "europa conference league": ["uefa.europa.conf"],
    "laliga": ["esp.1"],
    "la liga": ["esp.1"],
    "liga": ["esp.1"],
    "serie a": ["ita.1"],
    "seria a": ["ita.1"],
    "bundesliga": ["ger.1"],
    "ligue 1": ["fra.1"],
    "ligue1": ["fra.1"],
    "eredivisie": ["ned.1"],
    "primeira liga": ["por.1"],
    "liga portugal": ["por.1"],
    "botola": ["mar.1"],
    "botola pro": ["mar.1"],
    "saudi pro league": ["ksa.1"],
    "roshn saudi league": ["ksa.1"],
    "championship": ["eng.2"],
    "fa cup": ["eng.fa"],
    "carabao cup": ["eng.league_cup"],
    "efl cup": ["eng.league_cup"],
    "league cup": ["eng.league_cup"],
    "copa del rey": ["esp.copa_del_rey"],
    "coppa italia": ["ita.coppa_italia"],
    "dfb pokal": ["ger.dfb_pokal"],
    "coupe de france": ["fra.coupe_de_france"],
    "club world cup": ["fifa.cwc"],
    "world cup": ["fifa.world"],
    "afcon": ["caf.nations"],
    "africa cup of nations": ["caf.nations"],
    "caf champions league": ["caf.champions"],
    "nations league": ["uefa.nations"],
    "mls": ["usa.1"],
}

# Searched when a match's competition is unknown or generic
# (e.g. the site just says "Other Leagues").
DEFAULT_SLUGS = [
    "uefa.champions",
    "esp.1",
    "ita.1",
    "ger.1",
    "fra.1",
    "uefa.europa",
    "uefa.europa.conf",
    "ned.1",
    "por.1",
    "mar.1",
    "ksa.1",
    "eng.fa",
    "eng.league_cup",
    "esp.copa_del_rey",
    "ita.coppa_italia",
    "ger.dfb_pokal",
    "fra.coupe_de_france",
    "eng.2",
]


# Words that carry no identity ("FC Barcelona" == "Barcelona").
_FILLER = {
    "fc", "cf", "afc", "ac", "sc", "ssc", "as", "cd", "ud", "sd", "rc",
    "rcd", "sv", "vfb", "vfl", "tsg", "fsv", "bv", "ogc", "us", "sk",
    "fk", "club", "de", "del", "la", "calcio", "sl", "losc", "sco", "ca",
    "the", "cp",
}

# Normalized (after filler removal) -> canonical key.
TEAM_ALIASES = {
    # England (for UCL/UEL games involving English clubs)
    "man city": "manchester city",
    "man utd": "manchester united",
    "man united": "manchester united",
    "spurs": "tottenham hotspur",
    "tottenham": "tottenham hotspur",
    "newcastle": "newcastle united",
    "nottm forest": "nottingham forest",
    "nott m forest": "nottingham forest",
    "west ham": "west ham united",
    "wolves": "wolverhampton wanderers",
    "brighton": "brighton and hove albion",
    "leeds": "leeds united",
    # Spain
    "barca": "barcelona",
    "barcelone": "barcelona",
    "deportivo": "deportivo coruna",
    "deportivo la coruna": "deportivo coruna",
    "depor": "deportivo coruna",
    "atletico": "atletico madrid",
    "atleti": "atletico madrid",
    "atl madrid": "atletico madrid",
    "athletic bilbao": "athletic",
    "betis": "real betis",
    "celta vigo": "celta",
    "celta de vigo": "celta",
    "rayo": "rayo vallecano",
    "deportivo alaves": "alaves",
    "sociedad": "real sociedad",
    # Italy
    "inter": "internazionale",
    "inter milan": "internazionale",
    "inter milano": "internazionale",
    "fc internazionale milano": "internazionale",
    "internazionale milano": "internazionale",
    "ac milan": "milan",
    "juve": "juventus",
    "roma": "roma",
    "hellas verona": "verona",
    # Germany
    "bayern": "bayern munich",
    "bayern munchen": "bayern munich",
    "dortmund": "borussia dortmund",
    "bvb": "borussia dortmund",
    "leverkusen": "bayer leverkusen",
    "bayer": "bayer leverkusen",
    "leipzig": "rb leipzig",
    "gladbach": "borussia monchengladbach",
    "monchengladbach": "borussia monchengladbach",
    "frankfurt": "eintracht frankfurt",
    "koln": "cologne",
    "fc koln": "cologne",
    "mainz": "mainz",
    "hoffenheim": "hoffenheim",
    "stuttgart": "stuttgart",
    "wolfsburg": "wolfsburg",
    # France
    "psg": "paris saint germain",
    "paris sg": "paris saint germain",
    "olympique marseille": "marseille",
    "om": "marseille",
    "olympique lyonnais": "lyon",
    "olympique lyon": "lyon",
    "ol": "lyon",
    "stade rennais": "rennes",
    "lille osc": "lille",
    "osc lille": "lille",
    "stade brestois": "brest",
    "stade brestois 29": "brest",
    "rc lens": "lens",
    "ogc nice": "nice",
    "as monaco": "monaco",
    # Portugal / Netherlands / others
    "sporting": "sporting",
    "sporting lisbon": "sporting",
    "sporting lisboa": "sporting",
    "benfica": "benfica",
    "porto": "porto",
    "psv eindhoven": "psv",
    "ajax amsterdam": "ajax",
    "club brugge": "brugge",
    "red star belgrade": "crvena zvezda",
    "red star": "crvena zvezda",
    "fenerbahce": "fenerbahce",
    "galatasaray": "galatasaray",
    # Morocco
    "raja": "raja casablanca",
    "raja ca": "raja casablanca",
    "wydad": "wydad casablanca",
    "wydad ac": "wydad casablanca",
    "wac": "wydad casablanca",
    "as far": "far rabat",
    "far": "far rabat",
    "rsb": "rs berkane",
    "renaissance berkane": "rs berkane",
    "berkane": "rs berkane",
}


def _strip_accents(value):
    value = unicodedata.normalize("NFKD", str(value))
    return "".join(c for c in value if not unicodedata.combining(c))


def _norm(value):
    if value is None:
        return ""
    value = _strip_accents(value).casefold().replace("&", " and ")
    value = re.sub(r"[^a-z0-9]+", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def team_key(value):
    """
    Canonical comparison key for a team name, e.g.
    "FC Bayern München" -> "bayern munich", "Inter" -> "internazionale".
    """

    cleaned = _norm(value)

    if not cleaned:
        return ""

    if cleaned in TEAM_ALIASES:
        return TEAM_ALIASES[cleaned]

    tokens = [
        t for t in cleaned.split()
        if t not in _FILLER and not t.isdigit()
    ]

    reduced = " ".join(tokens) or cleaned

    return TEAM_ALIASES.get(reduced, reduced)


def _team_keys(team):
    """All comparison keys for an ESPN team object."""

    keys = set()

    for field in ("displayName", "shortDisplayName", "name"):
        key = team_key((team or {}).get(field))
        if key:
            keys.add(key)

    return keys


def names_match(site_name, espn_team):
    """
    Exact canonical-key match first. Falls back to "every word of the
    shorter name appears in the longer one" (e.g. "Real Madrid" vs
    "Real Madrid CF"), only when the shorter side has 1+ meaningful words.
    """

    site_key = team_key(site_name)

    if not site_key:
        return False

    keys = _team_keys(espn_team)

    if site_key in keys:
        return True

    site_tokens = set(site_key.split())

    for key in keys:
        espn_tokens = set(key.split())
        shorter, longer = sorted(
            (site_tokens, espn_tokens), key=len
        )
        if shorter and shorter <= longer and len(" ".join(shorter)) >= 4:
            return True

    return False


def slugs_for_competition(competition):
    key = _norm(competition)
    return COMPETITION_SLUGS.get(key) or list(DEFAULT_SLUGS)


def site_kickoff_utc(match, site_tz):
    """
    Site match_date is local site time ("YYYY-MM-DD HH:MM:SS").
    Returns an aware UTC datetime or None.
    """

    value = (
        match.get("match_date")
        or match.get("kickoff")
        or match.get("kickoff_at")
    )

    if not value:
        return None

    value = str(value).strip()

    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None

    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ZoneInfo(site_tz))

    return dt.astimezone(timezone.utc)


def _parse_espn_date(value):
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _competitors(event):
    comps = event.get("competitions") or []

    if not comps or not isinstance(comps[0], dict):
        return None, None

    home = away = None

    for c in comps[0].get("competitors") or []:
        if not isinstance(c, dict):
            continue
        side = str(c.get("homeAway") or "").lower()
        if side == "home":
            home = c
        elif side == "away":
            away = c

    return home, away


def _status(event):
    status = event.get("status") or {}

    comps = event.get("competitions") or []
    if not status and comps and isinstance(comps[0], dict):
        status = comps[0].get("status") or {}

    return status.get("type") or {}


FULL_TIME_STATUSES = {"STATUS_FULL_TIME", "STATUS_FINAL"}
EXTRA_TIME_STATUSES = {
    "STATUS_FINAL_AET",
    "STATUS_FINAL_ET",
    "STATUS_FINAL_PEN",
    "STATUS_FINAL_PK",
    "STATUS_END_OF_EXTRATIME",
}


def event_to_result(event):
    """
    Turn one matched ESPN event into a provider result dict:
        status: "final" | "pending" | "needs_manual_entry"
    """

    home, away = _competitors(event)
    stype = _status(event)

    name = str(stype.get("name") or "").upper()
    completed = bool(stype.get("completed"))

    base = {
        "provider": "espn",
        "provider_fixture_id": event.get("id"),
        "espn_status": name or None,
    }

    if name in EXTRA_TIME_STATUSES:
        return {
            **base,
            "status": "needs_manual_entry",
            "reason": "decided_after_extra_time_or_penalties",
        }

    if not completed or name not in FULL_TIME_STATUSES:
        return {
            **base,
            "status": "pending",
            "reason": "espn_not_full_time",
        }

    try:
        home_score = int(str(home.get("score")).strip())
        away_score = int(str(away.get("score")).strip())
    except (AttributeError, TypeError, ValueError):
        return {
            **base,
            "status": "pending",
            "reason": "espn_final_without_score",
        }

    return {
        **base,
        "status": "final",
        "home_team": (home.get("team") or {}).get("displayName"),
        "away_team": (away.get("team") or {}).get("displayName"),
        "home_score": home_score,
        "away_score": away_score,
    }


class ESPNClient:
    def __init__(self, session=None):
        self.session = session or requests.Session()
        self.session.headers.update(
            {
                "User-Agent": "FPL-Fixture-Bot/1.0",
                "Accept": "application/json",
            }
        )
        self._cache = {}

    def scoreboard(self, slug, start_date, end_date):
        """
        Events for one league between two dates (inclusive). Cached per
        run so several matches on the same days share one request.
        """

        dates = f"{start_date:%Y%m%d}-{end_date:%Y%m%d}"
        cache_key = (slug, dates)

        if cache_key in self._cache:
            return self._cache[cache_key]

        response = self.session.get(
            f"{BASE_URL}/{slug}/scoreboard",
            params={"dates": dates, "limit": 200},
            timeout=30,
        )

        if response.status_code in (400, 404):
            # Unknown/unsupported league slug - treat as "no events".
            self._cache[cache_key] = []
            return []

        response.raise_for_status()

        payload = response.json()

        events = payload.get("events") if isinstance(payload, dict) else None

        if not isinstance(events, list):
            events = []

        self._cache[cache_key] = events

        return events


def find_result_for_match(client, match, site_tz):
    """
    Returns a provider result dict (see event_to_result) or None when
    ESPN has no matching event at all.
    """

    kickoff = site_kickoff_utc(match, site_tz)

    if kickoff is None:
        return {"provider": "espn", "status": "error", "reason": "invalid_match_date"}

    start = (kickoff - timedelta(days=1)).date()
    end = (kickoff + timedelta(days=1)).date()

    tolerance = timedelta(hours=KICKOFF_TOLERANCE_HOURS)

    candidates = {}

    for slug in slugs_for_competition(match.get("competition")):

        for event in client.scoreboard(slug, start, end):
            if not isinstance(event, dict):
                continue

            event_dt = _parse_espn_date(event.get("date"))

            if event_dt is None or abs(event_dt - kickoff) > tolerance:
                continue

            home, away = _competitors(event)

            if not home or not away:
                continue

            if not names_match(match.get("home_team"), home.get("team")):
                continue

            if not names_match(match.get("away_team"), away.get("team")):
                continue

            candidates[str(event.get("id"))] = (slug, event)

    if not candidates:
        return None

    if len(candidates) > 1:
        return {
            "provider": "espn",
            "status": "ambiguous",
            "reason": "multiple_matching_events",
            "count": len(candidates),
        }

    slug, event = next(iter(candidates.values()))

    result = event_to_result(event)
    result["league"] = slug

    return result
