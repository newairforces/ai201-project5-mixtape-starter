"""
tests/test_feed.py — Mixtape

Regression tests for the "Friends Listening Now" recency window (Issue #2).

These tests would FAIL against the buggy code, where
RECENT_THRESHOLD = timedelta(hours=24): a friend who listened hours ago
would still be reported as "listening now".
"""

import pytest
from datetime import datetime, timedelta, timezone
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
def seed_feed(app):
    """
    `me` has two friends:
      - `recent` listened 5 minutes ago  -> should appear in "listening now"
      - `stale`  listened 3 hours ago     -> should NOT appear
    """
    with app.app_context():
        now = datetime.now(timezone.utc)

        me = User(username="me", email="me@example.com")
        recent = User(username="recent", email="recent@example.com")
        stale = User(username="stale", email="stale@example.com")
        db.session.add_all([me, recent, stale])
        db.session.flush()

        for other in (recent, stale):
            db.session.execute(friendships.insert().values(user_id=me.id, friend_id=other.id))
            db.session.execute(friendships.insert().values(user_id=other.id, friend_id=me.id))

        song = Song(title="Test Song", artist="Tester", shared_by=me.id)
        db.session.add(song)
        db.session.flush()

        db.session.add(ListeningEvent(
            user_id=recent.id, song_id=song.id, listened_at=now - timedelta(minutes=5)
        ))
        db.session.add(ListeningEvent(
            user_id=stale.id, song_id=song.id, listened_at=now - timedelta(hours=3)
        ))
        db.session.commit()

        yield {"me_id": me.id}


def test_listening_now_includes_recent_friend(app, seed_feed):
    """A friend who listened 5 minutes ago appears in the feed."""
    with app.app_context():
        feed = get_friends_listening_now(seed_feed["me_id"])
        usernames = [entry["friend"]["username"] for entry in feed]
        assert "recent" in usernames


def test_listening_now_excludes_stale_friend(app, seed_feed):
    """
    A friend who listened 3 hours ago must NOT appear in "listening now".
    This is the assertion that fails against the 24-hour threshold bug.
    """
    with app.app_context():
        feed = get_friends_listening_now(seed_feed["me_id"])
        usernames = [entry["friend"]["username"] for entry in feed]
        assert "stale" not in usernames
