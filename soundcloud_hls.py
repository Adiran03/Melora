"""Serve public SoundCloud HLS via same-origin, bounded CDN requests."""
from collections import OrderedDict
from concurrent.futures import Future, TimeoutError, ThreadPoolExecutor
from io import BytesIO
from http.client import HTTPException as TransportError
import re
import secrets
from threading import Lock, BoundedSemaphore
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from fastapi import APIRouter, HTTPException, Request as APIRequest, Response

import soundcloud_parser

router = APIRouter(prefix="/api/soundcloud/hls")
_segments = OrderedDict()
_ready = OrderedDict()
_inflight = {}
# Small, short-lived playback buffers only. No signed links or media on disk.
_WARM_TTL = 240
_WARM_BYTES = 6 * 1024 * 1024
_warm = OrderedDict()
_lock = Lock()
_MANIFEST_LIMIT = 1024 * 1024
_SEGMENT_LIMIT = 8 * 1024 * 1024
_TTL = 1800
_buffer_slots = BoundedSemaphore(2)
_chunk_pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="mobile-buffer")
_file_limit = 10*1024*1024


def _pack_audio(data):
    """Repackage clear AAC/MP3 without re-encoding. No filesystem/network inputs."""
    import av
    mime = "audio/mp4" if data[4:8] == b"ftyp" else "audio/mpeg"
    output = BytesIO()
    with av.open(BytesIO(data), mode="r", format="mov" if mime=="audio/mp4" else "mp3",
                 options={"protocol_whitelist":"pipe","enable_drefs":"0"}) as source:
        stream = source.streams.audio[0]
        codec = stream.codec_context.name
        if codec not in ("aac","mp3","mp3float"):
            raise ValueError("Unsupported audio")
        kind = "mp4" if codec=="aac" else "mp3"
        with av.open(output, mode="w", format=kind) as dest:
            target = dest.add_stream_from_template(stream)
            count = 0
            for packet in source.demux(stream):
                if packet.dts is None:
                    continue
                packet.stream = target
                dest.mux(packet)
                count += 1
                if output.tell() > _file_limit:
                    raise ValueError("Buffer limit")
    if count < 10 or output.tell() > _file_limit:
        raise ValueError("Incomplete audio")
    return output.getvalue(), "audio/mp4" if kind=="mp4" else "audio/mpeg"


def _buffer_part(ref):
    with _lock:
        entry = _segments.get(ref)
    if not entry or entry[1] <= monotonic():
        raise ValueError("Expired part")
    chunk = _fetch(entry[0])
    if chunk.status_code != 200 or chunk.body.startswith(b"#EXTM3U"):
        raise ValueError("Incomplete part")
    return chunk.body


def _collect_audio(playlist):
    # Keep one small window of requests. Only use IDs from the server's own
    # validated playlist, never a caller-provided URL or playlist.
    text = playlist.body.decode()
    if "#EXT-X-ENDLIST" not in text or any(tag in text for tag in
            ("#EXT-X-BYTERANGE", "#EXT-X-STREAM-INF", "#EXT-X-DISCONTINUITY", "#EXT-X-KEY")):
        raise ValueError("Use native player")
    refs = re.findall(r'/api/soundcloud/hls/part/([A-Za-z0-9_-]+)', text)
    if not 1 <= len(refs) <= 64 or text.count("#EXT-X-MAP:") > 1:
        raise ValueError("Use native player")
    deadline = monotonic()+14
    data = bytearray()
    for i in range(0,len(refs),3):
        if monotonic() >= deadline:
            raise TimeoutError()
        batch = [_chunk_pool.submit(_buffer_part,ref) for ref in refs[i:i+3]]
        for job in batch:
            part = job.result(timeout=max(0,deadline-monotonic()))
            if len(data)+len(part) > _file_limit:
                raise ValueError("Buffer limit")
            data.extend(part)
    return _pack_audio(data)


def playback_buffer(track_id, duration):
    if not _buffer_slots.acquire(blocking=False):
        raise HTTPException(503)
    try:
        playlist = prepare(track_id)
        if not playlist:
            raise HTTPException(404)
        seconds = sum(map(float,re.findall(rb"#EXTINF:(\d+(?:\.\d+)?)",playlist.body)))
        if not 1 < seconds <= 420 or (duration and abs(seconds-duration)>max(6,duration*.04)):
            raise HTTPException(404)
        data, mime = _collect_audio(playlist)
        return Response(data,media_type=mime,headers={"Cache-Control":"private, no-store"})
    except (IndexError, ValueError, OSError, TransportError, TimeoutError, RuntimeError) as error:
        raise HTTPException(502,"Попробуй потоковое воспроизведение") from error
    finally:
        _buffer_slots.release()


def _is_cdn(url):
    if not soundcloud_parser.cdn_url(url):
        return False
    try:
        parts = urlsplit(url)
        return ((parts.hostname.endswith(".sndcdn.com") or parts.hostname == soundcloud_parser.PLAYBACK_HOST)
                and parts.port in (None, 443)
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


def _segment_slice(chunk, byte_range):
    if not byte_range or chunk.status_code != 200:
        return chunk
    size = len(chunk.body)
    m = re.fullmatch(r"bytes=(\d{0,18})-(\d{0,18})",byte_range)
    if not m or not any(m.groups()):
        raise HTTPException(416)
    start = int(m[1]) if m[1] else max(0,size-int(m[2]))
    end = min(size-1,int(m[2])) if m[1] and m[2] else size-1
    if start>end:
        raise HTTPException(416,headers={"Content-Range":f"bytes */{size}"})
    return Response(chunk.body[start:end+1],status_code=206,media_type=chunk.media_type,
                    headers={"Content-Range":f"bytes {start}-{end}/{size}", "Accept-Ranges":"bytes"})


def _fetch(url, *, manifest=False, byte_range=""):
    if not _is_cdn(url):
        raise ValueError("Unexpected SoundCloud CDN URL")
    if not manifest:
        with _lock:
            cached = _warm.get(url)
            if cached and cached[0] > monotonic():
                return _segment_slice(cached[1], byte_range)
    headers = {"Range": byte_range} if byte_range else {}
    with _http.open(Request(url, headers=headers), timeout=4) as remote:
        data = remote.read(_MANIFEST_LIMIT + 1 if manifest else _SEGMENT_LIMIT + 1)
        if manifest or data.startswith(b"#EXTM3U"):
            if len(data) > _MANIFEST_LIMIT:
                raise ValueError("HLS playlist too large")
            return Response(_rewrite(data.decode("utf-8-sig"), remote.geturl()),
                            media_type="application/vnd.apple.mpegurl",
                            headers={"Cache-Control": "no-store"})
        if not data or data.lstrip().lower().startswith((b"<", b"{")):
            raise ValueError("Invalid HLS audio data")
        if len(data) > _SEGMENT_LIMIT:
            raise ValueError("HLS segment too large")
        content_type = remote.headers.get_content_type()
        if not (content_type.startswith("audio/") or content_type in {
            "video/mp2t", "video/mp4", "application/octet-stream", "application/mp4", "binary/octet-stream"
        }):
            raise ValueError("Invalid HLS audio segment")
        if len(data)>=8 and data[4:8] in (b"ftyp", b"styp", b"moof", b"sidx"):
            content_type = "audio/mp4"
        elif data.startswith(b"ID3"):
            content_type = "audio/mpeg"
        response_headers = {"Cache-Control": "no-store","Accept-Ranges":"bytes"}
        if remote.status == 206 and remote.headers.get("Content-Range"):
            response_headers["Content-Range"] = remote.headers["Content-Range"]
        return _segment_slice(Response(data, status_code=remote.status, media_type=content_type,
                                       headers=response_headers), byte_range)


def _warm_start(response):
    text = response.body.decode("utf-8")
    # SC serves fragmented MP4 (init + media) or plain MP3. A byterange
    # manifest is left to the player, which supplies the exact offset.
    if "#EXT-X-BYTERANGE" in text or "#EXT-X-STREAM-INF" in text:
        return False
    if "#EXT-X-MAP:" in text and not re.search(r'^#EXT-X-MAP:URI="/api/soundcloud/hls/part/', text, re.M):
        raise ValueError("Invalid HLS init segment")
    parts = re.findall(r'/api/soundcloud/hls/part/([A-Za-z0-9_-]+)', text)
    if len(parts) < (2 if "#EXT-X-MAP:" in text else 1) or "#EXTINF:" not in text:
        raise ValueError("Missing media")
    for ref in parts[:2 if "#EXT-X-MAP:" in text else 1]:
        with _lock:
            item = _segments.get(ref)
        if not item:
            raise ValueError("Expired segment")
        url = item[0]
        chunk = _fetch(url)
        if len(chunk.body) < 16 or chunk.body.startswith(b"#EXTM3U"):
            raise ValueError("Missing audio")
        with _lock:
            _warm[url] = (monotonic() + _WARM_TTL, chunk)
            while _warm and sum(len(entry[1].body) for entry in _warm.values()) > _WARM_BYTES:
                _warm.popitem(last=False)
    return True


def prepare(track_id, *, playback=False, refresh=False):
    """Reuse the same manifest and first segment for preflight and the real player."""
    if not soundcloud_parser.TRACK_ID.fullmatch(track_id):
        return None
    with _lock:
        item = _ready.get(track_id)
        if item and not refresh and item[0] > monotonic() and (playback or item[2]):
            return item[1]
        job = _inflight.get(track_id)
        owner = job is None
        if owner:
            job = _inflight[track_id] = Future()
    if not owner:
        try:
            response, warmed = job.result(timeout=14)
            return response if playback or warmed else None
        except TimeoutError:
            return None
    result, warmed = None, False
    try:
        for url in soundcloud_parser.stream_urls(track_id, hls=True)[:3]:
            try:
                response = _fetch(url, manifest=True)
                warmed = _warm_start(response)
                result = response
                break
            except (OSError, ValueError, TransportError):
                continue
        return result if playback or warmed else None
    finally:
        with _lock:
            if result is not None:
                _ready[track_id] = (monotonic() + _WARM_TTL, result, warmed)
                _ready.move_to_end(track_id)
                while len(_ready) > 24:
                    _ready.popitem(last=False)
            _inflight.pop(track_id, None)
        job.set_result((result, warmed))


def for_player(result, request):
    # Native HLS cannot set our X-Melora-Session header. Scope each segment to
    # this player's media key, without changing the shared, cached manifest.
    key = getattr(request.state, "audio_key", "")
    if not key or result.media_type != "application/vnd.apple.mpegurl":
        return result
    text = re.sub(r'(/api/soundcloud/hls/part/[A-Za-z0-9_-]+)', r'\1?media=' + key, result.body.decode())
    return Response(text, media_type=result.media_type, headers={"Cache-Control":"private, no-store"})


@router.api_route("/playlist.m3u8", methods=["GET","HEAD"])
@router.api_route("/playlist", methods=["GET","HEAD"])
def playlist(request: APIRequest, id: str = "", refresh: bool = False):
    match = re.fullmatch(r"sc_track_([0-9]{1,20})", id)
    if not match:
        raise HTTPException(400, "Некорректный трек SoundCloud")
    result = prepare(match[1], playback=True, refresh=refresh)
    if result is not None:
        return for_player(result, request)
    raise HTTPException(502, "Поток SoundCloud недоступен")


@router.api_route("/part/{ref}", methods=["GET","HEAD"])
def part(ref: str, request: APIRequest):
    with _lock:
        item = _segments.get(ref)
    if not item or item[1] <= monotonic():
        raise HTTPException(404, "Ссылка на аудио устарела")
    byte_range = request.headers.get("range", "")
    if byte_range and not re.fullmatch(r"bytes=(?:\d{1,18}-\d{0,18}|-\d{1,18})", byte_range):
        raise HTTPException(416, "Неподдерживаемый диапазон")
    try:
        return for_player(_fetch(item[0], byte_range=byte_range), request)
    except HTTPError as error:
        if error.code == 416:
            raise HTTPException(416, "Диапазон вышел за пределы аудио") from None
        raise HTTPException(502, "Аудио SoundCloud недоступно") from None
    except (OSError, ValueError, TransportError):
        raise HTTPException(502, "Аудио SoundCloud недоступно") from None
