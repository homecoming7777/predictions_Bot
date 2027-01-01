from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace

from bot import admin_tasks as at
from bot import main as bot_main
from bot.notify import build_report_message


TZ = "Africa/Casablanca"
NOW = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)


def _local(dt_utc):
    return at.to_site_local(dt_utc, TZ)


def _site(mid, home, away, kickoff_utc, comp="Premier League", hs=None, as_=None):
    return {
        "id": mid, "home_team": home, "away_team": away, "competition": comp,
        "match_date": _local(kickoff_utc), "home_score": hs, "away_score": as_,
    }


# =====================================================================
# Kickoff sync
# =====================================================================

def _fpl_index(entries):
    return {
        (h.casefold(), a.casefold()): {"kickoff_utc": k, "event": 13}
        for h, a, k in entries
    }


def test_pl_kickoff_moved_is_planned():
    old = NOW + timedelta(days=2)
    new = old + timedelta(hours=2, minutes=30)
    m = _site(1, "Chelsea", "Fulham", old)

    plan = at.plan_kickoff_changes([m], TZ, NOW, _fpl_index([("Chelsea", "Fulham", new)]), lambda _: None)

    assert len(plan) == 1
    assert plan[0]["new_match_date"] == _local(new)
    assert plan[0]["source"] == "fpl"


def test_small_change_or_started_or_finished_matches_are_ignored():
    soon = NOW + timedelta(minutes=5)
    later = NOW + timedelta(days=1)
    idx = _fpl_index([
        ("A", "B", later + timedelta(minutes=2)),      # < 5 min change
        ("C", "D", soon + timedelta(hours=3)),         # kicks off in 5 min
        ("E", "F", later + timedelta(hours=3)),        # already has result
        ("G", "H", NOW - timedelta(hours=1)),          # new time in the past
    ])
    matches = [
        _site(1, "A", "B", later),
        _site(2, "C", "D", soon),
        _site(3, "E", "F", later, hs=1, as_=0),
        _site(4, "G", "H", later),
    ]

    assert at.plan_kickoff_changes(matches, TZ, NOW, idx, lambda _: None) == []


def test_other_league_kickoff_from_football_data_and_postponed_skipped():
    old = NOW + timedelta(days=2)
    m1 = _site(1, "Real Madrid", "Alaves", old, comp="LaLiga")
    m2 = _site(2, "Lyon", "Monaco", old, comp="Ligue 1")

    def lookup(match):
        if match["id"] == 1:
            return {"status": "TIMED", "utcDate": (old + timedelta(hours=1)).isoformat()}
        return {"status": "POSTPONED", "utcDate": (old + timedelta(days=3)).isoformat()}

    plan = at.plan_kickoff_changes([m1, m2], TZ, NOW, {}, lookup)

    assert [p["match"]["id"] for p in plan] == [1]
    assert plan[0]["source"] == "football_data"


class FakeSite:
    def __init__(self, matches=None, teams=None, responses=None):
        self.matches = matches or []
        self.teams = teams or []
        self.responses = responses or {}
        self.posts = []

    def api(self, action, gw=None):
        assert action == "matches"
        return {"success": True, "matches": self.matches}

    def admin_get(self, action):
        assert action == "teams"
        return {"success": True, "teams": self.teams}

    def admin_post(self, action, form):
        self.posts.append((action, form))
        return self.responses.get(action, {"success": True, "changed": True})


def _config(**kw):
    base = dict(
        kickoff_sync_enabled=True, admin_api_enabled=True, site_timezone=TZ,
        other_leagues_auto=True, other_leagues_count=5,
        other_leagues_competitions="CL,PD,SA,BL1,FL1",
        other_leagues_max_per_competition=2, other_leagues_ucl_count=3,
        stuck_match_hours=24.0,
    )
    base.update(kw)
    return SimpleNamespace(**base)


def test_sync_kickoffs_posts_and_reports(monkeypatch):
    monkeypatch.setattr(at, "_now", lambda: NOW)
    old = NOW + timedelta(days=2)
    new = old + timedelta(hours=1)
    site = FakeSite(responses={"update_kickoff": {"success": True, "changed": True, "deadline_changed": False}})
    report = {}

    at.sync_kickoffs(site, _config(), 13, [_site(7, "Chelsea", "Fulham", old)],
                     _fpl_index([("Chelsea", "Fulham", new)]), None, report, dry=False)

    assert site.posts == [("update_kickoff", {"match_id": "7", "match_date": _local(new)})]
    assert report["kickoff_sync"]["changed"][0]["new_match_date"] == _local(new)


def test_sync_kickoffs_needs_admin_token():
    report = {}
    at.sync_kickoffs(FakeSite(), _config(admin_api_enabled=False), 13, [], {}, None, report, dry=False)
    assert "BOT_ADMIN_TOKEN" in report["kickoff_sync"]["skipped"]


def test_rejected_kickoff_change_is_reported(monkeypatch):
    monkeypatch.setattr(at, "_now", lambda: NOW)
    old = NOW + timedelta(days=2)
    site = FakeSite(responses={"update_kickoff": {"success": False, "error": "deadline passed"}})
    report = {}

    at.sync_kickoffs(site, _config(), 13, [_site(7, "Chelsea", "Fulham", old)],
                     _fpl_index([("Chelsea", "Fulham", old + timedelta(hours=1))]), None, report, dry=False)

    assert report["kickoff_sync"]["rejected"][0]["reason"] == "deadline passed"


# =====================================================================
# Stuck matches
# =====================================================================

def test_caf_match_without_source_stops_blocking_after_24h():
    kickoff = NOW - timedelta(hours=25)
    caf = _site(252, "De agosto", "Raja ca", kickoff, comp="Caf confederation")
    recent = _site(253, "Mas", "Al-hilal", NOW - timedelta(hours=3), comp="Caf champions")

    out = at.classify_stuck([caf, recent], TZ, NOW, 24, {}, {})

    assert [m["match_id"] for m in out] == [252]
    assert out[0]["reason"] == "no_result_after_24h"


def test_postponed_matches_stop_blocking_immediately():
    future = NOW + timedelta(hours=5)
    other = _site(1, "Lyon", "Monaco", NOW - timedelta(hours=1), comp="Ligue 1")
    pl = _site(2, "Chelsea", "Fulham", NOW - timedelta(hours=1))
    pl_ok = _site(3, "Spurs", "Leeds", NOW - timedelta(hours=1))

    out = at.classify_stuck(
        [other, pl, pl_ok], TZ, NOW, 24,
        {1: {"status": "postponed"}},
        _fpl_index([("Chelsea", "Fulham", None), ("Spurs", "Leeds", future)]),
    )

    assert sorted(m["match_id"] for m in out) == [1, 2]
    assert all(m["reason"] == "postponed" for m in out)


def test_gw13_completes_when_only_uncovered_caf_matches_remain(monkeypatch):
    """Full check_and_apply_results run with a fake site (preview mode)."""

    kickoff = NOW - timedelta(hours=30)
    matches = [_site(i, f"PL{i}", f"PLX{i}", kickoff, hs=1, as_=0) for i in range(1, 11)]
    matches += [
        _site(251, "Barcelona", "Atl.Madrid", kickoff, comp="LaLiga"),
        _site(252, "De agosto", "Raja ca", kickoff, comp="Caf confederation"),
        _site(253, "Mas", "Al-hilal", kickoff, comp="Caf champions"),
    ]

    class Site(FakeSite):
        def api(self, action, gw=None):
            return {"success": True, "matches": self.matches}

    monkeypatch.setattr(at, "_now", lambda: NOW)
    monkeypatch.setattr(bot_main, "fetch_backup_results", lambda c, p, s: {})
    monkeypatch.setattr(bot_main, "fetch_espn_results", lambda c, p, s: {})
    monkeypatch.setattr(
        bot_main, "fetch_football_data_results",
        lambda c, p, s: {251: {"status": "final", "home_score": 2, "away_score": 1}},
    )

    config = _config(football_data_enabled=False, football_data_api_token="")
    result = {}

    complete = bot_main.check_and_apply_results(Site(matches), config, 13, True, result)

    summary = result["results"]
    assert [u["match_id"] for u in summary["would_update"]] == [251]
    assert sorted(m["match_id"] for m in summary["given_up"]) == [252, 253]
    assert complete is True

    text = build_report_message({"results": summary})
    assert "ACTION NEEDED" in text and "Raja ca" in text


# =====================================================================
# Other Leagues auto-pick
# =====================================================================

def _fd(mid, code, utc, home, away, home_id, away_id, status="TIMED"):
    return {
        "id": mid, "status": status, "utcDate": utc.isoformat(),
        "competition": {"code": code},
        "homeTeam": {"id": home_id, "name": home, "shortName": home, "crest": f"https://crests.football-data.org/{home_id}.png"},
        "awayTeam": {"id": away_id, "name": away, "shortName": away, "crest": f"https://crests.football-data.org/{away_id}.png"},
    }


WIN_START = NOW + timedelta(days=2)
WIN_END = NOW + timedelta(days=5)


def test_pick_prefers_top_teams_and_limits_per_league():
    t = WIN_START + timedelta(hours=3)
    fd = [
        _fd(1, "PD", t, "Real Madrid CF", "FC Barcelona", 1, 2),     # 1st v 2nd
        _fd(2, "PD", t, "Atlético de Madrid", "Villarreal CF", 3, 4),  # 3rd v 4th
        _fd(3, "PD", t, "Getafe CF", "Elche CF", 19, 20),            # bottom
        _fd(4, "SA", t, "Inter", "Juventus FC", 101, 102),
        _fd(5, "SA", WIN_END + timedelta(days=1), "Milan", "Napoli", 103, 104),  # outside window
        _fd(6, "BL1", t, "Bayern", "Dortmund", 201, 202, status="FINISHED"),     # not upcoming
    ]
    standings = {
        "PD": {1: 1, 2: 2, 3: 3, 4: 4, 19: 19, 20: 20} | {i: i for i in range(5, 19)},
        "SA": {101: 1, 102: 3, 103: 2, 104: 4} | {i: i for i in range(105, 121)},
    }

    picked = at.pick_other_matches(fd, standings, 5, 2, WIN_START, WIN_END)

    assert sorted(m["id"] for m in picked) == [1, 2, 4]


def test_reuses_site_spelling_logo_and_competition_label():
    site_teams = [
        {"competition": "Seria A", "team": "Juventus", "pic": "/SerieA_Teams/juve.png"},
        {"competition": "LaLiga", "team": "Barcelone", "pic": "/LaLiga_Teams/barca.png"},
    ]

    assert at.competition_label("SA", site_teams) == "Seria A"
    assert at.competition_label("BL1", site_teams) == "Bundesliga"

    name, pic, known = at.site_name_and_logo({"name": "Juventus FC", "shortName": "Juventus"}, "Seria A", site_teams)
    assert (name, pic, known) == ("Juventus", "/SerieA_Teams/juve.png", True)

    # The site's own upload paths have no leading slash.
    rel = [{"competition": "LaLiga", "team": "Real Madrid", "pic": "uploads/team_logos/team_e3d7.png"}]
    _, pic, _ = at.site_name_and_logo({"name": "Real Madrid CF", "shortName": "Real Madrid"}, "LaLiga", rel)
    assert pic == "/uploads/team_logos/team_e3d7.png"

    name, pic, known = at.site_name_and_logo({"name": "FC Barcelona", "shortName": "Barça"}, "LaLiga", site_teams)
    assert (name, pic, known) == ("Barcelone", "/LaLiga_Teams/barca.png", True)

    name, pic, known = at.site_name_and_logo(
        {"name": "Como 1907", "shortName": "Como", "crest": "https://crests.football-data.org/7397.png"},
        "Seria A", site_teams,
    )
    assert (name, known) == ("Como", False) and pic.startswith("https://")


class FakeFD:
    def __init__(self, fd_matches, standings):
        self._m = fd_matches
        self._s = standings

    def matches(self, start, end, competitions=None):
        return self._m

    def standings(self, code):
        return self._s.get(code, {})


def test_maybe_add_other_matches_posts_payload(monkeypatch):
    monkeypatch.setattr(at, "_now", lambda: NOW)
    first = NOW + timedelta(days=2)
    pl = [_site(i, f"PL{i}", f"PLX{i}", first + timedelta(hours=i)) for i in range(10)]
    site = FakeSite(
        matches=pl,
        teams=[{"competition": "LaLiga", "team": "Barcelone", "pic": "/LaLiga_Teams/barca.png"}],
        responses={"add_other_matches": {"success": True, "added": 1}},
    )
    fd = FakeFD([_fd(1, "PD", first + timedelta(hours=4), "Real Madrid CF", "FC Barcelona", 1, 2)],
                {"PD": {1: 1, 2: 2}})
    result = {}

    at.maybe_add_other_matches(site, _config(), 14, fd, result, dry=False, fpl_bootstrap={"events": []})

    action, form = site.posts[0]
    rows = json.loads(form["matches"])
    assert action == "add_other_matches" and form["gameweek"] == "14"
    assert rows[0]["competition"] == "LaLiga"
    assert rows[0]["away_team"] == "Barcelone"
    assert rows[0]["away_team_pic"] == "/LaLiga_Teams/barca.png"
    assert "new_team_names" not in rows[0]
    assert result["other_leagues_auto"]["added"]

    text = build_report_message(result)
    assert "bot added 1 match" in text


def test_maybe_add_replaces_match_whose_teams_become_the_same(monkeypatch):
    # Paris FC matched the site's "PSG" -> "PSG vs PSG"; the site rejected
    # the whole batch. That match must be replaced by the next best one.
    monkeypatch.setattr(at, "_now", lambda: NOW)
    first = NOW + timedelta(days=2)
    pl = [_site(i, f"PL{i}", f"PLX{i}", first + timedelta(hours=i)) for i in range(10)]
    site = FakeSite(
        matches=pl,
        teams=[{"competition": "Ligue 1", "team": "PSG", "pic": "/Ligue1_Teams/psg.png"}],
        responses={"add_other_matches": {"success": True, "added": 1}},
    )
    fd = FakeFD(
        [
            _fd(1, "FL1", first + timedelta(hours=4), "Paris Saint-Germain FC", "Paris FC", 1, 2),
            _fd(2, "FL1", first + timedelta(hours=5), "Olympique Lyonnais", "Olympique de Marseille", 3, 4),
            _fd(3, "FL1", first + timedelta(hours=6), "Stade Rennais FC 1901", "LOSC Lille", 5, 6),
        ],
        {"FL1": {1: 1, 2: 2, 3: 3, 4: 4, 5: 5, 6: 6}},
    )
    result = {}

    at.maybe_add_other_matches(site, _config(), 14, fd, result, dry=False, fpl_bootstrap={"events": []})

    rows = json.loads(site.posts[0][1]["matches"])
    assert all(r["home_team"] != r["away_team"] for r in rows)
    assert {r["home_team"] for r in rows} == {"Olympique Lyonnais", "Stade Rennais FC 1901"}
    assert result["other_leagues_auto"]["replaced_same_team"]


def test_maybe_add_skips_when_gameweek_already_has_other_matches(monkeypatch):
    monkeypatch.setattr(at, "_now", lambda: NOW)
    first = NOW + timedelta(days=2)
    matches = [_site(i, f"PL{i}", f"PLX{i}", first) for i in range(10)]
    matches.append(_site(99, "Real Madrid", "Alaves", first, comp="LaLiga"))
    site = FakeSite(matches=matches)
    result = {}

    at.maybe_add_other_matches(site, _config(), 14, FakeFD([], {}), result, dry=False, fpl_bootstrap={"events": []})

    assert site.posts == []
    assert "already has 1 other" in result["other_leagues_auto"]["skipped"]


def test_maybe_add_skips_when_gameweek_starts_soon(monkeypatch):
    monkeypatch.setattr(at, "_now", lambda: NOW)
    pl = [_site(i, f"PL{i}", f"PLX{i}", NOW + timedelta(minutes=30)) for i in range(10)]
    result = {}

    at.maybe_add_other_matches(FakeSite(matches=pl), _config(), 14, FakeFD([], {}), result, dry=False, fpl_bootstrap={"events": []})

    assert result["other_leagues_auto"]["skipped"] == "gameweek starts too soon"


def test_admin_api_health_check():
    ok = at.check_admin_api(FakeSite(teams=[{"team": "A"}]), _config())
    assert ok["ok"] is True

    class Broken(FakeSite):
        def admin_get(self, action):
            raise RuntimeError("bot_admin_api.php returned non-JSON response")

    bad = at.check_admin_api(Broken(), _config())
    assert bad["ok"] is False and "non-JSON" in bad["error"]

    off = at.check_admin_api(FakeSite(), _config(admin_api_enabled=False))
    assert off["enabled"] is False

    assert "WARNING Admin API" in build_report_message({"admin_api": bad})
    assert "Admin API: OK" in build_report_message({"admin_api": {"enabled": True, "ok": True, "teams": 12}})


def test_safe_logo_matches_what_the_php_accepts():
    assert at.safe_logo("uploads/team_logos/a_b-1.png") == "/uploads/team_logos/a_b-1.png"
    assert at.safe_logo("/LaLiga_Teams/x.svg") == "/LaLiga_Teams/x.svg"
    assert at.safe_logo("https://crests.football-data.org/86.png") == "https://crests.football-data.org/86.png"
    # Unacceptable values fall back to the crest, else empty.
    crest = "https://crests.football-data.org/86.png"
    assert at.safe_logo("LaLiga Teams/Real Madrid.png", crest) == crest
    assert at.safe_logo("../../etc/passwd", crest) == crest
    assert at.safe_logo("http://insecure.example/x.png", crest) == crest
    assert at.safe_logo("", "") == ""


# ---------------- Champions League focus ----------------

SAT = datetime(2026, 12, 5, 12, 30, tzinfo=timezone.utc)      # first PL kickoff
SUN = datetime(2026, 12, 6, 16, 30, tzinfo=timezone.utc)      # last PL kickoff
TUE = datetime(2026, 12, 8, 20, 0, tzinfo=timezone.utc)       # UCL night
WED = datetime(2026, 12, 9, 20, 0, tzinfo=timezone.utc)       # UCL night
NEXT_DEADLINE = datetime(2026, 12, 12, 11, 0, tzinfo=timezone.utc)

UCL_WEEK = [
    _fd(1, "CL", TUE, "Real Madrid CF", "Manchester City FC", 1, 2),
    _fd(2, "CL", TUE, "FC Barcelona", "FC Bayern München", 3, 4),
    _fd(3, "CL", WED, "Arsenal FC", "Paris Saint-Germain FC", 5, 6),
    _fd(4, "CL", WED, "Club Brugge KV", "FK Qarabağ", 30, 31),
    _fd(10, "PD", SAT + timedelta(hours=3), "Real Betis", "Sevilla FC", 11, 12),
    _fd(11, "SA", SUN, "Inter", "AC Milan", 101, 102),
    _fd(12, "BL1", SAT + timedelta(hours=2), "Bayer 04 Leverkusen", "Borussia Dortmund", 201, 202),
]
UCL_STANDINGS = {
    "CL": {1: 1, 2: 2, 3: 3, 4: 4, 5: 5, 6: 6, 30: 30, 31: 31} | {i: i for i in range(7, 37) if i not in (30, 31)},
    "PD": {11: 5, 12: 6} | {i: i for i in range(13, 31)},
    "SA": {101: 1, 102: 2} | {i: i for i in range(103, 121)},
    "BL1": {201: 3, 202: 4} | {i: i for i in range(203, 221)},
}


def test_three_ucl_matches_from_the_midweek_after_the_gameweek():
    picked = at.pick_other_matches(
        UCL_WEEK, UCL_STANDINGS, 5, 2, SAT, SUN + timedelta(days=1),
        ucl_count=3, ucl_end=NEXT_DEADLINE - timedelta(hours=24),
    )
    codes = [m["competition"]["code"] for m in picked]

    assert codes.count("CL") == 3
    assert {m["id"] for m in picked if m["competition"]["code"] == "CL"} == {1, 2, 3}
    assert len(picked) == 5


def test_no_ucl_week_falls_back_to_five_league_matches():
    leagues_only = [m for m in UCL_WEEK if m["competition"]["code"] != "CL"]
    picked = at.pick_other_matches(
        leagues_only, UCL_STANDINGS, 5, 2, SAT, SUN + timedelta(days=1),
        ucl_count=3, ucl_end=NEXT_DEADLINE,
    )
    assert len(picked) == 3 and all(m["competition"]["code"] != "CL" for m in picked)


def test_ucl_after_next_deadline_margin_is_not_picked():
    picked = at.pick_other_matches(
        UCL_WEEK, UCL_STANDINGS, 5, 2, SAT, SUN + timedelta(days=1),
        ucl_count=3, ucl_end=TUE - timedelta(hours=1),   # next GW is midweek
    )
    assert all(m["competition"]["code"] != "CL" for m in picked)


def test_next_deadline_from_fpl_bootstrap():
    boot = {"events": [{"id": 14, "deadline_time": "2026-12-05T11:00:00Z"},
                       {"id": 15, "deadline_time": "2026-12-12T11:00:00Z"}]}
    assert at.next_gameweek_deadline_utc(14, boot) == NEXT_DEADLINE
    assert at.next_gameweek_deadline_utc(38, boot) is None


def test_maybe_add_uses_ucl_window_until_next_deadline(monkeypatch):
    now = SAT - timedelta(days=1)
    monkeypatch.setattr(at, "_now", lambda: now)
    pl = [_site(i, f"PL{i}", f"PLX{i}", SAT + (SUN - SAT) * i / 9) for i in range(10)]
    site = FakeSite(matches=pl, responses={"add_other_matches": {"success": True}})
    boot = {"events": [{"id": 15, "deadline_time": NEXT_DEADLINE.isoformat()}]}
    result = {}

    at.maybe_add_other_matches(site, _config(), 14, FakeFD(UCL_WEEK, UCL_STANDINGS), result, dry=False, fpl_bootstrap=boot)

    rows = json.loads(site.posts[0][1]["matches"])
    assert sum(1 for r in rows if r["competition"] == "Champions League") == 3
    assert len(rows) == 5
    assert result["other_leagues_auto"]["window"]["ucl_until"].startswith("2026-12-11")


# ---------------------------------------------------------------------
# "choose" mode: ~15 suggestions by email, the admin picks 5.
# ---------------------------------------------------------------------

def _choose_setup(monkeypatch, tmp_path, now_offset_days=2):
    monkeypatch.setattr(at, "_now", lambda: NOW)
    monkeypatch.setattr(at, "SUGGESTIONS_PATH", tmp_path / "other_suggestions.json")
    sent = []
    monkeypatch.setattr(at, "_send_email", lambda cfg, subj, body: sent.append((subj, body)) or (True, "me"))
    first = NOW + timedelta(days=now_offset_days)
    pl = [_site(i, f"PL{i}", f"PLX{i}", first + timedelta(hours=i)) for i in range(10)]
    fd_list = [
        _fd(i, code, first + timedelta(hours=3 + i), f"Home{i} FC", f"Away{i} FC", 100 + 2 * i, 101 + 2 * i)
        for i, code in enumerate(["PD"] * 5 + ["SA"] * 5 + ["BL1"] * 5 + ["FL1"] * 5, start=1)
    ]
    standings = {c: {i: i for i in range(100, 150)} for c in ("PD", "SA", "BL1", "FL1")}
    return sent, pl, FakeFD(fd_list, standings)


def test_choose_mode_emails_suggestions_and_adds_nothing(monkeypatch, tmp_path):
    sent, pl, fd = _choose_setup(monkeypatch, tmp_path)
    site = FakeSite(matches=pl)
    result = {}

    at.maybe_add_other_matches(site, _config(other_leagues_mode="choose"), 15, fd, result, dry=False,
                               fpl_bootstrap={"events": []})

    report = result["other_leagues_auto"]
    assert site.posts == []
    assert len(report["suggested"]) == at.SUGGESTION_COUNT
    assert [r["n"] for r in report["suggested"]] == list(range(1, at.SUGGESTION_COUNT + 1))
    assert len(sent) == 1 and "GW15" in sent[0][0] and "2,5,7,11,14" in sent[0][1]
    assert at.load_suggestions()["gameweek"] == 15

    # Next run: list stored, no choice yet, not late -> just waits, no new email.
    result = {}
    at.maybe_add_other_matches(site, _config(other_leagues_mode="choose"), 15, fd, result, dry=False,
                               fpl_bootstrap={"events": []})
    assert result["other_leagues_auto"]["waiting_for_choice"]["suggestions"] == at.SUGGESTION_COUNT
    assert site.posts == [] and len(sent) == 1


def test_choose_mode_adds_the_admins_picks(monkeypatch, tmp_path):
    sent, pl, fd = _choose_setup(monkeypatch, tmp_path)
    site = FakeSite(matches=pl, responses={"add_other_matches": {"success": True}})
    at.maybe_add_other_matches(site, _config(other_leagues_mode="choose"), 15, fd, {}, dry=False,
                               fpl_bootstrap={"events": []})
    stored = at.load_suggestions()["rows"]

    result = {}
    at.maybe_add_other_matches(site, _config(other_leagues_mode="choose", other_leagues_picks="2, 5,7 11,14"),
                               15, fd, result, dry=False, fpl_bootstrap={"events": []})

    rows = json.loads(site.posts[0][1]["matches"])
    want = {(stored[n - 1]["home_team"], stored[n - 1]["away_team"]) for n in (2, 5, 7, 11, 14)}
    assert {(r["home_team"], r["away_team"]) for r in rows} == want
    assert all("n" not in r and "new_team_names" not in r for r in rows)
    assert result["other_leagues_auto"]["source"].startswith("your choice")


def test_choose_mode_rejects_bad_picks(monkeypatch, tmp_path):
    sent, pl, fd = _choose_setup(monkeypatch, tmp_path)
    site = FakeSite(matches=pl)
    at.maybe_add_other_matches(site, _config(other_leagues_mode="choose"), 15, fd, {}, dry=False,
                               fpl_bootstrap={"events": []})

    for bad in ("2,2,3", "1,99", "abc"):
        result = {}
        at.maybe_add_other_matches(site, _config(other_leagues_mode="choose", other_leagues_picks=bad),
                                   15, fd, result, dry=False, fpl_bootstrap={"events": []})
        assert site.posts == []
        assert "was not used" in result["other_leagues_auto"]["errors"][0]


def test_choose_mode_adds_top_five_when_no_choice_in_time(monkeypatch, tmp_path):
    sent, pl, fd = _choose_setup(monkeypatch, tmp_path, now_offset_days=2)
    site = FakeSite(matches=pl, responses={"add_other_matches": {"success": True}})
    at.maybe_add_other_matches(site, _config(other_leagues_mode="choose"), 15, fd, {}, dry=False,
                               fpl_bootstrap={"events": []})
    assert site.posts == []

    # 25h before the first PL kickoff: past the choice limit.
    later = NOW + timedelta(days=2) - timedelta(hours=25)
    monkeypatch.setattr(at, "_now", lambda: later)
    result = {}
    at.maybe_add_other_matches(site, _config(other_leagues_mode="choose"), 15, fd, result, dry=False,
                               fpl_bootstrap={"events": []})

    assert len(json.loads(site.posts[0][1]["matches"])) == 5
    assert result["other_leagues_auto"]["source"].startswith("automatic")


def test_choose_mode_ignores_suggestions_of_another_gameweek(monkeypatch, tmp_path):
    sent, pl, fd = _choose_setup(monkeypatch, tmp_path)
    at.save_suggestions({"gameweek": 14, "rows": [{"n": 1, "home_team": "A", "away_team": "B"}]})
    site = FakeSite(matches=pl)
    result = {}
    at.maybe_add_other_matches(site, _config(other_leagues_mode="choose", other_leagues_picks="1"),
                               15, fd, result, dry=False, fpl_bootstrap={"events": []})
    assert site.posts == []
    assert "no suggestion list for GW15" in result["other_leagues_auto"]["errors"][0]


def test_choose_mode_suggests_more_than_12_with_three_leagues(monkeypatch, tmp_path):
    monkeypatch.setattr(at, "_now", lambda: NOW)
    monkeypatch.setattr(at, "SUGGESTIONS_PATH", tmp_path / "other_suggestions.json")
    monkeypatch.setattr(at, "_send_email", lambda cfg, subj, body: (True, "me"))
    first = NOW + timedelta(days=2)
    pl = [_site(i, f"PL{i}", f"PLX{i}", first + timedelta(hours=i)) for i in range(10)]
    codes = ["PD"] * 6 + ["SA"] * 6 + ["BL1"] * 6 + ["DED"] * 3 + ["PPL"] * 3
    fd_list = [
        _fd(i, code, first + timedelta(hours=3 + i % 9), f"Home{i} FC", f"Away{i} FC", 100 + 2 * i, 101 + 2 * i)
        for i, code in enumerate(codes, start=1)
    ]
    standings = {c: {i: i for i in range(100, 160)} for c in ("PD", "SA", "BL1", "DED", "PPL")}
    result = {}

    at.maybe_add_other_matches(FakeSite(matches=pl), _config(other_leagues_mode="choose"), 16,
                               FakeFD(fd_list, standings), result, dry=False, fpl_bootstrap={"events": []})

    rows = result["other_leagues_auto"]["suggested"]
    assert len(rows) >= 15
    labels = {r["competition"] for r in rows}
    assert {"Eredivisie", "Primeira Liga"} & labels
    assert at.load_suggestions()["version"] == at.SUGGESTIONS_VERSION


def test_old_short_list_is_replaced_once(monkeypatch, tmp_path):
    sent, pl, fd = _choose_setup(monkeypatch, tmp_path)
    at.save_suggestions({"gameweek": 15, "rows": [{"n": 1}], "fallback_at": "x"})
    result = {}

    at.maybe_add_other_matches(FakeSite(matches=pl), _config(other_leagues_mode="choose"), 15, fd, result,
                               dry=False, fpl_bootstrap={"events": []})

    assert result["other_leagues_auto"].get("suggestions_refreshed")
    assert len(result["other_leagues_auto"]["suggested"]) > 1 and len(sent) == 1

    result = {}
    at.maybe_add_other_matches(FakeSite(matches=pl), _config(other_leagues_mode="choose"), 15, fd, result,
                               dry=False, fpl_bootstrap={"events": []})
    assert "waiting_for_choice" in result["other_leagues_auto"] and len(sent) == 1


def test_fallback_uses_only_configured_leagues(monkeypatch, tmp_path):
    sent, pl, _ = _choose_setup(monkeypatch, tmp_path, now_offset_days=1)
    first = NOW + timedelta(days=1)
    fd_list = [_fd(1, "DED", first + timedelta(hours=3), "Ajax", "PSV", 1, 2),
               _fd(2, "PD", first + timedelta(hours=4), "Home2 FC", "Away2 FC", 3, 4)]
    site = FakeSite(matches=pl, responses={"add_other_matches": {"success": True}})
    result = {}

    at.maybe_add_other_matches(site, _config(other_leagues_mode="choose"), 15,
                               FakeFD(fd_list, {"PD": {3: 1, 4: 2}, "DED": {1: 1, 2: 2}}), result,
                               dry=False, fpl_bootstrap={"events": []})

    rows = json.loads(site.posts[0][1]["matches"])
    assert [r["competition"] for r in rows] == ["LaLiga"]


def test_rayo_vallecano_is_not_renamed_to_madrid():
    site_teams = [
        {"competition": "LaLiga", "team": "Madrid", "pic": "https://x/rm.png"},
        {"competition": "LaLiga", "team": "Atl.Madrid", "pic": "https://x/atm.png"},
    ]
    rayo = {"name": "Rayo Vallecano de Madrid", "shortName": "Rayo Vallecano", "crest": "https://x/rayo.png"}
    real = {"name": "Real Madrid CF", "shortName": "Real Madrid", "crest": "https://x/rm2.png"}
    atm = {"name": "Club Atlético de Madrid", "shortName": "Atleti", "crest": "https://x/atm2.png"}

    assert at.site_name_and_logo(rayo, "LaLiga", site_teams)[0] == "Rayo Vallecano"
    assert at.site_name_and_logo(real, "LaLiga", site_teams)[0] == "Madrid"
    assert at.site_name_and_logo(atm, "LaLiga", site_teams)[0] == "Atl.Madrid"
