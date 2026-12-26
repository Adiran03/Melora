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
from fastapi import APIRouter, HTTPException
import database as db
import telegram_mini as tg

router = APIRouter(prefix="/api/accounts")
_profile_lock = threading.RLock()
_owner_hash = "a8aeda97f2901d53b0c8b5a7ea93a6a72980c1fa793a30baa8cb069cddc620fa"

def _current(profile):
    user = tg.identity.get()
    if tg.profile_key(user) != profile:
        raise HTTPException(403)
    return None, user


def _profile_path(profile):
    _current(profile)
    return tg.path_for(profile)


def _can_use_panel(profile, entry):
    return tg.profile_key(entry) == profile == _owner_hash


@router.get("")
def account():
    user = tg.identity.get()
    key = tg.profile_key(user)
    path = _profile_path(key)
    owner = _can_use_panel(key, user)
    avatar = user.get("photo_url", "")
    profile = {"id": key, "name": " ".join(filter(None, (user.get("first_name"), user.get("last_name")))) or "Telegram",
               "username": user.get("username", ""), "avatar": avatar if avatar.startswith("https://") else ""}
    return {"owner": owner, "panel": owner, "active": key, "profiles": [profile],
            "learning_exclusions": db.learning_exclusions(path) if owner else [],
            "appearance": db.get_appearance(path), **db.profile_stats(path)}


# Only operation categories, HTTP status and header latency, never URLs or session data.
_timings = deque(maxlen=2400)
_timings_lock = threading.Lock()
_started = time.monotonic()


def measure(operation, status, elapsed, profile):
    with _timings_lock:
        _timings.append((time.monotonic(), operation, status, round(elapsed * 1000), profile))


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
