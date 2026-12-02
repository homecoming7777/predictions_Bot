from datetime import datetime, timezone
import json

from bot import gate
from bot import main as bot_main


def _at(h, m, day=29):
    return datetime(2026, 11, day, h, m, tzinfo=timezone.utc)


def _schedule(written="2026-11-29T10:00:00+00:00"):
    return {
        "written_at": written,
        "pending_matches": [
            {"home_team": "Como", "away_team": "Juventus", "kickoff_utc": "2026-11-29T14:00:00+00:00"},
            {"home_team": "Lyon", "away_team": "Monaco", "kickoff_utc": "2026-11-29T19:45:00+00:00"},
        ],
    }


# ---------------- decide() ----------------

def test_runs_when_no_schedule():
    assert gate.decide(None, _at(10, 32))[0] is True


def test_skips_when_recent_run_and_no_match_ended():
    assert gate.decide(_schedule("2026-11-29T10:10:00+00:00"), _at(10, 32))[0] is False


def test_hourly_safety_run_when_last_run_is_old():
    run, reason = gate.decide(_schedule("2026-11-29T09:00:00+00:00"), _at(10, 2))
    assert run is True and "hourly" in reason


def test_runs_when_match_ended_even_if_check_is_hours_late():
    # Como-Juventus is over at 16:00; GitHub skipped checks until 18:50.
    run, reason = gate.decide(_schedule("2026-11-29T18:40:00+00:00"), _at(18, 50))
    assert run is True and "Como" in reason


# ---------------- sleep_seconds() ----------------

def test_sleeps_until_next_match_end():
    # 15:30 -> Como-Juventus over at 16:00 -> wait 30 min.
    assert gate.sleep_seconds(_schedule(), _at(15, 30)) == 30 * 60


def test_sleep_is_capped_at_one_hour():
    assert gate.sleep_seconds(_schedule(), _at(10, 0)) == 60 * 60


def test_retries_in_20_minutes_when_result_still_missing():
    assert gate.sleep_seconds(_schedule(), _at(16, 30)) == 20 * 60


def test_hourly_when_nothing_pending():
    assert gate.sleep_seconds({"pending_matches": []}, _at(12, 0)) == 60 * 60
    assert gate.sleep_seconds(None, _at(12, 0)) == 60 * 60


def test_never_sleeps_less_than_a_minute():
    assert gate.sleep_seconds(_schedule(), _at(15, 59)) == 60


# ---------------- CLI / bot side ----------------

def test_main_writes_github_output(tmp_path, monkeypatch):
    out = tmp_path / "out.txt"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))

    gate.main([str(tmp_path / "missing.json")])

    assert "run=true" in out.read_text()


def test_main_sleep_prints_seconds(tmp_path, capsys):
    gate.main(["--sleep", str(tmp_path / "missing.json")])

    assert capsys.readouterr().out.strip() == str(60 * 60)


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
