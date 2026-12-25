from collections import deque
import hashlib
import json
from fastapi import Header, Response
from pydantic import BaseModel, Field
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit
import uuid
import webbrowser
from pathlib import Path

from fastapi import APIRouter, HTTPException

import database as db

router = APIRouter(prefix="/api/accounts")
_profile_lock = threading.RLock()
_login_lock = threading.Lock()
_login = None
GUEST = "local"
_owner_hash = "a8aeda97f2901d53b0c8b5a7ea93a6a72980c1fa793a30baa8cb069cddc620fa"
_admin = {}
_panel = {}
_sync_lock = threading.Lock()


def _owner(entry):
    return hashlib.sha256(str(entry.get("telegram_id")).encode()).hexdigest() == _owner_hash


def _can_use_panel(profile, entry):
    if _owner(entry):
        return True
    cached = _panel.get(profile)
    return bool(cached and cached[0] == entry.get("panel_ticket") and
                cached[1] == entry.get("telegram_id") and time.monotonic() < cached[2])


def _registry_path():
    return db.DB_PATH.parent / "melora-accounts.json"


def _load():
    path = _registry_path()
    if not path.exists():
        return {"active": GUEST, "accounts": {}, "removed": []}
    return json.loads(path.read_text(encoding="utf-8"))


def _save(state):
    path = _registry_path()
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    temp.replace(path)


def _profile_path(profile_id):
    return db.DB_PATH.parent / f"profile-{uuid.UUID(hex=profile_id).hex}.db"


def initialize():
    with _profile_lock:
        state = _load()
        remaining = []
        active = state["active"]
        if active in state["accounts"]:
            db.init_db(_profile_path(active))
        for profile in state["removed"]:
            path = _profile_path(profile)
            try:
                for suffix in ("-wal", "-shm", ""):
                    Path(str(path) + suffix).unlink(missing_ok=True)
            except OSError:
                remaining.append(profile)
        if remaining != state["removed"]:
            state["removed"] = remaining
            _save(state)


def active_profile():
    with _profile_lock:
        state = _load()
        active = state["active"]
        return active if active in state["accounts"] else None


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


_http = urllib.request.build_opener(NoRedirect())


def _gateway_url():
    value = os.getenv("MELORA_TELEGRAM_GATEWAY", "").strip()
    if not value:
        try:
            path = db.user_data_directory() / "telegram-gateway-url.txt"
            value = path.read_text(encoding="utf-8-sig").strip()
        except OSError:
            return "https://melora-login.onrender.com"
    try:
        parts = urlsplit(value)
        if (parts.scheme == "https" or (parts.scheme == "http" and parts.hostname == "127.0.0.1")) and (
            parts.hostname and not parts.username and not parts.password and not parts.query and not parts.fragment
        ):
            return value.rstrip("/")
    except ValueError:
        pass
    raise HTTPException(503, "Некорректный адрес сервиса входа Telegram.")


def _gateway_request(base, path, **params):
    request = urllib.request.Request(base + path, data=json.dumps(params).encode(),
                                    headers={"Content-Type": "application/json"})
    try:
        with _http.open(request, timeout=75 if path == "/login" else 10) as response:
            result = json.load(response)
    except (OSError, ValueError) as error:
        status = getattr(error, "code", None)
        if hasattr(error, "close"):
            error.close()
        if status == 403:
            raise HTTPException(403, "Подтвердите вход заново через Telegram.") from None
        if status == 410:
            raise HTTPException(410, "Ссылка устарела. Начните вход заново.") from None
        if status == 429:
            raise HTTPException(429, "Сервис входа занят. Попробуйте чуть позже.") from None
        if status in (502, 503, 504) or isinstance(error, (TimeoutError, urllib.error.URLError)) and not status:
            raise HTTPException(503, "Сервер входа не ответил. Попробуй ещё раз через минуту.") from None
        raise HTTPException(502, "Сервис входа Telegram вернул неожиданный ответ.") from None
    if not isinstance(result, dict):
        raise HTTPException(502, "Не удалось прочитать ответ сервиса входа.")
    return result


@router.get("")
def accounts():
    with _profile_lock:
        state = _load()
        active = state["active"] if state["active"] in state["accounts"] else None
        if not active:
            return {"active": None, "profiles": []}
        profiles = [{"id": key, "name": value["name"], "username": value["username"],
                     "avatar": value.get("avatar", "")} for key, value in state["accounts"].items()]
        path = _profile_path(active)
        entry = state["accounts"][active]
        owner = _owner(entry)
        panel = _can_use_panel(active, entry)
        return {"owner": owner, "admin": active in _admin and time.monotonic() < _admin[active][1],
                "panel": panel, "panel_check": bool(entry.get("panel_ticket")) and not owner,
                "learning_exclusions": db.learning_exclusions(path) if panel else [],
                "sharing": entry.get("sharing", False), "connected": bool(entry.get("share")),
                "active": active, "profiles": profiles, "appearance": db.get_appearance(path),
                **db.profile_stats(path)}


def _open_telegram(url):
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, r"tg\shell\open\command"):
                parts = urlsplit(url)
                os.startfile(f"tg://resolve?domain={parts.path[1:]}&{parts.query}")
                return True
        except OSError:
            pass
    return webbrowser.open(url)


@router.post("/telegram")
def start_login():
    global _login
    with _login_lock:
        base = _gateway_url()
        result = _gateway_request(base, "/login")
        code, gateway_claim, url = (result.get(key) for key in ("code", "claim", "url"))
        if not (isinstance(code, str) and re.fullmatch(r"[A-Za-z0-9_-]{32}", code)
                and isinstance(gateway_claim, str) and re.fullmatch(r"[A-Za-z0-9_-]{32}", gateway_claim)
                and isinstance(url, str)
                and re.fullmatch(r"https://t\.me/[A-Za-z0-9_]{5,32}\?start=" + code, url)):
            raise HTTPException(502, "Сервис входа вернул некорректную ссылку.")
        claim = secrets.token_urlsafe(24)
        if not _open_telegram(url):
            raise HTTPException(503, "Не удалось открыть Telegram. Попробуйте ещё раз.")
        _login = {"claim": claim, "gateway_claim": gateway_claim, "code": code,
                  "base": base, "expires": time.monotonic() + 180}
        return {"claim": claim}


def _pending_login(claim):
    if not re.fullmatch(r"[A-Za-z0-9_-]{32}", claim) or not _login or time.monotonic() >= _login["expires"] or not secrets.compare_digest(
        _login["claim"], claim
    ):
        raise HTTPException(410, "Ссылка устарела. Начните вход заново.")
    return _login


def _activate_user(user, result, base):
    with _profile_lock:
        state = _load()
        telegram_id = user["id"]
        profile = next((key for key, entry in state["accounts"].items()
                        if entry["telegram_id"] == telegram_id), None)
        if profile is None:
            profile = uuid.uuid4().hex
        db.init_db(_profile_path(profile))
        name = " ".join(str(user.get(field) or "") for field in ("first_name", "last_name")).strip()
        avatar = user.get("avatar")
        if not isinstance(avatar, str) or len(avatar) > 175000 or not re.fullmatch(r"[A-Za-z0-9+/]+={0,2}", avatar):
            avatar = state["accounts"].get(profile, {}).get("avatar", "")
        previous = state["accounts"].get(profile, {})
        _admin.clear()
        _panel.clear()
        ticket = result.get("panel_ticket")
        if not isinstance(ticket, str) or not ticket.startswith(str(telegram_id) + ".") or len(ticket) > 100:
            ticket = None
        if result.get("admin") and _owner({"telegram_id": telegram_id}):
            _admin[profile] = (result["admin"], time.monotonic() + 890, base)
        state["accounts"][profile] = {
            "panel_ticket": ticket,
            "share": result.get("share") or (previous.get("share") if previous.get("gateway") == base else None),
            "sharing": previous.get("sharing", False) and previous.get("gateway") == base,
            "gateway": base,
            "telegram_id": telegram_id,
            "avatar": avatar,
            "name": name[:128] or "Telegram",
            "username": str(user.get("username") or "")[:64],
        }
        state["active"] = profile
        _save(state)


@router.post("/telegram/{claim}/check")
def check_login(claim: str):
    global _login
    with _login_lock:
        login = _pending_login(claim)
        result = _gateway_request(login["base"], "/login/status", code=login["code"], claim=login["gateway_claim"])
        _pending_login(claim)
        user = result.get("user")
        if user is None:
            return {"complete": False}
        if not isinstance(user, dict) or type(user.get("id")) is not int or user["id"] <= 0:
            raise HTTPException(502, "Не удалось подтвердить аккаунт Telegram.")
        _activate_user(user, result, login["base"])
        _login = None
        return {"complete": True}


@router.post("/{profile_id}/switch")
def switch_account(profile_id: str):
    with _profile_lock:
        state = _load()
        if state["active"] not in state["accounts"]:
            raise HTTPException(401, "Войдите через Telegram.")
        if profile_id != GUEST and profile_id not in state["accounts"]:
            raise HTTPException(404, "Профиль не найден.")
        if profile_id != GUEST:
            db.init_db(_profile_path(profile_id))
        _admin.clear()
        _panel.clear()
        state["active"] = profile_id
        _save(state)
    return {"ok": True}


@router.delete("/{profile_id}")
def delete_account(profile_id: str):
    with _profile_lock:
        state = _load()
        if state["active"] not in state["accounts"]:
            raise HTTPException(401, "Войдите через Telegram.")
        if profile_id not in state["accounts"]:
            raise HTTPException(404, "Профиль не найден.")
        _admin.pop(profile_id, None)
        _panel.pop(profile_id, None)
        del state["accounts"][profile_id]
        state["removed"].append(profile_id)
        if state["active"] == profile_id:
            state["active"] = GUEST
        _save(state)
    return {"ok": True}


def _current(profile):
    state = _load()
    if not profile or profile != state["active"] or profile not in state["accounts"]:
        raise HTTPException(403, "Войдите в нужный профиль.")
    return state, state["accounts"][profile]


@router.post("/panel-status")
def panel_status(response: Response, x_melora_profile: str = Header()):
    response.headers["Cache-Control"] = "no-store"
    profile = x_melora_profile
    with _profile_lock:
        _, entry = _current(profile)
        ticket = entry.get("panel_ticket")
        base = _gateway_url()
        if _owner(entry) or not ticket or entry.get("gateway") != base:
            return {"enabled": _owner(entry), "check": False}
        uid = entry["telegram_id"]
        started = time.monotonic()
        cached = _panel.get(profile)
        if _can_use_panel(profile, entry) and cached[2] - started > 45:
            return {"enabled": True, "check": True,
                    "learning_exclusions": db.learning_exclusions(_profile_path(profile))}
    # Never block the playback or profile lock on a Telegram round-trip.
    try:
        result = _gateway_request(base, "/panel/status", ticket=ticket)
    except HTTPException as error:
        if error.status_code != 403:
            raise
        result = {}
    with _profile_lock:
        state, entry = _current(profile)
        if entry.get("panel_ticket") != ticket or entry["telegram_id"] != uid:
            raise HTTPException(409, "Профиль изменился.")
        if result.get("enabled") is True and result.get("uid") == uid:
            _panel[profile] = (ticket, uid, started + 90)
            return {"enabled": True, "check": True,
                    "learning_exclusions": db.learning_exclusions(_profile_path(profile))}
        _panel.pop(profile, None)
        entry.pop("panel_ticket", None)
        _save(state)
        return {"enabled": False, "check": False}


class DirectoryRequest(BaseModel):
    uid: int | None = Field(default=None, gt=0, lt=2**63)
    offset: int = Field(default=0, ge=0, le=10**8)


# Only operation categories, HTTP status and header latency, never URLs or session data.
_timings = deque(maxlen=2400)
_timings_lock = threading.Lock()
_started = time.monotonic()


def measure(operation, status, elapsed, profile):
    with _timings_lock:
        _timings.append((time.monotonic(), operation, status, round(elapsed * 1000), profile))


def _require_admin(profile):
    _, entry = _current(profile)
    session = _admin.get(profile)
    if not _owner(entry) or not session or time.monotonic() >= session[1]:
        raise HTTPException(403, "Подтвердите вход заново через Telegram.")
    return session


def _panel_feedback(profile, details=False):
    with _profile_lock:
        _, entry = _current(profile)
        if not _can_use_panel(profile, entry):
            raise HTTPException(403, "Требуются права администратора.")
        path = _profile_path(profile)
        if not details:
            return db.wave_feedback(path)
        with db.get_conn(path) as conn:
            analyzed = db.sonic_count(conn)
        rows, excluded = db.wave_feedback(path, history=True)
        return rows, excluded, analyzed


class LearningTrack(BaseModel):
    artist: str = Field(min_length=1, max_length=512)
    title: str = Field(min_length=1, max_length=1024)
    enabled: bool = Field(strict=True)


def record_manual_vote(profile, data):
    # Same local access check as the learning panel. Never trust a UI flag.
    with _profile_lock:
        _, entry = _current(profile)
        if not _can_use_panel(profile, entry) or db.current_database() != _profile_path(profile):
            raise HTTPException(403, "Требуются права администратора.")
        if db.learning_key(data.artist, data.title) in db.learning_exclusions(db.current_database()):
            raise HTTPException(409, "Песня исключена из обучения.")
        db.record_feedback(data.artist, data.title, data.source, True, data.reason,
                           manual_id=data.manual_id, manual_video=data.manual_video)


@router.post("/community/learning-track")
def learning_track(track: LearningTrack, response: Response, x_melora_profile: str = Header()):
    with _profile_lock:
        _, entry = _current(x_melora_profile)
        if not _can_use_panel(x_melora_profile, entry):
            raise HTTPException(403, "Требуются права администратора.")
        if not track.artist.strip() or not track.title.strip():
            raise HTTPException(422, "Не хватает данных о песне.")
        db.set_learning(_profile_path(x_melora_profile), track.artist, track.title, track.enabled)
        return learning(response, x_melora_profile)


@router.post("/community/learning")
def learning(response: Response, x_melora_profile: str = Header()):
    response.headers["Cache-Control"] = "no-store"
    rows, excluded, analyzed = _panel_feedback(x_melora_profile, details=True)
    ignored = {t["signature"] for t in excluded}
    recent = [{**{key: row[key] for key in ("seq", "artist", "title", "source", "enjoyed", "stamp", "reason", "manual")},
               "enabled": db.feedback_key(row) not in ignored} for row in rows]
    feedback = [row for row in recent if row["enabled"]]
    return {"samples":len(feedback), "positive":sum(row["enjoyed"] for row in feedback),
            "learning": {
                "seq": feedback[0]["seq"] if feedback else 0,
                "analyzed": analyzed,
                "recent": recent, "excluded": excluded,
                "outcomes": [row["enjoyed"] for row in feedback[:40]],
            }}


@router.post("/community/diagnostics")
def diagnostics(response: Response, x_melora_profile: str = Header()):
    response.headers["Cache-Control"] = "no-store"
    feedback = _panel_feedback(x_melora_profile)
    now = time.monotonic()
    with _timings_lock:
        samples = [s[:4] for s in _timings if now - s[0] <= 600 and s[4] == x_melora_profile]
    groups = {}
    incidents = []
    for stamp, op, status, ms in samples:
        group = groups.setdefault(op, {"times": [], "errors": 0})
        group["times"].append(ms)
        if status >= 400:
            group["errors"] += 1
        if status >= 400 or ms >= 3000:
            incidents.append({"op":op,"status":status,"ms":ms,"age":int(now-stamp)})
    for group in groups.values():
        times = sorted(group.pop("times"))
        group.update(count=len(times), p95=times[(95*len(times)-1)//100])
    return {"uptime":int(now-_started), "groups":groups, "incidents":incidents[-5:][::-1],
            "samples":len(feedback), "positive":sum(row["enjoyed"] for row in feedback)}


@router.post("/community/directory")
def directory(page: DirectoryRequest, response: Response, x_melora_profile: str = Header()):
    response.headers["Cache-Control"] = "no-store"
    with _profile_lock:
        session = _require_admin(x_melora_profile)
    path = "/community/songs" if page.uid else "/community/listeners"
    result = _gateway_request(session[2], path, token=session[0], **page.model_dump(exclude_none=True))
    with _profile_lock:
        _current(x_melora_profile)
        if session != _admin.get(x_melora_profile):
            raise HTTPException(403, "Сеанс завершён.")
    return result


@router.post("/community/{action}")
def synchronize(action: str, x_melora_profile: str = Header()):
    if action not in ("enable", "disable", "sync"):
        raise HTTPException(404)
    with _sync_lock:
        with _profile_lock:
            _, entry = _current(x_melora_profile)
            if action == "sync" and not entry.get("sharing"):
                return {"sharing": False}
            if not entry.get("share") or entry.get("gateway") != _gateway_url():
                raise HTTPException(403, "Нужно повторно войти через Telegram.")
        enabled = action != "disable"
        params = {"token": entry["share"]}
        if enabled:
            path = _profile_path(x_melora_profile)
            with db.get_conn(path) as conn:
                params["songs"] = [{"artist": a[:256], "title": t[:512]} for a,t in conn.execute(
                    "SELECT artist,title FROM likes ORDER BY liked_at DESC,rowid DESC")]
            if len(params["songs"]) > 50000:
                raise HTTPException(413, "Библиотека слишком большая для синхронизации.")
            params["seconds"] = db.profile_stats(path)["seconds"]
        result = _gateway_request(entry["gateway"], "/community/share" if enabled else "/community/withdraw", **params)
        if not result.get("ok"):
            raise HTTPException(502, "Не удалось обновить настройки.")
        with _profile_lock:
            state, current = _current(x_melora_profile)
            if entry["share"] != current.get("share"):
                raise HTTPException(409, "Сеанс изменился.")
            if action != "sync":
                current["sharing"] = enabled
                _save(state)
        return {"sharing": enabled}

