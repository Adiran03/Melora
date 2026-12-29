"""Offline: isolated SQLite, fake identities, no bot or deployed database calls."""
import os
import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch, AsyncMock
from fastapi.testclient import TestClient
from cryptography.exceptions import InvalidTag
import community
import encrypted_backup
import telegram_bot as service


class Security(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        cfg=patch.multiple(community,LOCAL=str(self.root/"sample.db"),DATABASE="")
        cfg.start()
        self.addCleanup(cfg.stop)
        community.initialize()
        self.panel=service.PanelAccess(None,"test")
        self.panel.granted=AsyncMock(return_value=False)
        self.bot=service.LoginRequests("example", self.panel)
        service.app.state.bot=self.bot
        service.app.middleware_stack=None
        self.client=TestClient(service.app)
        self.addCleanup(self.client.close)

    def login(self,uid):
        code=self.bot.create()
        self.bot.pending[code["code"]].user={"id":uid,"username":"test"+str(uid)}
        return self.bot.status(code["code"],code["claim"])

    def test_isolation(self):
        a,b=self.login(10001),self.login(10002)
        for obj in (a,b):
            resp=self.client.post("/community/share",json={"token":obj["share"],"seconds":7,"songs":[]})
            self.assertEqual(resp.status_code,200)
        for endpoint,payload in [("songs",{"uid":10002}),("listeners",{}),("withdraw",{"uid":10002})]:
            resp=self.client.post("/community/"+endpoint,json={"token":a["share"],**payload})
            self.assertIn(resp.status_code,(403,422))
        self.assertEqual(self.client.post("/sessions/erase",json={"ticket":a["panel_ticket"]}).status_code,200)
        with community.connection() as run:
            self.assertEqual(run("SELECT uid,seconds FROM listeners").fetchall(),[(10002,7)])
        self.assertEqual(self.client.post("/community/withdraw",json={"token":a["share"]}).status_code,403)
        self.assertEqual(self.client.post("/community/withdraw",json={"token":b["share"]}).status_code,200)

    def test_revoke(self):
        a=self.login(10001)
        other=self.login(10001)
        body={"ticket":a["panel_ticket"]}
        self.panel.granted.return_value=True
        self.assertTrue(self.client.post("/panel/status",json=body).json()["enabled"])
        self.panel.granted.return_value=False
        self.assertFalse(self.client.post("/panel/status",json=body).json()["enabled"])
        self.assertEqual(self.client.post("/sessions/revoke",json=body).status_code,200)
        self.assertEqual(self.client.post("/panel/status",json={"ticket":other["panel_ticket"]}).status_code,403)
        self.assertEqual(self.client.post("/community/withdraw",json={"token":other["share"]}).status_code,403)

    def test_limits(self):
        self.assertEqual(self.client.post("/login",content=b"x"*10000).status_code,413)
        self.assertEqual(self.client.post("/telegram/updates",json={}).status_code,403)
        codes=[self.client.post("/login").status_code for _ in range(7)]
        self.assertIn(200,codes)
        self.assertEqual(codes[-1],429)
        self.assertEqual(self.client.get("/health").status_code,200)

    def test_backup(self):
        self.login(10002)
        path=self.root/"sample.enc"
        key=os.urandom(32)
        encrypted_backup.backup(path,key)
        self.assertNotIn(b"test10002",path.read_bytes())
        self.assertEqual(encrypted_backup.read(path,key)[0][0],10002)
        with self.assertRaises(InvalidTag):
            encrypted_backup.read(path,os.urandom(32))
