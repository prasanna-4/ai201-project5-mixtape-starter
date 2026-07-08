"""
tests/test_notifications.py — Mixtape

Tests for notification creation on song rating (Issue #4).
"""

import pytest
from app import create_app, db
from models import User, Song
from services.notification_service import rate_song, get_notifications


@pytest.fixture
def app():
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:"})
    with app.app_context():
        db.create_all()
        yield app
        db.drop_all()


@pytest.fixture
def shared_song(app):
    """aaliya shares a song; kenji is a separate user who will rate it."""
    with app.app_context():
        aaliya = User(username="aaliya", email="aaliya@example.com")
        kenji = User(username="kenji", email="kenji@example.com")
        db.session.add_all([aaliya, kenji])
        db.session.flush()
        song = Song(title="Golden Hour", artist="Skyline", shared_by=aaliya.id)
        db.session.add(song)
        db.session.commit()
        yield {"aaliya": aaliya, "kenji": kenji, "song": song}


def test_rating_notifies_sharer(app, shared_song):
    """
    Rating a song should notify the user who originally shared it. (Issue #4)
    """
    with app.app_context():
        aaliya = shared_song["aaliya"]
        kenji = shared_song["kenji"]
        song = shared_song["song"]

        rate_song(kenji.id, song.id, 5)

        notifs = get_notifications(aaliya.id)
        assert len(notifs) == 1
        assert notifs[0]["type"] == "song_rated"
        assert "kenji" in notifs[0]["body"]


def test_rating_own_song_does_not_notify(app, shared_song):
    """Rating your own song should not create a self-notification."""
    with app.app_context():
        aaliya = shared_song["aaliya"]
        song = shared_song["song"]

        rate_song(aaliya.id, song.id, 4)

        assert get_notifications(aaliya.id) == []
