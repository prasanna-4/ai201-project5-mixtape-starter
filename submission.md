# Project 5 — Mixtape Bug Hunt: Submission

Branch: `bugfix/mixtape`. All five open issues were fixed (3 required + 2 stretch),
each in its own conventional commit, plus regression tests for the two bugs that
had no existing coverage.

---

## AI Usage

I used an AI assistant primarily for **codebase navigation and understanding**, not
for guessing at fixes. Specifically:

- **Orientation:** I asked it to summarize what each `services/*.py` module was
  responsible for and to trace the route → service call chains (e.g. `POST
  /songs/<id>/rate` → `routes/songs.py` → `notification_service.rate_song`). This
  let me build the codebase map below quickly before touching any bug.
- **Explaining specific code:** For the streak bug I asked what
  `datetime.weekday()` returns for each day (Monday = 0 … Sunday = 6) to confirm my
  reading of the `!= 6` guard.
- **Comparing two code paths:** For the notification bug I had it diff
  `add_to_playlist` against `rate_song` structurally — the AI confirmed that
  `add_to_playlist` calls `create_notification` and `rate_song` never does.

**Where I had to verify / override the AI:**

- On the **search duplicate** bug, the AI's plausible explanation was "the outerjoin
  produces duplicate rows, so search returns duplicates." That's the right *cause*,
  but when I actually ran `search_songs("Anthem")` against a 3-tag song, it returned
  **1** result, not 3. Reading the code and testing myself revealed that
  SQLAlchemy 2.0's legacy `Query.all()` auto-deduplicates full-entity rows, which
  masks the duplication at runtime. The join is still a latent defect (it emits
  duplicate SQL rows and would break the moment the query switched to `select()` or
  `.count()`), so I removed it — but I would not have caught the nuance if I'd
  trusted the AI's "it obviously duplicates" claim without reproducing it.
- I verified every fix by running the test suite (`pytest tests/`) and, for the feed
  and notification bugs, by calling the service functions directly in a Python shell
  with controlled inputs.

---

## Codebase Map (written before fixing anything)

### Main files and their roles

| File | Responsibility |
|------|----------------|
| `app.py` | Flask application factory (`create_app`). Sets up the `SQLAlchemy` `db`, registers the four blueprints under `/songs`, `/playlists`, `/users`, `/feed`, and calls `db.create_all()`. **Note:** must run via `FLASK_APP=app:create_app flask run`, not `python app.py` (double-import). |
| `models.py` | All SQLAlchemy models: `User`, `Tag`, `Song`, `ListeningEvent`, `Rating`, `Playlist`, `Notification`, plus three association tables (`friendships`, `song_tags`, `playlist_entries`). |
| `routes/*.py` | Thin HTTP layer. Each route parses input, calls a service function, and formats the JSON response. No business logic lives here. |
| `services/*.py` | All business logic. One module per feature: `streak_service`, `feed_service`, `search_service`, `notification_service`, `playlist_service`. **All five bugs live here.** |
| `seed_data.py` | Populates the DB with test users, songs, friendships, listening events, playlists, ratings. |
| `tests/` | pytest suites using an in-memory SQLite DB via the `create_app({"TESTING": True, ...})` factory. |

### Data model notes

- **`playlist_entries`** is an association table with extra columns: `position`
  (explicit ordering, not insertion order), `added_by`, and `added_at`. Songs in a
  playlist have a defined position.
- **`Rating`** is its own table with a `UniqueConstraint(user_id, song_id)` — a user
  can rate a song once; re-rating updates the existing row.
- **`song_tags`** is a plain many-to-many join; `Song.tags` is loaded via
  `lazy="subquery"`, so tags come back **without** needing a manual join in queries.

### Data flow — user rates a song (Issue #4's feature)

1. `POST /songs/<song_id>/rate` with JSON `{user_id, score}` hits
   `rate()` in `routes/songs.py`.
2. The route validates presence of `user_id`/`score` and calls
   `notification_service.rate_song(user_id, song_id, int(score))`.
3. `rate_song` validates the score range, looks up the `Song` and rating `User`,
   then either updates the existing `Rating` (unique per user+song) or inserts a new
   one, and commits.
4. **(After my fix)** it then calls `create_notification` for `song.shared_by`,
   creating a `song_rated` notification — unless the rater is the sharer.
5. The recipient later reads it via `GET /users/<id>/notifications` →
   `get_notifications`.

### Patterns I noticed

- **Route → service delegation is universal.** Every route does parsing + response
  shaping only; logic is in `services/`. So every bug traces back from an endpoint
  to exactly one service function.
- **Services return dicts (`to_dict()`), routes `jsonify` them.**
- **Timestamps are UTC-aware** (`datetime.now(timezone.utc)`), and streak/feed code
  normalizes naive DB datetimes back to UTC before comparing.

---

## Root Cause Analyses

### Issue #1 — My listening streak keeps resetting (`streak_service.py`)

**How I reproduced it.** `tests/test_streaks.py::test_streak_increments_on_sunday`
already encodes the scenario: `update_listening_streak` on a Saturday
(`2024-06-15`), then on the following Sunday (`2024-06-16`). Running `pytest` showed
the streak was **1** after the Sunday call instead of the expected **2**.

**How I found the root cause.** Route path: `GET /users/<id>/streak` →
`users.py` → `get_streak`, but the *write* path is `POST /songs/<id>/listen` →
`streak_service.record_listening_event` → `update_listening_streak`. I read
`update_listening_streak` top to bottom. The increment branch read
`elif days_since_last == 1 and today.weekday() != 6:`. Confirming that
`datetime.weekday()` returns 6 for Sunday made it obvious: a consecutive-day listen
that lands on a Sunday fails the `!= 6` guard and falls through to the reset branch.

**The root cause.** Python's `datetime.weekday()` returns `6` for Sunday. The
increment condition explicitly excluded Sunday (`today.weekday() != 6`), so any
listen on a Sunday — even one day after the previous listen — skipped the
`streak += 1` branch and hit the `else: streak = 1` reset. The day of week is
irrelevant to a streak; that condition should never have been there.

**Fix and side-effect check.** Removed the `and today.weekday() != 6` clause so the
branch is just `elif days_since_last == 1:`. I confirmed the other streak tests still
pass: new-user start (1), consecutive weekday increment, same-day no-double-count,
and skipped-day reset. Reset behavior for a genuinely skipped day
(`days_since_last > 1`) is untouched — it still hits the `else`.

---

### Issue #5 — The last song in a playlist never shows up (`playlist_service.py`)

**How I reproduced it.** `tests/test_playlists.py::test_playlist_returns_all_songs`
seeds a 5-song playlist and asserts `len == 5`; it failed with `4`.
`test_playlist_returns_songs_in_order` similarly failed because "Track 5" was
missing.

**How I found the root cause.** `GET /playlists/<id>/songs` → `playlists.py` →
`get_playlist_songs`. The query itself was correct — join `playlist_entries`, filter
by playlist, order by `position` ascending. The bug was in the very last line:
`return [song.to_dict() for song in songs[:-1]]`.

**The root cause.** The result was sliced with `songs[:-1]`, which drops the last
element. Because the query orders ascending by `position`, the last element is always
the highest-position song — i.e. the most recently added. That exactly matches the
report: the newest song is always the hidden one, and adding another song pushes the
previously-hidden one into a non-last position (revealing it) while hiding the new
last one.

**Fix and side-effect check.** Changed `songs[:-1]` to `songs`. Verified with the
existing tests: all-songs count is 5, order is Track 1–5, and the empty-playlist case
still returns `[]` (slicing an empty list also returned `[]`, so that case never
regressed).

---

### Issue #4 — Notified on playlist-add but not on rating (`notification_service.py`)

**How I reproduced it.** In a `flask shell`-style script: aaliya shares a song, kenji
calls `rate_song(kenji, song, 5)`, then `get_notifications(aaliya)` returns `[]`. For
contrast, `add_to_playlist` on a shared song *does* create a notification. I later
codified this in `tests/test_notifications.py::test_rating_notifies_sharer`.

**How I found the root cause.** Both handlers live in `notification_service.py`, so I
diffed them line by line. `add_to_playlist` ends with an
`if song.shared_by != added_by_user_id: create_notification(...)` block.
`rate_song` saves the rating, commits, and returns — with **no** `create_notification`
call anywhere. The moment I saw that the two sibling functions had structurally
different endings, I was confident: the notification step was simply never written for
ratings.

**The root cause.** `rate_song` never created a notification. The rating persisted
correctly (which is why the score shows on the song), but there was no code path that
informed the song's sharer — an architectural omission, not a typo, exactly as the
brief hinted.

**Fix and side-effect check.** Added a `create_notification` call mirroring
`add_to_playlist`: after commit, if `song.shared_by != user_id`, create a
`song_rated` notification addressed to `song.shared_by`. I checked the re-rating path
(unique constraint updates the existing rating) still works, and added a test
(`test_rating_own_song_does_not_notify`) confirming rating your own song creates no
self-notification. `get_notifications` ordering/formatting is unchanged.

---

### Issue #2 — Friends Listening Now shows people from yesterday (`feed_service.py`) *(stretch)*

**How I reproduced it.** Script: nova is friends with darius; darius has a
`ListeningEvent` timestamped ~10 hours ago. `get_friends_listening_now(nova)` returned
darius even though that listen was the previous evening. Codified as
`tests/test_feed.py::test_feed_excludes_yesterday_evening` using a listen at yesterday
23:00 UTC.

**How I found the root cause.** `GET /feed/<id>/listening-now` → `feed.py` →
`get_friends_listening_now`. The cutoff was `datetime.now(timezone.utc) -
RECENT_THRESHOLD` where `RECENT_THRESHOLD = timedelta(hours=24)`.

**The root cause.** "Listening now" was implemented as a **rolling 24-hour window**
rather than "today (this calendar day)." At 9am, the cutoff is 9am *yesterday*, so an
11pm listen from the previous night is still within the window and keeps appearing
until 11pm today. The requirement is calendar-day, not last-24h.

**Fix and side-effect check.** Replaced the 24h cutoff with the start of the current
UTC day: `datetime.combine(now.date(), time.min, tzinfo=timezone.utc)`. Removed the
now-unused `RECENT_THRESHOLD`/`timedelta` import. I confirmed `get_activity_feed`
(which intentionally is *not* time-filtered) was untouched, and added a
today-side test (`test_feed_includes_today`) so both sides of the midnight boundary
are covered.

---

### Issue #3 — The same song shows up multiple times in search (`search_service.py`) *(stretch)*

**How I reproduced it.** Tricky one. `tests/test_search.py` asserts no duplicates and
those tests *pass* on this environment, and calling `search_songs("Anthem")` on a
3-tag song returned **1** result, not 3. So the runtime symptom didn't reproduce
directly — see the AI-usage note. The defect is nonetheless real in the query.

**How I found the root cause.** `GET /songs/search` → `songs.py` → `search_songs`.
The query does `.outerjoin(song_tags, Song.id == song_tags.c.song_id)` and then
`.filter(...).all()`. A join against a one-to-many table yields **one row per (song,
tag) pair**, so a song with 3 tags produces 3 rows. What hides it here is that
SQLAlchemy 2.0's legacy `Query.all()` de-duplicates full-entity results by identity —
so the duplicates collapse before they reach the caller. That masking is fragile: it
disappears the instant the query uses the `select()` API, `.count()`, or column
selection, which is presumably what the reporter's environment hit.

**The root cause.** An unnecessary `outerjoin(song_tags)` in the search query fanned
out one row per tag. Tags are already loaded via the `Song.tags` relationship
(`lazy="subquery"`), so the join contributed nothing but duplicate rows.

**Fix and side-effect check.** Removed the `outerjoin` entirely (and the now-unused
`Tag`/`song_tags` imports). Tags still come back via the relationship, so `to_dict()`
output is identical. Verified all `test_search.py` cases (no-tag, one-tag, multi-tag,
empty result, basic match) pass, and that removing the join addresses the duplication
at the SQL level rather than relying on the Query layer to hide it.

---

## Regression Tests Added (stretch)

- `tests/test_feed.py` — `test_feed_excludes_yesterday_evening` (fails on the old
  24h-window code) and `test_feed_includes_today`.
- `tests/test_notifications.py` — `test_rating_notifies_sharer` (fails on the old
  `rate_song` that never notified) and `test_rating_own_song_does_not_notify`.

The pre-existing suites (`test_streaks.py`, `test_search.py`, `test_playlists.py`)
already contained tests that catch Issues #1, #3, and #5.

Full run: **17 passed.**

---

## Commit History

Run on the `bugfix/mixtape` branch — one commit per fix:

```
$ git log --oneline main..bugfix/mixtape
3991cf8 fix: stop search from returning duplicate rows per song tag
cffefd9 fix: scope Friends Listening Now to today, not a rolling 24h window
9330d02 fix: notify song sharer when their song is rated
e1dfe24 fix: return every playlist song instead of dropping the last one
124e357 fix: count Sunday listens toward streak instead of resetting
```

*(Screenshot of `git log --oneline` to be attached here.)*
![alt text](image.png)
