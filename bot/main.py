import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from .config import load_config
from .fpl_client import FPLClient, team_names
from .fixtures import normalize, validate
from .sql_generator import generate, save
from .site import Site
from . import results as results_mod
from .backup_results import (
    SportmonksClient,
    find_final_result_for_match,
)
from .espn_results import (
    ESPNClient,
    find_result_for_match as find_espn_result_for_match,
    site_kickoff_utc,
)
from .football_data_results import (
    get_client as get_football_data_client,
    find_result_for_match as find_football_data_result_for_match,
)
from . import admin_tasks
from . import feed as feed_mod
from . import whatsapp
from .notify import send_email_report
from .monitor import run_monitor


def save_report(result, gameweek=None):
    reports_dir = Path("reports")

    reports_dir.mkdir(
        parents=True,
        exist_ok=True,
    )

    if gameweek is not None:
        filename = (
            f"gameweek_{gameweek}_report.json"
        )
    else:
        filename = "bot_report.json"

    path = reports_dir / filename

    path.write_text(
        json.dumps(
            result,
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    return path


def _parse_site_datetime(value, tz):
    if not value:
        return None
    try:
        naive = datetime.strptime(str(value), "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return None
    return naive.replace(tzinfo=ZoneInfo(tz))


def _min_max_match_date(matches, tz):
    dates = [
        _parse_site_datetime(m.get("match_date"), tz)
        for m in matches
    ]
    dates = [d for d in dates if d is not None]
    if not dates:
        return None, None
    return min(dates), max(dates)


def compute_report_gap(site, config, latest, target, next_fixtures=None):
    """
    Gap (in hours) between the LAST match of the gameweek that just
    ended (`latest`) and the FIRST match of the next gameweek
    (`target`). Used to decide whether the personal email report
    should be suppressed while we're deep in the inter-gameweek gap.

    Never raises - any failure here defaults to (None, True) so this
    feature can never silently block a real notification.
    """

    try:
        tz = config.site_timezone

        current_resp = site.api("matches", latest)
        current_matches = current_resp.get("matches", [])
        _, last_dt = _min_max_match_date(current_matches, tz)

        if next_fixtures:
            first_dt = _parse_site_datetime(
                next_fixtures[0]["match_date"], tz
            )
        else:
            next_resp = site.api("matches", target)
            next_matches = next_resp.get("matches", [])
            first_dt, _ = _min_max_match_date(next_matches, tz)

        if last_dt is None or first_dt is None:
            return None, True

        gap_hours = (first_dt - last_dt).total_seconds() / 3600.0

        allow = gap_hours <= config.report_gap_hours

        return gap_hours, allow

    except Exception:
        return None, True


def maybe_capture_leaderboard(site, config, latest, results_summary, result):
    """
    If the gameweek that was just checked went from "had pending
    matches" to "fully complete" IN THIS RUN, screenshot the
    leaderboard so it can be attached to the email report. Never
    raises - failures are recorded on `result` and the bot keeps going.
    """

    pending_before = results_summary.get("pending_before", 0) or 0
    still_pending_after = results_summary.get("still_pending_after", [])
    discrepancies = results_summary.get("discrepancies", [])

    just_completed = (
        pending_before > 0
        and not still_pending_after
        and not discrepancies
    )

    if not just_completed:
        return

    try:
        screenshots_dir = Path("reports")
        screenshots_dir.mkdir(parents=True, exist_ok=True)

        image_path = screenshots_dir / f"gameweek_{latest}_leaderboard.png"

        site.screenshot_leaderboard(latest, config, image_path)

        result["leaderboard_image"] = str(image_path)
        result["leaderboard_screenshot_taken"] = True

    except Exception as exc:
        result["leaderboard_screenshot_taken"] = False
        result["leaderboard_screenshot_error"] = f"{type(exc).__name__}: {exc}"


def finish(result, gameweek=None, config=None, allow_personal_report=True):
    report_path = save_report(
        result,
        gameweek,
    )

    result["report_file"] = str(
        report_path
    )

    if config is not None:
        attachments = []

        try:
            attachments.append(str(report_path))

            image_path = result.get("leaderboard_image")

            if image_path:
                attachments.append(str(image_path))
        except Exception:
            attachments = []

        send_email_report(
            config,
            result,
            allow=allow_personal_report,
            attachments=attachments,
        )

    report_path.write_text(
        json.dumps(
            result,
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    print(
        json.dumps(
            result,
            indent=2,
        )
    )


def fetch_backup_results(
    config,
    pending,
    summary,
):
    """
    Query Sportmonks for every pending site match - Premier League and
    Other Leagues alike. Sportmonks matches purely by team name + date,
    so it doesn't care which competition a match belongs to.

    A failed backup API request does NOT automatically fail the entire bot.
    The match simply remains pending unless FPL already has a safe result.
    """

    backup_results = {}

    summary["backup_api"] = {
        "enabled": bool(
            config.sportmonks_enabled
        ),
        "provider": "sportmonks",
        "checked": 0,
        "final": 0,
        "waiting": 0,
        "errors": 0,
        "ambiguous": 0,
    }

    if not config.sportmonks_enabled:
        return backup_results

    try:
        client = SportmonksClient(
            config.sportmonks_api_token
        )
    except Exception as exc:
        summary["backup_api"].update(
            {
                "errors": 1,
                "error": (
                    f"{type(exc).__name__}: {exc}"
                ),
            }
        )

        return backup_results

    for match in pending:

        summary["backup_api"]["checked"] += 1

        try:
            response = find_final_result_for_match(
                client,
                match,
            )

            if response is None:
                summary["backup_api"]["waiting"] += 1
                continue

            status = response.get(
                "status"
            )

            if status == "final":
                backup_results[
                    match["id"]
                ] = response

                summary["backup_api"]["final"] += 1

            elif status == "ambiguous":
                summary["backup_api"][
                    "ambiguous"
                ] += 1

            elif status == "error":
                summary["backup_api"][
                    "errors"
                ] += 1

            else:
                summary["backup_api"][
                    "waiting"
                ] += 1

        except Exception as exc:
            summary["backup_api"][
                "errors"
            ] += 1

            summary.setdefault(
                "backup_errors",
                [],
            ).append(
                {
                    "match_id": match.get("id"),
                    "home_team": match.get(
                        "home_team"
                    ),
                    "away_team": match.get(
                        "away_team"
                    ),
                    "error": (
                        f"{type(exc).__name__}: {exc}"
                    ),
                }
            )

    return backup_results


def fetch_espn_results(
    config,
    pending,
    summary,
):
    """
    Query ESPN for every pending Other Leagues match. Same contract as
    fetch_backup_results: a failure never fails the bot, the match just
    stays pending.
    """

    espn_results = {}

    summary["espn_api"] = {
        "enabled": bool(config.espn_enabled),
        "provider": "espn",
        "checked": 0,
        "final": 0,
        "waiting": 0,
        "not_found": 0,
        "needs_manual_entry": 0,
        "errors": 0,
        "ambiguous": 0,
    }

    if not config.espn_enabled or not pending:
        return espn_results

    client = ESPNClient()

    stats = summary["espn_api"]

    for match in pending:

        stats["checked"] += 1

        try:
            response = find_espn_result_for_match(
                client,
                match,
                config.site_timezone,
            )
        except Exception as exc:
            stats["errors"] += 1
            summary.setdefault("espn_errors", []).append(
                {
                    "match_id": match.get("id"),
                    "home_team": match.get("home_team"),
                    "away_team": match.get("away_team"),
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )
            continue

        if response is None:
            stats["not_found"] += 1
            summary.setdefault("espn_not_found", []).append(
                {
                    "match_id": match.get("id"),
                    "home_team": match.get("home_team"),
                    "away_team": match.get("away_team"),
                    "competition": match.get("competition"),
                    "match_date": match.get("match_date"),
                }
            )
            continue

        espn_results[match["id"]] = response

        status = response.get("status")

        if status in stats and status != "checked":
            stats[status] += 1
        elif status == "error":
            stats["errors"] += 1
        else:
            stats["waiting"] += 1

    return espn_results


def fetch_football_data_results(
    config,
    pending,
    summary,
):
    """
    Query football-data.org for every pending Other Leagues match.
    Skipped when FOOTBALL_DATA_API_TOKEN is not set. Never fails the bot.
    """

    fd_results = {}

    stats = {
        "enabled": bool(config.football_data_enabled),
        "provider": "football_data",
        "checked": 0,
        "final": 0,
        "waiting": 0,
        "not_found": 0,
        "needs_manual_entry": 0,
        "errors": 0,
        "ambiguous": 0,
    }

    summary["football_data_api"] = stats

    if not config.football_data_enabled or not pending:
        return fd_results

    try:
        client = get_football_data_client(config.football_data_api_token)
    except Exception as exc:
        stats["errors"] += 1
        stats["error"] = f"{type(exc).__name__}: {exc}"
        return fd_results

    for match in pending:

        stats["checked"] += 1

        try:
            response = find_football_data_result_for_match(
                client,
                match,
                config.site_timezone,
            )
        except Exception as exc:
            stats["errors"] += 1
            summary.setdefault("football_data_errors", []).append(
                {
                    "match_id": match.get("id"),
                    "home_team": match.get("home_team"),
                    "away_team": match.get("away_team"),
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )
            continue

        if response is None:
            stats["not_found"] += 1
            summary.setdefault("football_data_not_found", []).append(
                {
                    "match_id": match.get("id"),
                    "home_team": match.get("home_team"),
                    "away_team": match.get("away_team"),
                    "competition": match.get("competition"),
                    "match_date": match.get("match_date"),
                }
            )
            continue

        fd_results[match["id"]] = response

        status = response.get("status")

        if status in ("final", "needs_manual_entry", "ambiguous"):
            stats[status] += 1
        elif status == "postponed":
            stats["postponed"] = stats.get("postponed", 0) + 1
        elif status == "error":
            stats["errors"] += 1
        else:
            stats["waiting"] += 1

    return fd_results


SCHEDULE_PATH = Path("state") / "match_schedule.json"


def write_match_schedule(pending, site_tz, gameweek, path=SCHEDULE_PATH):
    """
    Save kickoff times (UTC) of matches still waiting for a result.
    Read by bot/gate.py. Never raises.
    """

    try:
        rows = []

        for match in pending:
            kickoff = site_kickoff_utc(match, site_tz)
            if kickoff is None:
                continue
            rows.append(
                {
                    "match_id": match.get("id"),
                    "home_team": match.get("home_team"),
                    "away_team": match.get("away_team"),
                    "competition": match.get("competition"),
                    "kickoff_utc": kickoff.isoformat(),
                }
            )

        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "written_at": datetime.now(timezone.utc).isoformat(),
                    "gameweek": gameweek,
                    "pending_matches": rows,
                },
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
    except Exception as exc:
        print(f"[schedule] could not write match schedule: {exc}")


def _fd_client_or_none(config):
    if not config.football_data_enabled:
        return None
    try:
        return get_football_data_client(config.football_data_api_token)
    except Exception:
        return None


def _is_premier_league(match):
    return (
        (match.get("competition") or "").strip().casefold()
        == "premier league"
    )


def check_and_apply_results(
    site,
    config,
    latest,
    dry,
    result,
):
    summary = {
        "checked_gameweek": latest,
        "pending_before": 0,
        "updated": [],
        "waiting": [],
        "discrepancies": [],
        "still_pending_after": [],
    }

    if latest is None:
        result["results"] = summary
        return True

    matches_resp = site.api(
        "matches",
        latest,
    )

    all_matches = matches_resp.get(
        "matches",
        [],
    )

    # Tell the 15-minute run gate (bot/gate.py) when this gameweek's
    # unfinished matches end, so the bot runs right after each one.
    write_match_schedule(
        results_mod.pending_matches(all_matches),
        config.site_timezone,
        latest,
    )

    # `matches` (gameweek numbers) are shared across competitions on
    # the site (Premier League + Other Leagues can use the same
    # gameweek number). FPL only ever knows about Premier League
    # fixtures, so it can only ever resolve Premier League rows.
    # Other Leagues rows are resolved through ESPN (primary, see
    # fetch_espn_results) cross-checked with the Sportmonks backup
    # provider (see fetch_backup_results / results.compare_results).
    # Results are saved through the same admin save_result form as
    # Premier League rows, so the site scores them the same way. The gameweek is only considered
    # "complete" - and the next Premier League gameweek only gets
    # imported - once EVERY match this gameweek, across every
    # competition, has a safe final result.
    pl_matches = [
        m for m in all_matches if _is_premier_league(m)
    ]

    other_matches = [
        m for m in all_matches if not _is_premier_league(m)
    ]

    pending_pl = results_mod.pending_matches(pl_matches)
    pending_other = results_mod.pending_matches(other_matches)
    pending = pending_pl + pending_other

    summary["premier_league_matches_this_gameweek"] = len(pl_matches)
    summary["other_league_matches_this_gameweek"] = len(other_matches)
    summary["pending_before"] = len(pending)
    summary["pending_before_premier_league"] = len(pending_pl)
    summary["pending_before_other_leagues"] = len(pending_other)

    # If there is nothing to reconcile, the gameweek is complete.
    if not pending:
        summary["still_pending_after"] = []

        result["results"] = summary

        return True

    # -------------------------------
    # Primary source for Premier League matches: FPL.
    # Other Leagues matches get fpl_result=None below and are resolved
    # by ESPN and/or the Sportmonks backup.
    # -------------------------------

    fpl_index = {}
    fpl_kickoffs = {}

    if pending_pl:
        fpl = FPLClient()

        teams = team_names(
            fpl.bootstrap()
        )

        # NOTE: this intentionally fetches the WHOLE season's fixtures, not
        # just `latest`. FPL sometimes reschedules a match to a different
        # gameweek than it was originally set for (TV picks, European
        # fixtures, postponements). If we only asked for event=latest, a
        # rescheduled match would never show up here and would stay stuck
        # on "waiting" forever, even after it finished - which is exactly
        # the "already finished but bot says waiting" bug. Matching by
        # (home_team, away_team) is still safe across the whole season
        # because each ordered pair only plays once a season.
        raw = fpl.fixtures_all()

        fpl_index = (
            results_mod.build_fpl_results_index(
                raw,
                teams,
            )
        )

        fpl_kickoffs = admin_tasks.fpl_kickoff_index(raw, teams)

    # -------------------------------
    # Backup source for EVERYONE (Premier League + Other Leagues):
    # Sportmonks
    # -------------------------------

    backup_results = fetch_backup_results(
        config,
        pending,
        summary,
    )

    # -------------------------------
    # Primary source for Other Leagues: ESPN (free, no key).
    # Premier League keeps its existing FPL + Sportmonks flow.
    # -------------------------------

    espn_results = fetch_espn_results(
        config,
        pending_other,
        summary,
    )

    # Official API (free key) for Other Leagues - cross-checks ESPN and
    # covers runs where ESPN refuses requests from GitHub's servers.
    football_data_results = fetch_football_data_results(
        config,
        pending_other,
        summary,
    )

    # -------------------------------
    # Kickoff sync: matches moved before kickoff (TV picks, etc.)
    # -------------------------------

    fd_client = None

    if config.football_data_enabled:
        try:
            fd_client = get_football_data_client(config.football_data_api_token)
        except Exception:
            fd_client = None

    try:
        admin_tasks.sync_kickoffs(
            site,
            config,
            latest,
            all_matches,
            fpl_kickoffs,
            fd_client,
            summary,
            dry,
        )
    except Exception as exc:
        summary["kickoff_sync"] = {"errors": [f"{type(exc).__name__}: {exc}"]}

    # -------------------------------
    # Compare providers
    # -------------------------------

    pending_pl_ids = {m["id"] for m in pending_pl}

    decisions = []

    for match in pending:

        fpl_result = (
            results_mod.get_fpl_result(
                match,
                fpl_index,
            )
            if match["id"] in pending_pl_ids
            else None
        )

        backup_result = (
            backup_results.get(
                match["id"]
            )
        )

        decision = (
            results_mod.compare_results(
                match,
                fpl_result,
                backup_result,
                espn_results.get(match["id"]),
                football_data_results.get(match["id"]),
            )
        )

        decision["competition"] = match.get("competition")

        decisions.append(
            decision
        )

    updates = [
        d
        for d in decisions
        if d["status"] == "update"
    ]

    waiting = [
        d
        for d in decisions
        if d["status"] == "waiting"
    ]

    discrepancies = [
        d
        for d in decisions
        if d["status"] == "discrepancy"
    ]

    summary["waiting"] = waiting

    summary["discrepancies"] = (
        discrepancies
    )

    if dry:
        summary["would_update"] = updates

    else:
        applied = []

        for update in updates:

            site.save_result(
                update["match_id"],
                latest,
                update["home_score"],
                update["away_score"],
            )

            # Re-read the website after each update
            # and verify that the actual database value
            # is what we intended to save.
            verify_resp = site.api(
                "matches",
                latest,
            )

            verify_row = next(
                (
                    m
                    for m in verify_resp.get(
                        "matches",
                        [],
                    )
                    if m.get("id")
                    == update["match_id"]
                ),
                None,
            )

            if verify_row is None:
                raise RuntimeError(
                    "Result verification failed: "
                    f"match {update['match_id']} "
                    "was not returned by the website."
                )

            try:
                verified_home = int(
                    verify_row.get(
                        "home_score"
                    )
                )

                verified_away = int(
                    verify_row.get(
                        "away_score"
                    )
                )
            except (
                TypeError,
                ValueError,
            ):
                raise RuntimeError(
                    "Result verification failed: "
                    f"match {update['match_id']} "
                    "returned invalid scores."
                )

            if (
                verified_home
                != update["home_score"]
                or
                verified_away
                != update["away_score"]
            ):
                raise RuntimeError(
                    "Result verification failed for "
                    f"match {update['match_id']} "
                    f"({update['home_team']} vs "
                    f"{update['away_team']}). "
                    f"Expected "
                    f"{update['home_score']}-"
                    f"{update['away_score']}, "
                    f"website has "
                    f"{verified_home}-"
                    f"{verified_away}."
                )

            applied.append(
                update
            )

        summary["updated"] = applied

    # -------------------------------
    # Re-check the website AFTER updates - across EVERY competition,
    # not just Premier League, since the gameweek (and therefore the
    # next Premier League gameweek import) is only "complete" once
    # every match this gameweek has a result.
    # -------------------------------

    if dry:
        updated_ids = {
            d["match_id"]
            for d in updates
        }

        still_pending_matches = [
            m
            for m in pending
            if m["id"]
            not in updated_ids
        ]

    else:
        final_resp = site.api(
            "matches",
            latest,
        )

        final_matches = final_resp.get(
            "matches",
            [],
        )

        still_pending_matches = [
            m
            for m in final_matches
            if m.get("home_score") is None
            or m.get("away_score") is None
        ]

    still_pending = [m["id"] for m in still_pending_matches]

    summary[
        "still_pending_after"
    ] = still_pending

    # -------------------------------
    # Postponed matches, and matches with no result STUCK_MATCH_HOURS
    # after kickoff (e.g. competitions no source covers), stop blocking
    # the next gameweek. The admin gets them in the report to enter by
    # hand (or leave void when postponed).
    # -------------------------------

    given_up = admin_tasks.classify_stuck(
        still_pending_matches,
        config.site_timezone,
        admin_tasks._now(),
        config.stuck_match_hours,
        football_data_results,
        fpl_kickoffs,
    )

    summary["given_up"] = given_up

    result["results"] = summary

    return len(still_pending) == len(given_up)


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--execute",
        action="store_true",
        help=(
            "Actually import the next gameweek "
            "and/or save real results."
        ),
    )

    args = parser.parse_args()

    dry = not args.execute

    result = {
        "started_at": datetime.now(
            timezone.utc
        ).isoformat(),

        "mode": (
            "PREVIEW"
            if dry
            else "EXECUTE"
        ),

        "status": "FAILED",
    }

    target = None
    latest = None
    config = None

    try:
        config = load_config()

        result[
            "backup_results_provider"
        ] = "sportmonks"

        result[
            "backup_results_enabled"
        ] = config.sportmonks_enabled

        with Site(config) as site:

            site.login()

            status = site.api(
                "status"
            )

            latest = status.get(
                "latest_gameweek"
            )

            result[
                "website_latest_gameweek"
            ] = latest

            # ---------------------------------------------------
            # Activity / prediction-deadline monitor.
            # Read-only. Runs on every bot run, before any import
            # or result logic, and can never raise.
            # ---------------------------------------------------
            run_monitor(
                site,
                config,
                result,
            )

            # Health check for bot_admin_api.php (read-only, never raises).
            result["admin_api"] = admin_tasks.check_admin_api(site, config)

            # Auto-add Other Leagues matches to a gameweek that has its
            # 10 Premier League matches and none yet (never raises).
            try:
                admin_tasks.maybe_add_other_matches(
                    site,
                    config,
                    latest,
                    _fd_client_or_none(config),
                    result,
                    dry,
                )
            except Exception as exc:
                result["other_leagues_auto"] = {
                    "errors": [f"{type(exc).__name__}: {exc}"]
                }

            # Publish this gameweek's matches for the prediction
            # suggestions feed (never raises).
            feed_mod.write_upcoming_feed(site, config, latest, result)

            gameweek_complete = (
                check_and_apply_results(
                    site,
                    config,
                    latest,
                    dry,
                    result,
                )
            )

            # Capture the leaderboard screenshot the moment this run is
            # the one that finished off the gameweek (does nothing on
            # every other run). It is attached to the email report.
            if not dry:
                maybe_capture_leaderboard(
                    site,
                    config,
                    latest,
                    result.get("results", {}),
                    result,
                )

            if not gameweek_complete:

                results_data = result.get(
                    "results",
                    {},
                )

                results_found = (
                    results_data.get(
                        "updated"
                    )
                    or results_data.get(
                        "would_update"
                    )
                    or []
                )

                discrepancies = (
                    results_data.get(
                        "discrepancies"
                    )
                    or []
                )

                waiting_count = len(
                    results_data.get(
                        "waiting"
                    )
                    or []
                )

                if discrepancies:
                    message = (
                        f"GW{latest} has result "
                        "discrepancies. "
                        f"{len(discrepancies)} "
                        "match(es) were blocked "
                        "for safety. "
                        "Next gameweek was not added."
                    )

                else:
                    message = (
                        f"GW{latest} still has "
                        "unfinished matches. "
                        f"{len(results_found)} "
                        "result(s) "
                        + (
                            "updated."
                            if not dry
                            else "would be updated."
                        )
                        + f" {waiting_count} "
                        "match(es) are still waiting. "
                        "Next gameweek was not added."
                    )

                result.update(
                    {
                        "status": (
                            "SUCCESS - RESULTS ONLY"
                            if not dry
                            else
                            "SUCCESS - PREVIEW "
                            "(RESULTS ONLY)"
                        ),

                        "message": message,
                    }
                )

                finish(
                    result,
                    latest,
                    config,
                )

                return 0

            # -------------------------------
            # Current gameweek is complete
            # -------------------------------

            target = (
                int(latest) + 1
                if latest is not None
                else 1
            )

            result[
                "target_gameweek"
            ] = target

            exists = site.api(
                "exists",
                target,
            )

            if exists.get("exists"):

                feed_mod.write_upcoming_feed(site, config, target, result)

                result.update(
                    {
                        "status": "STOPPED",
                        "message": (
                            f"GW{target} already exists. "
                            "No changes made."
                        ),
                    }
                )

                gap_hours, allow_personal = compute_report_gap(
                    site,
                    config,
                    latest,
                    target,
                )

                result["report_gap_hours"] = gap_hours

                finish(
                    result,
                    target,
                    config,
                    allow_personal_report=allow_personal,
                )

                return 0

        # -------------------------------
        # FPL fixture import
        # -------------------------------

        fpl = FPLClient()

        bootstrap = fpl.bootstrap()

        teams = {
            int(team["id"]): team["name"]
            for team in bootstrap["teams"]
        }

        raw = fpl.fixtures(
            target
        )

        result[
            "fpl_fixtures_retrieved"
        ] = len(raw)

        fixtures = normalize(
            raw,
            teams,
            config.site_timezone,
            target,
        )

        validate(
            fixtures,
            target,
        )

        result[
            "validated_fixtures"
        ] = len(fixtures)

        sql = generate(
            fixtures
        )

        sql_path = save(
            sql,
            target,
        )

        result[
            "sql_file"
        ] = str(sql_path)

        if dry:

            result.update(
                {
                    "status":
                        "SUCCESS - PREVIEW",

                    "message": (
                        "Preview only. "
                        "Website was not modified."
                    ),
                }
            )

            allow_personal = True

            try:
                with Site(config) as gap_site:
                    gap_site.login()

                    gap_hours, allow_personal = compute_report_gap(
                        gap_site,
                        config,
                        latest,
                        target,
                        next_fixtures=fixtures,
                    )

                    result["report_gap_hours"] = gap_hours
            except Exception:
                allow_personal = True

            finish(
                result,
                target,
                config,
                allow_personal_report=allow_personal,
            )

            return 0

        # -------------------------------
        # Import next gameweek
        # -------------------------------

        with Site(config) as site:

            site.login()

            exists = site.api(
                "exists",
                target,
            )

            if exists.get("exists"):
                raise RuntimeError(
                    "Target gameweek appeared "
                    "before import. "
                    "Import cancelled."
                )

            import_response = (
                site.import_sql(
                    target,
                    sql,
                )
            )

            result[
                "import_response"
            ] = import_response

            verification = site.api(
                "verify",
                target,
            )

            result[
                "verification"
            ] = verification

            if not verification.get(
                "verified"
            ):
                raise RuntimeError(
                    "Post-import verification "
                    "failed."
                )

            try:
                admin_tasks.maybe_add_other_matches(
                    site,
                    config,
                    target,
                    _fd_client_or_none(config),
                    result,
                    dry,
                )
            except Exception as exc:
                result["other_leagues_auto"] = {
                    "errors": [f"{type(exc).__name__}: {exc}"]
                }

            new_feed = feed_mod.write_upcoming_feed(site, config, target, result)

            # Tell the players' WhatsApp group (never raises).
            whatsapp.announce_new_gameweek(site, config, new_feed, result, dry)

            gap_hours, allow_personal = compute_report_gap(
                site,
                config,
                latest,
                target,
                next_fixtures=fixtures,
            )

            result["report_gap_hours"] = gap_hours

        result.update(
            {
                "status":
                    "SUCCESS - VERIFIED",

                "message": (
                    f"GW{target} imported "
                    "and verified successfully."
                ),

                "next_gameweek_added":
                    target,
            }
        )

        finish(
            result,
            target,
            config,
            allow_personal_report=allow_personal,
        )

        return 0

    except Exception as exc:

        result["error"] = (
            f"{type(exc).__name__}: {exc}"
        )

        finish(
            result,
            target
            if target is not None
            else latest,
            config,
        )

        return 1


if __name__ == "__main__":
    raise SystemExit(
        main()
    )