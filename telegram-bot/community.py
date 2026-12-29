"""Server only. Resolve identity exclusively from completed Telegram logins."""
import hashlib
import json
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager
from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

router = APIRouter()
def owner(uid):
    return hashlib.sha256(str(uid).encode()).hexdigest() == "a8aeda97f2901d53b0c8b5a7ea93a6a72980c1fa793a30baa8cb069cddc620fa"



DATABASE = os.getenv("MELORA_DATABASE_URL", "")
LOCAL = os.getenv("MELORA_COMMUNITY_SQLITE", "")


@contextmanager
def connection():
    if DATABASE:
        import psycopg
        conn = psycopg.connect(DATABASE, connect_timeout=6, sslmode="verify-full",
                               sslrootcert="system", options="-c statement_timeout=6000")
    elif LOCAL:
        conn = sqlite3.connect(LOCAL, timeout=6)
    else:
        raise HTTPException(503, "Community database not configured")
    try:
        with conn:
            def execute(sql, params=()):
                return conn.execute(sql.replace("?", "%s") if DATABASE else sql, params)
            yield execute
    finally:
        conn.close()


def initialize():
    with connection() as run:
        run("""CREATE TABLE IF NOT EXISTS listeners (
            uid BIGINT PRIMARY KEY, handle TEXT NOT NULL, joined BIGINT NOT NULL,
            last_login BIGINT NOT NULL, seconds BIGINT, count_likes INTEGER, songs TEXT, synced BIGINT)""")
        run("""CREATE TABLE IF NOT EXISTS sessions (
            digest TEXT PRIMARY KEY, uid BIGINT NOT NULL REFERENCES listeners(uid),
            scope TEXT NOT NULL, expires BIGINT NOT NULL)""")
        run("CREATE INDEX IF NOT EXISTS sessions_expiry ON sessions(expires)")
        run("DELETE FROM sessions WHERE expires<=? OR expires>?",(int(time.time()),int(time.time())+7*86400))
        if DATABASE:
            run("REVOKE ALL ON listeners,sessions FROM PUBLIC")


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def register(user):
    if not (DATABASE or LOCAL):
        return {}
    now = int(time.time())
    uid = user["id"]
    result = {}
    with connection() as run:
        run("DELETE FROM sessions WHERE expires <= ?", (now,))
        run("""INSERT INTO listeners(uid,handle,joined,last_login) VALUES(?,?,?,?)
               ON CONFLICT(uid) DO UPDATE SET handle=excluded.handle,last_login=excluded.last_login""",
            (uid, user.get("username") or "", now, now))
        for scope, ttl in (("share", 7*86400), ("admin", 900)):
            if scope == "admin" and not owner(uid):
                continue
            token = secrets.token_urlsafe(32)
            run("INSERT INTO sessions VALUES(?,?,?,?)", (digest(token), uid, scope, now + ttl))
            result[scope] = token
    return result


def invalidate(uid, erase=False):
    if not (DATABASE or LOCAL):
        return
    with connection() as run:
        run("DELETE FROM sessions WHERE uid=?", (uid,))
        if erase:
            run("DELETE FROM listeners WHERE uid=?", (uid,))


class Auth(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(pattern=r"^[a-zA-Z0-9_-]{43}$")


def authorize(run, auth, response, scope):
    response.headers["Cache-Control"] = "no-store"
    now = int(time.time())
    row = run("SELECT uid FROM sessions WHERE digest=? AND scope=? AND expires>? AND expires<=?",
              (digest(auth.token), scope, now, now + (900 if scope=="admin" else 7*86400))).fetchone()
    if not row or (scope == "admin" and not owner(row[0])):
        raise HTTPException(403, "Confirm login in Telegram")
    return row[0]


class Song(BaseModel):
    artist: str = Field(max_length=256)
    title: str = Field(max_length=512)


class Snapshot(Auth):
    seconds: int = Field(ge=0, le=10**10)
    songs: list[Song] = Field(max_length=50000)


@router.post("/community/share")
def share(data: Snapshot, response: Response):
    with connection() as run:
        uid = authorize(run, data, response, "share")
        songs = json.dumps([[s.artist, s.title] for s in data.songs], ensure_ascii=False)
        run("UPDATE listeners SET seconds=?,count_likes=?,songs=?,synced=? WHERE uid=?",
            (data.seconds, len(data.songs), songs, int(time.time()), uid))
    return {"ok": True}


@router.post("/community/withdraw")
def withdraw(data: Auth, response: Response):
    with connection() as run:
        uid = authorize(run, data, response, "share")
        run("UPDATE listeners SET seconds=NULL,count_likes=NULL,songs=NULL,synced=NULL WHERE uid=?", (uid,))
        run("DELETE FROM sessions WHERE uid=? AND scope='share' AND digest<>?", (uid, digest(data.token)))
    return {"ok": True}


class Page(Auth):
    offset: int = Field(default=0, ge=0, le=10**8)


@router.post("/community/listeners")
def listeners(data: Page, response: Response):
    with connection() as run:
        authorize(run, data, response, "admin")
        total = run("SELECT COUNT(*) FROM listeners").fetchone()[0]
        rows = run("""SELECT uid,handle,joined,last_login,seconds,count_likes,synced
                      FROM listeners ORDER BY joined DESC,uid DESC LIMIT 50 OFFSET ?""", (data.offset,)).fetchall()
    return {"total": total, "items": [dict(zip(
        ("id","handle","joined","login","seconds","likes","synced"), row)) for row in rows]}


class Selection(Page):
    uid: int = Field(gt=0, lt=2**63)


@router.post("/community/songs")
def songs(data: Selection, response: Response):
    with connection() as run:
        authorize(run, data, response, "admin")
        row = run("SELECT songs FROM listeners WHERE uid=?", (data.uid,)).fetchone()
        if not row or row[0] is None:
            raise HTTPException(404, "Not shared")
        items = json.loads(row[0])
    return {"total": len(items), "items": items[data.offset:data.offset+50]}
