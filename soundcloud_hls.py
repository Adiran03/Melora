"""Serve public SoundCloud HLS via same-origin, bounded CDN requests."""
from collections import OrderedDict
import re
import secrets
from threading import Lock
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from fastapi import APIRouter, HTTPException, Request as APIRequest, Response

import soundcloud_parser

router = APIRouter(prefix="/api/soundcloud/hls")
_segments = OrderedDict()
_lock = Lock()
_MANIFEST_LIMIT = 1024 * 1024
_SEGMENT_LIMIT = 8 * 1024 * 1024
_TTL = 1800


def _is_cdn(url):
    if not soundcloud_parser.cdn_url(url):
        return False
    try:
        parts = urlsplit(url)
        return (parts.hostname.endswith(".sndcdn.com") and parts.port in (None, 443)
                and not parts.fragment and len(url) <= 8192)
    except ValueError:
        return False


class CDNRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, message, headers, new_url):
        if not _is_cdn(new_url):
            raise URLError("Unexpected SoundCloud CDN redirect")
        return super().redirect_request(req, fp, code, message, headers, new_url)


_http = build_opener(CDNRedirects())


def _register(url):
    if not _is_cdn(url):
        raise ValueError("Unexpected SoundCloud CDN URL")
    ref = secrets.token_urlsafe(16)
    with _lock:
        now = monotonic()
        while _segments:
            _, expires = next(iter(_segments.values()))
            if len(_segments) < 8192 and expires > now:
                break
            _segments.popitem(last=False)
        _segments[ref] = (url, now + _TTL)
    return "/api/soundcloud/hls/part/" + ref


def _rewrite(text, base):
    lines = text.splitlines()
    if not lines or lines[0].strip() != "#EXTM3U":
        raise ValueError("Invalid HLS playlist")
    result = []
    for line in lines:
        if line.startswith(("#EXT-X-KEY:", "#EXT-X-SESSION-KEY:")) and line.split(":", 1)[1] != "METHOD=NONE":
            raise ValueError("Protected HLS playlist")
        if line.startswith("#"):
            line = re.sub(r'\bURI="([^"]+)"', lambda m: 'URI="' + _register(urljoin(base, m[1])) + '"', line)
        elif line.strip():
            line = _register(urljoin(base, line.strip()))
        result.append(line)
    return "\n".join(result) + "\n"


def _fetch(url, *, manifest=False, byte_range=""):
    if not _is_cdn(url):
        raise ValueError("Unexpected SoundCloud CDN URL")
    headers = {"Range": byte_range} if byte_range else {}
    with _http.open(Request(url, headers=headers), timeout=7) as remote:
        data = remote.read(_MANIFEST_LIMIT + 1 if manifest else _SEGMENT_LIMIT + 1)
        if manifest or data.startswith(b"#EXTM3U"):
            if len(data) > _MANIFEST_LIMIT:
                raise ValueError("HLS playlist too large")
            return Response(_rewrite(data.decode("utf-8-sig"), remote.geturl()),
                            media_type="application/vnd.apple.mpegurl",
                            headers={"Cache-Control": "no-store"})
        if len(data) > _SEGMENT_LIMIT:
            raise ValueError("HLS segment too large")
        content_type = remote.headers.get_content_type()
        if not (content_type.startswith("audio/") or content_type in {
            "video/mp2t", "video/mp4", "application/octet-stream", "application/mp4", "binary/octet-stream"
        }):
            raise ValueError("Invalid HLS audio segment")
        response_headers = {"Cache-Control": "no-store"}
        if remote.status == 206 and remote.headers.get("Content-Range"):
            response_headers["Content-Range"] = remote.headers["Content-Range"]
        return Response(data, status_code=remote.status, media_type=content_type, headers=response_headers)


@router.get("/playlist")
def playlist(id: str = ""):
    match = re.fullmatch(r"sc_track_([0-9]{1,20})", id)
    if not match:
        raise HTTPException(400, "Некорректный трек SoundCloud")
    for url in soundcloud_parser.stream_urls(match[1], hls=True)[:3]:
        try:
            return _fetch(url, manifest=True)
        except (OSError, ValueError):
            continue
    raise HTTPException(502, "Поток SoundCloud недоступен")


@router.get("/part/{ref}")
def part(ref: str, request: APIRequest):
    with _lock:
        item = _segments.get(ref)
    if not item or item[1] <= monotonic():
        raise HTTPException(404, "Ссылка на аудио устарела")
    byte_range = request.headers.get("range", "")
    if byte_range and not re.fullmatch(r"bytes=\d{1,18}-\d{0,18}", byte_range):
        raise HTTPException(416, "Неподдерживаемый диапазон")
    try:
        return _fetch(item[0], byte_range=byte_range)
    except HTTPError as error:
        if error.code == 416:
            raise HTTPException(416, "Диапазон вышел за пределы аудио") from None
        raise HTTPException(502, "Аудио SoundCloud недоступно") from None
    except (OSError, ValueError):
        raise HTTPException(502, "Аудио SoundCloud недоступно") from None
