"""Two devices, signed Mini App login, owner-only pairing and retry invariants."""
import base64
import sqlite3
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient

import database as db
import library_sync as lib
from test_telegram import signed,app,tg
import sync_gateway as gateway


@contextmanager
def local(path):
    token=db.profile_database.set(path)
    try:
        yield
    finally:
        db.profile_database.reset(token)


class Store:
    def __init__(self):
        self.conn=sqlite3.connect(":memory:",check_same_thread=False)
        self.conn.execute("""CREATE TABLE library(profile TEXT PRIMARY KEY, credential TEXT,
            revision TEXT NOT NULL DEFAULT '', state BLOB, updated_at TEXT)""")

    @contextmanager
    def open(self):
        with self.conn:
            yield self

    def execute(self,sql,params):
        return self.conn.execute(sql.replace('melora.', '').replace('%s','?').replace(' FOR UPDATE','')
                                 .replace('now()','CURRENT_TIMESTAMP'),params)


def track(name):
    return dict(video_id="v"+name,artist="Someone",title=name,duration="2:10",thumbnail="")


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.pc=Path(self.temp.name)/"pc.db"
        self.phone=Path(self.temp.name)/"mobile.db"
        for path in [self.pc,self.phone]:
            db.init_db(path)

    def sync(self):
        a,b=[lib.checkpoint(p)[0] for p in (self.pc,self.phone)]
        merged=lib.merge(a,b)
        lib.validate(merged)
        self.assertEqual(merged,lib.merge(b,a))
        for path in [self.pc,self.phone]:
            lib.checkpoint(path,merged)
            self.assertEqual(lib.checkpoint(path)[0],merged)

    def test_batched_likes_keep_order_after_serialization(self):
        names = ["Late", "Early", "Another", "Song"]
        with local(self.phone):
            for name in names:
                db.toggle_like(track(name))
            with db.get_conn() as c:
                c.execute("UPDATE likes SET liked_at='2025-01-01 01:01:01'")
        doc, _ = lib.checkpoint(self.phone)
        lib.checkpoint(self.pc, lib.unpack(lib.pack(doc)))
        with local(self.pc):
            self.assertEqual([row["title"] for row in db.get_likes()], names[::-1])

    def test_wave_reactions_during_sync(self):
        song = track("Concurrent")
        capture = lib.capture
        writes = []

        def listen(c):
            snapshot = capture(c)
            if not writes:
                with local(self.phone):
                    db.record_wave_play(song)
                    db.record_feedback(song["artist"], song["title"], "wave", True)
                    db.add_listening_time(9000, song, True)
                writes.append(True)
            return snapshot

        with patch.object(lib, "capture", side_effect=listen) as scan:
            doc, _ = lib.checkpoint(self.phone)
            self.assertGreaterEqual(scan.call_count, 2)
        self.assertEqual(doc, lib.checkpoint(self.phone)[0])
        self.sync()
        for path in (self.phone, self.pc):
            with local(path):
                self.assertEqual(len(db.wave_feedback()), 1)
                self.assertEqual(db.profile_stats(path)["seconds"], 9)
                self.assertIn(song["title"], [r["title"] for r in db.recently_played_tracks()])

    def test_merge_and_retry(self):
        for i,path in enumerate([self.pc,self.phone]):
            with local(path):
                db.toggle_like(track("Shared"))
                db.toggle_like(track(str(i)))
                pid=db.create_playlist("List "+str(i))["id"]
                db.add_track_to_playlist(pid,track(str(i)))
                db.record_play(track("Shared"))
                db.add_listening_time(9000,track("Shared"),bool(i))
                db.record_wave_play(track(str(i)))
                db.record_feedback("Someone",str(i),"wave",bool(i))
                db.sonic_save(track(str(i)),{"offsets":[12]})
        for i in range(3):
            self.sync()
        for path in [self.pc,self.phone]:
            with local(path):
                self.assertEqual(len(db.get_likes()),3)
                self.assertEqual(db.profile_stats(path)["seconds"],18)
                self.assertEqual(len(db.wave_feedback()),2)
                self.assertEqual(len(db.get_playlists()),2)
                for playlist in db.get_playlists():
                    self.assertEqual(db.get_playlist_tracks(playlist["id"])[0]["title"],playlist["name"][-1])
                with db.get_conn() as c:
                    self.assertEqual(tuple(c.execute("SELECT direct_ms,wave_ms FROM listening_tracks").fetchone()),(9000,9000))
                    self.assertEqual(c.execute("SELECT play_count FROM taste_history").fetchone()[0],2)
                    self.assertEqual(db.sonic_count(c),2)
                self.assertTrue(db.get_taste_seeds())
        with local(self.phone):
            db.toggle_like(track("Shared"))
            db.add_dislike(track("1"))
            db.delete_playlist(1)
            db.add_listening_time(1000,track("Shared"),False)
            db.set_learning(self.phone,"Someone","0",False)
        with local(self.pc):
            db.add_listening_time(3000,track("Shared"),True)
            db.remove_track_from_playlist(1,"v0")
        self.sync()
        self.sync()
        with local(self.pc):
            self.assertEqual(db.get_liked_ids(),{"v0"})
            self.assertEqual(db.profile_stats(self.pc)["seconds"],22)
            self.assertEqual(db.get_playlists()[0]["track_count"],0)
            self.assertEqual(len(db.get_playlists()),1)
            self.assertEqual(len(db.wave_feedback()),1)
            self.assertTrue("v1" in db.get_dislike_filters()["ids"])

    def test_pairing(self):
        store=Store()
        self.addCleanup(store.conn.close)
        with patch.object(gateway,"connection",store.open), TestClient(app) as c:
            uid=715
            profile=tg.profile_key({"id":uid})
            login=c.post("/api/telegram/session",json={"initData":signed(uid)}).json()
            header={"X-Melora-Session":login["session"]}
            code=c.post("/api/library/code",json={},headers=header).json()["code"]
            self.assertEqual(c.post("/pc-sync/link",json={"profile":"f"*64,"code":code}).status_code,403)
            pair={"profile":profile,"code":code}
            token=c.post("/pc-sync/link",json=pair).json()["token"]
            self.assertEqual(c.post("/pc-sync/link",json=pair).status_code,403)
            self.assertFalse(c.post("/api/library/code",json={}).is_success)
            auth={"X-Melora-Device": token}
            self.assertEqual(c.post("/pc-sync/exchange",json={"profile":"f"*64},headers=auth).status_code,403)
            with local(self.pc):
                db.toggle_like(track("Desktop"))
            data={"profile":profile,"state":base64.b64encode(lib.pack(lib.checkpoint(self.pc)[0])).decode()}
            c.post("/api/likes/toggle",json=track("Telegram"),headers=header)
            self.assertTrue(c.post("/pc-sync/exchange",json=data,headers=auth).is_success)
            self.assertTrue(c.post("/api/library/sync",json={},headers=header).is_success)
            self.assertEqual(len(c.get("/api/likes",headers=header).json()["tracks"]),2)
            remote=c.post("/pc-sync/exchange",json=data,headers=auth).json()
            lib.checkpoint(self.pc,lib.unpack(base64.b64decode(remote["state"])))
            self.assertEqual(lib.digest(lib.checkpoint(self.pc)[0]),remote["revision"])
            self.assertEqual(db.profile_stats(self.pc)["likes"],2)
            c.post("/api/library/stop",json={},headers=header)
            self.assertEqual(c.post("/pc-sync/exchange",json=data,headers=auth).status_code,403)
