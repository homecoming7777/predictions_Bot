"""
Other Leagues results (ESPN provider) - offline tests using payloads
shaped like ESPN's real scoreboard API.
"""

from types import SimpleNamespace

from bot import espn_results as espn
from bot import results
from bot import main as bot_main
from bot.backup_results import SportmonksClient


def _event(event_id, date, home, away, hs, as_, status="STATUS_FULL_TIME", completed=True):
    return {
        "id": str(event_id),
        "date": date,
        "status": {"type": {"name": status, "completed": completed, "state": "post" if completed else "in"}},
        "competitions": [
            {
                "competitors": [
                    {"homeAway": "home", "score": str(hs), "team": {"displayName": home, "shortDisplayName": home, "name": home}},
                    {"homeAway": "away", "score": str(as_), "team": {"displayName": away, "shortDisplayName": away, "name": away}},
                ]
            }
        ],
    }


class FakeClient:
    def __init__(self, by_slug):
        self.by_slug = by_slug
        self.calls = []

    def scoreboard(self, slug, start, end):
        self.calls.append(slug)
        return self.by_slug.get(slug, [])


TZ = "Africa/Casablanca"


def test_team_key_variants():
    assert espn.team_key("FC Barcelona") == espn.team_key("Barcelona")
    assert espn.team_key("FC Bayern München") == "bayern munich"
    assert espn.team_key("Bayern Munich") == "bayern munich"
    assert espn.team_key("Inter") == espn.team_key("Internazionale")
    assert espn.team_key("Inter Milan") == "internazionale"
    assert espn.team_key("AC Milan") == "milan"
    assert espn.team_key("PSG") == espn.team_key("Paris Saint-Germain")
    assert espn.team_key("Atlético de Madrid") == "atletico madrid"
    assert espn.team_key("Olympique de Marseille") == "marseille"
    assert espn.team_key("Sporting CP") == espn.team_key("Sporting Lisbon")
    # Paris FC must NOT become PSG.
    assert espn.team_key("Paris FC") != espn.team_key("PSG")
    # Milan clubs must stay different.
    assert espn.team_key("Inter") != espn.team_key("AC Milan")


def test_finds_laliga_result():
    client = FakeClient({"esp.1": [_event(1, "2026-11-22T13:00Z", "Barcelona", "Villarreal", 3, 2)]})
    match = {"id": 7, "competition": "LaLiga", "home_team": "FC Barcelona", "away_team": "Villarreal CF", "match_date": "2026-11-22 14:00:00"}

    r = espn.find_result_for_match(client, match, TZ)

    assert r["status"] == "final"
    assert (r["home_score"], r["away_score"]) == (3, 2)
    assert client.calls == ["esp.1"]


def test_unknown_competition_searches_default_leagues():
    client = FakeClient({"uefa.champions": [_event(9, "2026-11-25T20:00Z", "Internazionale", "Bayern Munich", 1, 1)]})
    match = {"id": 8, "competition": "Other Leagues", "home_team": "Inter", "away_team": "Bayern Munich", "match_date": "2026-11-25 21:00:00"}

    r = espn.find_result_for_match(client, match, TZ)

    assert r["status"] == "final"
    assert (r["home_score"], r["away_score"]) == (1, 1)


def test_reversed_teams_do_not_match():
    client = FakeClient({"esp.1": [_event(1, "2026-11-22T13:00Z", "Villarreal", "Barcelona", 0, 1)]})
    match = {"id": 7, "competition": "LaLiga", "home_team": "Barcelona", "away_team": "Villarreal", "match_date": "2026-11-22 14:00:00"}

    assert espn.find_result_for_match(client, match, TZ) is None


def test_far_away_kickoff_does_not_match():
    client = FakeClient({"esp.1": [_event(1, "2026-11-29T13:00Z", "Barcelona", "Villarreal", 3, 2)]})
    match = {"id": 7, "competition": "LaLiga", "home_team": "Barcelona", "away_team": "Villarreal", "match_date": "2026-11-22 14:00:00"}

    assert espn.find_result_for_match(client, match, TZ) is None


def test_live_match_is_not_final():
    client = FakeClient({"ita.1": [_event(2, "2026-11-22T19:45Z", "Juventus", "Napoli", 1, 0, status="STATUS_SECOND_HALF", completed=False)]})
    match = {"id": 3, "competition": "Serie A", "home_team": "Juventus", "away_team": "SSC Napoli", "match_date": "2026-11-22 20:45:00"}

    r = espn.find_result_for_match(client, match, TZ)

    assert r["status"] == "pending"
    assert results.compare_results(match, None, None, r)["status"] == "waiting"


def test_extra_time_needs_manual_entry():
    client = FakeClient({"uefa.champions": [_event(3, "2026-05-30T19:00Z", "Real Madrid", "Arsenal", 2, 1, status="STATUS_FINAL_AET")]})
    match = {"id": 4, "competition": "Champions League", "home_team": "Real Madrid", "away_team": "Arsenal", "match_date": "2026-05-30 20:00:00"}

    r = espn.find_result_for_match(client, match, TZ)
    decision = results.compare_results(match, None, None, r)

    assert r["status"] == "needs_manual_entry"
    assert decision["status"] == "waiting"
    assert decision["espn"] == "decided_after_extra_time_or_penalties"


def test_espn_alone_allows_update():
    match = {"id": 5, "home_team": "Lyon", "away_team": "Lens"}
    espn_r = {"status": "final", "home_score": 2, "away_score": 0}

    d = results.compare_results(match, None, None, espn_r)

    assert d["status"] == "update"
    assert d["source"] == "espn"
    assert (d["home_score"], d["away_score"]) == (2, 0)


def test_espn_and_sportmonks_agree_is_cross_checked():
    match = {"id": 5, "home_team": "Lyon", "away_team": "Lens"}
    same = {"status": "final", "home_score": 2, "away_score": 0}

    d = results.compare_results(match, None, dict(same), dict(same))

    assert d["status"] == "update"
    assert d["source"] == "sportmonks+espn"
    assert d["confidence"] == "cross_checked"


def test_espn_and_sportmonks_disagree_blocks():
    match = {"id": 5, "home_team": "Lyon", "away_team": "Lens"}

    d = results.compare_results(
        match,
        None,
        {"status": "final", "home_score": 2, "away_score": 0},
        {"status": "final", "home_score": 2, "away_score": 1},
    )

    assert d["status"] == "discrepancy"
    assert d["sportmonks"] == (2, 0)
    assert d["espn"] == (2, 1)


def test_fetch_espn_results_counts_and_never_raises(monkeypatch):
    config = SimpleNamespace(espn_enabled=True, site_timezone=TZ)
    pending = [
        {"id": 1, "home_team": "A", "away_team": "B"},
        {"id": 2, "home_team": "C", "away_team": "D"},
        {"id": 3, "home_team": "E", "away_team": "F"},
    ]

    def fake_find(client, match, tz):
        if match["id"] == 1:
            return {"status": "final", "home_score": 1, "away_score": 0}
        if match["id"] == 2:
            return None
        raise RuntimeError("boom")

    monkeypatch.setattr(bot_main, "find_espn_result_for_match", fake_find)

    summary = {}
    out = bot_main.fetch_espn_results(config, pending, summary)

    assert list(out) == [1]
    assert summary["espn_api"]["final"] == 1
    assert summary["espn_api"]["not_found"] == 1
    assert summary["espn_api"]["errors"] == 1


def test_sportmonks_reads_every_page():
    client = SportmonksClient("token")
    pages = {
        1: {"data": [{"id": 1}], "pagination": {"has_more": True}},
        2: {"data": [{"id": 2}], "pagination": {"has_more": True}},
        3: {"data": [{"id": 3}], "pagination": {"has_more": False}},
    }
    client.get = lambda path, params=None: pages[params["page"]]

    payload = client.fixtures_by_date("2026-11-22")

    assert [f["id"] for f in payload["data"]] == [1, 2, 3]
