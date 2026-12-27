import telegram_mini as tg
import sync_gateway
from collections import OrderedDict
from http.client import HTTPException as TransportError
import json

import urllib.request
from hashlib import sha256
from typing import Literal

import os
import logging
import re
import sqlite3
import sys
from urllib.error import HTTPError
from urllib.parse import urlsplit
import threading
from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError as LookupTimeout
from contextvars import copy_context
from urllib.parse import urlencode
from fastapi.responses import RedirectResponse
import time
from pathlib import Path

import anyio
from starlette.background import BackgroundTask
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse, Response
from starlette.middleware.trustedhost import TrustedHostMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import accounts
import database as db
import music_engine as engine
import soundcloud_parser
import soundcloud_hls

app = FastAPI(title="Melora", docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(tg.router)
app.include_router(sync_gateway.router)
app.include_router(accounts.router)
app.include_router(soundcloud_hls.router)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver", urlsplit(tg.ORIGIN).hostname or "localhost"])
logger = logging.getLogger(__name__)
STATIC_DIR = Path(__file__).parent / "static"
if getattr(sys, "frozen", False):
    app.state.revision = "installed-" + (STATIC_DIR.parent / "app_revision.txt").read_text(encoding="ascii").strip()
else:
    app.state.revision = sha256(b"".join(
        Path(module_file).read_bytes() for module_file in (__file__, db.__file__, engine.__file__, accounts.__file__, soundcloud_parser.__file__, soundcloud_hls.__file__)
    )).hexdigest()[:12]

_operations = {
    "/api/recommendations": "wave", "/api/mood": "mood", "/api/search": "search",
    "/api/soundcloud/search": "search", "/api/soundcloud/match": "match",
    "/api/stream": "audio", "/api/artist": "artist", "/api/artist/discography": "artist",
    "/api/accounts/community/directory": "directory",
}


async def _measured(request, call_next, profile=None):
    path = request.url.path
    op = _operations.get(path)
    if path.startswith(("/api/soundcloud/hls/", "/api/stream/")):
        op = "audio"
    if not op:
        return await call_next(request)
    start = time.monotonic()
    try:
        response = await call_next(request)
    except Exception:
        accounts.measure(op, 500, time.monotonic()-start, profile)
        raise
    accounts.measure(op, response.status_code, time.monotonic()-start, profile)
    return response


@app.middleware("http")
async def access(request: Request, call_next):
    if request.method not in ("GET", "HEAD"):
        size = request.headers.get("content-length", "")
        limit = {"/api/telegram/session":4600000, "/pc-sync/exchange":7600000}.get(request.url.path,131072)
        if not size.isdecimal() or len(size)>9 or int(size)>limit:
            return JSONResponse({}, status_code=413)
    try:
        response = await tg.guard(request, call_next, _measured)
    except sqlite3.OperationalError as error:
        # These writes each use a single transaction. Only tell the client
        # to retry a known rollback, never an ambiguous network failure.
        if (request.method != "POST" or request.url.path not in
                ("/api/history", "/api/listening-time", "/api/wave-feedback", "/api/sonic")
                or getattr(error, "sqlite_errorcode", 0) & 255 not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)):
            raise
        response = JSONResponse({}, status_code=503, headers={"X-Melora-Rollback":"1"})
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Cache-Control"] = ("private, max-age=600" if request.url.path == "/api/cover.jpg" and response.status_code == 200
        else "public, max-age=86400"
        if request.url.path.startswith("/static/") and request.url.path.endswith((".bin",".min.js",".png",".ico"))
        else "no-store")
    return response


class TrackModel(BaseModel):
    video_id: str
    title: str
    artist: str
    thumbnail: str = ""
    duration: str = ""

class PlaylistCreateModel(BaseModel):
    name: str

class WaveSeed(BaseModel):
    video_id: str = Field(min_length=1, max_length=1024)
    artist: str = Field(min_length=1, max_length=512)
    title: str = Field(min_length=1, max_length=1024)


class WaveRequest(BaseModel):
    size: int = Field(default=engine.RADIO_LIMIT, ge=1, le=engine.RADIO_LIMIT)
    expansion: int = Field(default=0, ge=0, le=2)
    seed: WaveSeed | None = None
    mode: Literal["all", "ru", "foreign", "discover"] = "all"
    page: int = Field(default=0, ge=0)
    exclude: list[str] = Field(default_factory=list)
    recent_artists: list[str] = Field(default_factory=list)


class PrefetchModel(BaseModel):
    video_ids: list[str]
    durations: dict[str, str] = Field(default_factory=dict)

@app.on_event("startup")
async def startup():
    await tg.initialize()
    threading.Thread(target=sync_gateway.check, daemon=True).start()
    if os.getenv("MINI_CATALOG_CHECK") == "1":
        threading.Thread(target=check_catalog, daemon=True).start()


@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")

@app.get("/api/health")
def api_health():
    return {"app": "Melora", "ready": True, "telegram": tg.configured, "bot": tg.name, "revision": app.state.revision}


class _NoCoverRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


_cover_http = urllib.request.build_opener(_NoCoverRedirects())
_cover_host = re.compile(r"https://(?:is\d+(-ssl)?\.mzstatic\.com|cdn-images(?:-\d+)?\.dzcdn\.net|i\d+\.sndcdn\.com)/[^\s?#\\]+\.jpe?g",re.I)


@app.get("/api/cover.jpg")
def lockscreen_cover(src: str = Query(max_length=1400)):
    # WebKit's system player downloads artwork separately from the page.
    # Only public catalogue JPEGs. Never forward the session or follow redirects.
    if not _cover_host.fullmatch(src):
        raise HTTPException(400)
    try:
        with _cover_http.open(urllib.request.Request(src, headers={"Accept":"image/jpeg"}),timeout=4) as res:
            data = res.read(1536 * 1024 + 1)
            if data.startswith(b"\xff\xd8\xff") and len(data) <= 1536 * 1024:
                return Response(data, media_type="image/jpeg")
    except (OSError,ValueError,TransportError):
        pass
    raise HTTPException(404)


@app.get("/api/recommendations")
def api_recommendations():
    return engine.get_personalized_recommendations(db.get_taste_seeds(), db.get_liked_ids())


@app.post("/api/recommendations")
def api_wave_page(data: WaveRequest):
    return engine.get_personalized_recommendations(
        [] if data.seed else db.get_taste_seeds(), set() if data.seed else db.get_liked_ids(),
        anchor=data.seed.model_dump() if data.seed else None, page=data.page, exclude=set(data.exclude),
        recent_artists=data.recent_artists, mode=data.mode, size=data.size, expansion=data.expansion,
    )


@app.post("/api/history")
def api_record_history(track: TrackModel, request: Request, wave: bool = False):
    if wave:
        db.record_wave_play(track.model_dump())
    else:
        db.record_play(track.model_dump())
    _shortcut_current(request, track)
    return {"ok": True}


def _shortcut_current(request, track):
    with tg.lock:
        entry = request.state.mini_session
        if track is None:
            entry.pop("current", None)
            return
        seconds = engine._parse_duration_sec(track.duration) or 300
        entry["current"] = (track.model_dump(), time.monotonic() + min(3600, seconds + 45))


class ShortcutKey(BaseModel):
    key: str


@app.post("/api/shortcut/link")
def link_shortcut(data: ShortcutKey, request: Request):
    if data.key and not re.fullmatch(r"[a-f0-9]{64}",data.key):
        raise HTTPException(400)
    entry = request.state.mini_session
    digest = sha256(data.key.encode()).digest() if data.key else None
    with tg.lock:
        if digest and any(s.get("shortcut") == digest and s["profile"] != entry["profile"]
                          for s in tg.sessions.values()):
            raise HTTPException(409)
        for other in tg.sessions.values():
            if other["profile"] == entry["profile"] and (other is entry or
                    (digest and other.get("shortcut") == digest)):
                other.pop("shortcut", None)
        if digest:
            entry["shortcut"] = digest
    return {"enabled":bool(digest)}


@app.post("/api/shortcut/current")
def shortcut_current(request: Request, track: TrackModel | None = None):
    _shortcut_current(request, track)
    return {"ok":True}


@app.get("/api/shortcut/status")
def shortcut_status(request: Request):
    return {"revision":request.state.mini_session.get("like_revision",0)}


@app.post("/shortcuts/like")
def shortcut_like(data: ShortcutKey):
    # The shortcut is a single-purpose capability, never a Telegram session.
    # Never accept a profile, song or desired like state from Shortcuts.
    if not re.fullmatch(r"[a-f0-9]{64}",data.key):
        raise HTTPException(403,"Проверь ключ Melora")
    digest = sha256(data.key.encode()).digest()
    with tg.lock:
        entry = next((s for s in tg.sessions.values() if s.get("shortcut")==digest and
                      s["expires"] > time.time()), None)
        if not entry:
            raise HTTPException(403,"Открой Melora в Telegram и проверь ключ")
        current = entry.get("current")
        if not current or current[1] <= time.monotonic():
            raise HTTPException(409,"Сначала включи музыку")
        if entry.get("last_action",0) > time.monotonic()-0.5:
            raise HTTPException(429)
        entry["last_action"] = time.monotonic()
    scope = db.profile_database.set(tg.path_for(entry["profile"]))
    try:
        db.toggle_like(current[0], add_only=True)
    finally:
        db.profile_database.reset(scope)
    with tg.lock:
        entry["like_revision"] = entry.get("like_revision",0)+1
    return {"ok":True}

class WaveFeedback(BaseModel):
    reason: str | None = Field(default=None, max_length=2000)
    manual_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    manual_video: str | None = Field(default=None, min_length=1, max_length=1024)
    artist: str = Field(min_length=1, max_length=512)
    title: str = Field(min_length=1, max_length=1024)
    # Keep historical recommendation labels separate from explicit library choices.
    source: Literal["related", "artist", "recording", "liked", "wave", "track_wave",
                    "likes", "playlist", "album", "artist_page", "mood", "search"]
    enjoyed: bool


@app.post("/api/wave-feedback")
def api_wave_feedback(data: WaveFeedback, request: Request):
    if (data.manual_id is None) != (data.manual_video is None) or (data.manual_id and not data.enjoyed):
        raise HTTPException(422, "Некорректный ручной зачёт")
    if data.manual_id:
        accounts.record_manual_vote(request.headers.get("x-melora-profile"), data)
        return {"ok": True}
    if data.source == "search" and not data.enjoyed:
        # Sampling search results does not signal a dislike.
        return {"ok": True, "recorded": False}
    db.record_feedback(data.artist, data.title, data.source, data.enjoyed, data.reason)
    return {"ok": True}


class ListeningTime(BaseModel):
    track: TrackModel | None = None
    wave: bool = False
    milliseconds: int = Field(ge=1, le=30000)


class Appearance(BaseModel):
    theme: Literal["dark", "light"]
    color: str = Field(pattern=r"^(sage|#[0-9a-fA-F]{6})$")


@app.post("/api/appearance")
def api_appearance(data: Appearance):
    db.save_appearance(data.theme, data.color)
    return {"ok": True}


@app.post("/api/listening-time")
def api_listening_time(data: ListeningTime):
    db.add_listening_time(data.milliseconds, data.track.model_dump() if data.track else None, data.wave)
    return {"ok": True}


@app.post("/api/dislikes")
def api_add_dislike(track: TrackModel):
    db.add_dislike(track.model_dump())
    return {"ok": True}

@app.post("/api/prefetch")
def api_prefetch(data: PrefetchModel):
    engine.prefetch_streams(data.video_ids[:2], data.durations)
    return {"ok": True}

class SearchHistoryRequest(BaseModel):
    action: Literal["list", "save", "remove", "clear"]
    query: str = Field(default="", max_length=160)


@app.post("/api/search-history")
def api_search_history(change: SearchHistoryRequest):
    return db.search_history(change.action, change.query)


@app.get("/api/search/hints")
def api_artist_hints(q: str = ""):
    return {"artists": [name for name, _ in engine._artist_matches(q.strip()[:160])]}


@app.get("/api/search")
def api_search(q: str = "", kind: Literal["all", "tracks", "artists"] = "all"):
    if not q.strip():
        return {"tracks": [], "artists": []}
    try:
        liked_ids = db.get_liked_ids()
        res = engine.search_catalog(q.strip(), liked_ids, kind)
        tracks = res.get("tracks") or []
        return {"tracks": tracks, "artists": res.get("artists") or [], "matched_artist": res.get("matched_artist", "")}
    except Exception:
        logger.exception("Catalog search failed")
        raise HTTPException(status_code=502, detail="Поиск временно недоступен")

@app.get("/api/soundcloud/search")
def api_search_soundcloud(q: str = ""):
    return engine.search_soundcloud(q.strip()[:400])


@app.get("/api/soundcloud/match")
def api_match_soundcloud(artist: str = "", title: str = "", duration: str = ""):
    matches = engine.soundcloud_matches(artist[:200], title[:250], duration[:15])[:4]
    return {"id": matches[0] if matches else "", "alternatives": matches[1:]}


@app.api_route("/api/play", methods=["GET","HEAD"])
def play_catalog(request: Request, artist: str, title: str, duration: str = ""):
    # A .m3u8 suffix can force HLS demuxing even after a redirect to MP3.
    return native_recording(request, artist, title, duration, resolve=True)


@app.api_route("/api/radio.m3u8",methods=["GET","HEAD"])
def native_recording(request: Request, artist: str, title: str, duration: str = "", resolve: bool = False):
    # Give WebKit one stable, authenticated URL during the original play gesture.
    if resolve:
        track = TrackModel(video_id="", artist=artist[:200], title=title[:250], duration=duration[:15])
        source = resolve_recording(track)
        params = {"id":source["id"], "media":getattr(request.state, "audio_key", "")}
        if source["via"] == "direct":
            params.update(artist=track.artist,title=track.title,duration=track.duration)
            path = "/api/stream"
        else:
            path = "/api/soundcloud/hls/playlist.m3u8"
        return RedirectResponse(path + "?" + urlencode(params), status_code=307)
    for alt in engine.soundcloud_matches(artist[:200], title[:250], duration[:15])[:4]:
        playlist = soundcloud_hls.prepare(alt[9:], playback=True)
        if playlist is not None and _full_playlist(playlist, duration):
            return soundcloud_hls.for_player(playlist, request)
    raise HTTPException(404, "Совпадающий поток недоступен")


def _full_playlist(playlist, duration):
    # The catalog may report full length while the CDN only offers a preview.
    if 0 < engine._parse_duration_sec(duration) <= 50 or b"#EXT-X-ENDLIST" not in playlist.body:
        return True
    parts = re.findall(rb"#EXTINF:(\d+(?:\.\d+)?)", playlist.body)
    expected = engine._parse_duration_sec(duration)
    if not parts:
        return True
    seconds = sum(map(float, parts))
    return seconds > 32 and (not expected or abs(seconds-expected) <= max(6,expected*.04))


@app.get("/api/artist/discography")
def api_discography(browse_id: str = "", name: str = "", offset: int = Query(0, ge=0),
                    source: Literal["", "apple", "deezer"] = ""):
    try:
        return engine.artist_discography(browse_id.strip(), name.strip(), offset, source)
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise HTTPException(502, "Не удалось загрузить дискографию") from error


@app.get("/api/artist")
def api_artist_profile(browse_id: str = "", name: str = ""):
    liked_ids = db.get_liked_ids()
    prof = engine.get_artist_profile(browse_id.strip(), name.strip(), liked_ids)
    return prof

@app.get("/api/album/{browse_id:path}")
def api_album_tracks(browse_id: str, title: str = "", artist: str = ""):
    liked_ids = db.get_liked_ids()
    alb = engine.get_album_tracks(browse_id.strip(), liked_ids, title.strip(), artist.strip())
    return alb

@app.get("/api/likes")
def api_likes():
    tracks = db.get_likes()
    return {"tracks": tracks}

@app.post("/api/likes/toggle")
def api_toggle_like(track: TrackModel):
    is_liked = db.toggle_like(track.model_dump())
    return {"liked": is_liked}

@app.get("/api/playlists")
def api_get_playlists():
    return {"playlists": db.get_playlists()}

@app.post("/api/playlists")
def api_create_playlist(data: PlaylistCreateModel):
    if not data.name.strip():
        raise HTTPException(status_code=400, detail="Название не может быть пустым")
    return db.create_playlist(data.name)

@app.delete("/api/playlists/{playlist_id}")
def api_delete_playlist(playlist_id: int):
    db.delete_playlist(playlist_id)
    return {"ok": True}

@app.get("/api/playlists/{playlist_id}/tracks")
def api_playlist_tracks(playlist_id: int):
    liked_sigs = db.get_liked_sigs()
    tracks = db.get_playlist_tracks(playlist_id)
    for t in tracks:
        t["liked"] = db.normalize_sig(t["artist"], t["title"]) in liked_sigs
    return {"tracks": tracks}

@app.post("/api/playlists/{playlist_id}/tracks")
def api_add_playlist_track(playlist_id: int, track: TrackModel):
    if not db.add_track_to_playlist(playlist_id, track.model_dump()):
        raise HTTPException(status_code=404, detail="Плейлист не найден")
    return {"ok": True}

@app.delete("/api/playlists/{playlist_id}/tracks/{video_id:path}")
def api_remove_playlist_track(playlist_id: int, video_id: str):
    db.remove_track_from_playlist(playlist_id, video_id)
    return {"ok": True}

def _audio_content_type(response, url: str) -> str:
    content_type = (response.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
    if content_type.startswith("audio/") or content_type in {"video/mp4", "video/webm", "application/ogg"}:
        return content_type
    if content_type and content_type != "application/octet-stream":
        return ""
    suffix = Path(urlsplit(url).path).suffix.lower()
    return {
        ".m4a": "audio/mp4",
        ".mp4": "audio/mp4",
        ".aac": "audio/aac",
        ".webm": "audio/webm",
        ".ogg": "audio/ogg",
        ".opus": "audio/ogg",
        ".wav": "audio/wav",
        ".flac": "audio/flac",
    }.get(suffix, "audio/mpeg")


# Only cache a short prefix of a seekable, versioned response. No audio on disk.
_AUDIO_HEAD_LIMIT = 192 * 1024
_heads = OrderedDict()
_heads_lock = threading.Lock()


def _validator(response):
    tag = response.headers.get("ETag")
    return tag if tag and not tag.startswith("W/") else response.headers.get("Last-Modified")


def _save_head(url, remote, prefix, total, mime):
    validator = _validator(remote)
    if not validator or not total or total <= _AUDIO_HEAD_LIMIT:
        return
    try:
        # Don't delay a successful availability check on a slow server.
        deadline = time.monotonic() + 1.0
        data = bytearray(prefix)
        while len(data) < _AUDIO_HEAD_LIMIT and time.monotonic() < deadline:
            chunk = remote.read1(_AUDIO_HEAD_LIMIT - len(data))
            if not chunk:
                return
            data.extend(chunk)
        if len(data) < 32768:
            return
    except (OSError, TransportError):
        return
    with _heads_lock:
        _heads[url] = (time.monotonic() + 420, bytes(data), total, mime, validator)
        _heads.move_to_end(url)
        while len(_heads) > 16:
            _heads.popitem(last=False)


def _resume_audio(url, offset, end, size, validator):
    headers = {"Range": f"bytes={offset}-{end}"}
    if validator:
        headers["If-Range"] = validator
    response = engine.open_url_stream(url, extra_headers=headers, timeout=5)
    try:
        if validator and _validator(response) != validator:
            raise OSError("Audio changed")
        if response.status == 206 and response.headers.get("Content-Range") == f"bytes {offset}-{end}/{size}":
            return response
        # A CDN may ignore If-Range. Recover only the same versioned file,
        # at the exact byte after the cached prefix.
        if (response.status == 200 and validator and offset <= _AUDIO_HEAD_LIMIT
                and response.headers.get("Content-Length") == str(size)):
            if len(response.read(offset)) == offset:
                return response
        raise OSError("Unexpected resume range")
    except Exception:
        response.close()
        raise


async def _audio_chunks(upstream, prefix, url, first, length, size, validator=None):
    # Retry only the same file at the exact next byte. Never splice two recordings.
    end = first + length - 1 if length else None
    if upstream is not None:
        validator = _validator(upstream)
    offset = first + len(prefix)
    attempts = 0
    try:
        yield prefix
        while end is None or offset <= end:
            try:
                if upstream is None:
                    upstream = await anyio.to_thread.run_sync(_resume_audio, url, offset, end, size, validator)
                chunk = await anyio.to_thread.run_sync(upstream.read1, min(65536,end-offset+1) if end is not None else 65536)
                if not chunk:
                    if end is None:
                        return
                    raise OSError("Incomplete audio response")
            except (OSError, TransportError) as err:
                if isinstance(err, HTTPError):
                    err.close()
                if not size or end is None or attempts >= 2:
                    raise
                if upstream is not None:
                    upstream.close()
                    upstream = None
                attempts += 1
                await anyio.sleep(.15 * attempts)
                continue
            offset += len(chunk)
            yield chunk
    finally:
        if upstream is not None:
            upstream.close()


def _interval(requested, size):
    if not requested:
        return 0, size-1
    start, stop = requested.groups()
    first = int(start) if start else max(0, size-int(stop))
    last = min(size-1,int(stop)) if start and stop else size-1
    if not size or first>last:
        raise HTTPException(416,headers={"Content-Range":f"bytes */{size}"})
    return first,last


def _range_headers(mime,first,last,size):
    return {"Content-Type":mime,"Accept-Ranges":"bytes","Content-Length":str(last-first+1),
            "Content-Range":f"bytes {first}-{last}/{size}", "Cache-Control":"private, no-store, no-transform"}


def _prepared_response(url, requested):
    with _heads_lock:
        item = _heads.get(url)
    if not item or item[0] <= time.monotonic():
        return None
    _, prefix, total, mime, validator = item
    first,last=_interval(requested,total)
    if last<len(prefix):
        return Response(prefix[first:last+1],status_code=206,headers=_range_headers(mime,first,last,total))
    if first or last!=total-1:
        return None
    return StreamingResponse(
        _audio_chunks(None, prefix, url, 0, total, total, validator), status_code=206,
        headers={"Cache-Control": "no-store", "Content-Type": mime, "Accept-Ranges": "bytes",
                 "Content-Length": str(total), "Content-Range": f"bytes 0-{total-1}/{total}"})


def _proxy_audio_stream(video_id: str, artist: str, title: str, request: Request, duration: str = "", *, probe=False):
    if not video_id or len(video_id) > 500:
        raise HTTPException(status_code=400, detail="Некорректный идентификатор трека")
    rng = request.headers.get("range")
    requested = re.fullmatch(r"bytes=(\d{0,18})-(\d{0,18})", rng or "", re.ASCII)
    if rng and (not requested or not any(requested.groups())):
        raise HTTPException(status_code=416, detail="Неподдерживаемый диапазон")
    # WebKit verifies the file with a tiny byte range before starting the player.
    # Some origins reject two-byte requests but support a normal stream.
    tiny = bool(requested and requested[1]=="0" and requested[2] and int(requested[2])<8192)
    extra = {"Range": "bytes=0-" if tiny else rng} if rng else {}
    candidates = engine.get_candidate_stream_urls(video_id, artist, title, duration=duration, prefetch=probe)
    deadline = time.monotonic() + 5
    expected = engine._parse_duration_sec(duration)
    quality_choice = None
    range_error = None

    # Если сохранённый адрес устарел, ищем новый даже при наличии записи в кеше.
    for refresh in (False, True):
        tried = []
        for cand_url in candidates:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            if not probe and rng:
                prepared = _prepared_response(cand_url,requested)
                if prepared is not None:
                    return prepared
            tried.append(cand_url)
            response = None
            try:
                response = engine.open_url_stream(cand_url, extra_headers=extra, timeout=min(2.5, remaining))
                status = response.status
                supports_resume = status == 206
                content_type = _audio_content_type(response, response.geturl())
                content_range = response.headers.get("Content-Range")
                first = 0
                total = None
                if status == 206:
                    actual = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+|\*)", content_range or "", re.ASCII)
                    if not actual:
                        continue
                    first, last = map(int, actual.groups()[:2])
                    total = int(actual[3]) if actual[3] != "*" else None
                elif status != 200:
                    continue
                if not content_type:
                    continue
                length = int(response.headers.get("Content-Length") or 0)
                if status == 206:
                    if last < first or (total and last >= total) or (length and last-first+1 != length):
                        continue
                    length = last-first+1
                else:
                    total = length
                if requested:
                    if not total:
                        if rng!="bytes=0-":
                            continue
                    else:
                        start,end=_interval(requested,total)
                        if first>start or (status==206 and last<end):
                            continue
                        # Support origins that ignore Range. Bound the work on seeks.
                        skip=start-first
                        if skip>16*1024*1024:
                            continue
                        while skip and time.monotonic()<deadline:
                            block=response.read1(min(65536,skip))
                            if not block:
                                break
                            skip-=len(block)
                        if skip:
                            continue
                        status,first,length=206,start,end-start+1
                # Reject empty sources before committing response headers.
                prefix = response.read1(min(8192,length or 8192))
                if not prefix or (first == 0 and prefix.lstrip().lower().startswith((
                    b"<", b"{", b"#extm3u", b"access denied", b"forbidden", b"too many requests",
                    b"bad gateway", b"service unavailable", b"not found", b"error 4", b"error 5",
                ))):
                    continue
                headers = {"Cache-Control": "no-store", "Content-Type": content_type}
                if status == 206 or response.headers.get("Accept-Ranges", "").lower() == "bytes":
                    headers["Accept-Ranges"] = "bytes"
                for name in ("Content-Length", "Content-Range"):
                    if value := response.headers.get(name):
                        headers[name] = value
                if status==206 and total:
                    headers=_range_headers(content_type,first,first+length-1,total)
                if request.scope.get("method")=="HEAD":
                    return Response(status_code=status,headers=headers)
                # Compare only verified MP3s already matched to the recording.
                # Do not switch a running byte stream or transcode a low-rate file.
                if probe and expected>=45 and not video_id.startswith("sc_track_"):
                    kbps = (total*8/expected/1000 if total and content_type.startswith("audio/mpeg") else 0)
                    if quality_choice and (kbps < quality_choice[0]+32 or kbps>345):
                        continue
                    if 48 <= kbps < 192 and not quality_choice and len(candidates)>1:
                        quality_choice=(kbps,cand_url)
                        deadline=min(deadline,time.monotonic()+1.1)
                        continue
                try:
                    engine.remember_stream(video_id, cand_url, duration)
                except sqlite3.Error:
                    logger.warning("Could not cache audio source", exc_info=True)
                if probe:
                    if supports_resume and first == 0 and length == total:
                        _save_head(cand_url, response, prefix, total, content_type)
                    return True  # finally closes the origin connection
                upstream, response = response, None

                return StreamingResponse(
                    _audio_chunks(upstream, prefix, cand_url, first, length, total), status_code=status, headers=headers,
                    background=BackgroundTask(upstream.close),
                )
            except HTTPError as error:
                if error.code == 416:
                    range_error = error.headers.get("Content-Range")
                error.close()
            except (OSError, ValueError, TransportError):
                logger.debug("Audio source unavailable", exc_info=True)
            finally:
                if response is not None:
                    response.close()
        if quality_choice:
            try:
                engine.remember_stream(video_id,quality_choice[1],duration)
            except sqlite3.Error:
                logger.warning("Could not cache audio source", exc_info=True)
            return True
        if not range_error and rng in (None, "bytes=0-"):
            for url in tried:
                try:
                    engine.forget_stream(video_id, url, duration)
                except sqlite3.Error:
                    logger.debug("Could not evict expired stream")
        if refresh or not candidates:
            break
        candidates = engine.get_candidate_stream_urls(video_id, artist, title, exclude=tried,
                                                     duration=duration, prefetch=probe)
        deadline = time.monotonic() + 3

    if range_error:
        raise HTTPException(status_code=416, detail="Диапазон вышел за пределы трека",
                            headers={"Content-Range": range_error})
    raise HTTPException(status_code=502, detail="Аудиоисточник недоступен")


# A small separate budget prevents stale background work starving play/seek.
_probe_slots = threading.BoundedSemaphore(2)
_sc_wave_slot = threading.BoundedSemaphore(1)


def _probe_direct(video_id, track):
    request = Request({"type": "http", "headers": [(b"range", b"bytes=0-")]})
    try:
        return _proxy_audio_stream(video_id, track.artist, track.title, request, track.duration or "", probe=True)
    except HTTPException:
        return False


_resolve_pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="recording")
_resolve_slots = threading.BoundedSemaphore(4)
_resolve_lock = threading.Lock()
_resolving = {}


def _catalog_source(track, direct):
    if direct:
        vid = f"q:{track.artist} - {track.title}"
        if _probe_direct(vid, track):
            return {"id":vid, "via":"direct"}
    else:
        fallback = []
        for alt in engine.soundcloud_matches(track.artist, track.title, track.duration)[:4]:
            # Only hand out a stream once its first audio bytes were fetched.
            try:
                manifest = soundcloud_hls.prepare(alt[9:])
            except (HTTPException, OSError, TransportError, ValueError):
                manifest = None
            if manifest and _full_playlist(manifest, track.duration):
                return {"id":alt, "via":"hls"}
            if not manifest:
                fallback.append(alt)
        # A CDN failure on HLS need not affect the progressive recording.
        # Never retry a known preview as the full song.
        for alt in fallback[:2]:
            if _probe_direct(alt, track):
                return {"id":alt, "via":"direct"}


@app.post("/api/resolve")
def resolve_recording(track: TrackModel):
    if not track.artist or not track.title or len(track.artist)+len(track.title)>490:
        raise HTTPException(400,"Не хватает данных о записи")
    # A tap on an item already being prepared must join that work, not start
    # another round of requests. Keep database and cache scopes per profile.
    key = (db.profile_database.get(),track.artist,track.title,track.duration)
    with _resolve_lock:
        job = _resolving.get(key)
        if not job:
            _resolving[key] = job = Future()
            owner = True
        else:
            owner = False
    if not owner:
        try:
            return job.result(timeout=23)
        except LookupTimeout:
            raise HTTPException(504,"Истекло время проверки записи") from None
    try:
        source = _desktop_source(track)
        job.set_result(source)
        return source
    except Exception as exc:
        job.set_exception(exc)
        raise
    finally:
        with _resolve_lock:
            _resolving.pop(key,None)


def _desktop_source(track):
    # Desktop prefers a verified catalogue file. A faster match from another
    # service must not replace it. Overlap only slow lookups, with a deadline.
    if not _resolve_slots.acquire(timeout=1):
        raise HTTPException(503,"Повтори запрос")
    jobs = []
    deadline = time.monotonic() + 22

    def submit(direct):
        job = _resolve_pool.submit(copy_context().run, _catalog_source, track, direct)
        jobs.append(job)
        return job

    def checked(job, timeout):
        try:
            return job.result(timeout=max(0, timeout))
        except LookupTimeout:
            if not job.done():
                raise
            return None
        except (HTTPException, OSError, TransportError, ValueError, sqlite3.Error):
            return None

    try:
        primary = submit(True)
        backup = None
        try:
            source = checked(primary, 2)
        except LookupTimeout:
            backup = submit(False)
            try:
                source = checked(primary, 10)
            except LookupTimeout:
                source = None
        if source:
            return source
        source = checked(backup or submit(False), deadline-time.monotonic())
        if source:
            return source
        if not primary.done():
            raise LookupTimeout()
    except LookupTimeout:
        raise HTTPException(504,"Истекло время проверки записи") from None
    finally:
        for job in jobs:
            job.cancel()
        _resolve_slots.release()
    raise HTTPException(404,"Не найден полный поток этой записи")


def _prepare_audio(track):
    vid = track.video_id
    if vid.startswith("sc_track_"):
        manifest = soundcloud_hls.prepare(vid[9:])
        if manifest and _full_playlist(manifest, track.duration):
            return {"id": vid, "via": "hls"}
        if _probe_direct(vid, track):
            return {"id": vid, "via": "direct"}
        alternate = f"q:{track.artist} - {track.title}"
        if track.duration and _probe_direct(alternate, track):
            return {"id": alternate, "via": "direct"}
    else:
        try:
            return resolve_recording(track)
        except HTTPException as error:
            return {"via":"unavailable" if error.status_code == 404 else "busy"}
    if track.artist and track.title and track.duration:
        choices = [alt for alt in engine.soundcloud_matches(track.artist, track.title, track.duration)[:4] if alt != vid]
        for alt in choices:
            manifest = soundcloud_hls.prepare(alt[9:])
            if manifest and _full_playlist(manifest, track.duration):
                return {"id": alt, "via": "hls"}
        for alt in choices[:2]:
            if _probe_direct(alt, track):
                return {"id": alt, "via": "direct"}
    return {"via": "unavailable"}


def _remember_recording(request, track, source):
    with tg.lock:
        key = (track.artist, track.title, track.duration or "")
        choices = request.state.mini_session.setdefault("recordings", OrderedDict())
        choices[key] = (time.monotonic()+150, source)
        choices.move_to_end(key)
        while len(choices)>8:
            choices.popitem(last=False)


@app.post("/api/prepare")
def api_prepare(track: TrackModel, request: Request):
    if not track.video_id or len(track.video_id) > 500 or not _probe_slots.acquire(blocking=False):
        return {"via": "busy"}
    try:
        source = _prepare_audio(track)
        if source.get("id") and not track.video_id.startswith("sc_track_"):
            _remember_recording(request, track, source)
        return source
    finally:
        _probe_slots.release()


_packed_lock = threading.Lock()
_packed_files = OrderedDict()
_packing = {}


def _mobile_audio(ref, seconds):
    # WebKit may probe, reopen and seek in parallel with next-track prefetch.
    # Keep only verified public bytes, never credentials or signed URLs.
    key = (ref, seconds)
    with _packed_lock:
        now = time.monotonic()
        for old in list(_packed_files):
            if _packed_files[old][0] <= now:
                del _packed_files[old]
        if key in _packed_files:
            _packed_files.move_to_end(key)
            return _packed_files[key][1]
        job = _packing.get(key)
        owner = job is None
        if owner:
            _packing[key] = job = Future()
    if not owner:
        try:
            return job.result(timeout=22)
        except LookupTimeout:
            raise HTTPException(504) from None
    try:
        packed = soundcloud_hls.playback_buffer(ref, seconds)
        result = (packed.body, packed.media_type)
        with _packed_lock:
            _packed_files[key] = (time.monotonic()+150, result)
            while len(_packed_files)>4 or sum(len(v[1][0]) for v in _packed_files.values())>20*1024*1024:
                _packed_files.popitem(last=False)
        job.set_result(result)
        return result
    except Exception as error:
        job.set_exception(error)
        raise
    finally:
        with _packed_lock:
            _packing.pop(key, None)


@app.post("/api/audio-buffer")
def api_audio_buffer(track: TrackModel):
    # A mobile player can request one compatible, seekable recording while
    # the current track plays. The media-only token cannot authorize a POST.
    ref = re.fullmatch(r"sc_track_(\d{1,20})",track.video_id)
    if not ref:
        raise HTTPException(400)
    data, mime = _mobile_audio(ref[1], engine._parse_duration_sec(track.duration))
    return Response(data, media_type=mime)


class WaveSoundCloud(BaseModel):
    artists: list[str] = Field(max_length=2)
    mode: Literal["all", "discover", "foreign", "ru"]
    exclude: list[str] = Field(default_factory=list)


@app.post("/api/wave-soundcloud")
def api_wave_soundcloud(data: WaveSoundCloud):
    # A slow SC search must never block the regular recommendations.
    if not _sc_wave_slot.acquire(blocking=False):
        return {}
    try:
        start = time.monotonic()
        checks = 0
        for index, artist in enumerate(data.artists):
            if time.monotonic() - start > 20:
                break
            for track in engine.wave_soundcloud_tracks(artist[:160], data.mode, data.exclude):
                if checks >= 3 or time.monotonic() - start > 30:
                    return {}
                checks += 1
                if soundcloud_hls.prepare(track["video_id"][9:]):
                    return {"index": index, "track": track, "via": "hls"}
                if _probe_direct(track["video_id"], TrackModel(**track)):
                    return {"index": index, "track": track, "via": "direct"}
        return {}
    finally:
        _sc_wave_slot.release()


@app.post("/api/stream/change")
def api_change_source(track: TrackModel):
    return {"changed": engine.change_stream_source(track.video_id, track.artist, track.title, track.duration or "")}


def _mobile_stream(request, track):
    raw = request.headers.get("range")
    requested = re.fullmatch(r"bytes=(\d{0,18})-(\d{0,18})", raw or "", re.ASCII)
    if raw and (not requested or not any(requested.groups())):
        raise HTTPException(416)
    key = (track.artist, track.title, track.duration)
    with tg.lock:
        choices = request.state.mini_session.setdefault("recordings", OrderedDict())
        expiry, source = choices.get(key, (0, None))
    if time.monotonic() >= expiry:
        source = resolve_recording(track)
        _remember_recording(request, track, source)
    if source["via"] == "direct":
        try:
            return _proxy_audio_stream(source["id"], track.artist, track.title, request, track.duration)
        except HTTPException as error:
            if error.status_code != 416:
                with tg.lock:
                    choices.pop(key, None)
            raise
    ref = source["id"][9:]
    try:
        data, mime = _mobile_audio(ref, engine._parse_duration_sec(track.duration))
    except HTTPException:
        # Long tracks and playlists that cannot be remuxed retain native HLS.
        params = urlencode({"id":source["id"], "media":getattr(request.state, "audio_key", "")})
        return RedirectResponse("/api/soundcloud/hls/playlist.m3u8?"+params)
    first, last = _interval(requested, len(data))
    headers = _range_headers(mime, first, last, len(data))
    if not requested:
        del headers["Content-Range"]
    body = b"" if request.method=="HEAD" else data[first:last+1]
    return Response(body, status_code=206 if requested else 200, headers=headers)


@app.api_route("/api/stream",methods=["GET","HEAD"])
def api_stream_query(request: Request, id: str = "", artist: str = "", title: str = "", duration: str = "", mobile: bool = False):
    if mobile and artist and title and not id.startswith("sc_track_"):
        return _mobile_stream(request, TrackModel(video_id=id[:500], artist=artist[:200],
                                                 title=title[:250], duration=duration[:15]))
    return _proxy_audio_stream(id, artist, title, request, duration)

@app.get("/api/stream/{video_id:path}")
def api_stream_path(video_id: str, request: Request):
    return _proxy_audio_stream(video_id, "", "", request)

app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

class SoundAnalysis(BaseModel):
    track: TrackModel
    bpm: int = Field(ge=0, le=240)
    bass: float = Field(ge=0, le=1)
    energy: float = Field(ge=0, le=1)
    tags: list[float] = Field(min_length=50, max_length=50)
    offsets: list[int] = Field(default_factory=list, max_length=4)
    hits: int = Field(default=0, ge=0, le=4)
    instrumental: int = Field(default=0, ge=0, le=4)
    voice: Literal["present","absent","unknown"] = "unknown"


@app.get("/api/sonic")
def sound_analysis(id: str = Query(min_length=1, max_length=1024)):
    return {"features": db.sonic_get(id)}


@app.post("/api/sonic")
def store_sound_analysis(data: SoundAnalysis):
    if any(not 0 <= t <= 1 for t in data.tags) or not 1 <= len(data.track.video_id) <= 1024:
        raise HTTPException(422, "Некорректный анализ")
    db.sonic_save(data.track.model_dump(), data.model_dump(exclude={"track"}))
    return {"ok": True}


class MoodPrompt(BaseModel):
    size: int = Field(default=engine.RADIO_LIMIT, ge=1, le=engine.RADIO_LIMIT)
    prompt: str = Field(min_length=1, max_length=200)
    page: int = Field(default=0, ge=0, le=100000)
    exclude: list[str] = Field(default_factory=list, max_length=2000)
    recent_artists: list[str] = Field(default_factory=list, max_length=60)


@app.post("/api/mood")
def mood(data: MoodPrompt):
    return engine.mood_mix(data.prompt, set(data.exclude), data.page, data.recent_artists, size=data.size)


async def _check_player_routes():
    # Opt-in deployment smoke check. One random media-only session, no login
    # credentials, library, external calls to the app or diagnostics endpoint.
    import httpx
    from collections import deque
    from secrets import token_urlsafe
    log = logging.getLogger("uvicorn.error")
    key, sid = token_urlsafe(32),token_urlsafe(32)
    with tg.lock:
        tg.sessions[sid] = dict(user={},profile="catalog",audio=key,expires=time.time()+300,calls=deque())
        tg.media[key] = sid
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                base_url=tg.ORIGIN or "http://testserver",follow_redirects=True) as client:
            for i, (artist, title, duration) in enumerate((
                    ("Baby Cute","m3",""), ("9mice","LMFAO","2:34"), ("Хаски","Отопление","4:31"),
                    ("Big Baby Tape","Windows","2:53"), ("Drake","God's Plan","3:18"),
                    ("Men I Trust","Numb","3:39"), ("Валентин Стрыкало","Кладбище самолётов","5:54"),
                    ("Baby Cute","m3","1:42"))):
                start = time.monotonic()
                try:
                    response = await client.get("/api/stream",params=dict(media=key,mobile=1,artist=artist,title=title,duration=duration),
                                                headers={"Origin":"null","Range":"bytes=0-1"})
                    response.raise_for_status()
                    elapsed = round(1000*(time.monotonic()-start))
                    if response.content.startswith(b"#EXTM3U"):
                        parts = re.findall(r'(/api/soundcloud/hls/part/[a-zA-Z0-9_-]+\?media=[a-zA-Z0-9_-]+)',response.text)
                        # Exercise the init, two consecutive chunks and a seek.
                        sizes=[]
                        for path in dict.fromkeys(parts[:3]+parts[-1:]):
                            chunk=await client.get(path,headers={"Origin":"null","Range":"bytes=0-"})
                            chunk.raise_for_status()
                            if len(chunk.content)<32:
                                raise ValueError()
                            sizes.append(len(chunk.content))
                        log.info("Mini playback web%d hls=%d ms=%d chunks=%d bytes=%d",i,response.status_code,
                                 elapsed,len(sizes),sum(sizes))
                        if i in (0,1,2,4):
                            import av, io
                            ref = response.url.params["id"][9:]
                            then = time.monotonic()
                            packed = await anyio.to_thread.run_sync(soundcloud_hls.playback_buffer,
                                                                ref,engine._parse_duration_sec(duration))
                            with av.open(io.BytesIO(packed.body)) as src:
                                frames=src.decode(audio=0)
                                first=next(frames)
                                last=first
                                for frame in frames:
                                    last=frame
                                log.info("Mini playback decode%d seconds=%d ms=%d bytes=%d",i,
                                         round(last.time-first.time),round(1000*(time.monotonic()-then)),len(packed.body))
                    else:
                        if response.status_code!=206 or len(response.content)!=2:
                            raise ValueError()
                        data=await client.get(response.url,headers={"Origin":"null","Range":"bytes=0-"})
                        data.raise_for_status()
                        seek=await client.get(response.url,headers={"Range":"bytes=250000-254095"})
                        if (seek.status_code!=206 or data.content[250000:254096]!=seek.content
                                or len(data.content)!=int(data.headers["content-length"])):
                            raise ValueError()
                        log.info("Mini playback web%d file=%d ms=%d bytes=%d",i,data.status_code,elapsed,len(data.content))
                except httpx.HTTPStatusError as err:
                    log.info("Mini playback web%d fail=%d",i,err.response.status_code)
                except Exception as err:
                    log.info("Mini playback web%d error=%s",i,type(err).__name__)
    finally:
        with tg.lock:
            tg.media.pop(key,None)
            tg.sessions.pop(sid,None)


def check_catalog():
    # Only public metadata, never a user's library or listening history.
    log = logging.getLogger("uvicorn.error")
    try:
        db.init_db()
        import asyncio
        asyncio.run(_check_player_routes())
    except Exception as exc:
        logging.getLogger("uvicorn.error").warning("Mini catalog check: %s", type(exc).__name__)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8000, access_log=False)




