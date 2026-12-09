"""
"Make the admin's job almost zero":

1. Kickoff sync      - keep matches.match_date in line with FPL (Premier
                       League) and football-data.org (Other Leagues)
                       when a match is moved before it kicks off.
2. Stuck matches     - postponed matches, or matches with no result
                       STUCK_MATCH_HOURS after kickoff, stop blocking
                       the next gameweek; the admin gets a list.
3. Other Leagues     - when a gameweek has its 10 Premier League matches
   auto-pick           and no other matches yet, add the biggest matches
                       from the configured leagues (football-data.org),
                       reusing the site's own team names and logos.

Write actions go through website/bot_admin_api.php (BOT_ADMIN_TOKEN).
Every step here is defensive: it records errors in the run report and
never stops the bot.
"""

from datetime import datetime, timedelta, timezone
import json
import re
from zoneinfo import ZoneInfo

from . import results as results_mod
from .espn_results import names_match, site_kickoff_utc, _norm
from .football_data_results import (
    POSTPONED_STATUSES,
    codes_for_competition,
    find_fd_match,
)


KICKOFF_MIN_CHANGE_MINUTES = 5
KICKOFF_MAX_MOVE_DAYS = 21
KICKOFF_LOCK_MINUTES = 10           # never touch a match this close to kickoff
PICK_MIN_LEAD_HOURS = 2             # first PL kickoff must be this far away

DEFAULT_COMPETITION_LABELS = {
    "CL": "Champions League",
    "PD": "LaLiga",
    "SA": "Serie A",
    "BL1": "Bundesliga",
    "FL1": "Ligue 1",
    "DED": "Eredivisie",
    "PPL": "Primeira Liga",
    "ELC": "Championship",
}

UCL_DEADLINE_MARGIN_HOURS = 24     # UCL kickoff at least 24h before next deadline
UCL_MAX_DAYS_AFTER_LAST_PL = 7     # must match bot_admin_api.php


def _now():
    """Current UTC time (patched in tests)."""
    return datetime.now(timezone.utc)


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


def to_site_local(dt_utc, site_tz):
    return dt_utc.astimezone(ZoneInfo(site_tz)).strftime("%Y-%m-%d %H:%M:%S")


def _is_pl(match):
    return str(match.get("competition") or "").strip().casefold() == "premier league"


def _has_result(match):
    return match.get("home_score") is not None and match.get("away_score") is not None


def check_admin_api(site, config):
    """
    Read-only health check of website/bot_admin_api.php ("teams").
    Returns {"enabled", "ok", "teams"?, "error"?}. Never raises.
    """

    if not config.admin_api_enabled:
        return {"enabled": False, "ok": False, "error": "BOT_ADMIN_TOKEN not set"}

    try:
        response = site.admin_get("teams")
    except Exception as exc:
        return {"enabled": True, "ok": False, "error": f"{type(exc).__name__}: {str(exc)[:300]}"}

    if not response.get("success"):
        return {"enabled": True, "ok": False, "error": str(response.get("error") or "unknown error")[:300]}

    return {"enabled": True, "ok": True, "teams": response.get("count")}


# =====================================================================
# 1. Kickoff sync
# =====================================================================

def fpl_kickoff_index(raw_fixtures, teams):
    """(home_key, away_key) -> {"kickoff_utc": dt | None, "event": int | None}"""

    index = {}

    for fx in raw_fixtures or []:
        try:
            home = teams[int(fx.get("team_h"))]
            away = teams[int(fx.get("team_a"))]
        except (KeyError, TypeError, ValueError):
            continue

        index[(results_mod.normalize_team(home), results_mod.normalize_team(away))] = {
            "kickoff_utc": _parse_utc(fx.get("kickoff_time")),
            "event": fx.get("event"),
        }

    return index


def plan_kickoff_changes(matches, site_tz, now_utc, fpl_index, fd_lookup):
    """
    Returns a list of {"match", "new_match_date", "source"} for matches
    whose real kickoff moved. Only matches with no result that have not
    kicked off are considered. `fd_lookup(match)` returns the
    football-data.org match dict (any status) or None.
    """

    changes = []
    lock = timedelta(minutes=KICKOFF_LOCK_MINUTES)

    for match in matches:
        if _has_result(match):
            continue

        current = site_kickoff_utc(match, site_tz)

        if current is None or current <= now_utc + lock:
            continue

        new_utc = None
        source = None

        if _is_pl(match):
            entry = fpl_index.get(
                (
                    results_mod.normalize_team(match.get("home_team")),
                    results_mod.normalize_team(match.get("away_team")),
                )
            )
            if entry and entry.get("kickoff_utc") is not None:
                new_utc, source = entry["kickoff_utc"], "fpl"
        else:
            try:
                fd_match = fd_lookup(match)
            except Exception:
                fd_match = None

            if fd_match and str(fd_match.get("status") or "").upper() not in POSTPONED_STATUSES:
                new_utc, source = _parse_utc(fd_match.get("utcDate")), "football_data"

        if new_utc is None:
            continue

        moved = abs(new_utc - current)

        if moved < timedelta(minutes=KICKOFF_MIN_CHANGE_MINUTES):
            continue

        if moved > timedelta(days=KICKOFF_MAX_MOVE_DAYS) or new_utc <= now_utc + lock:
            continue

        changes.append(
            {
                "match": match,
                "new_match_date": to_site_local(new_utc, site_tz),
                "source": source,
            }
        )

    return changes


def sync_kickoffs(site, config, gameweek, matches, fpl_index, fd_client, result, dry):
    report = {"checked": 0, "changed": [], "rejected": [], "errors": []}
    result["kickoff_sync"] = report

    if not config.kickoff_sync_enabled or gameweek is None:
        report["skipped"] = "disabled"
        return report

    if not config.admin_api_enabled:
        report["skipped"] = "BOT_ADMIN_TOKEN not set"
        return report

    def fd_lookup(match):
        if fd_client is None:
            return None
        fd_match, _ = find_fd_match(fd_client, match, config.site_timezone)
        return fd_match

    now = _now()

    try:
        changes = plan_kickoff_changes(
            matches, config.site_timezone, now, fpl_index, fd_lookup
        )
    except Exception as exc:
        report["errors"].append(f"{type(exc).__name__}: {exc}")
        return report

    report["checked"] = len([m for m in matches if not _has_result(m)])

    for change in changes:
        match = change["match"]
        entry = {
            "match_id": match.get("id"),
            "home_team": match.get("home_team"),
            "away_team": match.get("away_team"),
            "old_match_date": match.get("match_date"),
            "new_match_date": change["new_match_date"],
            "source": change["source"],
        }

        if dry:
            report["changed"].append({**entry, "preview": True})
            continue

        try:
            response = site.admin_post(
                "update_kickoff",
                {"match_id": str(match.get("id")), "match_date": change["new_match_date"]},
            )
        except Exception as exc:
            report["errors"].append(f"{entry['home_team']} vs {entry['away_team']}: {exc}")
            continue

        if response.get("success") and response.get("changed"):
            entry["deadline_changed"] = bool(response.get("deadline_changed"))
            entry["new_deadline"] = response.get("new_deadline")
            report["changed"].append(entry)
        elif not response.get("success"):
            report["rejected"].append({**entry, "reason": response.get("error")})

    return report


# =====================================================================
# 2. Stuck matches
# =====================================================================

def classify_stuck(still_pending, site_tz, now_utc, stuck_hours, fd_results, fpl_index):
    """
    Which still-pending matches should stop blocking the next gameweek.
    Returns [{"match_id", "home_team", "away_team", "competition",
              "match_date", "reason"}] with reason "postponed" or
    "no_result_after_<N>h".
    """

    given_up = []
    limit = timedelta(hours=stuck_hours)

    for match in still_pending:
        reason = None

        fd = (fd_results or {}).get(match.get("id")) or {}

        if fd.get("status") == "postponed":
            reason = "postponed"

        if reason is None and _is_pl(match) and fpl_index:
            entry = fpl_index.get(
                (
                    results_mod.normalize_team(match.get("home_team")),
                    results_mod.normalize_team(match.get("away_team")),
                )
            )
            if entry is not None and entry.get("kickoff_utc") is None:
                reason = "postponed"

        if reason is None:
            kickoff = site_kickoff_utc(match, site_tz)
            if kickoff is not None and now_utc - kickoff >= limit:
                reason = f"no_result_after_{int(stuck_hours)}h"

        if reason:
            given_up.append(
                {
                    "match_id": match.get("id"),
                    "home_team": match.get("home_team"),
                    "away_team": match.get("away_team"),
                    "competition": match.get("competition"),
                    "match_date": match.get("match_date"),
                    "reason": reason,
                }
            )

    return given_up


# =====================================================================
# 3. Other Leagues auto-pick
# =====================================================================

def _site_team_lookup(site_teams):
    """[(competition_label, team, pic), ...] from bot_admin_api teams."""

    rows = []

    for row in site_teams or []:
        team = row.get("team")
        if team:
            rows.append((row.get("competition") or "", team, row.get("pic") or ""))

    return rows


def competition_label(code, site_teams):
    """Reuse the site's own label for a competition when it exists."""

    labels = {label for label, _, _ in _site_team_lookup(site_teams)}

    for label in sorted(labels):
        if codes_for_competition(label) == [code]:
            return label

    return DEFAULT_COMPETITION_LABELS.get(code, code)


_LOCAL_LOGO = re.compile(r"^/[A-Za-z0-9_\-./]+\.(png|jpe?g|svg|webp|gif)$", re.I)
_HTTPS_LOGO = re.compile(r"^https://[A-Za-z0-9.\-]+/[^\s\"'<>]+$", re.I)


def safe_logo(pic, fallback=""):
    """
    A logo value bot_admin_api.php accepts.

    The site stores uploaded logos as "uploads/team_logos/x.png" and
    DELETES that file when a match using it is deleted. The bot reuses
    logos across matches, so it writes "/uploads/team_logos/x.png": the
    same image on the site, but never treated as deletable, so deleting
    one bot-added match can't break other matches' logos.
    """

    pic = (pic or "").strip()

    if pic and ".." not in pic and len(pic) <= 255:
        if _HTTPS_LOGO.match(pic):
            return pic
        local = pic if pic.startswith("/") else "/" + pic
        if _LOCAL_LOGO.match(local):
            return local

    fallback = (fallback or "").strip()
    return fallback if _HTTPS_LOGO.match(fallback) else ""


def site_name_and_logo(fd_team, label, site_teams):
    """Existing site spelling + logo for a football-data team, if any."""

    espn_like = {
        "displayName": (fd_team or {}).get("name"),
        "shortDisplayName": (fd_team or {}).get("shortName"),
        "name": (fd_team or {}).get("shortName") or (fd_team or {}).get("name"),
    }

    rows = _site_team_lookup(site_teams)
    same_comp = [r for r in rows if _norm(r[0]) == _norm(label)]

    crest = (fd_team or {}).get("crest") or ""

    for _, team, pic in same_comp + [r for r in rows if r not in same_comp]:
        if names_match(team, espn_like):
            return team, safe_logo(pic, crest), True

    name = (fd_team or {}).get("shortName") or (fd_team or {}).get("name") or "?"
    return name, safe_logo(crest), False


def _rank(fd_matches, standings, start, end, codes=None):
    """[(score, when, code, match)] for upcoming matches in [start, end]."""

    ranked = []

    for m in fd_matches or []:
        if str(m.get("status") or "").upper() not in {"SCHEDULED", "TIMED"}:
            continue

        when = _parse_utc(m.get("utcDate"))

        if when is None or not (start <= when <= end):
            continue

        code = str((m.get("competition") or {}).get("code") or "").upper()

        if codes is not None and code not in codes:
            continue

        table = standings.get(code) or {}
        size = max(len(table), 1)

        def pos(team):
            tid = (team or {}).get("id")
            return table.get(int(tid)) if tid is not None and int(tid) in table else size

        score = (pos(m.get("homeTeam")) + pos(m.get("awayTeam"))) / (2 * size)
        ranked.append((score, when, code, m))

    ranked.sort(key=lambda item: (item[0], item[1]))
    return ranked


def pick_other_matches(
    fd_matches,
    standings,
    count,
    max_per_comp,
    window_start,
    window_end,
    ucl_count=0,
    ucl_end=None,
    skip=None,
):
    """
    Pick the Other Leagues matches for a gameweek.

    1. Up to `ucl_count` Champions League matches between `window_start`
       and `ucl_end` (until shortly before the next gameweek's deadline,
       so midweek UCL nights count), best teams first.
    2. Fill the rest with the biggest league matches between
       `window_start` and `window_end`, at most `max_per_comp` per league.
    3. If leagues can't fill it, more UCL matches are used.

    Matches for which `skip(match)` is true are never picked; the next
    best match takes their place.
    """

    ucl_end = ucl_end or window_end
    picked = []
    used = set()

    ucl = _rank(fd_matches, standings, window_start, ucl_end, codes={"CL"})

    if skip is not None:
        ucl = [item for item in ucl if not skip(item[3])]

    for _, _, _, m in ucl[: max(0, min(ucl_count, count))]:
        picked.append(m)
        used.add(id(m))

    per_comp = {}

    for _, _, code, m in _rank(fd_matches, standings, window_start, window_end):
        if len(picked) >= count:
            break
        if code == "CL" or id(m) in used or per_comp.get(code, 0) >= max_per_comp:
            continue
        if skip is not None and skip(m):
            continue
        picked.append(m)
        used.add(id(m))
        per_comp[code] = per_comp.get(code, 0) + 1

    for _, _, _, m in ucl:
        if len(picked) >= count:
            break
        if id(m) not in used:
            picked.append(m)
            used.add(id(m))

    return sorted(picked, key=lambda m: m.get("utcDate") or "")


def next_gameweek_deadline_utc(gameweek, fpl_bootstrap=None):
    """FPL deadline of gameweek + 1 (UTC), or None."""

    try:
        if fpl_bootstrap is None:
            from .fpl_client import FPLClient
            fpl_bootstrap = FPLClient().bootstrap()

        for event in fpl_bootstrap.get("events") or []:
            if int(event.get("id")) == int(gameweek) + 1:
                return _parse_utc(event.get("deadline_time"))
    except Exception:
        return None

    return None


def maybe_add_other_matches(site, config, gameweek, fd_client, result, dry, fpl_bootstrap=None):
    report = {"gameweek": gameweek, "added": [], "errors": []}
    result["other_leagues_auto"] = report

    if not config.other_leagues_auto:
        report["skipped"] = "disabled"
        return report

    if not config.admin_api_enabled:
        report["skipped"] = "BOT_ADMIN_TOKEN not set"
        return report

    if fd_client is None:
        report["skipped"] = "FOOTBALL_DATA_API_TOKEN not set"
        return report

    if gameweek is None:
        report["skipped"] = "no gameweek"
        return report

    try:
        matches = site.api("matches", gameweek).get("matches", [])
    except Exception as exc:
        report["errors"].append(f"matches: {exc}")
        return report

    pl = [m for m in matches if _is_pl(m)]
    others = [m for m in matches if not _is_pl(m)]

    if len(pl) != 10:
        report["skipped"] = f"GW{gameweek} has {len(pl)} Premier League matches"
        return report

    if others:
        report["skipped"] = f"GW{gameweek} already has {len(others)} other matches"
        return report

    pl_kickoffs = [k for k in (site_kickoff_utc(m, config.site_timezone) for m in pl) if k]

    if not pl_kickoffs:
        report["skipped"] = "no Premier League kickoff times"
        return report

    now = _now()
    first_pl, last_pl = min(pl_kickoffs), max(pl_kickoffs)

    if first_pl <= now + timedelta(hours=PICK_MIN_LEAD_HOURS):
        report["skipped"] = "gameweek starts too soon"
        return report

    codes = [c.strip().upper() for c in config.other_leagues_competitions.split(",") if c.strip()]

    # League matches: around this gameweek's weekend.
    window_end = last_pl + timedelta(days=1)

    # UCL: until the next gameweek's deadline (minus a margin so results
    # are in and players have time to predict the next gameweek).
    ucl_count = config.other_leagues_ucl_count if "CL" in codes else 0
    ucl_end = window_end
    next_deadline = next_gameweek_deadline_utc(gameweek, fpl_bootstrap)

    if next_deadline is not None:
        limit = next_deadline - timedelta(hours=UCL_DEADLINE_MARGIN_HOURS)
        window_end = min(window_end, limit)
        ucl_end = min(last_pl + timedelta(days=UCL_MAX_DAYS_AFTER_LAST_PL), limit)

    report["window"] = {
        "from": first_pl.isoformat(),
        "leagues_until": window_end.isoformat(),
        "ucl_until": ucl_end.isoformat(),
        "next_deadline": next_deadline.isoformat() if next_deadline else None,
    }

    try:
        fd_matches = fd_client.matches(
            first_pl.date(), max(window_end, ucl_end).date(), competitions=codes
        )

        standings = {}
        for code in codes:
            try:
                standings[code] = fd_client.standings(code)
            except Exception as exc:
                report["errors"].append(f"standings {code}: {exc}")
                standings[code] = {}

        site_teams = (site.admin_get("teams") or {}).get("teams") or []
    except Exception as exc:
        report["errors"].append(f"{type(exc).__name__}: {exc}")
        return report

    def code_of(m):
        return str((m.get("competition") or {}).get("code") or "").upper()

    def site_names(m):
        label = competition_label(code_of(m), site_teams)
        home = site_name_and_logo(m.get("homeTeam"), label, site_teams)[0]
        away = site_name_and_logo(m.get("awayTeam"), label, site_teams)[0]
        return home, away

    skipped_same_team = []

    def same_team(m):
        # e.g. "Paris FC" resolved to the site's "PSG": the site rejects a
        # match whose two teams are the same, which would drop the whole
        # batch, so pick another match instead.
        home, away = site_names(m)
        if _norm(home) == _norm(away):
            skipped_same_team.append(
                f"{(m.get('homeTeam') or {}).get('name')} vs "
                f"{(m.get('awayTeam') or {}).get('name')} (both became {home})"
            )
            return True
        return False

    picked = pick_other_matches(
        fd_matches,
        standings,
        max(1, min(config.other_leagues_count, 8)),
        max(1, config.other_leagues_max_per_competition),
        first_pl,
        window_end,
        ucl_count=ucl_count,
        ucl_end=ucl_end,
        skip=same_team,
    )

    if skipped_same_team:
        report["replaced_same_team"] = sorted(set(skipped_same_team))

    if not picked:
        report["skipped"] = "no suitable matches found"
        return report

    rows = []

    for m in picked:
        code = str((m.get("competition") or {}).get("code") or "").upper()
        label = competition_label(code, site_teams)
        home, home_pic, home_known = site_name_and_logo(m.get("homeTeam"), label, site_teams)
        away, away_pic, away_known = site_name_and_logo(m.get("awayTeam"), label, site_teams)

        rows.append(
            {
                "competition": label,
                "home_team": home,
                "home_team_pic": home_pic,
                "away_team": away,
                "away_team_pic": away_pic,
                "match_date": to_site_local(_parse_utc(m.get("utcDate")), config.site_timezone),
                "new_team_names": [
                    n for n, known in ((home, home_known), (away, away_known)) if not known
                ],
            }
        )

    report["picked"] = rows

    if dry:
        report["preview"] = True
        return report

    payload = [{k: v for k, v in r.items() if k != "new_team_names"} for r in rows]

    try:
        response = site.admin_post(
            "add_other_matches",
            {"gameweek": str(gameweek), "matches": json.dumps(payload, ensure_ascii=False)},
        )
    except Exception as exc:
        report["errors"].append(f"add_other_matches: {exc}")
        return report

    if response.get("success"):
        report["added"] = rows
    else:
        report["errors"].append(response.get("error") or "add_other_matches failed")

    return report
