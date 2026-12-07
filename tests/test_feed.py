from datetime import datetime, timezone

from bot import feed, publish_feed


MATCHES = [
    {"id": 2, "home_team": "Real Madrid", "away_team": "Man City", "competition": "Champions League",
     "match_date": "2026-12-09 21:00:00", "home_score": None, "away_score": None},
    {"id": 1, "home_team": "Arsenal", "away_team": "Chelsea", "competition": "Premier League",
     "match_date": "2026-12-12 13:30:00", "home_score": None, "away_score": None},
]

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)


def test_build_feed_sorted_and_not_started():
    f = feed.build_feed(MATCHES, 16, "Africa/Casablanca", deadline="2026-12-09 19:30:00", now=NOW)
    assert f["gameweek"] == 16
    assert [m["match_id"] for m in f["matches"]] == [2, 1]
    assert f["premier_league_count"] == 1
    assert f["started"] is False
    assert f["deadline_site_time"] == "2026-12-09 19:30:00"


def test_build_feed_started_when_result_present():
    played = [dict(MATCHES[0], home_score=1, away_score=0), MATCHES[1]]
    assert feed.build_feed(played, 16, "Africa/Casablanca", now=NOW)["started"] is True


def test_merge_keeps_changed_at_for_same_matches():
    new = feed.build_feed(MATCHES, 16, "Africa/Casablanca", now=NOW)
    old = dict(new, matches_changed_at="2026-12-06T10:00:00+00:00")
    moved = [dict(MATCHES[0], match_date="2026-12-09 20:00:00"), MATCHES[1]]
    new2 = feed.build_feed(moved, 16, "Africa/Casablanca", now=NOW)
    assert publish_feed.merge(new2, old, NOW)["matches_changed_at"] == "2026-12-06T10:00:00+00:00"


def test_merge_resets_changed_at_for_new_gameweek():
    old = dict(feed.build_feed(MATCHES, 15, "Africa/Casablanca", now=NOW),
               matches_changed_at="2026-12-01T10:00:00+00:00")
    new = feed.build_feed(MATCHES, 16, "Africa/Casablanca", now=NOW)
    assert publish_feed.merge(new, old, NOW)["matches_changed_at"] == NOW.isoformat(timespec="seconds")


def test_merge_without_old_copy():
    new = feed.build_feed(MATCHES, 16, "Africa/Casablanca", now=NOW)
    assert publish_feed.merge(new, None, NOW)["matches_changed_at"]
