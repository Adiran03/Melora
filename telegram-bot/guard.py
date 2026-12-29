"""Limits for the single-process login service. No account data or request bodies logged."""
import asyncio
import ipaddress
import os
import time
from collections import OrderedDict, Counter
from starlette.datastructures import Headers
from starlette.responses import JSONResponse


class TrafficGuard:
    def __init__(self, app):
        self.app = app
        self.buckets = OrderedDict()
        self.busy = Counter()

    def allow(self, key, capacity, per_minute):
        now = time.monotonic()
        tokens, stamp = self.buckets.pop(key, (capacity, now))
        tokens = min(capacity, tokens+(now-stamp)*per_minute/60)
        ok = tokens >= 1
        self.buckets[key] = (tokens-int(ok), now)
        if len(self.buckets) > 8192:
            self.buckets.popitem(last=False)
        return ok

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope["path"]
        headers = Headers(scope=scope)
        peer = (scope.get("client") or ("local",))[0]
        if os.getenv("RENDER_EXTERNAL_URL") and headers.get("x-forwarded-for"):
            try:
                peer = str(ipaddress.ip_address(headers["x-forwarded-for"].rsplit(",",1)[-1].strip()))
            except ValueError:
                pass
        group, burst, rate, parallel = {
            "/login": ("login", 6, 12, 6),
            "/login/status": ("poll", 32, 90, 14),
            "/telegram/updates": ("hook", 90, 1200, 8),
            "/panel/status": ("role", 20, 90, 8),
            "/community/share": ("share", 3, 10, 3),
        }.get(path, ("other", 20, 60, 10))
        async def reject(status):
            reply = JSONResponse({"detail":"Request rejected"},status_code=status,
                                 headers={"Retry-After":"5","Cache-Control":"no-store"})
            await reply(scope,receive,send)
        if (self.busy[group] >= parallel or not self.allow((peer, group),burst,rate)
                or not self.allow(("global",group),max(80,burst*2),max(240,rate*4))):
            return await reject(429)
        cap = 6_000_000 if group=="share" else 512_000 if group=="hook" else 8192
        try:
            if not 0 <= int(headers.get("content-length","0")) <= cap:
                return await reject(413)
        except ValueError:
            return await reject(400)
        self.busy[group] += 1
        try:
            body = bytearray()
            try:
                async with asyncio.timeout(12):
                    while True:
                        msg = await receive()
                        if msg["type"] == "http.disconnect":
                            return
                        if len(body)+len(msg["body"])>cap:
                            return await reject(413)
                        body.extend(msg["body"])
                        if not msg.get("more_body"):
                            break
            except TimeoutError:
                return await reject(408)
            delivered = False
            async def replay():
                nonlocal delivered
                if delivered:
                    return await receive()
                delivered = True
                return {"type":"http.request","body":bytes(body),"more_body":False}
            await self.app(scope,replay,send)
        finally:
            self.busy[group] -= 1
