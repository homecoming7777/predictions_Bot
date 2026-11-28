"""
Match-result reconciliation.

FPL is the primary provider.

Sportmonks is an independent backup provider.

Safety rules:

1. FPL finished + complete score = usable.
2. FPL finished_provisional + 90 minutes + complete score = usable.
3. Sportmonks final + complete score = usable.
3b. ESPN full-time + complete score = usable (Other Leagues).
4. If two providers have usable results and disagree -> NEVER update.
5. If no provider has a safe final result -> leave pending.
"""


def pending_matches(matches):
    """
    Site matches that do not yet have a recorded result.
    """

    return [
        m
        for m in matches
        if m.get("home_score") is None
        or m.get("away_score") is None
    ]


def build_fpl_results_index(raw_fixtures, teams):
    """
    Index FPL fixtures by normalized team names.
    """

    index = {}

    for fx in raw_fixtures:
        home_id = fx.get("team_h")
        away_id = fx.get("team_a")

        if home_id is None or away_id is None:
            continue

        try:
            home_id = int(home_id)
            away_id = int(away_id)
        except (TypeError, ValueError):
            continue

        home_name = teams.get(home_id)
        away_name = teams.get(away_id)

        if home_name is None or away_name is None:
            continue

        key = (
            normalize_team(home_name),
            normalize_team(away_name),
        )

        index[key] = {
            "finished": bool(
                fx.get("finished")
            ),
            "finished_provisional": bool(
                fx.get("finished_provisional")
            ),
            "minutes": safe_int(
                fx.get("minutes")
            ),
            "home_score": safe_int(
                fx.get("team_h_score")
            ),
            "away_score": safe_int(
                fx.get("team_a_score")
            ),
            "fpl_fixture_id": fx.get("id"),
            "started": bool(
                fx.get("started")
            ),
        }

    return index


# FPL's API often uses a short nickname for a club ("Man City", "Spurs",
# "Nott'm Forest", "Newcastle", "Leeds", "Hull", "Man Utd", "Wolves",
# "West Ham", "Leicester", "Ipswich", "Coventry", "Norwich",
# "Sheffield Utd") while a site's matches table may have been seeded
# with the full club name ("Manchester City", "Tottenham Hotspur",
# "Nottingham Forest", "Newcastle United", "Leeds United", "Hull City",
# "Manchester United", "Wolverhampton Wanderers", "West Ham United",
# "Leicester City", "Ipswich Town", "Coventry City", "Norwich City",
# "Sheffield United"). If those two spellings aren't collapsed to the
# same key, a fixture involving any of these clubs can never be
# matched between FPL's data and the site's data - it will report
# "waiting" forever, even long after the real match has finished.
# Every known variant below maps to the same canonical string
# regardless of which spelling FPL or the site happens to use.
_TEAM_ALIASES = {
    "man city": "manchester city",
    "manchester city": "manchester city",
    "man utd": "manchester united",
    "man united": "manchester united",
    "manchester united": "manchester united",
    "spurs": "tottenham hotspur",
    "tottenham": "tottenham hotspur",
    "tottenham hotspur": "tottenham hotspur",
    "nott'm forest": "nottingham forest",
    "nottm forest": "nottingham forest",
    "forest": "nottingham forest",
    "nottingham forest": "nottingham forest",
    "newcastle": "newcastle united",
    "newcastle united": "newcastle united",
    "leeds": "leeds united",
    "leeds united": "leeds united",
    "hull": "hull city",
    "hull city": "hull city",
    "wolves": "wolverhampton wanderers",
    "wolverhampton": "wolverhampton wanderers",
    "wolverhampton wanderers": "wolverhampton wanderers",
    "west ham": "west ham united",
    "west ham united": "west ham united",
    "leicester": "leicester city",
    "leicester city": "leicester city",
    "ipswich": "ipswich town",
    "ipswich town": "ipswich town",
    "coventry": "coventry city",
    "coventry city": "coventry city",
    "norwich": "norwich city",
    "norwich city": "norwich city",
    "sheffield utd": "sheffield united",
    "sheffield united": "sheffield united",
    "brighton": "brighton and hove albion",
    "brighton & hove albion": "brighton and hove albion",
    "brighton and hove albion": "brighton and hove albion",
    "bournemouth": "bournemouth",
    "afc bournemouth": "bournemouth",
}


def normalize_team(value):
    """
    Normalization for FPL/site team names.

    Collapses whitespace/case, then maps known club-name variants
    (short nickname vs full name) to one shared canonical form - see
    _TEAM_ALIASES above for why this is necessary.

    Sportmonks has its own stronger normalization in backup_results.py,
    but keeping this function here makes results.py independent and easy
    to test.
    """

    if value is None:
        return ""

    cleaned = " ".join(
        str(value)
        .casefold()
        .strip()
        .split()
    )

    return _TEAM_ALIASES.get(cleaned, cleaned)


def safe_int(value):
    if value is None:
        return None

    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def fpl_usable_result(fpl_result):
    """
    Return a normalized FPL result if it is safe to use.

    FPL sometimes exposes a real completed score as:
        finished_provisional=true
        finished=false
        minutes=90

    Therefore checking only finished=true is too strict.
    """

    if fpl_result is None:
        return None

    home_score = fpl_result.get(
        "home_score"
    )

    away_score = fpl_result.get(
        "away_score"
    )

    if home_score is None or away_score is None:
        return None

    if fpl_result.get("finished"):
        return {
            "provider": "fpl",
            "confidence": "final",
            "home_score": int(home_score),
            "away_score": int(away_score),
            "fpl_fixture_id": fpl_result.get(
                "fpl_fixture_id"
            ),
        }

    if (
        fpl_result.get("finished_provisional")
        and
        (fpl_result.get("minutes") or 0) >= 90
    ):
        return {
            "provider": "fpl",
            "confidence": "provisional_90",
            "home_score": int(home_score),
            "away_score": int(away_score),
            "fpl_fixture_id": fpl_result.get(
                "fpl_fixture_id"
            ),
        }

    return None


def get_fpl_result(match, fpl_index):
    key = (
        normalize_team(
            match.get("home_team")
        ),
        normalize_team(
            match.get("away_team")
        ),
    )

    return fpl_usable_result(
        fpl_index.get(key)
    )


def _final_score(provider_result):
    """(home, away) for a provider result marked final, else None."""

    if (
        not provider_result
        or provider_result.get("status") != "final"
        or provider_result.get("home_score") is None
        or provider_result.get("away_score") is None
    ):
        return None

    return (
        int(provider_result["home_score"]),
        int(provider_result["away_score"]),
    )


def compare_results(
    match,
    fpl_result,
    backup_result,
    espn_result=None,
    football_data_result=None,
):
    """
    Decide whether a result can safely be saved.

    Providers:
        fpl        - Premier League only (primary for PL)
        sportmonks - backup for every competition
        espn       - primary for Other Leagues

    Any provider with a safe final score is usable. If two or more
    usable providers disagree, the match is NEVER updated.

    Returns:
        {
            "status": "update" | "waiting" | "discrepancy",
            ...
        }
    """

    base = {
        "match_id": match.get("id"),
        "home_team": match.get("home_team"),
        "away_team": match.get("away_team"),
    }

    usable = []  # (provider, (home, away), confidence)

    if (
        fpl_result
        and fpl_result.get("home_score") is not None
        and fpl_result.get("away_score") is not None
    ):
        usable.append(
            (
                "fpl",
                (
                    int(fpl_result["home_score"]),
                    int(fpl_result["away_score"]),
                ),
                fpl_result.get("confidence"),
            )
        )

    for name, provider_result in (
        ("sportmonks", backup_result),
        ("espn", espn_result),
        ("football_data", football_data_result),
    ):
        score = _final_score(provider_result)
        if score is not None:
            usable.append((name, score, "final"))

    if not usable:
        waiting = {"status": "waiting", **base}

        # Surface WHY a match is still waiting (e.g. extra time needs a
        # manual entry) so it shows up in the report.
        for name, provider_result in (
            ("espn", espn_result),
            ("football_data", football_data_result),
        ):
            if provider_result and provider_result.get("status") not in (None, "final"):
                waiting[name] = (
                    provider_result.get("reason")
                    or provider_result.get("status")
                )

        return waiting

    scores = {score for _, score, _ in usable}

    if len(scores) > 1:
        discrepancy = {
            "status": "discrepancy",
            **base,
            "fpl": None,
            "sportmonks": None,
        }
        for name, score, _ in usable:
            discrepancy[name] = score
        return discrepancy

    home_score, away_score = usable[0][1]

    return {
        "status": "update",
        **base,
        "home_score": home_score,
        "away_score": away_score,
        "source": "+".join(name for name, _, _ in usable),
        "confidence": (
            "cross_checked"
            if len(usable) > 1
            else usable[0][2]
        ),
    }


def finished_updates(
    pending,
    fpl_index,
    backup_results=None,
):
    """
    Legacy-compatible helper.

    If backup_results is supplied, compare both providers.
    Otherwise this behaves as FPL-only reconciliation.
    """

    backup_results = backup_results or {}

    updates = []

    for match in pending:

        fpl_result = get_fpl_result(
            match,
            fpl_index,
        )

        backup_result = backup_results.get(
            match.get("id")
        )

        decision = compare_results(
            match,
            fpl_result,
            backup_result,
        )

        if decision["status"] == "update":
            updates.append(
                decision
            )

    return updates