"""The Mini App session proves Telegram identity. Windows pairs once using
a short-lived code for the very same Telegram ID. No bot secrets on Windows."""
import base64
import hashlib
import logging
import os
import secrets
import threading
import time
from contextlib import contextmanager

from fastapi import APIRouter, HTTPException, Header
from pydantic import BaseModel, Field
import psycopg

import library_sync as lib
import telegram_mini as tg

router = APIRouter()
DSN = os.getenv("MELORA_SYNC_URL")
_codes = {}
_lock = threading.Lock()
_slots = threading.BoundedSemaphore(6)
log = logging.getLogger("uvicorn.error")


@contextmanager
def connection():
    if not DSN or not _slots.acquire(timeout=3):
        raise HTTPException(503, "Синхронизация пока недоступна")
    try:
        with psycopg.connect(DSN, connect_timeout=12, prepare_threshold=None) as conn:
            conn.execute("SET LOCAL statement_timeout = '10s'")
            yield conn
    except psycopg.Error as error:
        # Never log connection strings, credentials, query arguments or addresses.
        categories=("password authentication","invalid connection","invalid uri","invalid dsn","sslmode",
                    "could not translate","name resolution","timeout","not supported","unsupported",
                    "permission denied","channel binding","certificate","role","database","endpoint",
                    "too many connections","network is unreachable","connection refused")
        kind=next((x for x in categories if x in str(error).lower()),type(error).__name__)
        log.warning("Library sync failure %s %s",error.sqlstate or "transport",kind)
        raise HTTPException(503, "Повторим синхронизацию позже") from None
    finally:
        _slots.release()


def check():
    if not DSN:
        return
    try:
        with connection() as conn:
            # A rolled-back write proves the deployed role can read and write.
            with conn.transaction(force_rollback=True):
                key="probe-"+secrets.token_hex(16)
                conn.execute("INSERT INTO melora.library(profile) VALUES(%s)",(key,))
                packed=lib.pack(lib.empty())
                conn.execute("UPDATE melora.library SET state=%s WHERE profile=%s",(packed,key))
                row=conn.execute("SELECT state FROM melora.library WHERE profile=%s FOR UPDATE",(key,)).fetchone()
                ok=lib.unpack(bytes(row[0]))==lib.empty()
            log.info("Library sync ready=%s", bool(ok))
    except HTTPException:
        log.warning("Library sync startup check delayed")


def fingerprint(token):
    return hashlib.sha256(token.encode()).hexdigest()


def active():
    return tg.profile_key(tg.identity.get())


@router.post("/api/library/code")
def code():
    profile=active()
    value=secrets.token_hex(6).upper()
    with _lock:
        now=time.monotonic()
        for uid in list(_codes):
            if _codes[uid][1]<now:
                _codes.pop(uid)
        _codes[profile]=(fingerprint(value),now+300,0)
    return {"code":value}


class Pair(BaseModel):
    profile: str = Field(pattern=r"^[a-f0-9]{64}$")
    code: str = Field(pattern=r"^[A-F0-9]{12}$")


@router.post("/pc-sync/link")
def link(pair: Pair):
    with _lock:
        item=_codes.get(pair.profile)
        if not item or item[1]<time.monotonic() or item[2]>=6:
            raise HTTPException(403,"Нужен новый код")
        if not secrets.compare_digest(item[0],fingerprint(pair.code)):
            _codes[pair.profile]=(*item[:2],item[2]+1)
            raise HTTPException(403,"Проверь код")
        del _codes[pair.profile]
    token=secrets.token_urlsafe(32)
    with connection() as conn:
        conn.execute("""INSERT INTO melora.library(profile,credential) VALUES(%s,%s)
            ON CONFLICT(profile) DO UPDATE SET credential=excluded.credential""",
            (pair.profile,fingerprint(token)))
    return {"token":token}


def authorize(conn, profile, token=None):
    item=conn.execute("SELECT credential,revision FROM melora.library WHERE profile=%s FOR UPDATE",
                      (profile,)).fetchone()
    if not item or not item[0] or (token is not None and not secrets.compare_digest(item[0],fingerprint(token))):
        raise HTTPException(403,"Подключи ПК в профиле Telegram")
    return item[1]


def exchange(profile, revision, supplied, token=None):
    # Serialize writers for just this Telegram account. Send no music on idle polls.
    with connection() as conn:
        old=authorize(conn,profile,token)
        if not supplied and revision==old and old:
            return old, None
        if not supplied:
            return "", None
        local=lib.unpack(supplied)
        lib.validate(local)
        if old:
            blob=conn.execute("SELECT state FROM melora.library WHERE profile=%s",(profile,)).fetchone()[0]
            merged=lib.merge(lib.unpack(bytes(blob)),local)
        else:
            merged=lib.merge(lib.empty(),local)
        new=lib.digest(merged)
        payload=lib.pack(merged)
        if old!=new:
            conn.execute("UPDATE melora.library SET revision=%s,state=%s,updated_at=now() WHERE profile=%s",
                         (new,payload,profile))
        return new, payload if new!=lib.digest(local) else None


class Desktop(BaseModel):
    profile: str = Field(pattern=r"^[a-f0-9]{64}$")
    revision: str = Field(default="",max_length=32)
    state: str = Field(default="",max_length=7500000)
    disconnect: bool=False


@router.post("/pc-sync/exchange")
def desktop(data: Desktop, x_melora_device: str=Header(min_length=40,max_length=64)):
    if data.disconnect:
        return stop(data.profile,x_melora_device)
    try:
        rev,blob=exchange(data.profile,data.revision,base64.b64decode(data.state,validate=True),x_melora_device)
        return {"revision":rev,"state":base64.b64encode(blob).decode() if blob else ""}
    except (ValueError,TypeError,KeyError,IndexError,OverflowError,lib.zlib.error,RecursionError):
        raise HTTPException(422,"Некорректная копия библиотеки") from None


def stop(profile,token=None):
    with connection() as conn:
        authorize(conn,profile,token)
        conn.execute("UPDATE melora.library SET credential=NULL WHERE profile=%s",(profile,))
    with _lock:
        _codes.pop(profile,None)
    return {"connected":False}


@router.post("/api/library/stop")
def stop_here():
    return stop(active())


@router.post("/api/library/status")
def status():
    with connection() as conn:
        item=conn.execute("SELECT credential IS NOT NULL FROM melora.library WHERE profile=%s",(active(),)).fetchone()
    return {"connected":bool(item and item[0])}


@router.post("/api/library/sync")
def synchronize():
    profile=active()
    path=tg.path_for(profile)
    with connection() as conn:
        old=authorize(conn,profile)
    local,_=lib.checkpoint(path)
    if old and old==lib.digest(local):
        return {"connected":True,"changed":[],"revision":old}
    revision,payload=exchange(profile,old,lib.pack(local))
    changed=lib.checkpoint(path,lib.unpack(payload))[1] if payload else []
    return {"connected":True,"changed":changed,"revision":revision}
