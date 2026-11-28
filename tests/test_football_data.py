"""
football-data.org provider - offline tests with payloads shaped like
the real v4 /matches response.
"""

from types import SimpleNamespace

from bot import football_data_results as fd
from bot import results
from bot import main as bot_main
from bot.notify import build_report_message


TZ = "Africa/Casablanca"


def _m(mid, code, utc, home, home_short, away, away_short, hs, as_, status="FINISHED", duration="REGULAR"):
    return {
        "id": mid,
        "utcDate": utc,
        "status": status,
        "competition": {"code": code},
        "homeTeam": {"name": home, "shortName": home_short},
        "awayTeam": {"name": away, "shortName": away_short},
        "score": {"duration": duration, "fullTime": {"home": hs, "away": as_}},
    }


class FakeFD:
    def __init__(self, matches):
        self._matches = matches

    def matches(self, start, end):
        return self._matches


# Same 5 Other Leagues matches (and spellings) as the site's GW12.
GW12 = [
    _m(1, "PD", "2026-11-28T15:15:00Z", "Real Madrid CF", "Real Madrid", "Deportivo Alavés", "Alavés", 2, 0),
    _m(2, "PD", "2026-11-29T20:00:00Z", "RC Deportivo La Coruña", "Deportivo", "FC Barcelona", "Barça", 1, 3),
    _m(3, "BL1", "2026-11-29T17:30:00Z", "Borussia Dortmund", "Dortmund", "Bayer 04 Leverkusen", "Leverkusen", 2, 2),
    _m(4, "SA", "2026-11-29T14:00:00Z", "Como 1907", "Como", "Juventus FC", "Juventus", 0, 1),
    _m(5, "FL1", "2026-11-29T19:45:00Z", "Olympique Lyonnais", "Lyon", "AS Monaco FC", "Monaco", 1, 1),
]


def _site(mid, comp, home, away, date):
    return {"id": mid, "competition": comp, "home_team": home, "away_team": away, "match_date": date}


def test_finds_all_gw12_other_league_matches_with_site_spellings():
    client = FakeFD(GW12)

    site = [
        _site(1, "LaLiga", "Real Madrid", "Alaves", "2026-11-28 16:15:00"),
        _site(2, "LaLiga", "Deportivo", "Barcelone", "2026-11-29 21:00:00"),
        _site(3, "Bundesliga", "Dortmund", "Leverkusen", "2026-11-29 18:30:00"),
        _site(4, "Seria A", "Como", "Juventus", "2026-11-29 15:00:00"),
        _site(5, "Ligue 1", "Lyon", "Monaco", "2026-11-29 20:45:00"),
    ]

    expected = {1: (2, 0), 2: (1, 3), 3: (2, 2), 4: (0, 1), 5: (1, 1)}

    for match in site:
        r = fd.find_result_for_match(client, match, TZ)
        assert r is not None, match
        assert r["status"] == "final", (match, r)
        assert (r["home_score"], r["away_score"]) == expected[match["id"]]


def test_wrong_competition_is_ignored():
    client = FakeFD([GW12[0]])
    match = _site(1, "Serie A", "Real Madrid", "Alaves", "2026-11-28 16:15:00")

    assert fd.find_result_for_match(client, match, TZ) is None


def test_not_finished_is_pending():
    client = FakeFD([_m(1, "PD", "2026-11-28T15:15:00Z", "Real Madrid CF", "Real Madrid", "Deportivo Alavés", "Alavés", 1, 0, status="IN_PLAY")])
    match = _site(1, "LaLiga", "Real Madrid", "Alaves", "2026-11-28 16:15:00")

    r = fd.find_result_for_match(client, match, TZ)

    assert r["status"] == "pending"
    assert results.compare_results(match, None, None, None, r)["status"] == "waiting"


def test_penalties_need_manual_entry():
    client = FakeFD([_m(9, "CL", "2026-05-30T19:00:00Z", "Real Madrid CF", "Real Madrid", "Arsenal FC", "Arsenal", 1, 1, duration="PENALTY_SHOOTOUT")])
    match = _site(9, "Champions League", "Real Madrid", "Arsenal", "2026-05-30 20:00:00")

    r = fd.find_result_for_match(client, match, TZ)
    d = results.compare_results(match, None, None, None, r)

    assert r["status"] == "needs_manual_entry"
    assert d["football_data"] == "decided_after_extra_time_or_penalties"


def test_football_data_vs_espn_disagreement_blocks():
    match = {"id": 1, "home_team": "Lyon", "away_team": "Monaco"}

    d = results.compare_results(
        match, None, None,
        {"status": "final", "home_score": 1, "away_score": 1},
        {"status": "final", "home_score": 2, "away_score": 1},
    )

    assert d["status"] == "discrepancy"
    assert d["espn"] == (1, 1)
    assert d["football_data"] == (2, 1)


def test_football_data_alone_allows_update():
    match = {"id": 1, "home_team": "Lyon", "away_team": "Monaco"}

    d = results.compare_results(match, None, None, None, {"status": "final", "home_score": 1, "away_score": 1})

    assert d["status"] == "update"
    assert d["source"] == "football_data"


def test_fetch_is_skipped_without_token():
    config = SimpleNamespace(football_data_enabled=False, football_data_api_token="", site_timezone=TZ)
    summary = {}

    assert bot_main.fetch_football_data_results(config, [{"id": 1}], summary) == {}
    assert summary["football_data_api"]["enabled"] is False


def test_report_warns_when_no_other_leagues_source():
    r = {
        "status": "SUCCESS - PREVIEW (RESULTS ONLY)",
        "results": {
            "waiting": [],
            "espn_api": {"checked": 5, "errors": 5},
            "football_data_api": {"enabled": False},
        },
    }

    assert "FOOTBALL_DATA_API_TOKEN" in build_report_message(r)
