"""Telegram Mini App: no desktop credentials, no bot token in the browser."""
import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import tempfile
import sqlite3
import threading
import time
import zlib
from collections import deque
from contextvars import ContextVar
from pathlib import Path
from urllib.parse import parse_qsl

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field
from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup, MenuButtonWebApp, WebAppInfo
import database as db
import library_sync

router = APIRouter()
TOKEN = os.environ["MELORA_MINI_TOKEN"]
ORIGIN = os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/")
WEBHOOK = "/telegram/update"
SECRET = hmac.digest(TOKEN.encode(), b"melora-webhook-v1", "sha256").hex()
root = Path(tempfile.mkdtemp(prefix="melora-tg-"))
db.DB_PATH = root / "catalog.db"
identity = ContextVar("telegram")
sessions = {}
media = {}
lock = threading.RLock()
ready = set()
name = ""
configured = False
bot = None
task = None
log = logging.getLogger("uvicorn.error")
logging.getLogger("httpx").setLevel(logging.WARNING)
TABLES = ("appearance", "search_history", "playback_total", "likes", "dislikes",
          "sonic_features", "wave_feedback", "learning_exclusions", "listening_tracks",
          "taste_history", "wave_history", "playlists", "playlist_tracks", "wave_seed_rotation","wave_neighbors","library_replica")


def validate(raw):
    try:
        pairs = parse_qsl(raw, strict_parsing=True, keep_blank_values=True, max_num_fields=40)
        values = dict(pairs)
        if len(values) != len(pairs):
            raise ValueError
        signature = values.pop("hash")
        check = "\n".join(f"{key}={values[key]}" for key in sorted(values))
        key = hmac.digest(b"WebAppData", TOKEN.encode(), "sha256")
        if not hmac.compare_digest(signature, hmac.digest(key, check.encode(), "sha256").hex()):
            raise ValueError
        if not -60 <= time.time() - int(values["auth_date"]) <= 3600:
            raise ValueError
        user = json.loads(values["user"])
        if type(user["id"]) is not int or user["id"] <= 0 or user.get("is_bot"):
            raise ValueError
        return user
    except (ValueError, KeyError, TypeError, AttributeError):
        raise HTTPException(401, "Открой Melora заново из меню бота.") from None


def profile_key(user):
    return hashlib.sha256(str(user["id"]).encode()).hexdigest()


def path_for(profile):
    return root / (profile + ".db")


def sign(profile, data):
    return hmac.digest(TOKEN.encode(), b"melora-v1:" + profile.encode() + b":" + data, "sha256")


@router.get("/api/telegram/save")
def snapshot():
    profile = profile_key(identity.get())
    with db.get_conn() as conn:
        conn.execute("BEGIN")
        rows = {table: [tuple(row) for row in conn.execute("SELECT * FROM " + table)] for table in TABLES}
    # Keep the desktop's related-recording cache over a cold start. It is
    # disposable and must never crowd out the user's actual library.
    data = zlib.compress(json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode(), 3)
    if len(data)>3300000:
        rows.pop("wave_neighbors",None)
        data = zlib.compress(json.dumps(rows,ensure_ascii=False,separators=(",",":")).encode(),3)
    return {"copy": base64.b64encode(sign(profile, data) + data).decode()}


def restore(profile, saved):
    path = path_for(profile)
    if profile in ready:
        return
    db.init_db(path)
    with db.get_conn(path) as conn:
        library_sync.init(conn)
    if saved:
        try:
            blob = base64.b64decode(saved, validate=True)
            data = blob[32:]
            if not hmac.compare_digest(blob[:32], sign(profile, data)):
                raise ValueError
            rows = json.loads(zlib.decompress(data))
            with db.get_conn(path) as conn:
                for table in TABLES:
                    items = rows.get(table)
                    if items:
                        slots = ",".join("?" for _ in items[0])
                        conn.executemany(f"INSERT OR REPLACE INTO {table} VALUES ({slots})", items)
                conn.execute("UPDATE library_replica SET device=?",(secrets.token_hex(12),))
        except (ValueError, TypeError, zlib.error, sqlite3.Error):
            raise HTTPException(409, "Не удалось восстановить библиотеку. Копия сохранена.") from None
    ready.add(profile)


class Login(BaseModel):
    initData: str = Field(max_length=16384)
    backup: str = Field(default="", alias="copy", max_length=4500000)


@router.post("/api/telegram/session")
def login(data: Login):
    user = validate(data.initData)
    profile = profile_key(user)
    with lock:
        restore(profile, data.backup)
        now = time.time()
        previous = []
        for sid, entry in list(sessions.items()):
            if entry["expires"] < now:
                media.pop(entry["audio"], None)
                del sessions[sid]
            elif entry["profile"] == profile:
                previous.append(sid)
        for sid in previous[:-4]:
            media.pop(sessions.pop(sid)["audio"], None)
        sid, audio = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        sessions[sid] = dict(user=user, profile=profile, expires=now+43200, audio=audio, calls=deque())
        media[audio] = sid
        return {"session": sid, "audio": audio, "user": str(user["id"])}


async def guard(request, call_next, measured):
    path = request.url.path
    if path.startswith("/api/") and path != "/api/health":
        origin = request.headers.get("origin")
        expected = ORIGIN or str(request.base_url).rstrip("/")
        stream = request.method in ("GET","HEAD") and (
            path in ("/api/stream", "/api/play", "/api/soundcloud/hls/playlist",
                     "/api/soundcloud/hls/playlist.m3u8", "/api/radio.m3u8", "/api/cover.jpg")
            or path.startswith("/api/soundcloud/hls/part/"))
        if origin and origin != expected and not (stream and origin=="null"):
            return JSONResponse({}, status_code=403)
        if path != "/api/telegram/session":
            sid = request.headers.get("x-melora-session")
            if stream and not sid:
                sid = media.get(request.query_params.get("media"))
            entry = sessions.get(sid)
            if not entry or entry["expires"] < time.time():
                return JSONResponse({"detail":"Открой Melora заново в Telegram."}, status_code=401)
            if stream and request.query_params.get("media") == entry["audio"]:
                request.state.audio_key = entry["audio"]
            profile = entry["profile"]
            if request.headers.get("x-melora-profile", profile) != profile:
                return JSONResponse({}, status_code=403)
            calls = entry["calls"]
            now = time.monotonic()
            while calls and calls[0] < now - 60:
                calls.popleft()
            if len(calls) >= 300:
                return JSONResponse({}, status_code=429)
            calls.append(now)
            request.state.mini_session = entry
            scope = db.profile_database.set(path_for(profile))
            who = identity.set(entry["user"])
            try:
                return await measured(request, call_next, profile)
            finally:
                identity.reset(who)
                db.profile_database.reset(scope)
    return await call_next(request)


@router.get("/open")
def open_bot():
    if not name:
        raise HTTPException(503, "Бот запускается. Попробуй ещё раз через минуту.")
    return RedirectResponse("https://t.me/" + name + "?start=mini")


async def connect():
    global name, configured, bot
    while True:
        try:
            client = Bot(TOKEN)
            await client.initialize()
            if client.id != 9207546982:
                await client.shutdown()
                log.error("Mini bot ID mismatch")
                return
            name = client.username
            url = ORIGIN + WEBHOOK
            old = await client.get_webhook_info()
            if old.url and old.url != url:
                log.error("Mini bot already connected to another service")
                await client.shutdown()
                return
            app = WebAppInfo(url=ORIGIN + "/")
            bot = client
            await client.set_chat_menu_button(menu_button=MenuButtonWebApp("Melora", app))
            await client.set_webhook(url, allowed_updates=["message"], secret_token=SECRET)
            menu = await client.get_chat_menu_button()
            info = await client.get_webhook_info()
            configured = info.url == url and getattr(menu, "web_app", None) == app
            if configured:
                log.info("Mini bot @%s ready (menu + webhook)", name)
                return
        except Exception as exc:
            log.warning("Mini bot setup retry: %s", type(exc).__name__)
        await asyncio.sleep(30)


async def initialize():
    global task
    db.init_db()
    if ORIGIN.startswith("https://"):
        task = asyncio.create_task(connect())


@router.post(WEBHOOK)
async def update(request: Request):
    if not secrets.compare_digest(request.headers.get("X-Telegram-Bot-Api-Secret-Token", ""), SECRET):
        raise HTTPException(403)
    message = (await request.json()).get("message", {})
    chat = message.get("chat", {})
    command = (message.get("text") or " ").partition(" ")[0].partition("@")[0]
    if chat.get("type") == "private" and command in ("/start", "/open", "/help"):
        if not bot:
            raise HTTPException(503)
        button = InlineKeyboardButton("Открыть Melora", web_app=WebAppInfo(ORIGIN + "/"))
        try:
            await bot.send_message(chat["id"], "Привет! Это тестовая Melora в Telegram.\n\n"
                "Ищи музыку, сохраняй любимое и слушай свою волну. Вход через Telegram автоматический. "
                "У мини-приложения отдельная библиотека. Её копия хранится на этом устройстве.",
                reply_markup=InlineKeyboardMarkup([[button]]))
        except Exception:
            raise HTTPException(503) from None
    return {"ok": True}
