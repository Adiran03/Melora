import json
import os
import re
import sys
import sqlite3
from pathlib import Path
from contextlib import contextmanager
from contextvars import ContextVar

def user_data_directory():
    local = Path(os.environ.get("LOCALAPPDATA") or Path.home())
    return Path(os.environ.get("MELORA_DATA_DIR") or local / "Melora")


DB_PATH = (user_data_directory() if getattr(sys, "frozen", False) else Path(__file__).parent) / "music_data.db"

profile_database = ContextVar("profile_database", default=None)


def current_database():
    return profile_database.get() or DB_PATH


@contextmanager
def get_conn(path=None):
    conn = sqlite3.connect(path if path is not None else current_database(), timeout=12)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        with conn:
            yield conn
    finally:
        conn.close()

def search_history(action="list", query=""):
    query = " ".join(query.split())
    with get_conn() as conn:
        if action == "clear":
            conn.execute("DELETE FROM search_history")
        elif action == "remove":
            conn.execute("DELETE FROM search_history WHERE normalized = ?", (query.casefold(),))
        elif action == "save" and query:
            conn.execute("INSERT OR REPLACE INTO search_history(normalized, query) VALUES (?, ?)",
                         (query.casefold(), query))
            conn.execute("DELETE FROM search_history WHERE id NOT IN "
                         "(SELECT id FROM search_history ORDER BY id DESC LIMIT 50)")
        return [row["query"] for row in conn.execute("SELECT query FROM search_history ORDER BY id DESC")]


def normalize_sig(artist: str, title: str) -> str:
    a = re.sub(r"[^a-zа-яё0-9]+", "", (artist or "").split(",")[0].split("feat")[0].split("ft.")[0].lower())
    t = re.sub(r"[\(\[].*?[\)\]]", "", (title or "").lower())
    t = re.sub(r"[^a-zа-яё0-9]+", "", t)
    return f"{a}::{t}"

def normalize_artist(artist: str) -> str:
    return re.sub(r"[^a-zа-яё0-9]+", "", (artist or "").split(",")[0].split("&")[0].lower())

def learning_key(artist, title):
    # Match the recording across providers. Preserve names outside the
    # Cyrillic/Latin alphabet if normalization would collapse them to "".
    a, t = normalize_sig(artist, title).split("::")
    return (a or artist.strip().lower()) + "::" + (t or title.strip().lower())

def init_db(path=None):
    path = path if path is not None else current_database()
    path.parent.mkdir(parents=True, exist_ok=True)
    with get_conn(path) as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS appearance (
                id INTEGER PRIMARY KEY CHECK(id = 1),
                theme TEXT NOT NULL,
                color TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS search_history (
                id INTEGER PRIMARY KEY,
                normalized TEXT NOT NULL UNIQUE,
                query TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS playback_total (
                id INTEGER PRIMARY KEY CHECK(id = 1),
                milliseconds INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS likes (
                video_id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                artist TEXT NOT NULL,
                thumbnail TEXT,
                duration TEXT,
                liked_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS wave_neighbors (
                video_id TEXT PRIMARY KEY REFERENCES likes(video_id) ON DELETE CASCADE,
                suggestions TEXT NOT NULL,
                saved_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS wave_seed_rotation (
                video_id TEXT PRIMARY KEY REFERENCES likes(video_id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS dislikes (
                video_id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                artist TEXT NOT NULL,
                sig TEXT NOT NULL,
                artist_norm TEXT NOT NULL,
                disliked_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS sonic_features (
                video_id TEXT PRIMARY KEY, track_json TEXT NOT NULL, features TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS wave_feedback (
                artist TEXT NOT NULL, signature TEXT NOT NULL, source TEXT NOT NULL,
                enjoyed INTEGER NOT NULL, created TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS learning_exclusions (
                signature TEXT PRIMARY KEY, artist TEXT NOT NULL, title TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS listening_tracks (
                video_id TEXT PRIMARY KEY, artist TEXT NOT NULL, title TEXT NOT NULL,
                duration TEXT NOT NULL, direct_ms INTEGER NOT NULL DEFAULT 0,
                wave_ms INTEGER NOT NULL DEFAULT 0, selected INTEGER DEFAULT 0,
                suggestions TEXT, saved_at TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS taste_history (
                video_id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                artist TEXT NOT NULL,
                thumbnail TEXT,
                duration TEXT,
                play_count INTEGER DEFAULT 1,
                last_played TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS wave_history (
                video_id TEXT PRIMARY KEY,
                artist TEXT NOT NULL,
                title TEXT NOT NULL,
                played_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS stream_map (
                track_key TEXT PRIMARY KEY,
                stream_url TEXT NOT NULL,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS playlists (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS playlist_tracks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                playlist_id INTEGER NOT NULL,
                video_id TEXT NOT NULL,
                title TEXT NOT NULL,
                artist TEXT NOT NULL,
                thumbnail TEXT,
                duration TEXT,
                added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(playlist_id, video_id),
                FOREIGN KEY (playlist_id) REFERENCES playlists(id) ON DELETE CASCADE
            );
        """)
        # 0.1.34 saved only normalized signatures. Preserve old votes without
        # presenting a guessed song title in the owner's activity log.
        feedback_columns = {r[1] for r in conn.execute("PRAGMA table_info(wave_feedback)")}
        for column in ("title", "reason", "manual_id", "manual_video"):
            if column not in feedback_columns:
                conn.execute(f"ALTER TABLE wave_feedback ADD COLUMN {column} TEXT")
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS feedback_manual_id ON wave_feedback(manual_id)")
        conn.execute("DELETE FROM stream_map WHERE updated_at < datetime('now', '-2 hours')")

def get_appearance(path):
    with get_conn(path) as conn:
        row = conn.execute("SELECT theme, color FROM appearance WHERE id = 1").fetchone()
        return dict(row) if row else None


def save_appearance(theme, color):
    with get_conn() as conn:
        conn.execute("INSERT OR REPLACE INTO appearance(id, theme, color) VALUES (1, ?, ?)",
                     (theme, color))


def profile_stats(path):
    with get_conn(path) as conn:
        likes = conn.execute("SELECT COUNT(*) FROM likes").fetchone()[0]
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='playback_total'").fetchone():
            return {"likes": likes, "seconds": 0}
        total = conn.execute("SELECT milliseconds FROM playback_total WHERE id = 1").fetchone()
        return {"likes": likes, "seconds": total[0] // 1000 if total else 0}


def add_listening_time(milliseconds, track=None, wave=False):
    with get_conn() as conn:
        conn.execute("""INSERT INTO playback_total(id, milliseconds) VALUES (1, ?)
                        ON CONFLICT(id) DO UPDATE SET milliseconds = milliseconds + excluded.milliseconds""",
                     (milliseconds,))
        if not track or not all(track.get(k) for k in ("video_id", "title", "artist")):
            return
        conn.execute('''INSERT INTO listening_tracks(video_id,artist,title,duration,direct_ms,wave_ms)
            VALUES(?,?,?,?,?,?) ON CONFLICT(video_id) DO UPDATE SET
            direct_ms=direct_ms+excluded.direct_ms, wave_ms=wave_ms+excluded.wave_ms,
            duration=CASE WHEN excluded.duration='' THEN duration ELSE excluded.duration END''',
            (track["video_id"], track["artist"], track["title"], track.get("duration") or "",
             0 if wave else milliseconds, milliseconds if wave else 0))


def get_liked_ids() -> set:
    with get_conn() as conn:
        rows = conn.execute("SELECT video_id FROM likes").fetchall()
        return {row["video_id"] for row in rows}

def get_liked_sigs() -> set:
    with get_conn() as conn:
        rows = conn.execute("SELECT artist, title FROM likes").fetchall()
        return {normalize_sig(r["artist"], r["title"]) for r in rows}

def get_likes() -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM likes ORDER BY liked_at DESC, rowid DESC").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["liked"] = True
            out.append(d)
        return out

def lookup_track_query_by_id(vid: str) -> str:
    if vid.startswith("q:"):
        return vid[2:].strip()
    with get_conn() as conn:
        for table in ("likes", "playlist_tracks", "taste_history"):
            row = conn.execute(f"SELECT artist, title FROM {table} WHERE video_id = ? LIMIT 1", (vid,)).fetchone()
            if row and row["artist"] and row["title"]:
                return f"{row['artist']} - {row['title']}"
    return vid

def get_dislike_filters() -> dict:
    with get_conn() as conn:
        rows = conn.execute("SELECT video_id, sig FROM dislikes").fetchall()
        return {
            "ids": {r["video_id"] for r in rows},
            "sigs": {r["sig"] for r in rows if r["sig"]},
            "artists": set()
        }

def add_dislike(track: dict):
    vid = track.get("video_id", "")
    title = track.get("title", "")
    artist = track.get("artist", "")
    if not vid:
        return
    sig = normalize_sig(artist, title)
    art_norm = normalize_artist(artist)
    with get_conn() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO dislikes (video_id, title, artist, sig, artist_norm) VALUES (?, ?, ?, ?, ?)",
            (vid, title, artist, sig, art_norm)
        )
        liking_rows = conn.execute("SELECT video_id, artist, title FROM likes").fetchall()
        conn.executemany(
            "DELETE FROM likes WHERE video_id = ?",
            [(r["video_id"],) for r in liking_rows
             if r["video_id"] == vid or normalize_sig(r["artist"], r["title"]) == sig],
        )
        conn.execute("DELETE FROM taste_history WHERE video_id = ?", (vid,))

def get_cached_stream_url(track_key: str) -> str:
    with get_conn() as conn:
        row = conn.execute("SELECT stream_url FROM stream_map WHERE track_key = ? AND updated_at >= datetime('now', '-2 hours')", (track_key,)).fetchone()
        if not row:
            return ""
        url = row["stream_url"]
        if "apple.com" in url or "mzstatic.com" in url:
            return ""
        return url

def save_cached_stream_url(track_key: str, stream_url: str):
    if not track_key or not stream_url:
        return
    if "apple.com" in stream_url or "mzstatic.com" in stream_url:
        return
    with get_conn() as conn:
        # A byte-range fetch must not wait behind a library merge to update
        # this disposable cache. The in-memory resolver already holds the URL.
        conn.execute("PRAGMA busy_timeout=50")
        try:
            conn.execute(
                """INSERT INTO stream_map (track_key, stream_url) VALUES (?, ?)
               ON CONFLICT(track_key) DO UPDATE SET stream_url = excluded.stream_url, updated_at = CURRENT_TIMESTAMP
               WHERE stream_map.stream_url != excluded.stream_url OR stream_map.updated_at < datetime('now', '-1 hour')""",
                (track_key, stream_url)
            )
        except sqlite3.OperationalError as error:
            if getattr(error, "sqlite_errorcode", 0) & 255 not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise

def record_play(track: dict):
    vid = track.get("video_id")
    if not vid:
        return
    with get_conn() as conn:
        is_disliked = conn.execute("SELECT 1 FROM dislikes WHERE video_id = ?", (vid,)).fetchone()
        if is_disliked:
            return
        conn.execute(
            """INSERT INTO taste_history (video_id, title, artist, thumbnail, duration, play_count, last_played)
               VALUES (?, ?, ?, ?, ?, 1, CURRENT_TIMESTAMP)
               ON CONFLICT(video_id) DO UPDATE SET
                   play_count = play_count + 1,
                   last_played = CURRENT_TIMESTAMP""",
            (vid, track.get("title", ""), track.get("artist", ""), track.get("thumbnail", ""), track.get("duration", ""))
        )

def set_learning(path, artist, title, enabled):
    key = learning_key(artist, title)
    with get_conn(path) as conn:
        if enabled:
            conn.execute("DELETE FROM learning_exclusions WHERE signature=?", (key,))
        else:
            conn.execute("INSERT OR IGNORE INTO learning_exclusions VALUES(?,?,?)", (key, artist, title))


def _excluded(conn):
    return {r[0] for r in conn.execute("SELECT signature FROM learning_exclusions")}


def learning_exclusions(path):
    with get_conn(path) as conn:
        return list(_excluded(conn))


def record_feedback(artist, title, source, enjoyed, reason=None, *, manual_id=None, manual_video=None):
    with get_conn() as conn:
        conn.execute("""INSERT INTO wave_feedback(artist,signature,source,enjoyed,title,reason,manual_id,manual_video)
                        VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(manual_id) DO NOTHING""",
                     (artist, normalize_sig(artist, title), source, int(enjoyed), title, reason, manual_id, manual_video))
        conn.execute("DELETE FROM wave_feedback WHERE rowid NOT IN "
                     "(SELECT rowid FROM wave_feedback ORDER BY rowid DESC LIMIT 320)")


def wave_feedback(path=None, *, details=False, history=False):
    # History retains muted reactions for undo. The ranker only sees active rows.
    fields = "artist,signature,source,enjoyed"
    if details or history:
        fields += ",rowid AS seq,title,unixepoch(created) AS stamp"
    if history:
        fields += ",reason,manual_id IS NOT NULL AS manual"
    with get_conn(path) as conn:
        where = "created >= datetime('now','-30 days')"
        if not history:
            conn.create_function("learning_key", 2, learning_key)
            where += """ AND (CASE WHEN title IS NULL THEN signature ELSE learning_key(artist,title) END)
                         NOT IN (SELECT signature FROM learning_exclusions)"""
        rows = conn.execute(f"SELECT {fields} FROM wave_feedback WHERE {where} ORDER BY rowid DESC LIMIT 320").fetchall()
        if history:
            ignored = [dict(r) for r in conn.execute("SELECT * FROM learning_exclusions ORDER BY rowid DESC")]
            return rows, ignored
        return rows


def feedback_key(row):
    return learning_key(row["artist"], row["title"]) if row["title"] else row["signature"]


def get_taste_seeds() -> list[dict]:
    dis = get_dislike_filters()
    likes = get_likes()
    with get_conn() as conn:
        ignored = _excluded(conn)
        history = [dict(row) for row in conn.execute(
            """SELECT video_id, title, artist, play_count FROM taste_history
               ORDER BY last_played DESC, rowid DESC"""
        )]
        timed = [dict(row) for row in conn.execute(
            "SELECT video_id,artist,title,duration,direct_ms,wave_ms FROM listening_tracks ORDER BY direct_ms+wave_ms DESC"
        )]
        # A manual positive can arrive before a single second has been logged.
        # Only the most recent reaction for that recording can grant this boost.
        manual = {}
        for row in conn.execute("""SELECT signature, artist, title, manual_video AS video_id
                                   FROM wave_feedback WHERE created >= datetime('now','-30 days')
                                   ORDER BY rowid DESC"""):
            manual.setdefault(row["signature"], dict(row) if row["video_id"] else None)
        manual = {sig: t for sig, t in manual.items() if t}
    totals = {}
    for row in timed:
        sig = normalize_sig(row["artist"], row["title"])
        direct, wave = totals.get(sig, (0, 0))
        totals[sig] = direct + row["direct_ms"], wave + row["wave_ms"]
    seeds = []
    seen = set()
    for track in (*likes, *timed, *history, *manual.values()):
        if learning_key(track["artist"], track["title"]) in ignored:
            continue
        signature = normalize_sig(track["artist"], track["title"])
        if track["video_id"] in dis["ids"] or signature in dis["sigs"] or signature in seen:
            continue
        seen.add(signature)
        if signature in manual:
            track["manual_positive"] = True
        if signature in totals:
            track["direct_ms"], track["wave_ms"] = totals[signature]
        seeds.append(track)
    return seeds


def rotate_wave_seeds(favorites, batch_size, *, reserved=()):
    # Reserve the next catalogue lookups atomically, including after a restart.
    by_id = {track["video_id"]: (key, track) for key, tracks in favorites.items() for track in tracks}
    if not by_id:
        return []
    with get_conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute("""SELECT likes.video_id FROM likes
            LEFT JOIN wave_seed_rotation AS rotation ON rotation.video_id = likes.video_id
            ORDER BY rotation.rowid, random()""")
        waiting = [by_id[row["video_id"]] for row in rows if row["video_id"] in by_id]
        # Never starve an artist with a large back catalogue. The oldest
        # waiting song always gets one slot, even if its artist was just used.
        reserved_ids = {t["video_id"] for _, t in reserved}
        waiting = [pair for pair in waiting if pair[1]["video_id"] not in reserved_ids]
        artists = {k for k, _ in reserved}
        batch = []
        while waiting and len(batch) < batch_size:
            index = 0
            if len(batch) == 1 and not any(t.get("recent_like") for _, t in (*reserved, *batch)):
                index = next((i for i, (_, t) in enumerate(waiting) if t.get("recent_like")), 0)
            elif batch:
                index = next((i for i, (key, _) in enumerate(waiting) if key not in artists), 0)
            key, track = waiting.pop(index)
            artists.add(key)
            batch.append((key, track))
        conn.executemany("INSERT OR REPLACE INTO wave_seed_rotation(video_id) VALUES (?)",
                         [(track["video_id"],) for _, track in batch])
    return batch


def rotate_listened(items, limit, *, first_page=True):
    if not items or not limit:
        return []
    with get_conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        counts = dict(conn.execute("SELECT video_id, selected FROM listening_tracks"))
        # First look up recent deliberate choices, rotating the rest as before.
        def order(pair):
            track = pair[1]
            count = counts.get(track["video_id"], 0)
            priority = track.get("direct_rank", 999) if first_page and not count else 999
            return priority, (count + 1) / track["interest"]
        items.sort(key=order)
        batch = {}
        for artist, track in items:
            batch.setdefault(artist, track)
            if len(batch) >= limit:
                break
        conn.executemany("UPDATE listening_tracks SET selected=selected+1 WHERE video_id=?",
                         [(t["video_id"],) for t in batch.values()])
    return list(batch.items())


def wave_neighbors():
    with get_conn() as conn:
        return {row["video_id"]: json.loads(row["suggestions"]) for row in conn.execute(
            """SELECT video_id,suggestions FROM listening_tracks WHERE saved_at >= datetime('now','-7 days')
               UNION ALL SELECT video_id, suggestions FROM wave_neighbors WHERE saved_at >= datetime('now', '-7 days')"""
        )}


def save_wave_neighbors(entries):
    with get_conn() as conn:
        conn.executemany("UPDATE listening_tracks SET suggestions=?,saved_at=CURRENT_TIMESTAMP WHERE video_id=?",
                         [(json.dumps(rows, ensure_ascii=False), vid) for vid,rows in entries.items() if rows])
        conn.executemany(
            """INSERT OR REPLACE INTO wave_neighbors(video_id, suggestions)
               SELECT video_id, ? FROM likes WHERE video_id = ?""",
            [(json.dumps(rows, ensure_ascii=False), vid) for vid, rows in entries.items() if rows],
        )


def record_wave_play(track):
    with get_conn() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO wave_history (video_id, artist, title) VALUES (?, ?, ?)",
            (track["video_id"], track["artist"], track["title"]),
        )


def recently_played_tracks():
    with get_conn() as conn:
        return [dict(row) for row in conn.execute(
            """SELECT artist, title, played >= datetime('now', '-48 hours') AS cooling FROM (
                SELECT artist, title, last_played AS played, rowid AS seq FROM taste_history
                UNION ALL SELECT artist, title, played_at, rowid FROM wave_history
            ) ORDER BY played DESC, seq DESC"""
        )]


def toggle_like(track: dict, *, add_only=False) -> bool:
    vid = track["video_id"]
    sig = normalize_sig(track.get("artist", ""), track.get("title", ""))
    with get_conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute("SELECT video_id, artist, title FROM likes").fetchall()
        matched_vid = None
        for r in rows:
            if r["video_id"] == vid or normalize_sig(r["artist"], r["title"]) == sig:
                matched_vid = r["video_id"]
                break
        if matched_vid:
            if add_only:
                return True
            conn.execute("DELETE FROM likes WHERE video_id = ?", (matched_vid,))
            return False
        else:
            conn.execute("DELETE FROM dislikes WHERE video_id = ? OR sig = ?", (vid, sig))
            conn.execute(
                "INSERT OR REPLACE INTO likes (video_id, title, artist, thumbnail, duration) VALUES (?, ?, ?, ?, ?)",
                (vid, track["title"], track["artist"], track.get("thumbnail", ""), track.get("duration", ""))
            )
            return True

def get_playlists() -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT p.id, p.name, COUNT(pt.id) as track_count
            FROM playlists p
            LEFT JOIN playlist_tracks pt ON p.id = pt.playlist_id
            GROUP BY p.id
            ORDER BY p.created_at DESC, p.id DESC
        """).fetchall()
        return [dict(r) for r in rows]

def create_playlist(name: str) -> dict:
    with get_conn() as conn:
        cur = conn.execute("INSERT INTO playlists (name) VALUES (?)", (name.strip(),))
        return {"id": cur.lastrowid, "name": name.strip(), "track_count": 0}

def delete_playlist(playlist_id: int):
    with get_conn() as conn:
        conn.execute("DELETE FROM playlist_tracks WHERE playlist_id = ?", (playlist_id,))
        conn.execute("DELETE FROM playlists WHERE id = ?", (playlist_id,))

def get_playlist_tracks(playlist_id: int) -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM playlist_tracks WHERE playlist_id = ? ORDER BY added_at DESC, id DESC",
            (playlist_id,)
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            out.append(d)
        return out

def add_track_to_playlist(playlist_id: int, track: dict) -> bool:
    with get_conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if not conn.execute("SELECT 1 FROM playlists WHERE id = ?", (playlist_id,)).fetchone():
            return False
        conn.execute(
            """INSERT OR IGNORE INTO playlist_tracks
               (playlist_id, video_id, title, artist, thumbnail, duration)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (
                playlist_id,
                track["video_id"],
                track["title"],
                track["artist"],
                track.get("thumbnail", ""),
                track.get("duration", "")
            )
        )
        return True

def remove_track_from_playlist(playlist_id: int, video_id: str):
    with get_conn() as conn:
        conn.execute(
            "DELETE FROM playlist_tracks WHERE playlist_id = ? AND video_id = ?",
            (playlist_id, video_id)
        )


# Analyses with no sampled offsets came from the misordered Musicnn pool.
# Ignore them in both ranking and diagnostics until playback replaces them.
_SONIC_VALID = "json_array_length(features, '$.offsets') > 0"


def sonic_count(conn):
    return conn.execute("SELECT COUNT(*) FROM sonic_features WHERE " + _SONIC_VALID).fetchone()[0]


def sonic_get(vid):
    with get_conn() as conn:
        row = conn.execute("SELECT features FROM sonic_features WHERE video_id=? AND " + _SONIC_VALID, (vid,)).fetchone()
        return json.loads(row[0]) if row else None


def sonic_save(track, features):
    with get_conn() as conn:
        conn.execute("INSERT OR REPLACE INTO sonic_features VALUES(?,?,?)",
                     (track["video_id"], json.dumps(track), json.dumps(features)))
        conn.execute("DELETE FROM sonic_features WHERE rowid <= "
                     "(SELECT rowid FROM sonic_features ORDER BY rowid DESC LIMIT 1 OFFSET 2000)")


def sonic_library():
    with get_conn() as conn:
        ignored = _excluded(conn)
        rows = conn.execute("SELECT track_json,features FROM sonic_features WHERE " + _SONIC_VALID + " ORDER BY rowid DESC").fetchall()
    return [(track, json.loads(features)) for raw, features in rows
            if (track := json.loads(raw)) and learning_key(track["artist"], track["title"]) not in ignored]
