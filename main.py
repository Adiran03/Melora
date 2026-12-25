import ctypes
from collections import OrderedDict
from http.client import HTTPException as TransportError
import json
import webbrowser
import urllib.request
from hashlib import sha256
from typing import Literal
from ctypes import wintypes
import os
import logging
import re
import sqlite3
import sys
from urllib.error import HTTPError
from urllib.parse import urlsplit
import threading
import time
from pathlib import Path

import anyio
from starlette.background import BackgroundTask
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import accounts
import database as db
import music_engine as engine
import soundcloud_parser
import soundcloud_hls

app = FastAPI(title="Melora")
app.include_router(accounts.router)
app.include_router(soundcloud_hls.router)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])
logger = logging.getLogger(__name__)
STATIC_DIR = Path(__file__).parent / "static"
if getattr(sys, "frozen", False):
    app.state.revision = "installed-" + (STATIC_DIR.parent / "app_revision.txt").read_text(encoding="ascii").strip()
else:
    app.state.revision = sha256(b"".join(
        Path(module_file).read_bytes() for module_file in (__file__, db.__file__, engine.__file__, accounts.__file__, soundcloud_parser.__file__, soundcloud_hls.__file__)
    )).hexdigest()[:12]

_media_seq = 0
_media_action = ""
_media_lock = threading.Lock()
_last_hook_time = 0.0

def _push_media_command(action: str):
    global _media_seq, _media_action, _last_hook_time
    now = time.time()
    if now - _last_hook_time < 0.7:
        return
    _last_hook_time = now
    with _media_lock:
        _media_seq += 1
        _media_action = action

def _start_windows_media_hook():
    if os.name != "nt":
        return

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    WH_KEYBOARD_LL = 13
    WM_KEYDOWN = 0x0100
    WM_SYSKEYDOWN = 0x0104

    VK_MAP = {
        0xB0: "next",
        0xB1: "prev",
        0xB2: "stop",
        0xB3: "toggle",
    }

    class KBDLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [
            ("vkCode", wintypes.DWORD),
            ("scanCode", wintypes.DWORD),
            ("flags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
        ]

    HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

    user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
    user32.SetWindowsHookExW.restype = wintypes.HHOOK
    user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
    user32.CallNextHookEx.restype = ctypes.c_ssize_t
    user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
    user32.GetMessageW.restype = wintypes.BOOL

    def low_level_handler(nCode, wParam, lParam):
        if nCode >= 0 and wParam in (WM_KEYDOWN, WM_SYSKEYDOWN):
            kb = ctypes.cast(lParam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
            cmd = VK_MAP.get(kb.vkCode)
            if cmd:
                _push_media_command(cmd)
        return user32.CallNextHookEx(None, nCode, wParam, lParam)

    hook_cb = HOOKPROC(low_level_handler)
    hook_id = user32.SetWindowsHookExW(WH_KEYBOARD_LL, hook_cb, None, 0)
    if not hook_id:
        return

    msg = wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))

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
async def no_cache_middleware(request: Request, call_next):
    path = request.url.path
    if path.startswith("/api/"):
        origin = request.headers.get("origin")
        expected = f"{request.url.scheme}://{request.url.netloc}"
        if (origin and origin != expected) or request.headers.get("sec-fetch-site") == "cross-site":
            return JSONResponse({"detail": "Недопустимый источник запроса."}, status_code=403)
        if not (path == "/api/accounts" or path.startswith("/api/accounts/") or path == "/api/health"):
            active = accounts.active_profile()
            if not active:
                return JSONResponse({"detail": "Войдите через Telegram."}, status_code=401)
            if path in ("/api/listening-time", "/api/wave-feedback", "/api/sonic", "/api/mood", "/api/search-history", "/api/appearance") and request.headers.get("x-melora-profile") != active:
                return JSONResponse({"detail": "Активный профиль изменился."}, status_code=409)
            scope = db.profile_database.set(accounts._profile_path(active))
            try:
                return await _measured(request, call_next, active)
            finally:
                db.profile_database.reset(scope)
    response = await _measured(request, call_next, request.headers.get("x-melora-profile"))
    if request.url.path.startswith("/static") or request.url.path == "/":
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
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
def on_startup():
    db.init_db()
    accounts.initialize()
    threading.Thread(target=_start_windows_media_hook, daemon=True).start()

@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")

@app.get("/api/media-poll")
def api_media_poll():
    with _media_lock:
        return {"seq": _media_seq, "action": _media_action}

@app.get("/api/health")
def api_health():
    return {"app": "Melora", "ready": True, "revision": app.state.revision}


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
def api_record_history(track: TrackModel, wave: bool = False):
    if wave:
        db.record_wave_play(track.model_dump())
    else:
        db.record_play(track.model_dump())
    return {"ok": True}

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
    engine.prefetch_streams(data.video_ids, data.durations)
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
    matches = engine.soundcloud_matches(artist[:200], title[:250], duration[:15])[:2]
    return {"id": matches[0] if matches else "", "alternatives": matches[1:]}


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
    if (response.status != 206 or response.headers.get("Content-Range") != f"bytes {offset}-{end}/{size}"
            or (validator and _validator(response) != validator)):
        response.close()
        raise OSError("Unexpected resume range")
    return response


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
                chunk = await anyio.to_thread.run_sync(upstream.read1, 65536)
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


def _prepared_response(url):
    with _heads_lock:
        item = _heads.pop(url, None)
    if not item or item[0] <= time.monotonic():
        return None
    _, prefix, total, mime, validator = item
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
    extra = {"Range": rng} if rng else {}
    candidates = engine.get_candidate_stream_urls(video_id, artist, title, duration=duration, prefetch=probe)
    deadline = time.monotonic() + 5
    range_error = None

    # Если сохранённый адрес устарел, ищем новый даже при наличии записи в кеше.
    for refresh in (False, True):
        tried = []
        for cand_url in candidates:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            if not probe and rng == "bytes=0-":
                prepared = _prepared_response(cand_url)
                if prepared is not None:
                    return prepared
            tried.append(cand_url)
            response = None
            try:
                response = engine.open_url_stream(cand_url, extra_headers=extra, timeout=min(2.5, remaining))
                status = response.status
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
                    if requested and requested[1] and first != int(requested[1]):
                        continue
                    if requested and requested[1] and requested[2]:
                        end = int(requested[2])
                        if last != (min(end, total - 1) if total else end):
                            continue
                elif status != 200 or (rng and rng != "bytes=0-"):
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
                # Reject empty sources before committing response headers.
                prefix = response.read1(8192)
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
                try:
                    engine.remember_stream(video_id, cand_url, duration)
                except sqlite3.Error:
                    logger.warning("Could not cache audio source", exc_info=True)
                if probe:
                    if status == 206 and first == 0 and length == total:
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
_probe_slots = threading.BoundedSemaphore(4)
_sc_wave_slot = threading.BoundedSemaphore(1)


def _probe_direct(video_id, track):
    request = Request({"type": "http", "headers": [(b"range", b"bytes=0-")]})
    try:
        return _proxy_audio_stream(video_id, track.artist, track.title, request, track.duration or "", probe=True)
    except HTTPException:
        return False


def _prepare_audio(track):
    vid = track.video_id
    if vid.startswith("sc_track_"):
        if soundcloud_hls.prepare(vid[9:]):
            return {"id": vid, "via": "hls"}
        if _probe_direct(vid, track):
            return {"id": vid, "via": "direct"}
        alternate = f"q:{track.artist} - {track.title}"
        if track.duration and _probe_direct(alternate, track):
            return {"id": alternate, "via": "direct"}
    else:
        if _probe_direct(vid, track):
            return {"id": vid, "via": "direct"}
        if track.artist and track.title and track.duration:
            for alt in engine.soundcloud_matches(track.artist, track.title, track.duration)[:2]:
                if soundcloud_hls.prepare(alt[9:]):
                    return {"id": alt, "via": "hls"}
                if _probe_direct(alt, track):
                    return {"id": alt, "via": "direct"}
    return {"via": "unavailable"}


@app.post("/api/prepare")
def api_prepare(track: TrackModel):
    if not track.video_id or len(track.video_id) > 500 or not _probe_slots.acquire(blocking=False):
        return {"via": "busy"}
    try:
        return _prepare_audio(track)
    finally:
        _probe_slots.release()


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


@app.get("/api/stream")
def api_stream_query(request: Request, id: str = "", artist: str = "", title: str = "", duration: str = ""):
    return _proxy_audio_stream(id, artist, title, request, duration)

@app.get("/api/stream/{video_id:path}")
def api_stream_path(video_id: str, request: Request):
    return _proxy_audio_stream(video_id, "", "", request)

app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

_RELEASES = "https://github.com/Adiran03/Melora/releases/latest"
_update_lock = threading.Lock()
_update_cache = {}


def _version(tag):
    match = re.fullmatch(r"[vV]?(\d{1,6})\.(\d{1,6})\.(\d{1,6})", str(tag))
    return tuple(map(int, match.groups())) if match else None


@app.get("/api/updates")
def updates(refresh: bool = False):
    current = app.state.revision.removeprefix("installed-").split("-")[0]
    if not _version(current):
        current = "0.1.5"
    with _update_lock:
        if not refresh and _update_cache.get("until", 0) > time.monotonic():
            return _update_cache["result"]
        req = urllib.request.Request("https://api.github.com/repos/Adiran03/Melora/releases/latest",
                                     headers={"User-Agent": "Melora/" + current})
        try:
            with accounts._http.open(req, timeout=7) as res:
                release = json.loads(res.read(1024 * 1024))
            latest = _version(release.get("tag_name"))
            if not latest or release.get("draft") or release.get("prerelease"):
                raise ValueError()
        except (OSError, ValueError, AttributeError):
            raise HTTPException(503, "Не удалось проверить обновления.") from None
        result = {"current": current, "new": latest > _version(current),
                  "latest": ".".join(map(str, latest))}
        _update_cache.update(result=result, until=time.monotonic() + 1800)
        return result


@app.post("/api/updates/open")
def open_release():
    if not webbrowser.open(_RELEASES):
        raise HTTPException(503, "Не удалось открыть GitHub.")
    return {"ok": True}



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


if __name__ == "__main__":
    from desktop import main

    main(app)




