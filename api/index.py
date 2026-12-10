# -*- coding: utf-8 -*-
"""
ACE — Vercel ASGI entrypoint.

A dependency-free ASGI -> aiohttp bridge for the ACE core. All imports are
defensive: if anything fails to load on the serverless runtime, requests
return a diagnostic JSON payload (with traceback + file listing) instead of
an opaque FUNCTION_INVOCATION_FAILED.
"""

import json
import os
import sys
import traceback

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

os.environ.setdefault("VERCEL", "1")
os.environ.setdefault("ACE_DATA_DIR", "/tmp/ace_data")

_ERRORS = []
ace_app = None
web = None
make_mocked_request = None

try:
    from aiohttp import web  # noqa: F401
    from aiohttp.test_utils import make_mocked_request  # noqa: F401
except Exception:
    _ERRORS.append("aiohttp import failed:\n" + traceback.format_exc())

if not _ERRORS:
    try:
        import app as ace_app  # noqa: E402
    except Exception:
        _ERRORS.append("app import failed:\n" + traceback.format_exc())

_AIOHTTP_APP = None


def _listing():
    try:
        root = sorted(os.listdir(_ROOT))
    except Exception as exc:
        root = ["<cannot list: %s>" % exc]
    info = {"root": _ROOT, "root_files": root}
    for sub in ("api", "templates", "assets"):
        p = os.path.join(_ROOT, sub)
        try:
            info[sub] = sorted(os.listdir(p))[:50]
        except Exception as exc:
            info[sub] = "<missing: %s>" % exc
    return info


class _BodyReader:
    def __init__(self, data: bytes = b""):
        self._data = data or b""
        self._pos = 0

    def set_read_chunk_size(self, n):
        pass

    def at_eof(self):
        return self._pos >= len(self._data)

    def is_eof(self):
        return self.at_eof()

    def exception(self):
        return None

    async def read(self, n=-1):
        if n is None or n < 0:
            n = len(self._data) - self._pos
        chunk = self._data[self._pos:self._pos + n]
        self._pos += len(chunk)
        return chunk

    async def readany(self):
        return await self.read(65536)

    async def readline(self):
        idx = self._data.find(b"\n", self._pos)
        if idx < 0:
            return await self.read()
        return await self.read(idx - self._pos + 1)

    async def readexactly(self, n):
        return await self.read(n)

    def __aiter__(self):
        return self

    async def __anext__(self):
        chunk = await self.read(65536)
        if not chunk:
            raise StopAsyncIteration
        return chunk

    async def iter_any(self):
        while True:
            chunk = await self.read(65536)
            if not chunk:
                break
            yield chunk


def _get_app():
    global _AIOHTTP_APP
    if _ERRORS:
        raise RuntimeError("; ".join(_ERRORS))
    if _AIOHTTP_APP is None:
        _AIOHTTP_APP = ace_app.create_web_app()
    return _AIOHTTP_APP


async def _read_body(receive) -> bytes:
    body = bytearray()
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            break
        chunk = message.get("body", b"")
        if chunk:
            body.extend(chunk)
        if not message.get("more_body", False):
            break
    return bytes(body)


def _headers_to_dict(raw_headers) -> dict:
    out = {}
    for key, value in raw_headers:
        k = key.decode("latin-1") if isinstance(key, (bytes, bytearray)) else str(key)
        v = value.decode("latin-1") if isinstance(value, (bytes, bytearray)) else str(value)
        if k.lower() == "cookie" and k in out:
            out[k] = out[k] + "; " + v
        else:
            out[k] = v
    return out


async def _dispatch(method, path, headers, body):
    aiohttp_app = _get_app()
    request = make_mocked_request(method, path, headers=headers)
    request._payload = _BodyReader(body)
    request._read_bytes = None
    return await aiohttp_app._handle(request)


async def _send_response(response, send):
    status = int(getattr(response, "status", 200))
    headers = []
    for key, value in response.headers.items():
        headers.append((key.encode("latin-1"), str(value).encode("latin-1")))
    try:
        for cookie in response.cookies.values():
            headers.append((b"set-cookie", cookie.OutputString().encode("latin-1")))
    except Exception:
        pass
    body = getattr(response, "body", None)
    if body is None:
        path = getattr(response, "_path", None)
        if path:
            try:
                with open(path, "rb") as fh:
                    body = fh.read()
            except Exception:
                body = b""
        else:
            body = b""
    elif isinstance(body, str):
        body = body.encode("utf-8")
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": bytes(body), "more_body": False})


async def _send_diag(send, detail):
    payload = json.dumps({
        "ok": False,
        "error": "startup_error",
        "python": sys.version,
        "detail": detail,
        "files": _listing(),
    }, ensure_ascii=False, indent=2).encode("utf-8")
    await send({
        "type": "http.response.start",
        "status": 500,
        "headers": [(b"content-type", b"application/json; charset=utf-8")],
    })
    await send({"type": "http.response.body", "body": payload, "more_body": False})


async def app(scope, receive, send):
    if scope.get("type") == "lifespan":
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                try:
                    _get_app()
                    await send({"type": "lifespan.startup.complete"})
                except Exception:
                    await send({"type": "lifespan.startup.failed", "message": "; ".join(_ERRORS) or "startup failed"})
            elif message["type"] == "lifespan.shutdown":
                await send({"type": "lifespan.shutdown.complete"})
                return
        return

    if scope.get("type") != "http":
        return

    if _ERRORS:
        await _send_diag(send, "; ".join(_ERRORS))
        return

    method = scope.get("method", "GET").upper()
    raw_path = scope.get("path", "/") or "/"
    query = scope.get("query_string", b"")
    if isinstance(query, (bytes, bytearray)):
        query = query.decode("latin-1")
    path = raw_path + (("?" + query) if query else "")

    headers = _headers_to_dict(scope.get("headers") or [])
    client = scope.get("client")
    if client and "X-Forwarded-For" not in headers:
        headers["X-Forwarded-For"] = str(client[0])

    body = await _read_body(receive) if method in ("POST", "PUT", "PATCH", "DELETE") else b""

    try:
        response = await _dispatch(method, path, headers, body)
    except web.HTTPException as exc:
        response = exc
    except Exception:
        await _send_diag(send, traceback.format_exc())
        return

    await _send_response(response, send)


handler = app
