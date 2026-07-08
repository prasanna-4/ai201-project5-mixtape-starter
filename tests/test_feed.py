"""
tests/test_feed.py — Mixtape

Tests for the "Friends Listening Now" feed logic (Issue #2).
"""

import pytest
from datetime import datetime, time, timedelta, timezone
from app import create_app, db
from models import User, Song, ListeningEvent, friendships
from services.feed_service import get_friends_listening_now


@pytest.fixture
def app():
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:"})
    with app.app_context():
        db.create_all()
        yield app
        db.drop_all()


@pytest.fixture
def two_friends(app):
    """A viewer (nova) who is friends with darius, and one song darius shared."""
    with app.app_context():
        nova = User(username="nova", email="nova@example.com")
        darius = User(username="darius", email="darius@example.com")
        db.session.add_all([nova, darius])
        db.session.flush()
        db.session.execute(
            friendships.insert().values(user_id=nova.id, friend_id=darius.id)
        )
        song = Song(title="Neon City", artist="The Glow", shared_by=darius.id)
        db.session.add(song)
        db.session.commit()
        yield {"nova": nova, "darius": darius, "song": song}


def test_feed_excludes_yesterday_evening(app, two_friends):
    """
    A friend's listen from yesterday evening must NOT appear in "listening now",
    even though it is less than 24 hours ago. (Issue #2)
    """
    with app.app_context():
        nova = two_friends["nova"]
        darius = two_friends["darius"]
        song = two_friends["song"]

        # Yesterday at 23:00 UTC — within a rolling 24h window if "now" is morning,
        # but a different calendar day, so it must be excluded.
        now = datetime.now(timezone.utc)
        yesterday_evening = datetime.combine(
            now.date() - timedelta(days=1), time(23, 0), tzinfo=timezone.utc
        )
        db.session.add(
            ListeningEvent(user_id=darius.id, song_id=song.id, listened_at=yesterday_evening)
        )
        db.session.commit()

        feed = get_friends_listening_now(nova.id)
        assert feed == []


def test_feed_includes_today(app, two_friends):
    """A friend's listen from earlier today should appear."""
    with app.app_context():
        nova = two_friends["nova"]
        darius = two_friends["darius"]
        song = two_friends["song"]

        # Start of today plus a minute — unambiguously "today".
        now = datetime.now(timezone.utc)
        this_morning = datetime.combine(now.date(), time(0, 1), tzinfo=timezone.utc)
        db.session.add(
            ListeningEvent(user_id=darius.id, song_id=song.id, listened_at=this_morning)
        )
        db.session.commit()

        feed = get_friends_listening_now(nova.id)
        assert len(feed) == 1
        assert feed[0]["friend"]["username"] == "darius"
