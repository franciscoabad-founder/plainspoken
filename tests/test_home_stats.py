"""Logica pura de las stats del Home: nada de HTTP aca, solo calculo sobre
filas de Dictation/Meeting - se testea con una DB temporal en memoria."""

import pathlib
import sys
from datetime import datetime, timedelta, timezone

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from db.models import init_db, Dictation, Meeting
from app import home_stats


@pytest.fixture
def session(tmp_path):
    Session = init_db(str(tmp_path / "t.db"))
    s = Session()
    yield s
    s.close()


def _dictation(session, word_count, days_ago=0):
    session.add(Dictation(
        text="x" * word_count,
        word_count=word_count,
        created_at=datetime.now(timezone.utc) - timedelta(days=days_ago),
    ))
    session.commit()


def _meeting(session, duration_seconds, days_ago=0, status="completed"):
    session.add(Meeting(
        title="m", duration_seconds=duration_seconds, status=status,
        created_at=datetime.now(timezone.utc) - timedelta(days=days_ago),
    ))
    session.commit()


def test_words_dictated_this_week_sums_recent_only(session):
    _dictation(session, word_count=100, days_ago=1)
    _dictation(session, word_count=50, days_ago=3)
    _dictation(session, word_count=999, days_ago=10)  # outside the week
    assert home_stats.words_dictated_this_week(session) == 150


def test_words_dictated_this_week_empty_db_is_zero(session):
    assert home_stats.words_dictated_this_week(session) == 0


def test_meeting_minutes_this_week_only_counts_completed(session):
    _meeting(session, duration_seconds=600, days_ago=1, status="completed")  # 10 min
    _meeting(session, duration_seconds=600, days_ago=1, status="recording")  # not counted
    _meeting(session, duration_seconds=6000, days_ago=10, status="completed")  # outside week
    assert home_stats.meeting_minutes_this_week(session) == 10.0


def test_day_streak_counts_consecutive_days_ending_today(session):
    _dictation(session, word_count=5, days_ago=0)
    _dictation(session, word_count=5, days_ago=1)
    _dictation(session, word_count=5, days_ago=2)
    assert home_stats.day_streak(session) == 3


def test_day_streak_a_gap_breaks_it(session):
    _dictation(session, word_count=5, days_ago=0)
    _dictation(session, word_count=5, days_ago=1)
    _dictation(session, word_count=5, days_ago=3)  # gap at day 2
    assert home_stats.day_streak(session) == 2


def test_day_streak_still_counts_if_only_yesterday_has_activity(session):
    _meeting(session, duration_seconds=60, days_ago=1)
    assert home_stats.day_streak(session) == 1


def test_day_streak_zero_with_no_activity(session):
    assert home_stats.day_streak(session) == 0


def test_recent_activity_merges_and_sorts_both_types(session):
    _dictation(session, word_count=10, days_ago=0)
    _meeting(session, duration_seconds=60, days_ago=1)
    _dictation(session, word_count=10, days_ago=2)

    activity = home_stats.recent_activity(session)
    assert [a["type"] for a in activity] == ["dictation", "meeting", "dictation"]
    assert activity[0]["timestamp"] >= activity[1]["timestamp"] >= activity[2]["timestamp"]


def test_recent_activity_respects_limit(session):
    for i in range(25):
        _dictation(session, word_count=1, days_ago=i)
    assert len(home_stats.recent_activity(session, limit=20)) == 20


def test_recent_activity_empty_db_returns_empty_list(session):
    assert home_stats.recent_activity(session) == []
