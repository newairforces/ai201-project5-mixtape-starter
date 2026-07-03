"""
tests/test_notifications.py — Mixtape

Regression tests for the "rating notifies the sharer" behavior (Issue #4).

test_rating_notifies_sharer would FAIL against the buggy code, where
rate_song persisted the rating but never called create_notification.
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
def seed(app):
    """A `sharer` who shared a song, and a separate `rater`."""
    with app.app_context():
        sharer = User(username="sharer", email="sharer@example.com")
        rater = User(username="rater", email="rater@example.com")
        db.session.add_all([sharer, rater])
        db.session.flush()

        song = Song(title="Shared Song", artist="Artist", shared_by=sharer.id)
        db.session.add(song)
        db.session.commit()

        yield {"sharer_id": sharer.id, "rater_id": rater.id, "song_id": song.id}


def test_rating_notifies_sharer(app, seed):
    """
    When someone rates a song, its original sharer receives a
    'song_rated' notification. This fails against the buggy code, which
    saved the rating but sent no notification.
    """
    with app.app_context():
        assert get_notifications(seed["sharer_id"]) == []

        rate_song(seed["rater_id"], seed["song_id"], 5)

        notifs = get_notifications(seed["sharer_id"])
        assert len(notifs) == 1
        assert notifs[0]["type"] == "song_rated"


def test_rating_own_song_does_not_notify(app, seed):
    """A user rating their own song is not notified about their own action."""
    with app.app_context():
        rate_song(seed["sharer_id"], seed["song_id"], 4)
        assert get_notifications(seed["sharer_id"]) == []
