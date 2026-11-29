from datetime import datetime, timezone
import json

from bot import gate
from bot import main as bot_main


def _at(h, m):
    return datetime(2026, 11, 29, h, m, tzinfo=timezone.utc)


SCHEDULE = {
    "pending_matches": [
        {"home_team": "Como", "away_team": "Juventus", "kickoff_utc": "2026-11-29T14:00:00+00:00"},
        {"home_team": "Lyon", "away_team": "Monaco", "kickoff_utc": "2026-11-29T19:45:00+00:00"},
    ]
}


def test_runs_when_no_schedule():
    assert gate.decide(None, _at(10, 32))[0] is True


def test_hourly_safety_run():
    run, reason = gate.decide(SCHEDULE, _at(10, 2))
    assert run is True and "hourly" in reason


def test_skips_when_no_match_just_ended():
    assert gate.decide(SCHEDULE, _at(10, 32))[0] is False
    assert gate.decide(SCHEDULE, _at(15, 47))[0] is False   # Como still playing


def test_runs_right_after_match_ends():
    # Como-Juventus kicks off 14:00 -> considered over at 16:00.
    run, reason = gate.decide(SCHEDULE, _at(16, 17))
    assert run is True and "Como" in reason
    # Lyon-Monaco 19:45 -> over at 21:45, next gate slot 21:47.
    assert gate.decide(SCHEDULE, _at(21, 47))[0] is True


def test_window_closes_after_20_minutes():
    assert gate.decide(SCHEDULE, _at(16, 32))[0] is False


def test_main_writes_github_output(tmp_path, monkeypatch):
    out = tmp_path / "out.txt"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))

    gate.main([str(tmp_path / "missing.json")])

    assert "run=true" in out.read_text()


def test_bot_writes_schedule_in_utc(tmp_path):
    path = tmp_path / "state" / "match_schedule.json"
    pending = [
        {"id": 1, "home_team": "Como", "away_team": "Juventus",
         "competition": "Seria A", "match_date": "2026-11-29 15:00:00"},
        {"id": 2, "home_team": "Bad", "away_team": "Date", "match_date": "??"},
    ]

    bot_main.write_match_schedule(pending, "Africa/Casablanca", 12, path)

    data = json.loads(path.read_text())

    assert data["gameweek"] == 12
    assert len(data["pending_matches"]) == 1
    from zoneinfo import ZoneInfo
    expected = (
        datetime(2026, 11, 29, 15, 0, tzinfo=ZoneInfo("Africa/Casablanca"))
        .astimezone(timezone.utc)
        .isoformat()
    )
    assert data["pending_matches"][0]["kickoff_utc"] == expected
