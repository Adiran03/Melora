"""Read public SoundCloud metadata and resolve playable HTTP audio on demand."""
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from itertools import islice
import logging
import re
from threading import RLock, local
from time import monotonic
from urllib.parse import urlsplit

log = logging.getLogger(__name__)
TRACK_ID = re.compile(r"[0-9]{1,20}")
SLUG = re.compile(r"[A-Za-z0-9_-]{1,100}")
PUBLIC_HOSTS = {"soundcloud.com", "www.soundcloud.com", "m.soundcloud.com"}
PLAYBACK_HOST = "playback.media-streaming.soundcloud.cloud"
AUDIO_HOSTS = {"sndcdn.com", "soundcloud.com"}

# Keep stalled or cancelled searches away from the player and the other catalogues.
_catalog_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="soundcloud-catalog")
_match_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="soundcloud-match")
_stream_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="soundcloud-stream")
_state_lock = RLock()
_downloaders = local()
_inflight = {}
_catalog_cache = OrderedDict()


class QuietLogger:
    def debug(self, message):
        pass

    warning = error = debug


def public_url(value):
    """Validate a public profile, track or playlist URL and discard tracking parameters."""
    if not isinstance(value, str) or len(value) > 400:
        return ""
    try:
        parts = urlsplit(value)
        if parts.scheme != "https" or parts.netloc.lower() not in PUBLIC_HOSTS:
            return ""
    except ValueError:
        return ""
    segments = parts.path.strip("/").split("/")
    if not all(SLUG.fullmatch(segment) for segment in segments):
        return ""
    if len(segments) in (1, 2) or (len(segments) == 3 and segments[1] == "sets"):
        return "https://soundcloud.com/" + "/".join(segments)
    return ""


def cdn_url(value):
    try:
        parts = urlsplit(value)
        host = parts.hostname or ""
        if parts.scheme == "https" and not parts.username and not parts.password and (
            host == PLAYBACK_HOST or host in AUDIO_HOSTS or any(host.endswith("." + suffix) for suffix in AUDIO_HOSTS)
        ):
            return value
    except (TypeError, ValueError):
        pass
    return ""


def _downloader(mode):
    # Each worker owns its downloader and can reuse the extractor and HTTP connections.
    if not hasattr(_downloaders, "sessions"):
        _downloaders.sessions = {}
    if mode not in _downloaders.sessions:
        # Import on a SoundCloud worker, not during startup of every player.
        from yt_dlp import YoutubeDL
        from yt_dlp.extractor.soundcloud import (
            SoundcloudIE, SoundcloudSearchIE, SoundcloudUserIE, SoundcloudSetIE,
            SoundcloudPlaylistIE, SoundcloudUserPermalinkIE, SoundcloudRelatedIE,
            SoundcloudTrackStationIE,
        )
        options = {
            "quiet": True,
            "logger": QuietLogger(),
            "extract_flat": mode == "metadata",
            "skip_download": True,
            "ignore_no_formats_error": True,
            "socket_timeout": 4,
            "extractor_retries": 0,
            "retries": 0,
            "usenetrc": False,
            "extractor_args": {"soundcloud": {"formats": (
                {
                    "track": ["http_aac", "http_opus", "http_mp3"],
                    "hls": ["hls_aac", "hls_mp3"],
                }.get(mode, ["none"])
            )}},
        }
        downloader = YoutubeDL(options, auto_init=False)
        for extractor in (SoundcloudSearchIE, SoundcloudSetIE, SoundcloudUserIE,
                          SoundcloudPlaylistIE, SoundcloudUserPermalinkIE, SoundcloudRelatedIE,
                          SoundcloudTrackStationIE, SoundcloudIE):
            downloader.add_info_extractor(extractor())
        _downloaders.sessions[mode] = downloader
    return _downloaders.sessions[mode]


def _extract(target, mode, consume):
    from yt_dlp.networking.exceptions import HTTPError, TransportError
    from yt_dlp.utils import DownloadError, YoutubeDLError

    for attempt in range(2):
        try:
            downloader = _downloader(mode)
            data = downloader.extract_info(target, download=False, process=False)
            return consume(data) if isinstance(data, dict) else None
        except DownloadError as error:
            source = error.exc_info[1] if error.exc_info else error
            cause = getattr(source, "cause", None)
            transient = isinstance(cause, (TransportError, TimeoutError)) or (
                isinstance(cause, HTTPError) and cause.status in (502, 503, 504)
            )
            if attempt == 0 and transient:
                continue
            log.debug("SoundCloud request failed (%s)", type(cause or source).__name__)
            return None
        except (YoutubeDLError, OSError, ValueError, TypeError, KeyError, AttributeError) as error:
            log.debug("SoundCloud request failed (%s)", type(error).__name__)
            return None


def _finish(key, cache, job):
    with _state_lock:
        _inflight.pop(key, None)
        if cache and not job.cancelled() and job.exception() is None:
            value = job.result()
            # A brief pause on failures avoids repeatedly hitting the source during an outage.
            _catalog_cache[key] = (monotonic() + (300 if value else 5), value)
            _catalog_cache.move_to_end(key)
            if len(_catalog_cache) > 48:
                _catalog_cache.popitem(last=False)


def _run(pool, key, function, timeout, *, cache=False):
    key = (pool, key)
    with _state_lock:
        if cached := _catalog_cache.get(key):
            expires, value = cached
            if expires > monotonic():
                _catalog_cache.move_to_end(key)
                return value
            del _catalog_cache[key]
        job = _inflight.get(key)
        if job is None:
            limit = 5 if pool in (_match_pool, _stream_pool) else 2
            if sum(item[0] is pool for item in _inflight) >= limit:
                return None
            try:
                job = pool.submit(function)
            except RuntimeError:
                return None
            _inflight[key] = job
            job.add_done_callback(lambda future: _finish(key, cache, future))
    try:
        return job.result(timeout=timeout)
    except TimeoutError:
        return None


def _metadata_rows(data, limit, offset=0):
    rows = (data.get("entries") or ()) if "entries" in data else (data,)
    # Avoid retaining formats, headers, extractor objects and all thumbnail sizes.
    result = []
    for row in islice(rows, offset, offset + limit):
        if not isinstance(row, dict):
            continue
        item = {key: row[key] for key in ("id", "url", "webpage_url", "artist", "artists",
                "title", "uploader", "duration", "thumbnail") if key in row}
        if not item.get("thumbnail"):
            item["thumbnail"] = next((t["url"] for t in reversed(row.get("thumbnails") or [])
                                      if isinstance(t, dict) and t.get("url")), "")
        result.append(item)
    return result


def search_tracks(query, limit=10, *, playback=False):
    query = query.strip()
    if not query:
        return []
    target = public_url(query)
    if not target:
        # A pasted URL belongs to an extractor only after public URL validation.
        if "://" in query:
            return []
        target = f"scsearch{limit}:{query[:160]}"
    if target.startswith("https://") and target.count("/") == 3:
        target += "/tracks"
    return _run(_match_pool if playback else _catalog_pool, (target.casefold(), limit),
                lambda: _extract(target, "metadata", lambda data: _metadata_rows(data, limit)),
                timeout=26, cache=True) or []


def artist_tracks(slug, limit=18, offset=0):
    if not SLUG.fullmatch(slug):
        return "", []
    return _run(
        _catalog_pool, ("artist", slug.casefold(), limit, offset),
        lambda: _extract(f"https://soundcloud.com/{slug}/tracks", "metadata",
                         lambda data: (str(data.get("title") or "").removesuffix(" (Tracks)"),
                                       _metadata_rows(data, limit, offset))),
        timeout=24, cache=True,
    ) or ("", [])


def stream_urls(track_id, *, hls=False):
    if not TRACK_ID.fullmatch(track_id):
        return []

    protocols = {"m3u8", "m3u8_native"} if hls else {"http", "https"}
    mode = "hls" if hls else "track"

    def audio_urls(data):
        if data.get("id") != track_id:
            return []
        formats = sorted(
            (fmt for fmt in data.get("formats") or [] if isinstance(fmt, dict)),
            key=lambda fmt: fmt.get("abr") if isinstance(fmt.get("abr"), (float, int)) else 0,
            reverse=True,
        )
        return list(dict.fromkeys(
            url for fmt in formats
            if fmt.get("protocol") in protocols and fmt.get("vcodec") == "none"
            and fmt.get("format_id") != "download" and "preview" not in str(fmt.get("format_id", "")).lower()
            and fmt.get("ext") in {"mp3", "m4a", "aac", "opus", "ogg"}
            and not (hls and "aes" in str(fmt.get("format_id", "")).lower())
            and (url := cdn_url(fmt.get("url")))
        ))

    return _run(_stream_pool, (mode, track_id),
                lambda: _extract(f"https://api.soundcloud.com/tracks/{track_id}", mode, audio_urls),
                timeout=15 if hls else 12) or []
