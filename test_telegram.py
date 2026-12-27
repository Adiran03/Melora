"""Offline integration checks. Run with python -m unittest test_telegram."""
import hashlib
import hmac
import json
import os
import time
import unittest
from unittest.mock import AsyncMock, patch
from urllib.parse import urlencode

os.environ["MELORA_MINI_TOKEN"] = "123456:test-only"
os.environ.pop("RENDER_EXTERNAL_URL", None)

from fastapi.testclient import TestClient
from main import app
import telegram_mini as tg


def signed(uid, age=0):
    fields = {"user": json.dumps({"id":uid, "first_name":"Тест"}), "auth_date":str(int(time.time())-age),
              "signature":"signed-by-telegram", "query_id":"test+xyz"}
    check = "\n".join(f"{k}={fields[k]}" for k in sorted(fields))
    key = hmac.new(b"WebAppData", tg.TOKEN.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(key, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


class Integration(unittest.TestCase):
    def test_start_button(self):
        client = AsyncMock()
        with TestClient(app) as c, patch.object(tg, "bot", client), patch.object(tg, "ORIGIN", "https://example.org"):
            message = {"message": {"chat": {"id": 123, "type": "private"}, "text":"/start mini"}}
            headers = {"X-Telegram-Bot-Api-Secret-Token":tg.SECRET}
            self.assertEqual(c.post(tg.WEBHOOK, headers=headers, json=message).status_code,200)
            client.send_message.assert_awaited_once()
            markup = client.send_message.call_args.kwargs["reply_markup"]
            self.assertEqual(markup.inline_keyboard[0][0].web_app.url, "https://example.org/")
            message["message"]["chat"]["type"] = "group"
            c.post(tg.WEBHOOK, headers=headers, json=message)
            client.send_message.assert_awaited_once()

    def test_isolation(self):
        with TestClient(app) as c:
            def login(uid, copy=""):
                response = c.post("/api/telegram/session", json={"initData":signed(uid),"copy":copy})
                self.assertEqual(response.status_code,200,response.text[:60])
                return {"x-melora-session":response.json()["session"]}

            self.assertEqual(c.get("/api/likes").status_code,401)
            self.assertEqual(c.get("/api/stream?id=fake").status_code,401)
            self.assertEqual(c.post(tg.WEBHOOK,json={}).status_code,403)
            for raw in [signed(2)+"x",signed(2,4000),signed(2)+"&user=bad"]:
                self.assertEqual(c.post("/api/telegram/session",json={"initData":raw}).status_code,401)
            a,b = login(11),login(12)
            profile = c.get("/api/accounts",headers=a).json()
            self.assertFalse(profile["panel"])
            self.assertEqual(c.post("/api/accounts/community/learning",headers={**a,"x-melora-profile":profile["active"]}).status_code,403)
            self.assertEqual(c.get("/api/likes",headers={**b,"x-melora-profile":profile["active"]}).status_code,403)
            track = dict(video_id="q:Somebody - Test",artist="Somebody",title="Test")
            self.assertTrue(c.post("/api/likes/toggle",json=track,headers=a).json()["liked"])
            self.assertEqual(c.post("/api/playlists",json={"name":"Test"},headers=a).status_code,200)
            self.assertEqual(c.get("/api/likes",headers=b).json()["tracks"],[])
            self.assertEqual(c.get("/api/playlists",headers=b).json()["playlists"],[])
            token=tg.db.profile_database.set(tg.path_for(profile["active"]))
            try:
                tg.db.save_wave_neighbors({track["video_id"]:[["Peer","Similar song",15]]})
            finally:
                tg.db.profile_database.reset(token)
            backup = c.get("/api/telegram/save",headers=a).json()["copy"]
            self.assertEqual(c.post("/api/telegram/session",json={"initData":signed(18),"copy":backup}).status_code,409)
            tg.ready.clear()
            tg.root = tg.root / "cold"
            a = login(11,backup)
            token=tg.db.profile_database.set(tg.path_for(profile["active"]))
            try:
                self.assertEqual(tg.db.wave_neighbors()[track["video_id"]],[["Peer","Similar song",15]])
            finally:
                tg.db.profile_database.reset(token)
            self.assertEqual(c.get("/api/likes",headers=a).json()["tracks"][0]["title"],"Test")
            self.assertEqual(c.get("/api/playlists",headers=a).json()["playlists"][0]["name"],"Test")
