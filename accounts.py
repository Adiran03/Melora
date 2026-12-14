import json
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
        if status == 410:
            raise HTTPException(410, "Ссылка устарела. Начните вход заново.") from None
        if status == 429:
            raise HTTPException(429, "Сервис входа занят. Попробуйте чуть позже.") from None
        raise HTTPException(503, "Сервис входа Telegram сейчас недоступен.") from None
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
        return {"active": active, "profiles": profiles, "appearance": db.get_appearance(path),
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


def _activate_user(user):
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
        state["accounts"][profile] = {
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
        _activate_user(user)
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
        del state["accounts"][profile_id]
        state["removed"].append(profile_id)
        if state["active"] == profile_id:
            state["active"] = GUEST
        _save(state)
    return {"ok": True}
