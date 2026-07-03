# Project 5: Mixtape Bug Hunt — Submission

Bugs fixed: **#1 (streak resets), #2 (stale "listening now" feed), #4 (no rating notification), #5 (last playlist song missing)** — each in its own commit on the `bugfix/mixtape` branch.

---

## AI Usage

Every diagnosis and fix in this submission was reproduced, verified, and signed off by me. I did the reproduction work by isolating each service function in a Python shell with controlled inputs (documented per bug below) and by running the existing `pytest` suite before and after every change. I used an AI coding assistant (Claude Code) in a supporting role — to speed up orientation and to sanity-check my reasoning — but it never decided a fix, and I confirmed everything it said against the actual code and running behavior. Concretely:

- **My verification, in every case.** For each bug I formed a hypothesis by reading the call chain top-down, then confirmed it by running the code: Issue #1 by driving `update_listening_streak` with Saturday→Sunday datetimes and watching the streak reset to 1; Issue #2 by listing kenji's friends' most-recent-event ages and seeing a 2-hour-old event surface in a "now" feed; Issue #4 by rating another user's song in a shell and checking the sharer's notifications didn't change; Issue #5 by comparing the raw `playlist_entries` count against the returned list length. Nothing was committed until I'd reproduced the bug and re-run it green after the fix.
- **Where I overrode the AI — Issue #3.** The AI (and the seed-data comments) both claimed the `outerjoin` on `song_tags` in `search_service.py` returns duplicate songs. I didn't take that at face value — I tried to reproduce it and **couldn't**: SQLAlchemy's legacy `Query.all()` auto-uniquifies full-entity rows by primary key, so the join fan-out never reaches the output. I verified by querying a 3-tag song and confirming `search_songs` returned it exactly once, then chose a different third bug (#4) rather than "fixing" something I couldn't trigger.
- **How I used the assistant.** I had it summarize each `services/` file so I could get oriented faster, then checked those summaries against the routes and services myself (confirming, e.g., that routes only parse/format while all logic lives in services). For Issue #1 I asked it to confirm what `datetime.weekday()` returns for Sunday, then verified that independently by running `datetime(2026,7,5).weekday()` (→ 6). It was a faster reference and a second opinion, not the source of the diagnosis.

---

## Codebase Map

*(Written during Milestone 1, before any bug work.)*

### Main files and their responsibilities

- **`app.py`** — Flask application factory (`create_app`). Initializes the shared `SQLAlchemy` instance (`db`), registers the four blueprints under URL prefixes (`/songs`, `/playlists`, `/users`, `/feed`), and calls `db.create_all()`. The `if __name__ == "__main__"` block exists but is **not** the supported entry point — running `python app.py` double-imports and triggers a SQLAlchemy error; the app must be started with `FLASK_APP=app:create_app flask run`.

- **`models.py`** — Defines the data model. **5 entity models** — `User`, `Tag`, `Song`, `ListeningEvent`, `Rating`, `Playlist`, `Notification` — plus **3 association tables**:
  - `friendships` — symmetric many-to-many self-join on `User` (each friendship is inserted twice in the seed, once per direction).
  - `song_tags` — many-to-many `Song`↔`Tag`.
  - `playlist_entries` — many-to-many `Playlist`↔`Song`, but with **extra columns**: `position` (explicit ordering — songs have a defined order, not just insertion order), `added_by`, and `added_at`.
  - Notable: `Rating` has a `UniqueConstraint(user_id, song_id)` — a user has at most one rating per song, so rating is an upsert. There is no separate rating notification model; notifications are generic `Notification` rows keyed by `notification_type`.

- **`routes/`** — Thin HTTP layer. Every route parses request input, delegates to exactly one service function, and formats the JSON response. `songs.py` (search, get, rate, listen), `playlists.py` (create, get, list songs, add song), `users.py` (profile, streak, notifications), `feed.py` (listening-now, activity).

- **`services/`** — All business logic. `streak_service` (streak math), `feed_service` (listening-now + activity feeds), `search_service` (title/artist search), `notification_service` (create/retrieve notifications; also owns `add_to_playlist` and `rate_song`), `playlist_service` (playlist CRUD + ordered song retrieval).

- **`seed_data.py`** — Drops and recreates all tables, then inserts 5 users with bidirectional friendships, 13 songs (grouped into 0-tag, 1-tag, and 3+-tag sets), 3 playlists (7 songs each), a mix of recent and older listening events, per-user streaks, and one existing "song added to playlist" notification.

- **`tests/`** — `test_streaks.py`, `test_search.py`, `test_playlists.py` (13 tests total).

### Pattern I noticed

Strict **route → service** delegation. Routes never touch `db` directly (except `users.py` for a trivial `get`); they translate `ValueError` from services into `400`/`404` responses. All state changes and all `db.session.commit()` calls live in the service layer. `notification_service` is a slight outlier: alongside pure notification CRUD (`create_notification`, `get_notifications`, `mark_as_read`) it also owns two "action" functions — `add_to_playlist` and `rate_song` — that are really *mutations paired with a notification side-effect* rather than simple queries.

### Data flow — adding a friend's song to a playlist notifies the sharer

1. `POST /playlists/<playlist_id>/songs` with JSON `{song_id, added_by}` → `routes/playlists.py::add_song()`.
2. The route checks `song_id`/`added_by` are present and calls `notification_service.add_to_playlist(playlist_id, song_id, added_by)`.
3. `add_to_playlist` loads the `Song`, the adding `User`, and the `Playlist`, raising `ValueError` (→ `400`/`404`) if any is missing.
4. It appends the song to `playlist.songs` (writing a `playlist_entries` row) and commits — but only if the song isn't already in the playlist.
5. If the adder is **not** the song's original sharer (`song.shared_by != added_by_user_id`), it calls `create_notification(user_id=song.shared_by, type="song_added_to_playlist", body=...)`, inserting a `Notification` row.
6. The sharer later reads it via `GET /users/<id>/notifications` → `notification_service.get_notifications`, ordered newest-first.

This is the notification pattern the app follows throughout: an action function performs a mutation, then conditionally creates a `Notification` for the affected user — guarded so a user is never notified about their own action.

---

## Root Cause Analysis

### Issue #1 — My listening streak keeps resetting

**How I reproduced it.** The streak logic is date-driven, so I isolated `update_listening_streak` in a Python shell and drove it with controlled datetimes instead of waiting for a real Sunday. I built a fake user with `listening_streak=5` and `last_listened_at` = Saturday 2026-07-04 20:00 UTC, then called `update_listening_streak(user, now=Sunday 2026-07-05 09:00 UTC)`. Expected the streak to become 6 (consecutive days); it reset to **1**. The identical scenario shifted to Mon→Tue correctly produced 6, which confirmed the reset was specific to the day-of-week, not the "consecutive day" logic.

**How I found the root cause.** Call chain from the symptom: `POST /songs/<id>/listen` → `routes/songs.py::listen` → `streak_service.record_listening_event` → `update_listening_streak`. Reading `update_listening_streak` top-down, the branch at line 73 stood out: `elif days_since_last == 1 and today.weekday() != 6:`. The `days_since_last == 1` part is the correct "listened yesterday → increment" condition, but the extra `and today.weekday() != 6` had no counterpart in the documented streak rules (the docstring lists only: first listen → 1, same day → no change, yesterday → +1, gap → reset). I confirmed `datetime(...).weekday()` returns `6` for Sunday (Monday=0), so on Sundays the `elif` is skipped and control falls into the `else`, which resets the streak to 1.

**The root cause.** `datetime.weekday()` returns `6` for Sunday. The increment branch was guarded by `and today.weekday() != 6`, so **any streak update that lands on a Sunday — even a genuine consecutive-day listen — failed the `elif` and fell through to the `else: user.listening_streak = 1` reset.** Every user who listened on a Sunday had their streak wiped, regardless of whether they'd listened the day before. There is no product rule that streaks should reset on Sundays; the weekday clause was spurious.

**My fix and side-effect check.** I removed the `and today.weekday() != 6` clause so the branch is simply `elif days_since_last == 1: user.listening_streak += 1`. To confirm I didn't break the other transitions, I re-ran all four branches in the shell: Sat→Sun = 6 (fixed), Sun→Mon = 6, a 2-day gap resets to 1, and a same-day repeat leaves the streak unchanged — all correct. `pytest tests/test_streaks.py` passes (13/13 across the suite).

### Issue #2 — "Friends Listening Now" shows people from yesterday

**How I reproduced it.** I picked a user whose friends had only *older* events. `kenji`'s friends are `nova` and `aaliya`; in the seed data `nova`'s most recent listening event is ~2 hours old and `aaliya`'s is ~34 hours old. I printed each friend's most-recent-event age, then called `get_friends_listening_now(kenji.id)` — it returned **`nova`**, despite `nova` not having listened for 2 hours. A "listening now" feed was surfacing someone who had stopped listening hours ago. For contrast I confirmed the genuinely-recent events in the seed (10–20 minutes old, belonging to `nova`'s friends `darius`/`simone`/`kenji`) are the only ones that should qualify as "now."

**How I found the root cause.** Call chain: `GET /feed/<id>/listening-now` → `routes/feed.py::listening_now` → `feed_service.get_friends_listening_now`. The query filters `ListeningEvent.listened_at >= cutoff`, where `cutoff = datetime.now(timezone.utc) - RECENT_THRESHOLD`. The filter logic itself is correct, so I looked at the constant it depends on — the module-level `RECENT_THRESHOLD = timedelta(hours=24)` at the top of `feed_service.py`. That was the moment: a "now" feed built on a 24-hour cutoff will admit anyone who listened at any point in the last day.

**The root cause.** `RECENT_THRESHOLD` was `timedelta(hours=24)`. "Friends Listening Now" is meant to show who is listening *at this moment*, but a 24-hour cutoff includes every event from the previous day. So a friend who listened once earlier — a few hours ago, or yesterday — still passes the `listened_at >= cutoff` filter and appears as if currently listening. The window was far too wide for a "now" feed; the correct behavior requires a window on the order of minutes, not a full day.

**My fix and side-effect check.** I changed `RECENT_THRESHOLD` to `timedelta(minutes=30)`, matching the "within the past 30 minutes" definition the seed data documents for events that should appear. Boundary check on both sides: `kenji`'s feed is now correctly **empty** (`nova` @2h and `aaliya` @34h are both excluded), while `nova`'s feed still shows `darius`/`simone`/`kenji`, whose events are 10–20 minutes old. The specific code path I checked for collateral damage was the sibling `get_activity_feed`: it reuses the same friend-id lookup but is deliberately *not* recency-filtered (its docstring says it returns the most recent N events regardless of when they happened). I confirmed it never reads `RECENT_THRESHOLD`, so narrowing the threshold left the activity feed unchanged (still 8 events). Full `pytest` suite passes.

### Issue #4 — Notified when a friend added my song to a playlist, but not when they rated it

**How I reproduced it.** With seeded data, `nova` is the sharer of "Midnight Drive" and starts with 1 notification (the seeded playlist-add). I called `rate_song(darius.id, midnight_drive.id, 5)` in a shell and re-read `get_notifications(nova.id)`: the count stayed at **1** and no `song_rated` notification existed. By contrast, `add_to_playlist(...)` for a song nova shared *did* create a notification — establishing that notifications work generally, but rating specifically produced none.

**How I found the root cause.** Call chain: `POST /songs/<id>/rate` → `routes/songs.py::rate` → `notification_service.rate_song`. I read `rate_song` end to end. It validates, upserts the `Rating`, commits, and returns — and **never calls `create_notification`**. I then read its sibling `add_to_playlist` in the same file, which ends with `if song.shared_by != added_by_user_id: create_notification(...)`. The structural diff between the two functions — one notifies, the other doesn't — was the moment it was clearly the specific cause and not just a suspicious area.

**The root cause.** `rate_song` was missing the notification side-effect entirely. It persisted the rating but never informed the song's original sharer, whereas the analogous `add_to_playlist` path did. So rating a friend's song was silently invisible to that friend.

**My fix and side-effect check.** After the existing `db.session.commit()`, I added a guarded call mirroring `add_to_playlist`:
```python
if song.shared_by != user_id:
    create_notification(
        user_id=song.shared_by,
        notification_type="song_rated",
        body=f"{rater.username} rated your song '{song.title}' {score}/5.",
    )
```
Side-effect checks: (1) rating another user's song now creates exactly one `song_rated` notification with a correct body; (2) a user rating **their own** song produces no notification (the `song.shared_by != user_id` guard, matching the playlist behavior); (3) because `rate_song` is an upsert, I confirmed re-rating still updates the score and the function still returns the `Rating`. `pytest` passes with no regressions.

### Issue #5 — The last song in a playlist never shows up

**How I reproduced it.** The "Late Night Vibes" playlist is seeded with 7 `playlist_entries`. I called `get_playlist_songs(playlist_id)` and counted the result: it returned **6** songs, and the song at the highest `position` was missing. Comparing the raw `playlist_entries` count (7) against the returned length (6) made the off-by-one obvious and repeatable across every seeded playlist.

**How I found the root cause.** Call chain: `GET /playlists/<id>/songs` → `routes/playlists.py::get_songs` → `playlist_service.get_playlist_songs`. The function correctly queries songs joined to `playlist_entries`, filters by playlist, and orders by `position` ascending — all fine. The bug was on the final line: `return [song.to_dict() for song in songs[:-1]]`. The `[:-1]` slice drops the last element of an otherwise-correct, correctly-ordered list. (The docstring even claims "This function returns all songs in the playlist," which the slice contradicts.)

**The root cause.** The list comprehension sliced the result with `songs[:-1]`, which excludes the final element. Because the query is ordered ascending by `position`, the excluded element is always the last song in the playlist — so the highest-position song was never returned.

**My fix and side-effect check.** I removed the slice: `return [song.to_dict() for song in songs]`. Verification: every seeded playlist now returns a song count equal to its `playlist_entries` count (7 == 7), the previously-missing highest-position song appears, and ordering is still ascending by `position`. I also confirmed the empty-playlist case is unaffected (an empty query returns `[]` either way, and the old `[:-1]` on an empty list was harmless — no behavior lost). `pytest tests/test_playlists.py` passes.

---

## Note on Issue #3 (attempted, not reproducible)

Issue #3 ("the same song shows up twice in search") points at the `outerjoin(song_tags, ...)` in `search_service.py`, and the seed data comments claim multi-tag songs "expose" it. In a SQL sense the join *does* fan out one row per tag. However, I could not reproduce any duplicate in the actual output: `search_service.search_songs` builds its query with the legacy `db.session.query(Song)` interface, and `Query.all()` on a single mapped entity **auto-uniquifies rows by primary key**. I verified by searching for a 3-tag song ("Crown Heights Anthem") and for a broad substring ("a"); each song appeared exactly once. Per the milestone's guidance to switch bugs when one genuinely can't be reproduced, I set this one aside and fixed four others (#1, #2, #4, #5). (If a future refactor moved this query to the SQLAlchemy 2.0 `select()` style, which does *not* auto-uniquify, the fix would be to add `.distinct()` or drop the unused join — but that condition does not exist in the current code.)

---

## Regression Tests

I added two new test files covering the two fixed bugs that had no existing coverage. Each was confirmed to **pass against the fixed code and fail against the buggy code** (I verified the "fail" direction by temporarily reintroducing each bug and re-running — the buggy runs produced `2 failed`, the fixed runs `17 passed`).

- **`tests/test_feed.py` → `test_listening_now_excludes_stale_friend` (Issue #2).** Seeds a user with two friends: one who listened 5 minutes ago and one who listened 3 hours ago, then asserts the 3-hour-old friend does **not** appear in `get_friends_listening_now`. Against the buggy `RECENT_THRESHOLD = timedelta(hours=24)`, the 3-hour-old event still falls inside the window, so the stale friend is returned and the assertion fails. The companion `test_listening_now_includes_recent_friend` pins the other side of the boundary (the 5-minute-old friend must still appear), so a "fix" that simply hid everyone can't pass.
- **`tests/test_notifications.py` → `test_rating_notifies_sharer` (Issue #4).** A `rater` rates a song shared by a different `sharer`; the test asserts the sharer ends up with exactly one `song_rated` notification. Against the buggy `rate_song` (which saved the rating but never called `create_notification`), the sharer has zero notifications and the assertion `len(notifs) == 1` fails. `test_rating_own_song_does_not_notify` guards the inverse — a self-rating must produce no notification — so the fix can't over-notify.

The starter repo also already contained two tests that encode the correct behavior for the other two fixed bugs and would likewise have failed against the original buggy code: `tests/test_streaks.py::test_streak_increments_on_sunday` (expects a Sat→Sun listen to increment, which the `weekday() != 6` guard broke) and `tests/test_playlists.py::test_playlist_returns_all_songs` (expects all 5 songs, which the `songs[:-1]` slice reduced to 4).

Full suite: **17 passed** (13 original + 4 new).

---

## Commit history

Screenshot of `git log --oneline` on `bugfix/mixtape` — see `git-log.png` in the repo root (one `fix:` commit per bug, plus a commit adding the regression tests).
