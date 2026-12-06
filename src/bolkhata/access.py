"""Shared-secret gate for the deployed prototype (not user accounts: see the README limits).
If BOLKHATA_ACCESS_KEY is unset (local dev) everything is open. When set, every HTTP and WebSocket request needs the key
either as ?key=... (first visit, which sets a cookie) or as the `bk` cookie. This exists so a public URL cannot be used
to spend Gemini credits or reset the demo data."""
import hmac
from http.cookies import SimpleCookie
from urllib.parse import parse_qs, parse_qsl, urlencode


class AccessKey:
    def __init__(self, app, key=None):
        self.app, self.key = app, key

    def _ok(self, given):
        return bool(given) and hmac.compare_digest(given.encode(), self.key.encode())

    async def __call__(self, scope, receive, send):
        if not self.key or scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        headers = dict(scope.get("headers") or [])
        jar = SimpleCookie(headers.get(b"cookie", b"").decode())
        cookie_ok = "bk" in jar and self._ok(jar["bk"].value)
        qkey = (parse_qs(scope.get("query_string", b"").decode()).get("key") or [""])[0]
        query_ok = self._ok(qkey)
        if not (cookie_ok or query_ok):
            if scope["type"] == "websocket":
                await receive()  # consume the connect event
                return await send({"type": "websocket.close", "code": 1008})
            await send({"type": "http.response.start", "status": 401,
                        "headers": [(b"content-type", b"text/plain; charset=utf-8")]})
            return await send({"type": "http.response.body", "body": b"access key required: open the link with ?key=..."})
        if query_ok and scope["type"] == "http" and scope.get("method") == "GET" and not scope["path"].startswith("/api"):
            # Page visit with ?key=: set the cookie and redirect to the same URL without the key, so the key never
            # stays in the address bar (screen recordings, screenshots, shared links).
            rest = [(k, v) for k, v in parse_qsl(scope.get("query_string", b"").decode()) if k != "key"]
            loc = scope["path"] + ("?" + urlencode(rest) if rest else "")
            await send({"type": "http.response.start", "status": 302, "headers": [
                (b"location", loc.encode()),
                (b"set-cookie", f"bk={self.key}; Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age=86400".encode())]})
            return await send({"type": "http.response.body", "body": b""})
        if query_ok and not cookie_ok and scope["type"] == "http":
            async def send_with_cookie(msg):
                if msg["type"] == "http.response.start":
                    msg = {**msg, "headers": list(msg.get("headers", [])) + [
                        (b"set-cookie", f"bk={self.key}; Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age=86400".encode())]}
                await send(msg)
            return await self.app(scope, receive, send_with_cookie)
        return await self.app(scope, receive, send)
