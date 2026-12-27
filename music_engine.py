from collections import Counter, defaultdict
import html
import random
from contextvars import copy_context
from difflib import SequenceMatcher
from functools import lru_cache
import http.cookiejar
import json
import re
import ssl
import time
import threading
import unicodedata
import urllib.parse
import urllib.request
import zlib
from concurrent.futures import FIRST_COMPLETED, wait, ThreadPoolExecutor, as_completed, TimeoutError as FuturesTimeoutError
import database as db
import soundcloud_parser as soundcloud

_SSL_CTX = ssl.create_default_context()
_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
_COOKIE_JAR = http.cookiejar.CookieJar()

class SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        try:
            newurl.encode("ascii")
        except UnicodeEncodeError:
            parsed = urllib.parse.urlsplit(newurl)
            safe_path = urllib.parse.quote(parsed.path, safe="/%:@+-_~.")
            safe_query = urllib.parse.quote(parsed.query, safe="=&?/%:@+-_~.")
            newurl = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, safe_path, safe_query, parsed.fragment))
        newurl = newurl.replace(" ", "%20")
        p = urllib.parse.urlsplit(newurl)
        new_headers = {
            "User-Agent": _UA,
            "Accept": "*/*",
            "Referer": f"{p.scheme}://{p.netloc}/"
        }
        for header in ("Range", "If-range"):
            if req.has_header(header):
                new_headers[header] = req.headers[header]
        return urllib.request.Request(newurl, headers=new_headers, method="GET")

_OPENER = urllib.request.build_opener(
    urllib.request.HTTPCookieProcessor(_COOKIE_JAR),
    urllib.request.HTTPSHandler(context=_SSL_CTX),
    SafeRedirectHandler()
)

_api_executor = ThreadPoolExecutor(max_workers=12)
_wave_executor = ThreadPoolExecutor(max_workers=12)
_stream_executor = ThreadPoolExecutor(max_workers=2)
_playback_sources = ThreadPoolExecutor(max_workers=8)
_prefetch_sources = ThreadPoolExecutor(max_workers=4)
_pending_prefetch: set[str] = set()

_stream_candidates: dict[str, tuple[list[str], float]] = {}
_search_cache: dict[tuple[str, ...], tuple[dict, float]] = {}
_artist_cache: dict[tuple, tuple[dict, float]] = {}
_album_cache: dict[tuple, tuple[dict, float]] = {}
_provider_rows_cache: dict[tuple, tuple[bytes, float]] = {}
_wave_reserve: dict[tuple, tuple[dict, float]] = {}
_CATALOG_BYTES = 4 * 1024 * 1024

_cache_lock = threading.Lock()


def _cache_page(cache, key, value, expires, limit):
    """Caller holds _cache_lock. Pages from closed tabs must not grow forever."""
    cache.pop(key, None)
    if len(cache) >= limit:
        cache.pop(next(iter(cache)))
    cache[key] = (value, expires)

BANNED_WORDS = (
    "клип", "интервью", "вдудь", "подкаст", "реакция", "обзор",
    "караоке", "karaoke", "минус", "минусовка", "рингтон", "ringtone",
    "speed up", "slowed", "nightcore", "bass boosted", "отрывок", "snippet"
)

CLEAN_TITLE_RE = re.compile(
    r"\s*[\(\[]\s*(?:official\s+audio|audio|lyrics?|prod\.?.*?|feat\.?.*?|ft\.?.*?|официальное\s+аудио)\s*[\)\]]",
    re.IGNORECASE
)

# Словарь популярных русскоязычных запросов и псевдонимов -> официальное имя в каталогах
ARTIST_ALIASES = {
    "фейс": "Face",
    "фэйс": "Face",
    "арни": "Aarne",
    "эминем": "Eminem",
    "aarne": "Aarne",
    "морген": "MORGENSHTERN",
    "моргенштерн": "MORGENSHTERN",
    "тейп": "Big Baby Tape",
    "биг бейби тейп": "Big Baby Tape",
    "буда": "OG Buda",
    "ог буда": "OG Buda",
    "кизару": "kizaru",
    "фараон": "PHARAOH",
    "мияги": "Miyagi & Эндшпиль",
    "макан": "MACAN",
    "токсис": "Toxi$",
    "обладает": "OBLADAET",
    "маркул": "Markul",
    "федук": "FEDUK",
    "салуки": "SALUKI",
    "платина": "Платина",
    "яникс": "Yanix",
    "слава марлоу": "SLAVA MARLOW",
    "егор крид": "Егор Крид",
    "крид": "Егор Крид",
    "тимати": "Тимати",
    "артик и асти": "Artik & Asti",
    "артик асти": "Artik & Asti",
    "джиган": "Джиган",
    "баста": "Баста",
    "скриптонит": "Скриптонит",
    "земфира": "Земфира",
    "кино": "Кино",
    "король и шут": "Король и Шут",
    "киш": "Король и Шут",
    "три дня дождя": "Три дня дождя",
    "лсп": "ЛСП",
    "элджей": "Элджей",
    "бушидо жо": "BUSHIDO ZHO",
    "bushido zho": "BUSHIDO ZHO",
    "френдли таг": "FRIENDLY THUG 52 NGG",
    "friendly thug": "FRIENDLY THUG 52 NGG",
    "алблак": "ALBLAK 52",
    "alblak": "ALBLAK 52",
    "майот": "MAYOT",
    "сода лав": "SODA LUV",
    "lovv66": "LOVV66",
    "ловв66": "LOVV66",
    "викенд": "The Weeknd",
    "уикенд": "The Weeknd",
    "зэ викенд": "The Weeknd",
    "линкин парк": "Linkin Park",
    "линкен парк": "Linkin Park",
    "имэджин дрэгонс": "Imagine Dragons",
    "имеджин драгонс": "Imagine Dragons",
    "имэджин драгонс": "Imagine Dragons",
    "билли айлиш": "Billie Eilish",
    "билли эйлиш": "Billie Eilish",
    "тейлор свифт": "Taylor Swift",
    "эд ширан": "Ed Sheeran",
    "ариана гранде": "Ariana Grande",
    "доджа кэт": "Doja Cat",
    "бруно марс": "Bruno Mars",
    "пост малон": "Post Malone",
    "пост мелон": "Post Malone",
    "джастин бибер": "Justin Bieber",
    "мэрилин мэнсон": "Marilyn Manson",
    "арктик манкис": "Arctic Monkeys",
    "арктик манкиз": "Arctic Monkeys",
    "туенти ван пилотс": "Twenty One Pilots",
    "лан дел рей": "Lana Del Rey",
    "лана дель рей": "Lana Del Rey",
    "фрэнк оушен": "Frank Ocean",
    "фрэнк оушн": "Frank Ocean",
    "тупак": "2Pac",
    "пятьдесят сент": "50 Cent",
    "фифти сент": "50 Cent",
    "дафт панк": "Daft Punk",
    "битлз": "The Beatles",
    "бейонсе": "Beyoncé",
    "бейонс": "Beyoncé",
    "металлика": "Metallica",
    "сабрина карпентер": "Sabrina Carpenter",
    "ред хот чили пепперс": "Red Hot Chili Peppers",
    "кинг энд джестер": "Король и Шут",
}

SIMILAR_ARTISTS_GRAPH = {
    "валентин стрыкало": ["Нервы", "Папин Олимпос", "Пошлая Молли", "Дайте танк (!)", "Перемотка", "Сметана Band"],
    "хаски": ["ATL", "ЛСП", "Скриптонит", "Кровосток", "Oxxxymiron", "масло черного тмина"],
    "men i trust": ["The Marías", "Crumb", "Beach House", "TOPS", "Clairo", "Mild High Club"],
    "aarne": ["Big Baby Tape", "BUSHIDO ZHO", "OG Buda", "Toxi$", "FRIENDLY THUG 52 NGG", "kizaru", "Платина", "FEDUK"],
    "земфира": ["Би-2", "Сплин", "Мумий Тролль", "Диана Арбенина", "Кино", "Ночные Снайперы", "Агата Кристи", "Три дня дождя"],
    "morgenshtern": ["SLAVA MARLOW", "Элджей", "Big Baby Tape", "kizaru", "OG Buda", "Тимати", "Скриптонит", "Платина"],
    "баста": ["Гуф", "Мот", "Скриптонит", "Miyagi & Эндшпиль", "Каста", "HammAli & Navai", "MACAN", "Ноггано"],
    "три дня дождя": ["Мукка", "Пошлая Молли", "ЛСП", "PHARAOH", "Нервы", "Земфира", "Кишлак", "XOLIDAYBOY"],
    "кино": ["Наутилус Помпилиус", "Агата Кристи", "ДДТ", "Сплин", "Би-2", "Король и Шут", "Ария", "Сектор Газа"],
    "король и шут": ["КняZz", "Кино", "Сектор Газа", "Ария", "Кукрыниксы", "Агата Кристи", "Би-2", "Сплин"],
    "скриптонит": ["Miyagi & Эндшпиль", "Баста", "ЛСП", "104", "T-Fest", "Markul", "Oxxxymiron", "SALUKI"],
    "miyagi & эндшпиль": ["Скриптонит", "Матранг", "Баста", "Каспийский Груз", "Santiz", "Мот", "MACAN"],
    "macan": ["Jakone", "A.V.G", "Xcho", "Баста", "Ramil'", "Мот", "Miyagi & Эндшпиль", "HammAli & Navai"],
    "лсп": ["Oxxxymiron", "PHARAOH", "Скриптонит", "Три дня дождя", "Markul", "Gone.Fludd", "SALUKI", "Пошлая Молли"],
    "big baby tape": ["Aarne", "kizaru", "OG Buda", "Платина", "FRIENDLY THUG 52 NGG", "ALBLAK 52", "OBLADAET", "MORGENSHTERN"],
    "og buda": ["MAYOT", "Платина", "Aarne", "Big Baby Tape", "SODA LUV", "LOVV66", "BUSHIDO ZHO", "163ONMYNECK"],
    "the weeknd": ["Post Malone", "Drake", "Travis Scott", "Lana Del Rey", "Bruno Mars", "Doja Cat", "Rihanna", "Daft Punk"],
}

_TO_LATIN = dict(zip("абвгдежзийклмнопрстуфхцчшщъыьэюяё", (
    "a", "b", "v", "g", "d", "e", "zh", "z", "i", "y", "k", "l", "m", "n",
    "o", "p", "r", "s", "t", "u", "f", "h", "ts", "ch", "sh", "shch",
    "", "y", "", "e", "yu", "ya", "yo",
)))
_CYRILLIC_SOUNDS = {"дж": "j", "кс": "x", "кв": "qu", "ай": "i", "эй": "ay"}
_TO_CYRILLIC = {value: key for key, value in _TO_LATIN.items() if value}
_TO_CYRILLIC.update({
    "e": "е", "y": "й", "j": "дж", "c": "к", "ck": "к", "w": "в",
    "x": "кс", "kh": "х", "ph": "ф", "sch": "щ", "ia": "ия", "ya": "я",
})


def _replace_sounds(text: str, mapping: dict[str, str]) -> str:
    pattern = "|".join(sorted(mapping, key=len, reverse=True))
    return re.sub(pattern, lambda match: mapping[match[0]], text)


def _latin(text: str, phonetic: bool = False) -> str:
    if phonetic:
        text = _replace_sounds(text, _CYRILLIC_SOUNDS)
    return "".join(_TO_LATIN.get(char, char) for char in text)


def _search_text(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold()
    return " ".join(re.findall(r"[^\W_]+", text, flags=re.UNICODE))


def _resolve_alias(query: str) -> str:
    query = " ".join((query or "").split())
    words = query.split()
    max_words = min(len(words), 5)
    for size in range(max_words, 0, -1):
        key = _search_text(" ".join(words[:size]))
        if alias := ARTIST_ALIASES.get(key):
            return " ".join([alias, *words[size:]])
    return query


def _catalog_queries(query: str) -> list[str]:
    primary, _ = _search_spelling(query)
    queries = [primary]
    if _search_text(primary) != _search_text(query):
        queries.append(query)
    elif re.search(r"[а-яё]", query, re.I):
        queries.extend(_latin(query.casefold(), phonetic) for phonetic in (True, False))
    elif re.fullmatch(r"[a-z0-9& .'-]{3,}", query, re.I):
        queries.append(_replace_sounds(query.casefold(), _TO_CYRILLIC))
    unique = {}
    for variant in queries:
        if key := _search_text(variant):
            unique.setdefault(key, variant)
    return list(unique.values())


def _phonetic_key(text: str) -> str:
    text = "".join(char for char in unicodedata.normalize("NFKD", text)
                   if not unicodedata.combining(char) or char == "̆")
    text = _latin(unicodedata.normalize("NFC", text).casefold(), True)
    text = re.sub(r"\bthe\b", "", text)
    text = re.sub(r"ph", "f", text)
    text = re.sub(r"ck|(?<![csz])c(?![eiyh])", "k", text)
    text = re.sub(r"c(?=[eiy])", "s", text)
    text = re.sub(r"w", "v", text)
    text = re.sub(r"[aeiouy\W_]", "", text)
    return re.sub(r"(.)\1+", r"\1", text)


def _artist_score(name: str, queries: list[str]) -> float:
    canonical = _search_text(name)
    if not canonical:
        return 0.0
    phonetic = _phonetic_key(name)
    score = 0.0
    for query in queries:
        normalized = _search_text(query)
        if canonical == normalized:
            return 3.0
        if normalized and set(normalized.split()) <= set(canonical.split()):
            score = max(score, 2.0)
        if len(canonical) >= 3 and (f" {canonical} " in f" {normalized} "):
            score = max(score, 2.0)
        key = _phonetic_key(query)
        if len(key) >= 3 and key == phonetic:
            score = max(score, 2.5)
        elif len(key) >= 5 and len(phonetic) >= 5:
            similarity = SequenceMatcher(None, key, phonetic, autojunk=False).ratio()
            if similarity >= 0.8 and key[0] == phonetic[0]:
                score = max(score, similarity + 1)
    return score


def open_url_stream(url: str, extra_headers: dict | None = None, timeout: int = 8):
    p = urllib.parse.urlsplit(url)
    hdrs = {
        "User-Agent": _UA,
        "Accept": "*/*",
        "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8",
        "Referer": f"{p.scheme}://{p.netloc}/"
    }
    if extra_headers:
        hdrs.update(extra_headers)
    req = urllib.request.Request(url, headers=hdrs, method="GET")
    return _OPENER.open(req, timeout=timeout)

_unavailable_sources = {}


def _http_get(url: str, timeout: int = 5) -> bytes:
    host = urllib.parse.urlsplit(url).hostname
    with _cache_lock:
        if _unavailable_sources.get(host, 0) > time.monotonic():
            raise OSError("Music source temporarily unavailable")
    try:
        with open_url_stream(url, timeout=timeout) as resp:
            return resp.read()
    except urllib.error.HTTPError as error:
        if error.code == 403 and host in {"muzofond.fm", *(urllib.parse.urlsplit(d).hostname for d in HITMO_DOMAINS)}:
            # Don't spend every song's startup budget rechecking a blocked origin.
            with _cache_lock:
                _unavailable_sources[host] = time.monotonic() + 180
        error.close()
        raise

def _clean_title(title: str) -> str:
    t = html.unescape(title or "").strip()
    cleaned = CLEAN_TITLE_RE.sub("", t).strip()
    return cleaned or t

def _clean_search_words(q: str) -> str:
    s = html.unescape(q or "")
    s = re.sub(r"[\(\[].*?[\)\]]", " ", s)
    s = re.sub(r"\b(?:feat|ft|prod)\b\.?", " ", s, flags=re.IGNORECASE)
    s = re.sub(r"[-–—,&/\\|]+", " ", s)
    return " ".join(s.split())

def _fmt_sec(sec) -> str:
    if not sec:
        return ""
    try:
        s = int(float(sec))
        return f"{s // 60}:{s % 60:02d}"
    except Exception:
        return ""

def _parse_duration_sec(dur_str: str) -> int:
    if not dur_str:
        return 0
    parts = [p.strip() for p in str(dur_str).split(":") if p.strip().isdigit()]
    if not parts:
        return 0
    sec = 0
    for p in parts:
        sec = sec * 60 + int(p)
    return sec

def _extract_primary_artist(artist_str: str, title_str: str = "") -> str:
    a = html.unescape(artist_str or "").strip()
    if (not a or a == "Исполнитель") and " - " in (title_str or ""):
        a = title_str.split(" - ", 1)[0].strip()
    a = re.split(r"[,]|\s+(?:&|/|feat\.?|ft\.?)\s+", a, flags=re.IGNORECASE)[0].strip()
    return a

def _is_valid_full_track(title: str, artist: str, dur_sec: int, dis_filters: dict | None = None, strict_artist_ban: bool = False) -> bool:
    if not title or not artist:
        return False
    low_t = title.lower()
    low_a = artist.lower()
    for bw in BANNED_WORDS:
        if bw in low_t or bw == low_a:
            return False
    if dur_sec > 0 and (dur_sec < 60 or dur_sec > 540):
        return False
    if dis_filters:
        sig = db.normalize_sig(artist, _clean_title(title))
        if sig in dis_filters["sigs"]:
            return False
        if strict_artist_ban:
            art_norm = db.normalize_artist(artist)
            if art_norm and art_norm in dis_filters["artists"]:
                return False
    return True

def _add_candidate_url(vid_key: str, url: str):
    if not vid_key or not url:
        return
    if "apple.com" in url or "mzstatic.com" in url:
        return
    with _cache_lock:
        existing, exp = _stream_candidates.get(vid_key, ([], 0))
        if time.time() > exp:
            existing = []
        if url not in existing:
            existing.append(url)
        if len(_stream_candidates) >= 512 and vid_key not in _stream_candidates:
            _stream_candidates.pop(next(iter(_stream_candidates)))
        ttl = 240 if vid_key.startswith("sc_track_") else 7200
        _stream_candidates[vid_key] = (existing[:8], time.time() + ttl)

# --- ИСТОЧНИК 1: HITMOTOP ---
HITMO_DOMAINS = ["https://rus.hitmotop.com", "https://hitmos.me", "https://eu.hitmotop.com"]
HITMO_META_RE = re.compile(r"data-musmeta='(\{[^']+\})'", re.IGNORECASE)
HITMO_DUR_RE = re.compile(r'class=["\']track__fulltime["\'][^>]*>\s*([0-9:]+)\s*<', re.IGNORECASE)

def _hitmotop_search(query: str, liked_sigs: set, dis_filters: dict | None = None, strict_artist_ban: bool = False, limit: int = 24) -> list[dict]:
    tracks = []
    clean_q = _clean_search_words(query)
    if not clean_q:
        return tracks

    q_enc = urllib.parse.quote(clean_q)
    raw_html = ""
    active_dom = HITMO_DOMAINS[0]

    for dom in HITMO_DOMAINS:
        try:
            raw_html = _http_get(f"{dom}/search?q={q_enc}", timeout=4).decode("utf-8", errors="ignore")
            if "data-musmeta" in raw_html or "/get/music/" in raw_html:
                active_dom = dom
                break
        except Exception:
            continue

    if not raw_html:
        return tracks

    for m in HITMO_META_RE.finditer(raw_html):
        if len(tracks) >= limit:
            break
        try:
            meta = json.loads(html.unescape(m.group(1)))
        except Exception:
            continue

        snippet = raw_html[m.end():m.end() + 1800]
        dur_m = HITMO_DUR_RE.search(snippet)
        dur_str = dur_m.group(1).strip() if dur_m else ""
        dur_sec = _parse_duration_sec(dur_str)

        artist = _clean_title(meta.get("artist") or "")
        title = _clean_title(meta.get("title") or "")
        mp3_url = (meta.get("url") or "").replace("\\/", "/").strip()
        img_url = (meta.get("img") or "").replace("\\/", "/").strip()

        if not mp3_url or not _is_valid_full_track(title, artist, dur_sec or 180, dis_filters, strict_artist_ban):
            continue

        if mp3_url.startswith("/"):
            mp3_url = active_dom + mp3_url
        if img_url.startswith("/"):
            img_url = active_dom + img_url

        sig = db.normalize_sig(artist, title)

        vid_key = f"q:{artist} - {title}"
        if dis_filters and vid_key in dis_filters["ids"]:
            continue

        tracks.append({
            '_url': mp3_url,
            "video_id": vid_key,
            "title": title,
            "artist": artist,
            "artist_id": "",
            "thumbnail": img_url,
            "duration": dur_str,
            "liked": sig in liked_sigs
        })

    return tracks

# --- ИСТОЧНИК 2: MUZOFOND ---
MUZO_ITEM_RE = re.compile(r'<li\s+class="item"(?=\s|>)', re.I)
MUZO_URL_RE = re.compile(r'data-url="(https://[a-z0-9.-]+\.muzofond\.fm/[^"]+)"', re.I)
MUZO_ARTIST_RE = re.compile(r'<span class="artist">(.*?)</span>', re.I | re.S)
MUZO_TITLE_RE = re.compile(r'<span class="track">(.*?)</span>', re.I | re.S)
MUZO_DURATION_RE = re.compile(r'data-duration="([0-9]{1,6})"')


def _muzofond_search(query: str, liked_sigs: set, dis_filters: dict | None = None, strict_artist_ban: bool = False, limit: int = 20) -> list[dict]:
    tracks = []
    clean_q = _clean_search_words(query)
    if not clean_q:
        return tracks

    query_path = urllib.parse.quote(clean_q.casefold(), safe="")
    try:
        raw_html = _http_get(f"https://muzofond.fm/music/{query_path}", timeout=4).decode("utf-8", errors="replace")
    except (OSError, ValueError):
        return tracks

    for block in MUZO_ITEM_RE.split(raw_html)[1:]:
        url = MUZO_URL_RE.search(block)
        artist_match = MUZO_ARTIST_RE.search(block)
        title_match = MUZO_TITLE_RE.search(block)
        duration = MUZO_DURATION_RE.search(block)
        if not (url and artist_match and title_match and duration):
            continue
        artist = _clean_title(re.sub(r"<[^>]+>", "", artist_match[1]))
        title = _clean_title(re.sub(r"<[^>]+>", "", title_match[1]))
        seconds = int(duration[1])
        if not _is_valid_full_track(title, artist, seconds, dis_filters, strict_artist_ban):
            continue
        vid_key = f"q:{artist} - {title}"
        if dis_filters and vid_key in dis_filters["ids"]:
            continue
        if len(tracks) >= limit:
            break
        tracks.append({
            "_url": html.unescape(url[1]),
            "video_id": vid_key, "title": title, "artist": artist, "artist_id": "",
            "thumbnail": "", "duration": _fmt_sec(seconds),
            "liked": db.normalize_sig(artist, title) in liked_sigs,
        })

    return tracks

def _audius_search_tracks(query: str, liked_sigs: set, dis_filters: dict | None = None, strict_artist_ban: bool = False, limit: int = 10) -> list[dict]:
    tracks = []
    clean_q = _clean_search_words(query)
    if not clean_q:
        return tracks
    try:
        q_enc = urllib.parse.quote(clean_q)
        raw = _http_get(f"https://api.audius.co/v1/tracks/search?query={q_enc}&app_name=melora", timeout=4)
        data = json.loads(raw.decode("utf-8", errors="ignore"))
        for item in (data.get("data") or [])[:limit]:
            tid = item.get("id")
            dur_sec = int(item.get("duration") or 0)
            title = _clean_title(item.get("title") or "")
            artist = _clean_title((item.get("user") or {}).get("name") or "")
            if not tid or not _is_valid_full_track(title, artist, dur_sec, dis_filters, strict_artist_ban):
                continue
            if not re.fullmatch(r"[a-zA-Z0-9_-]+",str(tid)) or item.get("is_stream_gated"):
                continue
            stream_url = f"https://api.audius.co/v1/tracks/{tid}/stream?app_name=melora"
            art_obj = item.get("artwork") or {}
            thumb = art_obj.get("480x480") or art_obj.get("150x150") or ""
            vid_key = f"q:{artist} - {title}"
            sig = db.normalize_sig(artist, title)
            tracks.append({
                "video_id": vid_key,
                "title": title,
                "artist": artist,
                "artist_id": "",
                "_url": stream_url,
                "thumbnail": thumb,
                "duration": _fmt_sec(dur_sec),
                "liked": sig in liked_sigs
            })
    except Exception:
        pass
    return tracks

# --- APPLE ITUNES RU API (ОФИЦИАЛЬНЫЙ РЕЙТИНГ ПОПУЛЯРНОСТИ, АРТИСТЫ, АЛЬБОМЫ, ОБЛОЖКИ) ---
def _itunes_get(url: str, timeout: int = 4) -> list[dict]:
    try:
        raw = _http_get(url, timeout=timeout)
        data = json.loads(raw.decode("utf-8", errors="ignore"))
        return data.get("results", [])
    except Exception:
        return []

def _format_itunes_catalog_item(row: dict, liked_sigs: set, dis_filters: dict | None = None, strict_artist_ban: bool = False) -> dict | None:
    if row.get("wrapperType") != "track":
        return None
    raw_title = (row.get("trackName") or "").strip()
    artist_name = (row.get("artistName") or "").strip()
    try:
        dur_sec = int(float(row.get("trackTimeMillis") or 0) / 1000)
    except (ValueError, OverflowError, TypeError):
        return None

    if not _is_valid_full_track(raw_title, artist_name, dur_sec, dis_filters, strict_artist_ban):
        return None

    clean_t = _clean_title(raw_title)
    vid_key = f"q:{artist_name} - {clean_t}"
    if dis_filters and vid_key in dis_filters["ids"]:
        return None

    thumb = (row.get("artworkUrl100") or "").replace("100x100bb", "400x400bb")
    sig = db.normalize_sig(artist_name, clean_t)
    artist_id = row.get("artistId")
    return {
        "video_id": vid_key,
        "title": clean_t,
        "artist": artist_name,
        "artist_id": f"it_art_{artist_id}" if artist_id else "",
        "genre": row.get("primaryGenreName") or "",
        "thumbnail": thumb,
        "duration": _fmt_sec(dur_sec),
        "liked": sig in liked_sigs
    }

def _merge_and_deduplicate(track_lists: list[list[dict]], itunes_rows: list[dict] | None = None, limit: int = 26) -> list[dict]:
    cover_map = {}
    if itunes_rows:
        for r in itunes_rows:
            if r.get("wrapperType") == "track":
                art = (r.get("artworkUrl100") or "").replace("100x100bb", "400x400bb")
                sig = db.normalize_sig(r.get("artistName") or "", _clean_title(r.get("trackName") or ""))
                if art and sig:
                    cover_map[sig] = art

    merged = []
    seen_sigs = set()
    seen_pairs = set()

    for lst in track_lists:
        for t in (lst or []):
            sig = db.normalize_sig(t["artist"], t["title"])
            title_only = re.sub(r"[^a-zа-яё0-9]+", "", t["title"].lower())
            art_norm = db.normalize_artist(t["artist"])
            pair_key = f"{art_norm}::{title_only}"

            if not title_only or sig in seen_sigs or pair_key in seen_pairs:
                continue

            if sig in cover_map and (not t.get("thumbnail") or "hitmo" in t.get("thumbnail", "")):
                t["thumbnail"] = cover_map[sig]

            seen_sigs.add(sig)
            seen_pairs.add(pair_key)
            merged.append(t)
            if len(merged) >= limit:
                return merged

    return merged

_RECORDING_VERSIONS = {
    "live": {"live", "лайв", "концерт", "концертная", "концертный"},
    "remix": {"remix", "remixes", "mix", "ремикс", "ремиксы", "mashup", "bootleg"},
    "acoustic": {"acoustic", "акустика", "акустическая", "unplugged"},
    "instrumental": {"instrumental", "инструментал", "минусовка"},
    "cover": {"cover", "кавер", "tribute", "трибьют"},
    "edit": {"edit", "sped", "slowed", "nightcore", "spedup", "sloweddown"},
}


def _search_key(text):
    text = re.sub(r"(?<=\w)['’‘ʼ`´](?=\w)", "", text)
    text = "".join(char for char in unicodedata.normalize("NFD", text.casefold())
                   if not unicodedata.combining(char) or char == "\u0306")
    return _search_text(unicodedata.normalize("NFC", text))


# Search-only names must not change the artist identity used for playback or taste.
_SEARCH_NAMES = {
    "Kanye West": ("канье", "канье вест", "канье уэст", "канье веста", "kanye", "kanye vest", "ye"),
    "Drake": ("дрейк", "дрэйк"), "Travis Scott": ("трэвис скотт", "тревис скотт"),
    "A$AP Rocky": ("асап роки", "эйсап роки", "asap rocky"),
    "Tyler, The Creator": ("тайлер зе криэйтор", "тайлер криейтор"),
    "Kendrick Lamar": ("кендрик ламар", "кендрик"),
    "Juice WRLD": ("джус ворлд", "джус врлд"), "9mice": ("найнмайс", "9майс"),
    "XXXTENTACION": ("икстентасьон", "икс икс икс тентасьон"),
    "Playboi Carti": ("плейбой карти", "плейбой картьи"),
    "The Weeknd": ("уикэнд", "викэнд", "weeknd", "the weekend", "weekend"), "Rihanna": ("рианна",),
    "Lil Peep": ("лил пип",), "Lil Uzi Vert": ("лил узи верт",), "Lil Wayne": ("лил уэйн",),
    "Adele": ("адель",), "Mac Miller": ("мак миллер",), "SZA": ("сиза",),
    "Lana Del Rey": ("лана дел рей",), "Lady Gaga": ("леди гага",),
    "Childish Gambino": ("чайлдиш гамбино",), "Michael Jackson": ("майкл джексон",),
    "Nirvana": ("нирвана",), "Twenty One Pilots": ("твенти ван пайлотс",),
    "Егор Крид": ("egor kreed",), "Валентин Стрыкало": ("стрыкало",),
    "Radiohead": ("радиохед",), "Beach House": ("бич хаус",),
    "Arctic Monkeys": ("арктик манкис",), "Eminem": ("эминэм",),
}
_EN_KEYS = "qwertyuiop[]asdfghjkl;'zxcvbnm,."
_RU_KEYS = "йцукенгшщзхъфывапролджэячсмитьбю"
_SWAP_KEYS = str.maketrans(_EN_KEYS + _RU_KEYS, _RU_KEYS + _EN_KEYS)


@lru_cache(maxsize=1)
def _artist_spellings():
    forms = defaultdict(set)
    def add(text, name):
        key = _search_key(text).replace(" ", "")
        if key:
            forms[name].add(key)
            forms[name].add(_latin(key))
            if "й" in key:
                forms[name].add(key.replace("й", "и"))
    for alias, name in ARTIST_ALIASES.items():
        add(alias, name)
    for name, aliases in _SEARCH_NAMES.items():
        for alias in aliases:
            add(alias, name)
    for names in SIMILAR_ARTISTS_GRAPH.values():
        for name in names:
            add(name, name)
    for name in forms:
        add(name, name)
    return tuple((key, name) for name, keys in forms.items() for key in keys)


def _near_spelling(a, b, limit):
    """Bounded edit distance, including one operation for swapped neighbours."""
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    older, prev = [], list(range(len(b)+1))
    for i, x in enumerate(a, 1):
        row = [i]
        for j, y in enumerate(b, 1):
            cost = min(prev[j]+1, row[-1]+1, prev[j-1]+(x != y))
            if i > 1 and j > 1 and x == b[j-2] and y == a[i-2]:
                cost = min(cost, older[j-2]+1)
            row.append(cost)
        if min(row) > limit:
            return limit + 1
        older, prev = prev, row
    return prev[-1]


@lru_cache(maxsize=256)
def _artist_matches(query):
    key = _search_key(query).replace(" ", "")
    if not 2 <= len(key) <= 42:
        return ()
    variants = {key, _latin(key)}
    if len(key) >= 4:
        variants.add(_search_key(query.casefold().translate(_SWAP_KEYS)).replace(" ", ""))
    scores = {}
    for candidate, name in _artist_spellings():
        for typed in variants:
            if len(typed) < 2:
                continue
            if candidate == typed:
                score = 100 if typed == key else 97
            elif candidate.startswith(typed):
                score = 80 + 9 * len(typed) / len(candidate)
            elif len(typed) >= 4 and len(candidate) >= 4:
                limit = 2 if min(len(typed),len(candidate)) >= 8 else 1
                edits = _near_spelling(typed, candidate, limit)
                if edits <= limit:
                    score = 95 - 2 * edits
                elif len(typed) >= 5 and len(typed) < len(candidate) and _near_spelling(typed, candidate[:len(typed)], 1) == 1:
                    score = 75
                else:
                    continue
            else:
                continue
            scores[name] = max(score, scores.get(name, 0))
    return tuple(sorted(scores.items(), key=lambda item: (-item[1], item[0]))[:5])


def _search_spelling(query):
    """Prefer a confident artist correction, retaining any track title."""
    words = query.split()
    if not words or "://" in query:
        return query, ""
    for count in range(min(5, len(words)), 0, -1):
        part = " ".join(words[:count])
        matches = _artist_matches(part)
        if not matches:
            continue
        name, score = matches[0]
        if len(matches) > 1 and matches[1][1] == score:
            continue
        compact = _search_key(part).replace(" ", "")
        length = len(compact)
        full = count == len(words)
        prefix = any(form.startswith(compact) and length >= .65 * len(form)
                     for form, artist in _artist_spellings() if artist == name)
        if score < 97 and count > 1 and len(words[count-1]) <= 2 and not prefix:
            # Don't absorb a short song title as an extra letter in an exact name.
            shorter = _artist_matches(" ".join(words[:count-1]))
            if shorter and shorter[0][1] >= 97:
                continue
        swapped = full and length == 4 and score == 93 and any(
            sorted(form) == sorted(compact) for form, artist in _artist_spellings() if artist == name)
        if score >= 97 or (length >= 5 and score >= 90) or (full and length >= 4 and prefix) or swapped:
            return " ".join([name, *words[count:]]), name if full else ""
    return _resolve_alias(query), ""


def _artist_search_score(name, queries):
    canonical = _search_key(name)
    if not canonical:
        return 0.0
    score = 0.0
    words = canonical.split()
    compact = "".join(words)
    for query in queries:
        key = _search_key(query)
        if key == canonical:
            return 3.0
        terms = key.split()
        if not terms:
            continue
        if len(key) >= 3 and any(
            all(word.startswith(term) for term, word in zip(terms, words[start:]))
            for start in range(len(words) - len(terms) + 1)
        ):
            score = max(score, 2.62 if words[0].startswith(terms[0]) else 2.35)
        other = "".join(terms)
        if other == compact:
            score = max(score, 2.95)
            continue
        if min(len(other), len(compact)) < 4:
            continue
        edits = _near_spelling(other, compact, 2)
        if edits == 1:
            score = max(score, 2.86)
        elif edits == 2 and min(len(other), len(compact)) >= 8:
            score = max(score, 2.74)
        elif min(len(other), len(compact)) >= 7:
            similarity = SequenceMatcher(None, other, compact, autojunk=False).ratio()
            if similarity >= .81:
                score = max(score, 2.1 + (similarity - .81) * 2)
    phonetic_score = _artist_score(name, queries)
    if phonetic_score == 2.5:
        phonetic_score = 2.7
    return max(score, phonetic_score)


def _recording_versions(title, version=""):
    markers = re.findall(r"[\(\[]([^\)\]]+)", title)
    markers.extend(re.split(r"\s[-–—]\s", title)[1:])
    words = set(_search_key(" ".join([version, *markers])).split())
    return {kind for kind, forms in _RECORDING_VERSIONS.items() if words & forms}


def _provider_rows(url: str, data_key: str | None = None, *, retry=False) -> list[dict]:
    now = time.monotonic()
    key = (url, data_key)
    with _cache_lock:
        cached = _provider_rows_cache.get(key)
    if cached and now < cached[1]:
        return json.loads(zlib.decompress(cached[0]))
    try:
        data = _artist_json(url) if retry else json.loads(_http_get(url, timeout=3))
        rows = data.get(data_key, []) if data_key and isinstance(data, dict) else data
        rows = [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
    except (OSError, ValueError):
        return []  # A failed connection must not poison the next attempt.
    # Hundreds of expanded catalogue responses can dwarf the audio buffers.
    # Compress outside the lock, retaining neither mutable rows nor cover metadata trees.
    packed = zlib.compress(json.dumps(rows, separators=(",", ":")).encode(), 1)
    if len(packed) <= _CATALOG_BYTES:
        with _cache_lock:
            pages = _provider_rows_cache
            for old in [k for k, (_, expiry) in pages.items() if expiry <= now]:
                del pages[old]
            _cache_page(pages, key, packed, now + (900 if rows else 20), 256)
            total = sum(len(blob) for blob, _ in pages.values())
            while total > _CATALOG_BYTES:
                total -= len(pages.pop(next(iter(pages)))[0])
    return rows


def _deezer_rows(endpoint: str, **params) -> list[dict]:
    query = urllib.parse.urlencode(params)
    return _provider_rows(f"https://api.deezer.com/{endpoint}?{query}", "data")


def _format_deezer_track(row, liked_sigs, dis_filters):
    artist_row = row.get("artist") or {}
    album = row.get("album") or {}
    artist, title = _clean_title(artist_row.get("name") or ""), _clean_title(row.get("title") or "")
    duration = row.get("duration")
    if not isinstance(duration, int) or not _is_valid_full_track(title, artist, duration, dis_filters):
        return None
    key = db.normalize_sig(artist, title)
    video_id = f"q:{artist} - {title}"
    if video_id in dis_filters["ids"]:
        return None
    artist_id = artist_row.get("id")
    rank = row.get("rank")
    return {
        "video_id": video_id, "title": title, "artist": artist,
        "artist_id": f"dz_art_{artist_id}" if isinstance(artist_id, int) else "",
        "thumbnail": album.get("cover_big") or album.get("cover_medium") or "",
        "duration": _fmt_sec(duration), "liked": key in liked_sigs,
        "catalog_rank": rank if isinstance(rank, int) else 0,
        "catalog_version": row.get("title_version") or "",
    }


def _catalog_jobs(jobs, timeout):
    try:
        for future in as_completed(jobs, timeout=timeout):
            try:
                yield jobs[future], future.result()
            except (OSError, ValueError, TypeError):
                continue
    except FuturesTimeoutError:
        pass
    finally:
        for future in jobs:
            future.cancel()


def search_catalog(query: str, liked_ids: set, kind: str = "all") -> dict:
    query = query.strip()[:160]
    queries = _catalog_queries(query)
    if not queries:
        return {"tracks": [], "artists": []}
    _, alias = _search_spelling(query)
    cache_key = (str(db.current_database()), kind, alias, *(variant.casefold() for variant in queries))
    liked_sigs = db.get_liked_sigs()
    dis = db.get_dislike_filters()
    now = time.monotonic()
    with _cache_lock:
        cached = _search_cache.get(cache_key)
        if cached and now < cached[1]:
            return {
                "tracks": [
                    {**track, "liked": db.normalize_sig(track["artist"], track["title"]) in liked_sigs}
                    for track in cached[0]["tracks"]
                    if track["video_id"] not in dis["ids"]
                    and db.normalize_sig(track["artist"], track["title"]) not in dis["sigs"]
                ],
                "artists": cached[0]["artists"],
                "matched_artist": alias,
            }

    jobs = {}
    if kind != "artists":
        params = urllib.parse.urlencode({
            "term": queries[0], "media": "music", "entity": "song", "country": "US", "limit": 50,
        })
        jobs[_api_executor.submit(_itunes_get, f"https://itunes.apple.com/search?{params}", 3)] = ("apple", "song")
    for variant in queries:
        entities = (["song"] if kind != "artists" else []) + (["musicArtist"] if kind != "tracks" else [])
        for entity in entities:
            params = urllib.parse.urlencode({
                "term": variant, "media": "music", "entity": entity, "country": "RU", "limit": 35,
            })
            jobs[_api_executor.submit(_itunes_get, f"https://itunes.apple.com/search?{params}", 3)] = ("apple", entity)
            endpoint = "search" if entity == "song" else "search/artist"
            limit = 80 if entity == "song" else 35
            jobs[_api_executor.submit(_deezer_rows, endpoint, q=variant, limit=limit)] = ("deezer", entity)
    if alias and kind != "artists":
        jobs[_api_executor.submit(_deezer_rows, "search", q=f'artist:"{alias}"', limit=25)] = ("deezer", "song")
    if kind != "tracks" and not alias:
        # Some catalog spellings are indexed under a prefix but not under the typo.
        for variant in queries[:2]:
            words = _search_key(variant).split()
            prefix = " ".join(words[:-1]) if len(words) > 1 else words[0][:-2] if words else ""
            if len(prefix) >= 4:
                jobs[_api_executor.submit(_deezer_rows, "search/artist", q=prefix, limit=18)] = ("deezer", "musicArtist")

    search_keys = list(dict.fromkeys(_search_key(term) for term in (query, *queries)))
    words_by_query = [set(key.split()) for key in search_keys if key]
    requested_versions = {
        version for version, forms in _RECORDING_VERSIONS.items()
        if any(words & forms for words in words_by_query)
    }
    tracks = []
    artist_cards = {}

    @lru_cache(maxsize=256)
    def artist_quality(name):
        return _artist_search_score(name, queries)

    for (provider, entity), rows in _catalog_jobs(jobs, 4.2):
        for row in rows:
            if entity == "musicArtist":
                name = (row.get("name") if provider == "deezer" else row.get("artistName")) or ""
                quality = artist_quality(name)
                if quality < 2 or re.search(r"\b(tribute|karaoke|трибьют|караоке)\b", _search_key(name)):
                    continue
                artist_id = row.get("id") if provider == "deezer" else row.get("artistId")
                prefix = "dz_art_" if provider == "deezer" else "it_art_"
                card = {"name": name, "browse_id": f"{prefix}{artist_id}" if artist_id else "",
                        "thumbnail": row.get("picture_medium") or ""}
                key = _search_key(name)
                fans = row.get("nb_fan", 0)
                fans = fans if isinstance(fans, int) else 0
                boost = (0.25 if fans >= 1000000 else 0.12 if fans >= 100000 else 0)
                score = (bool(alias and _search_text(name) == _search_text(alias)), quality + boost, quality, provider == "deezer", fans)
                if key not in artist_cards or score > artist_cards[key][0]:
                    artist_cards[key] = (score, card)
                continue

            formatter = _format_deezer_track if provider == "deezer" else _format_itunes_catalog_item
            track = formatter(row, liked_sigs, dis)
            if not track:
                continue
            title, artist = _search_key(track["title"]), _search_key(track["artist"])
            if re.search(r"\b(tribute|karaoke|трибьют|караоке)\b", artist):
                continue
            versions = _recording_versions(track["title"], track.get("catalog_version", ""))
            if versions - requested_versions:
                continue
            title_words, artist_words = set(title.split()), set(artist.split())
            relevance = 0
            for words in words_by_query:
                if artist_words and artist_words < words and words - artist_words == title_words:
                    relevance = max(relevance, 5)
                elif title in search_keys:
                    relevance = max(relevance, 4)
                elif words <= title_words:
                    relevance = max(relevance, 3)
                elif words <= title_words | artist_words and words & title_words:
                    relevance = max(relevance, 2)
            if alias and _search_text(track["artist"]) == _search_text(alias):
                relevance = 6
            if relevance == 0 and artist_quality(track["artist"]) >= 2.5:
                relevance = 1
            if relevance:
                popularity = track.pop("catalog_rank", 0)
                track.pop("catalog_version", None)
                tracks.append(((relevance, len(versions & requested_versions), provider == "deezer", popularity), track))
        # A complete artist hit needn't wait for every spelling and every mirror.
        if alias and kind == "all" and any(score[0] and score[3] for score, _ in artist_cards.values()):
            if sum(rank[0] == 6 and rank[2] for rank, _ in tracks) >= 12:
                break

    providers = defaultdict(set)
    for score, track in tracks:
        providers[db.normalize_sig(track["artist"], track["title"])].add(score[2])

    def search_rank(item):
        (relevance, version, deezer, popularity), track = item
        signature = db.normalize_sig(track["artist"], track["title"])
        confidence = popularity + 150000 * (len(providers[signature]) - 1)
        return relevance, version, track["liked"], confidence, deezer

    tracks.sort(key=search_rank, reverse=True)
    best = tracks[0][0][0] if tracks else 0
    threshold = best if best >= 4 else max(1, best - 1)
    matching = [track for score, track in tracks if score[0] >= threshold]
    ranked_artists = sorted(artist_cards.values(), key=lambda item: item[0], reverse=True)
    if ranked_artists and ranked_artists[0][0][0]:
        ranked_artists = [item for item in ranked_artists if item[0][0]]
    elif alias and kind != "tracks":
        # A provider may return songs even when the artist endpoint times out.
        found = next((t for t in matching if t.get("artist_id") and _search_key(t["artist"]) == _search_key(alias)), None)
        if found:
            ranked_artists = [((), {"name":found["artist"], "browse_id":found["artist_id"], "thumbnail":""})]
    result = {
        "matched_artist": alias,
        "tracks": _merge_and_deduplicate([matching], limit=50 if best >= 4 else 24),
        "artists": [card for _, card in ranked_artists[:2 if best == 4 else 8]],
    }
    if result["tracks"] or result["artists"]:
        with _cache_lock:
            _cache_page(_search_cache, cache_key, result, now + 600, 48)
    return result


def _soundcloud_track(row, liked_sigs, dis, owner=""):
    track_id = str(row.get("id") or "")
    url = soundcloud.public_url(row.get("webpage_url") or row.get("url"))
    if not soundcloud.TRACK_ID.fullmatch(track_id) or not url:
        return None
    segments = url.split("/")[3:]
    if len(segments) != 2 or segments[1] in {"tracks", "sets", "likes", "albums", "reposts"}:
        return None
    slug = segments[0]
    credits = row.get("artists")
    artist = _clean_title(credits[0] if isinstance(credits, list) and credits and isinstance(credits[0], str)
                          else row.get("uploader") or owner or slug)
    title = _clean_title(row.get("title") or "")
    prefix, separator, suffix = title.partition(" - ")
    if separator and _artist_key(prefix) == _artist_key(artist):
        title = suffix.strip()
    duration = row.get("duration")
    duration = duration if isinstance(duration, (int, float)) and 0 < duration < 86400 else 0
    if 29.9 <= duration <= 30.1:
        return None  # SoundCloud returns a 30s excerpt in place of many restricted songs.
    video_id = f"sc_track_{track_id}"
    signature = db.normalize_sig(artist, title)
    if not artist or not title or video_id in dis["ids"] or signature in dis["sigs"]:
        return None
    thumbnail = row.get("thumbnail")
    if not thumbnail:
        thumbnails = row.get("thumbnails") or []
        thumbnail = next((entry.get("url") for entry in reversed(thumbnails)
                          if isinstance(entry, dict) and entry.get("url")), "")
    return {
        "video_id": video_id, "artist_id": f"sc_art_{slug}", "artist": artist,
        "title": title, "thumbnail": soundcloud.cdn_url(thumbnail),
        "duration": _fmt_sec(duration) if duration else "", "liked": signature in liked_sigs,
        "source": "SoundCloud",
    }


def search_soundcloud(query):
    if not query.strip():
        return {"tracks": [], "artists": []}
    direct = soundcloud.public_url(query.strip())
    queries = _catalog_queries(query)
    liked_sigs, dis = db.get_liked_sigs(), db.get_dislike_filters()
    words = [set(_search_key(term).split()) for term in dict.fromkeys((query, *queries))]
    requested_versions = {
        version for version, forms in _RECORDING_VERSIONS.items() if any(item & forms for item in words)
    }
    tracks, artists, seen = [], {}, set()
    for row in soundcloud.search_tracks(direct or (queries[0] if queries else query)):
        track = _soundcloud_track(row, liked_sigs, dis)
        if not track or track["video_id"] in seen:
            continue
        taste = _artist_search_score(track["artist"], queries)
        title = set(_search_key(track["title"]).split())
        owner = set(_search_key(track["artist"]).split())
        if not direct and _recording_versions(track["title"]) - requested_versions:
            continue
        if not direct and taste < 2.5 and not any(item and item <= (title | owner) for item in words):
            continue
        if taste >= 2.5 or (direct and direct.count("/") == 3):
            artists.setdefault(track["artist_id"], {
                "browse_id": track["artist_id"], "name": track["artist"],
                "thumbnail": "", "source": "SoundCloud",
            })
        seen.add(track["video_id"])
        tracks.append(track)
    return {"tracks": tracks[:12], "artists": list(artists.values())[:6]}


def _soundcloud_artist_profile(slug, name):
    profile_name, rows = soundcloud.artist_tracks(slug)
    liked_sigs, dis = db.get_liked_sigs(), db.get_dislike_filters()
    tracks = []
    for row in rows:
        track = _soundcloud_track(row, liked_sigs, dis, profile_name or name or slug)
        if track and track["artist_id"].casefold() == f"sc_art_{slug}".casefold():
            tracks.append(track)
    return {"browse_id": f"sc_art_{slug}", "name": profile_name or name or slug,
            "photo": "", "subscribers": "SoundCloud", "top_songs": tracks,
            "albums": [], "similar_artists": []}


def _artist_json(url):
    for attempt in range(2):
        try:
            data = json.loads(_http_get(url, timeout=3 + attempt))
            if not isinstance(data, dict) or data.get("error"):
                raise ValueError("Invalid catalogue response")
            return data
        except (OSError, ValueError) as error:
            if attempt or 400 <= getattr(error, "code", 0) < 500:
                raise


def _release_tracks(album):
    songs = []
    first_ids = set()
    while True:
        params = urllib.parse.urlencode({"index": len(songs), "limit": 100})
        try:
            page = _artist_json(f"https://api.deezer.com/album/{album['id']}/tracks?{params}")
        except (OSError, ValueError):
            if songs:
                raise
            detail = json.loads(_http_get(f"https://api.deezer.com/album/{album['id']}", timeout=3))
            page = detail.get("tracks") or {}
        rows = page.get("data")
        if not rows or not isinstance(rows[0], dict) or not rows[0].get("id") or rows[0]["id"] in first_ids:
            raise ValueError("Incomplete album")
        first_ids.add(rows[0]["id"])
        songs.extend(rows)
        if not page.get("next") or len(songs) >= page.get("total", len(songs) + 1):
            return songs


def _release_track(row, cover, liked):
    artist = row.get("artist") or {}
    name, title = artist.get("name"), row.get("title")
    if not name or not title:
        return None
    return {
        "video_id": f"q:{name} - {title}", "artist": name, "title": title,
        "artist_id": f"dz_art_{artist['id']}" if artist.get("id") else "",
        "duration": _fmt_sec(row.get("duration")), "thumbnail": cover,
        "liked": db.normalize_sig(name, title) in liked,
    }


def _apple_discography(browse_id, name, offset, liked):
    selected = re.fullmatch(r"it_art_([0-9]+)", browse_id)
    params = {"entity": "album", "country": "RU", "limit": 200}
    if selected:
        params["id"] = selected[1]
        method = "lookup"
    else:
        params["term"] = name
        method = "search"
    url = f"https://itunes.apple.com/{method}?" + urllib.parse.urlencode(params)
    albums = [row for row in _provider_rows(url, "results", retry=True)
              if row.get("collectionId") and row.get("collectionName")
              and (str(row.get("artistId")) == selected[1] if selected
                   else _artist_key(row.get("artistName") or "") == _artist_key(name))]
    if not albums:
        raise ValueError("Artist not found")
    batch = albums[offset:offset + 5]
    ids = ",".join(str(album["collectionId"]) for album in batch)
    if not ids:
        return {"releases": [], "total": len(albums), "next": None, "source": "apple"}
    rows = _provider_rows(f"https://itunes.apple.com/lookup?id={ids}&entity=song&country=RU&limit=200", "results", retry=True)
    found = {r.get("collectionId") for r in rows if r.get("kind") == "song"}
    missing = {a["collectionId"] for a in batch} - found
    if missing:
        jobs = {_api_executor.submit(_itunes_get,
                f"https://itunes.apple.com/lookup?id={cid}&entity=song&country=RU", 4): cid for cid in missing}
        for cid, songs in _catalog_jobs(jobs, 5):
            rows.extend(s for s in songs if s.get("collectionId") == cid)
    releases = []
    for album in batch:
        tracks = []
        for row in rows:
            if row.get("collectionId") != album["collectionId"] or row.get("kind") != "song":
                continue
            artist = row.get("artistName") or name
            title = row.get("trackName")
            if title:
                tracks.append({
                    "video_id": f"q:{artist} - {title}", "artist": artist, "title": title,
                    "artist_id": f"it_art_{row['artistId']}" if row.get("artistId") else "",
                    "duration": _fmt_sec((row.get("trackTimeMillis") or 0) / 1000),
                    "thumbnail": (row.get("artworkUrl100") or "").replace("100x100bb", "400x400bb"),
                    "liked": db.normalize_sig(artist, title) in liked,
                })
        if not tracks:
            continue
        releases.append({"id": f"it_{album['collectionId']}", "title": album["collectionName"], "year": (album.get("releaseDate") or "")[:4],
                         "tracks": tracks})
    if batch and not releases:
        raise ValueError("Missing Apple Music tracks")
    return {"releases": releases, "total": len(albums), "partial": len(releases) < len(batch),
            "next": offset + 5 if offset + 5 < len(albums) else None, "source": "apple"}


def artist_discography(browse_id, name, offset, source=""):
    liked = db.get_liked_sigs()
    if browse_id.startswith("sc_art_"):
        slug = browse_id.removeprefix("sc_art_")
        owner, rows = soundcloud.artist_tracks(slug, limit=31, offset=offset)
        if not rows:
            raise ValueError("SoundCloud catalogue unavailable")
        tracks = []
        for row in rows[:30]:
            track = _soundcloud_track(row, liked, {"ids": set(), "sigs": set()}, owner or name)
            if track and track["artist_id"].casefold() == browse_id.casefold():
                tracks.append(track)
        return {"releases": [{"title": "Публикации SoundCloud", "tracks": tracks}],
                "next": offset + 30 if len(rows) > 30 else None}

    if source == "apple":
        return _apple_discography(browse_id, name, offset, liked)
    selected = re.fullmatch(r"dz_art_([0-9]+)", browse_id)
    artist_id = int(selected[1]) if selected else _deezer_artist_match(name, retry=True).get("id")
    try:
        if artist_id:
            return _deezer_discography(artist_id, offset, liked)
    except (OSError, ValueError, KeyError, TypeError):
        if offset or source == "deezer":
            raise
    if offset or source == "deezer":
        raise ValueError("Cannot change catalogue mid-page")
    return _apple_discography(browse_id, name, offset, liked)


def _deezer_discography(artist_id, offset, liked):
    params = urllib.parse.urlencode({"index": offset, "limit": 5})
    page = _artist_json(f"https://api.deezer.com/artist/{artist_id}/albums?{params}")
    albums = [a for a in page["data"] if isinstance(a, dict) and a.get("id") and a.get("title")]
    jobs = {_api_executor.submit(_release_tracks, album): album["id"] for album in albums}
    results = dict(_catalog_jobs(jobs, 12))
    releases = []
    for album in albums:
        if not results.get(album["id"]):
            continue
        cover = album.get("cover_medium") or album.get("cover_big") or ""
        tracks = [_release_track(row, cover, liked) for row in results[album["id"]] if isinstance(row, dict)]
        if not any(tracks):
            continue
        releases.append({
            "id": f"dz_{album['id']}",
            "title": album["title"], "year": (album.get("release_date") or "")[:4],
            "type": {"single": "Сингл", "ep": "EP", "album": "Альбом",
                     "compile": "Сборник"}.get(album.get("record_type"), "Релиз"),
            "tracks": [track for track in tracks if track],
        })
    if not releases:
        raise ValueError("No accessible releases")
    return {"releases": releases, "total": page.get("total"), "partial": len(releases) < len(albums),
            "browse_id": f"dz_art_{artist_id}", "source": "deezer",
            "next": offset + len(page["data"]) if page.get("next") else None}


# --- ПРОФИЛЬ АРТИСТА ---
def get_artist_profile(browse_id: str, name: str, liked_ids: set) -> dict:
    if browse_id.startswith("sc_art_"):
        return _soundcloud_artist_profile(browse_id.removeprefix("sc_art_"), name)
    clean_name = name.strip() if browse_id and name.strip() else _resolve_alias(_extract_primary_artist(name))
    cache_key = (db.current_database(), f"{browse_id}|{clean_name}".lower())
    liked_sigs = db.get_liked_sigs()
    dis_filters = db.get_dislike_filters()
    now = time.time()

    with _cache_lock:
        cached = _artist_cache.get(cache_key)
        if cached and now < cached[1]:
            prof = cached[0]
            songs_copy = [
                {**t, "liked": db.normalize_sig(t["artist"], t["title"]) in liked_sigs}
                for t in prof["top_songs"]
                if db.normalize_sig(t["artist"], t["title"]) not in dis_filters["sigs"]
                and t["video_id"] not in dis_filters["ids"]
            ]
            if songs_copy:
                return {**prof, "top_songs": songs_copy}

    selected_id = re.fullmatch(r"dz_art_([0-9]+)", browse_id)
    apple_id = re.fullmatch(r"it_art_([0-9]+)", browse_id)
    params = urllib.parse.urlencode({
        "term": clean_name, "media": "music", "entity": "album", "country": "RU", "limit": 22,
    })
    jobs = {
        _api_executor.submit(_itunes_get, f"https://itunes.apple.com/search?{params}", 3): "albums",
        _api_executor.submit(_apple_songs, clean_name): "apple",
    }
    match = {} if selected_id else _deezer_artist_match(clean_name, retry=True)
    artist_id = int(selected_id[1]) if selected_id else match.get("id")
    if artist_id:
        if not _portrait_url(match):
            jobs[_api_executor.submit(_artist_portrait, artist_id)] = "portrait"
        jobs[_api_executor.submit(_provider_rows, f"https://api.deezer.com/artist/{artist_id}/top?limit=26",
                                  "data", retry=True)] = "top"
        jobs[_api_executor.submit(_deezer_rows, f"artist/{artist_id}/related", limit=12)] = "related"
    else:
        jobs[_api_executor.submit(_deezer_rows, "search", q=f'artist:"{clean_name}"', limit=32)] = "deezer_search"
    rows = dict(_catalog_jobs(jobs, 7.5))
    artist_key = _artist_key(clean_name)

    def profile_songs(source, catalog_rows):
        songs = []
        is_deezer = source in {"top", "deezer_search"}
        formatter = _format_deezer_track if is_deezer else _format_itunes_catalog_item
        for row in catalog_rows:
            track = formatter(row, liked_sigs, dis_filters)
            if not track or _recording_versions(track["title"], track.get("catalog_version", "")):
                continue
            matches_id = apple_id and track["artist_id"] == browse_id
            # The artist's own top endpoint also contains tracks credited to a collaborator.
            if source != "top" and not matches_id and _artist_key(track["artist"]) != artist_key:
                continue
            track.pop("catalog_rank", None)
            track.pop("catalog_version", None)
            songs.append(track)
        return songs

    apple_songs = profile_songs("apple", rows.get("apple", []))
    if not artist_id:
        candidates = [s.get("artist") or {} for s in rows.get("deezer_search", [])]
        match = next((a for a in candidates if isinstance(a.get("id"), int)
                      and _artist_key(a.get("name") or "") == artist_key), {})
        artist_id = match.get("id")
    top_songs = _merge_and_deduplicate([profile_songs("top", rows.get("top", [])), apple_songs,
                                       profile_songs("deezer_search", rows.get("deezer_search", []))], limit=18)
    albums_by_title = {}
    for row in rows.get("albums", []):
        title = row.get("collectionName") or ""
        collection_id = row.get("collectionId")
        matches_id = apple_id and str(row.get("artistId")) == apple_id[1]
        if not collection_id or not title or (not matches_id and _artist_key(row.get("artistName") or "") != artist_key):
            continue
        albums_by_title.setdefault(_search_key(title), {
            "browse_id": f"it_alb_{collection_id}", "title": title, "artist": clean_name,
            "year": str(row.get("releaseDate") or "")[:4], "type": "Альбом",
            "thumbnail": (row.get("artworkUrl100") or "").replace("100x100bb", "400x400bb"),
        })
    albums = list(albums_by_title.values())
    if len(top_songs) < 4 and clean_name:
        fallbacks = {
            _api_executor.submit(_deezer_rows, "search", q=f'artist:"{clean_name}"', limit=32): "deezer_search",
        }
        if apple_id:
            for country in ("RU", "US"):
                query = urllib.parse.urlencode({"id": apple_id[1], "entity": "song", "country": country, "limit": 35})
                fallbacks[_api_executor.submit(_itunes_get, f"https://itunes.apple.com/lookup?{query}", 3)] = "apple"
        else:
            query = urllib.parse.urlencode({
                "term": clean_name, "media": "music", "entity": "song", "country": "US", "limit": 35,
            })
            fallbacks[_api_executor.submit(_itunes_get, f"https://itunes.apple.com/search?{query}", 3)] = "apple"
        for album in albums[:2]:
            query = urllib.parse.urlencode({
                "id": album["browse_id"].removeprefix("it_alb_"), "entity": "song", "country": "RU",
            })
            fallbacks[_api_executor.submit(_itunes_get, f"https://itunes.apple.com/lookup?{query}", 3)] = "album"
        if not artist_id:
            fallbacks[_api_executor.submit(_deezer_artist_match, clean_name)] = "match"
        else:
            fallbacks[_api_executor.submit(_deezer_rows, f"artist/{artist_id}/top", limit=20)] = "top"
        supplemental = []
        for source, result in _catalog_jobs(fallbacks, 3.5):
            if source == "match":
                match = result
                artist_id = match.get("id")
            else:
                supplemental.append(profile_songs(source, result))
        if artist_id and not top_songs and not any(supplemental) and not selected_id:
            supplemental.append(profile_songs("top", _deezer_rows(f"artist/{artist_id}/top", limit=18)))
        top_songs = _merge_and_deduplicate([top_songs, *supplemental], limit=18)
    main_genre = next((track["genre"] for track in [*apple_songs, *top_songs] if track.get("genre")), "")
    photo = _portrait_url(match) or rows.get("portrait") or ""
    if artist_id and not photo:
        for row in rows.get("top", []):
            credit = row.get("artist") or {}
            if credit.get("id") == artist_id and _portrait_url(credit):
                photo = _portrait_url(credit)
                break
    apple_artist = next((t["artist_id"] for t in apple_songs if t.get("artist_id")), "")

    similar_artists = [
        {"browse_id": f"dz_art_{row['id']}", "name": row["name"], "thumbnail": row.get("picture_medium") or ""}
        for row in rows.get("related", [])
        if isinstance(row.get("id"), int) and row.get("name")
        and _artist_key(row["name"]) != _artist_key(clean_name)
        and db.normalize_artist(row["name"]) not in dis_filters["artists"]
    ][:6]
    if not similar_artists:
        similar_artists = [
            {"browse_id": "", "name": name, "thumbnail": ""}
            for name in SIMILAR_ARTISTS_GRAPH.get(clean_name.lower(), [])[:6]
            if db.normalize_artist(name) not in dis_filters["artists"]
        ]

    profile = {
        "browse_id": browse_id,
        "discography_id": f"dz_art_{artist_id}" if artist_id else browse_id or apple_artist,
        "photo_fallback": f"https://api.deezer.com/artist/{artist_id}/image?size=big" if artist_id else "",
        "name": clean_name or "Исполнитель",
        "photo": photo,
        "subscribers": main_genre or "Официальный каталог",
        "top_songs": top_songs,
        "albums": albums[:12],
        "similar_artists": similar_artists
    }

    if top_songs and photo:
        with _cache_lock:
            _cache_page(_artist_cache, cache_key, profile, time.time() + 900, 24)
    return profile

# --- ТРЕКИ АЛЬБОМА ---
def get_album_tracks(browse_id: str, liked_ids: set, fallback_title: str = "", fallback_artist: str = "") -> dict:
    cache_key = (db.current_database(), f"{browse_id}|{fallback_artist}|{fallback_title}".lower())
    liked_sigs = db.get_liked_sigs()
    now = time.time()

    with _cache_lock:
        cached = _album_cache.get(cache_key)
        if cached and now < cached[1]:
            alb = cached[0]
            tracks_copy = [{**t, "liked": db.normalize_sig(t["artist"], t["title"]) in liked_sigs} for t in alb["tracks"]]
            return {**alb, "tracks": tracks_copy}

    if browse_id.startswith("it_alb_") or browse_id.startswith("itunes_alb_"):
        col_id = browse_id.replace("it_alb_", "").replace("itunes_alb_", "")
        rows = _itunes_get(f"https://itunes.apple.com/lookup?id={urllib.parse.quote(col_id)}&entity=song&country=RU", 5)
        alb_title = fallback_title or "Альбом"
        alb_artist = fallback_artist or "Исполнитель"
        alb_thumb = ""
        alb_year = ""
        tracks = []

        for r in rows:
            if r.get("wrapperType") == "collection":
                alb_title = r.get("collectionName") or alb_title
                alb_artist = r.get("artistName") or alb_artist
                alb_thumb = (r.get("artworkUrl100") or "").replace("100x100bb", "400x400bb")
                alb_year = str(r.get("releaseDate") or "")[:4]
            elif r.get("wrapperType") == "track":
                t_name = _clean_title(r.get("trackName") or "Трек")
                t_art = _extract_primary_artist(r.get("artistName") or alb_artist)
                dur_sec = int(float(r.get("trackTimeMillis") or 0) / 1000)
                if dur_sec < 60:
                    continue
                sig = db.normalize_sig(t_art, t_name)
                vid_key = f"q:{t_art} - {t_name}"
                tracks.append({
                    "video_id": vid_key,
                    "title": t_name,
                    "artist": t_art,
                    "thumbnail": alb_thumb or (r.get("artworkUrl100") or "").replace("100x100bb", "400x400bb"),
                    "duration": _fmt_sec(dur_sec),
                    "liked": sig in liked_sigs
                })

        if tracks:
            result = {
                "browse_id": browse_id,
                "title": alb_title,
                "artist": alb_artist,
                "year": alb_year,
                "thumbnail": alb_thumb,
                "tracks": tracks
            }
            with _cache_lock:
                _cache_page(_album_cache, cache_key, result, time.time() + 900, 32)
            return result

    res = search_catalog(f"{fallback_artist} {fallback_title}", liked_ids, "tracks")
    return {
        "browse_id": browse_id,
        "title": fallback_title or "Альбом",
        "artist": fallback_artist or "Исполнитель",
        "year": "",
        "thumbnail": res["tracks"][0]["thumbnail"] if res["tracks"] else "",
        "tracks": res["tracks"]
    }

def wave_track_key(track: dict) -> str:
    artist = _resolve_alias(_extract_primary_artist(track["artist"], track["title"]))
    return db.normalize_sig(artist, _clean_title(track["title"]))


def _primary_credit(name):
    return re.split(r"\s*,\s*|\s+(?:feat\.?|ft\.?)\s+", name, maxsplit=1, flags=re.I)[0].strip()


def _artist_key(name):
    name = _primary_credit(name)
    exact = _search_text(name)
    return _search_key(ARTIST_ALIASES.get(exact, name)).replace(" ", "")


def _portrait_url(artist):
    return artist.get("picture_big") or artist.get("picture_medium") or artist.get("picture_xl") or ""


def _artist_portrait(artist_id):
    artist = json.loads(_http_get(f"https://api.deezer.com/artist/{artist_id}", timeout=3))
    if isinstance(artist, dict) and artist.get("id") == artist_id:
        return _portrait_url(artist)
    return ""


def _deezer_artist_match(name, *, retry=False):
    expected = _artist_key(name)
    query = urllib.parse.urlencode({"q": name, "limit": 12})
    rows = _provider_rows(f"https://api.deezer.com/search/artist?{query}", "data", retry=retry)
    matches = [row for row in rows if _artist_key(row.get("name") or "") == expected
               and isinstance(row.get("id"), int)]
    if matches:
        return max(matches, key=lambda row: row.get("nb_fan") or 0)
    return {}


def _deezer_artist_id(name):
    return _deezer_artist_match(name).get("id")


def _apple_songs(term):
    params = urllib.parse.urlencode({
        "term": term, "media": "music", "entity": "song", "country": "RU", "limit": 45,
    })
    return _itunes_get(f"https://itunes.apple.com/search?{params}", 2.5)


def _similar_recordings(artist, title):
    base = "https://labs.api.listenbrainz.org"
    query = urllib.parse.urlencode({"artist_credit_name": artist, "recording_name": title})
    matches = _provider_rows(f"{base}/acr-lookup/json?{query}")
    if not matches:
        return []
    mbid = matches[0].get("recording_mbid")
    if not isinstance(mbid, str) or not re.fullmatch(r"[a-f0-9-]{36}", mbid):
        return []
    query = urllib.parse.urlencode({
        "recording_mbids": mbid,
        "algorithm": "session_based_days_7500_session_300_contribution_5_threshold_15_limit_50_skip_30",
    })
    return _provider_rows(f"{base}/similar-recordings/json?{query}")


def _catalog_recording(artist, title, liked_sigs, dis):
    artist_key, title_key = _artist_key(artist), _search_key(title)
    for row in _deezer_rows("search", q=f"{artist} {title}", limit=12):
        track = _format_deezer_track(row, liked_sigs, dis)
        if track and _artist_key(track["artist"]) == artist_key and _search_key(track["title"]) == title_key:
            return track
    return None


def _wave_artist_id(name, seed, liked_sigs, dis):
    if seed:
        track = _catalog_recording(name, seed["title"], liked_sigs, dis)
        if track and track["artist_id"].startswith("dz_art_"):
            return int(track["artist_id"].removeprefix("dz_art_"))
    return _deezer_artist_id(name)


def _listening_interest(track):
    direct = track.get("direct_ms", 0) / 1000
    wave = track.get("wave_ms", 0) / 1000
    duration = _parse_duration_sec(track.get("duration")) or 180
    # Early skips are handled separately by WaveRanker. Replays help, but a loop cannot dominate the profile.
    threshold = max(15, min(60, duration * 0.30))
    if direct + wave < threshold:
        return 0
    return min(1.25, ((direct + wave * 0.45) / max(45, duration)) ** 0.5 * 0.8)


def _wave_seeds(seed_tracks, liked_ids, disliked_artists):
    names, favorites, history, listened = {}, {}, {}, {}
    for track in seed_tracks:
        name = _primary_credit(track["artist"])
        name = ARTIST_ALIASES.get(_search_text(name), name)
        key = _artist_key(name)
        if not key or name == "Исполнитель" or db.normalize_artist(name) in disliked_artists:
            continue
        names.setdefault(key, name)
        interest = _listening_interest(track)
        if "direct_rank" in track:
            # Positive votes can reach the server before the next listening-time flush.
            interest = max(.7, interest) + .55 / (1 + track["direct_rank"] / 4)
        elif track.get("manual_positive"):
            # A deliberate vote in autoplay is a preference, not fabricated play time.
            interest = max(.7, interest)
        if track.get("liked") or track["video_id"] in liked_ids:
            favorites.setdefault(key, []).append({**track, "liked": True, "interest": 1 + interest})
        elif interest:
            listened.setdefault(key, []).append({**track, "interest": interest})
        elif "direct_ms" not in track and key not in history:
            history[key] = [track]
    return names, favorites, history, listened


def _wave_suggestions(rows):
    scores = [row["score"] for row in rows if isinstance(row.get("score"), (int, float))]
    if not scores:
        return
    minimum = max(25, max(scores) * 0.28)
    for index, row in enumerate(rows[:15]):
        artist, title, score = row.get("artist_credit_name"), row.get("recording_name"), row.get("score")
        if artist and title and isinstance(score, (int, float)) and score >= minimum:
            yield artist, title, 15 - index


def _title_script(title):
    letters = Counter("cyrillic" if "CYRILLIC" in unicodedata.name(ch, "") else
                      "latin" if "LATIN" in unicodedata.name(ch, "") else "other"
                      for ch in title if ch.isalpha())
    return max(letters, key=letters.get) if letters else "other"


# Point budgets for the five normalized components, not quotas of songs.
WAVE_WEIGHTS = {"library": 40, "recent": 15, "listening": 20, "sound": 15, "explore": 10}
RECENT_LIKES = 20


def _listen_strength(track):
    return max(0., track.get("interest", 0) - int(bool(track.get("liked"))))


class WaveTaste:
    """Summarize every eligible song before making a bounded set of catalogue calls."""
    def __init__(self, taste):
        self.by_artist = {}
        self.scripts = Counter()
        for key, tracks in taste.items():
            totals = Counter()
            for t in tracks:
                features = (int(bool(t.get("liked"))), int(bool(t.get("recent_like"))), _listen_strength(t))
                script = _title_script(t["title"])
                for field, value in zip(("library", "recent", "listening"), features):
                    totals[field] += value
                    self.scripts[script, field] += value
            # Diminishing returns stop a large album swallowing the mix.
            self.by_artist[key] = tuple((n / (n + scale)) ** .5 for n, scale in (
                (totals["library"], 3), (totals["recent"], 1), (totals["listening"], 2)))

    def languages(self):
        totals = Counter()
        weights = Counter()
        for (_, field), value in self.scripts.items():
            totals[field] += value
        for (script, field), value in self.scripts.items():
            if value:
                weights[script] += WAVE_WEIGHTS[field] * value / totals[field]
        return dict(weights)

    def affinity(self, key):
        library, recent, listening = self.by_artist.get(key, (0., 0., 0.))
        return (library * WAVE_WEIGHTS["library"], recent * WAVE_WEIGHTS["recent"],
                listening * WAVE_WEIGHTS["listening"])


def _wave_profile(favorites, listened, *, first_page=True, profile=None):
    if profile is None:
        combined = {k: list(v) for k, v in favorites.items()}
        for k, tracks in listened.items():
            combined.setdefault(k, []).extend(tracks)
        profile = WaveTaste(combined)
    # A full listen to a saved track still qualifies for a timed lookup.
    liked_count = sum(map(len, favorites.values()))
    timed_pool = [(k, t) for k, songs in listened.items() for t in songs]
    timed_pool.extend((k, {**t, "interest": _listen_strength(t)}) for k, songs in favorites.items()
                      for t in songs if "direct_rank" in t and t.get("direct_ms") and _listen_strength(t))
    timed = db.rotate_listened(timed_pool, max(2, 6 - liked_count), first_page=first_page)
    batch = db.rotate_wave_seeds(favorites, batch_size=6-len(timed), reserved=timed)
    return profile.languages(), batch + timed


RADIO_LIMIT = 10

def _mix_wave_tracks(familiar, discovery, recent_artists, weights=None, liked=None, discovery_target=2/3, *, size=RADIO_LIMIT, flexible=False):
    liked = {k: list(v) for k, v in (liked or {}).items()}
    weights = weights or {}
    exposure = Counter()
    pools = {
        artist: (is_discovery, sorted(
            (rating, key, track) for key, (rating, track) in pool.items()
        )[-limit:])
        for group, is_discovery, limit in ((familiar, False, 8), (discovery, True, 3))
        for artist, pool in group.items()
    }
    recent = [_artist_key(name) for name in recent_artists]
    last_seen = {key: i - len(recent) for i, key in enumerate(recent)}
    artist_plays = Counter(recent)
    # A thin catalogue response must not fill a whole page with A-B-A-B.
    # Return a short page so the player can rotate seeds before continuing.
    artist_limit = 2
    page_plays = Counter()
    discovery_count = 0
    favorite_count = 0
    tracks = []
    seen = set()
    # Start each page with two non-favorites, even if the previous page ended
    # on a favorite. A depleted catalog must not turn into a likes-only tail.
    next_like = 2
    while (pools or liked) and len(tracks) < min(size, RADIO_LIMIT):
        # Keep the page boundary under the same spacing rules as the rest of the queue.
        eligible = [artist for artist in pools
                    if page_plays[artist] < artist_limit
                    and len(tracks) - last_seen.get(artist, -100) >= 5]
        if flexible and not eligible:
            # Relax spacing only for a thin thematic page. Never repeat a recording.
            remaining = [a for a in pools if page_plays[a] < artist_limit]
            if remaining:
                oldest = min(last_seen.get(a, -100) for a in remaining)
                if oldest < len(tracks)-1 or not tracks:
                    eligible = [a for a in remaining if last_seen.get(a, -100) == oldest]
        choices = [artist for artist in liked
                   if page_plays[artist] < artist_limit
                   and len(tracks) - last_seen.get(artist, -100) >= 5]
        if choices and len(tracks) >= next_like:
            artist = max(choices, key=lambda k: (
                -page_plays[k], liked[k][-1][0], -artist_plays[k], liked[k][-1][1]))
            _, _, track_key, track = liked[artist].pop()
            if not liked[artist]:
                del liked[artist]
            next_like = len(tracks) + 5
            favorite_count += 1
            is_discovery = False
        elif not eligible:
            break
        else:
            def balance(key):
                script = _title_script(pools[key][1][-1][2]["title"])
                if not weights:
                    return 0
                expected = (len(tracks) + 1) * weights.get(script, 0) / sum(weights.values())
                return min(3, expected - exposure[script])

            # Gradually correct drift instead of forcing a fixed song quota.
            # Saved songs have separate slots. In short batches counting them as
            # familiar suggestions crowds out artists learned from listening.
            deficit = (len(tracks) - favorite_count + 1) * discovery_target - discovery_count
            want_discovery = deficit > .5
            correction = min(32, 7 + 7 * abs(deficit - .5))
            def relevance(key):
                discovery, options = pools[key]
                rating = options[-1][0][0]
                # Bound each penalty. One past play must not outweigh a strong match.
                return (rating + correction * (discovery == want_discovery)
                        - 5 * min(4, artist_plays[key])
                        - 2 * max(0, 10 - len(tracks) + last_seen.get(key, -100))
                        + max(-18, 7 * balance(key)) + random.uniform(0, 2))

            # Make room for a strong match on its second play, without lifting the hard spacing cap.
            artist = max(eligible, key=lambda key: relevance(key) - 22 * page_plays[key])
            is_discovery, pool = pools[artist]
            _, track_key, track = pool.pop()
            if not pool:
                del pools[artist]
        if track_key in seen:
            continue
        seen.add(track_key)
        last_seen[artist] = len(tracks)
        page_plays[artist] += 1
        discovery_count += int(is_discovery)
        tracks.append(track)
        exposure[_title_script(track["title"])] += 1
        artist_plays[artist] += 1
    return tracks


def _wave_language(artist, title):
    # Catalogue metadata has no reliable vocal language. Ignore guest credits.
    title = _clean_title(title)
    if re.search("[іїєґў]", title, re.I):
        return "foreign"
    if _title_script(title) == "cyrillic":
        return "ru"
    if _title_script(_primary_credit(artist)) == "cyrillic":
        return "ru"
    return "foreign"


DIRECT_SOURCES = {"likes", "playlist", "album", "artist_page", "mood", "search"}


class WaveRanker:
    """Profile-local Beta-Bernoulli bandit. Sample once per arm per page."""
    def __init__(self, feedback):
        self.arms = defaultdict(lambda: [2., 2.])
        self.draws = {}
        self.skips = set()
        self.direct = {}
        # Separate autoplay outcomes from deliberate choices when tuning exploration.
        familiar, discovery = [2., 2.], [2., 2.]
        seen = set()
        for i, (artist, signature, source, enjoyed) in enumerate(feedback):
            weight = 0.5 ** (i / 60)
            if i < 32 and signature not in seen and not enjoyed:
                self.skips.add(signature)
            if enjoyed and source in DIRECT_SOURCES and signature not in seen:
                self.direct[signature] = len(self.direct)
            if source in ("artist", "liked", "related", "recording"):
                group = discovery if source in ("related", "recording") else familiar
                group[0 if enjoyed else 1] += weight
            seen.add(signature)
            for arm in (("artist", _artist_key(artist)), ("source", source)):
                self.arms[arm][0 if enjoyed else 1] += weight

        difference = discovery[0]/sum(discovery) - familiar[0]/sum(familiar)
        self.discovery_target = min(.75, max(.30, 2/3 + .65 * difference))

    def signal(self, arm):
        if arm not in self.arms:
            return 0.
        if arm not in self.draws:
            a, b = self.arms[arm]
            # Blend exploration with the posterior mean for small samples.
            self.draws[arm] = 0.75 * a / (a + b) + 0.25 * random.betavariate(a, b) - 0.5
        return self.draws[arm]

    def feedback_points(self, key, source, listening):
        # Positive reactions use the remaining part of the listening budget.
        # Negative reactions are separate penalties, even without listening data.
        room = max(0., WAVE_WEIGHTS["listening"] - listening)
        artist = self.signal(("artist", key))
        origin = self.signal(("source", source))
        return (artist * (1.4 * room if artist >= 0 else 52),
                origin * (.6 * room if origin >= 0 else 28))


def _taste_groups(seed_tracks, liked_ids, dis, model, mode):
    # Apply recency globally before language filtering. Every like is a
    # library signal; the newest twenty receive a second, bounded signal.
    seeds_for_mode = []
    remaining_recent = RECENT_LIKES
    for track in seed_tracks:
        sig = db.normalize_sig(track["artist"], track["title"])
        if track.get("liked") or track["video_id"] in liked_ids:
            track = {**track, "recent_like": remaining_recent > 0}
            remaining_recent = max(0, remaining_recent - 1)
        if sig in model.direct:
            track = {**track, "direct_rank": model.direct[sig]}
        if mode in ("ru", "foreign") and _wave_language(track["artist"], track["title"]) != mode:
            continue
        seeds_for_mode.append(track)
    names, favorites, history, listened = _wave_seeds(seeds_for_mode, liked_ids, dis["artists"])
    # Repeated early skips shouldn't keep seeding searches via accumulated play time.
    listened = {k: [t for t in songs if db.normalize_sig(t["artist"], t["title"]) not in model.skips]
                for k, songs in listened.items()}
    listened = {k: songs for k, songs in listened.items() if songs}
    history = {k: songs for k, songs in history.items()
               if db.normalize_sig(songs[0]["artist"], songs[0]["title"]) not in model.skips}
    taste = {key: songs[:] for key, songs in favorites.items()}
    for key, songs in listened.items():
        taste.setdefault(key, []).extend(songs)
    return names, favorites, history, listened, taste


def _rank_reasons(factors):
    for key, label in (
        ("artist", "Реакции на артиста"),
        ("source", "Реакции на похожие рекомендации"),
        ("sound", "Звучание трека" if factors.get("direct_sound") else "Звучание других песен артиста"),
    ):
        value = factors.get(key, 0)
        if value:
            yield f"{label} · {value:+.1f}".replace(".", ",") + " к оценке"


def _wave_reason(track, links, taste, profile, names, matches, anchor, mode):
    # Explain the actual retrieval path separately from later score adjustments.
    if track.get("liked"):
        return "Из «Любимого». Волна чередует сохранённые песни с другими рекомендациями."
    source = track["wave_source"]
    lines = []
    if anchor:
        lines.append(f"Волна по треку «{anchor['title']}» — {anchor['artist']}.")
    if links:
        seed = max(links, key=lambda k: (sum(profile.affinity(k)) * links[k], links[k]))
        artist = names.get(seed) or seed
        songs = taste.get(seed, [])
        if source == "related":
            lines.append(f"По данным каталога, музыка {track['artist']} похожа на музыку {artist}.")
        elif source == "recording":
            match = matches.get((track["wave_key"], seed))
            if match:
                lines.append(f"Каталог нашёл сходство с песней «{match}» — {artist}.")
            else:
                lines.append(f"Песня из подборки похожих на музыку {artist}.")
        elif not songs:
            lines.append("Стартовая подборка. Пока мало данных о твоих предпочтениях.")
        elif not anchor:
            lines.append(f"Волна выбрала другую песню знакомого исполнителя — {artist}.")
        if not anchor and songs:
            saved = next((t for t in songs if t.get("liked")), None)
            heard = max(songs, key=_listen_strength)
            if heard.get("manual_positive"):
                lines.append(f"Ты вручную засчитал «{heard['title']}» — {artist}.")
            elif saved is heard and _listen_strength(heard) > 0:
                lines.append(f"Повлияли лайк и прослушивание песни «{heard['title']}» — {artist}.")
            else:
                if saved:
                    lines.append(f"В «Любимом» есть «{saved['title']}» — {artist}.")
                if _listen_strength(heard) > 0:
                    lines.append(f"Учтено прослушивание «{heard['title']}» — {artist}.")
                elif not saved:
                    lines.append(f"Из истории прослушиваний — «{heard['title']}».")
    if mode == "discover":
        lines.append("В режиме «Незнакомое» приоритет у новых для тебя исполнителей.")
    lines.extend(_rank_reasons(track["wave_factors"]))
    return "\n".join(lines)[:1950]


def get_personalized_recommendations(
    seed_tracks: list[dict], liked_ids: set, *, page: int = 0, exclude: set[str] | None = None,
    recent_artists: list[str] | None = None, mode: str = "all", anchor: dict | None = None, size: int = RADIO_LIMIT,
    expansion: int = 0,
) -> dict:
    liked_sigs = db.get_liked_sigs()
    dis = db.get_dislike_filters()
    feedback = [] if anchor else db.wave_feedback(details=True)
    model = WaveRanker([row[:4] for row in feedback])
    names, favorites, history, listened, taste = _taste_groups(seed_tracks, liked_ids, dis, model, mode)
    if anchor:
        name = _primary_credit(anchor["artist"])
        key = _artist_key(name)
        if not key or not anchor["title"].strip() or db.normalize_artist(name) in dis["artists"]:
            return {"tracks": [], "basis": ""}
        names, taste = {key: name}, {key: [anchor]}
        favorites, listened = {}, {}
    elif not taste:
        taste = history
    profile = WaveTaste(taste)
    sonic = SonicProfile(taste)
    recent = list(taste)
    basis = ", ".join(names[key] for key in recent[:3])
    if not recent:
        defaults = ("Земфира", "Баста", "Кино")
        if mode == "foreign":
            defaults = ("The Weeknd", "Arctic Monkeys", "Kendrick Lamar")
        elif mode in ("all", "discover"):
            defaults += ("The Weeknd", "Arctic Monkeys")
        for name in defaults:
            if db.normalize_artist(name) not in dis["artists"]:
                key = _artist_key(name)
                names[key], taste[key] = name, []
        recent = list(taste)
    if not recent:
        return {"tracks": [], "basis": basis}

    cached = db.wave_neighbors() if favorites or listened else {}
    if anchor:
        # Keep the same recording for all pages, independent of likes and their rotation.
        weights, batch = {}, [(recent[0], anchor)]
    else:
        weights, batch = _wave_profile(favorites, listened, first_page=page == 0, profile=profile)
    if batch:
        selected = list(dict.fromkeys(key for key, _ in batch))
    else:
        offset = page % len(recent)
        selected = (recent[offset:] + recent[:offset])[:4]
    # Rotate additional liked artists when the network batch is concentrated.
    last_positions = {_artist_key(name): i for i, name in enumerate(recent_artists or ())}
    remaining = [key for key in recent if key not in selected]
    strength = {key: sum(profile.affinity(key)) for key in recent}
    remaining.sort(key=lambda key: (last_positions.get(key, -1), -strength[key]))
    selected.extend(remaining[:max(0, 8 - len(selected))])
    basis = ", ".join(names[key] for key in selected[:4])
    excluded = set(exclude or ())
    if anchor:
        basis = f"{anchor['artist']} — {anchor['title']}"
        excluded.update((anchor["video_id"], wave_track_key(anchor)))
    played = db.recently_played_tracks()
    # The current queue also contains played songs. Count each recording only once.
    played_artists = {}
    for track in played:
        key = wave_track_key(track)
        if key not in excluded:
            played_artists.setdefault(key, track["artist"])
    recent_keys = set(played_artists)
    if not anchor:
        excluded.update(wave_track_key(t) for t in played if t.get("cooling"))
    known_artists = set(taste) | {_artist_key(t["artist"]) for t in played}
    if mode == "discover":
        excluded.update(recent_keys)
        excluded.update(wave_track_key(t) for t in seed_tracks)
        known_artists.update(_artist_key(t["artist"]) for t in seed_tracks)
    recent_artists = [*reversed(list(played_artists.values())[:40]), *(recent_artists or [])]
    recent_counts = Counter(_artist_key(name) for name in recent_artists)
    blocked_sigs = dis["sigs"] | model.skips
    excluded_sigs = blocked_sigs if anchor else liked_sigs | blocked_sigs
    # Keep the saved recording ID, even when the catalogue has another version.
    liked_pool = defaultdict(list)
    if mode != "discover":
        age = {key: i for i, key in enumerate(played_artists)}
        for artist, songs in favorites.items():
            for song in songs:
                key = wave_track_key(song)
                if (key in excluded or song["video_id"] in excluded or song["video_id"] in dis["ids"]
                        or db.normalize_sig(song["artist"], song["title"]) in blocked_sigs
                        or db.normalize_artist(song["artist"]) in dis["artists"]):
                    continue
                # Keep recency a bonus, not a cut-off for older favorites.
                chance = sum(profile.affinity(artist)) + WAVE_WEIGHTS["recent"] * song.get("recent_like", False)
                chance += WAVE_WEIGHTS["listening"] * min(1., _listen_strength(song))
                saved = {k: song[k] for k in ("video_id", "title", "artist", "duration", "thumbnail") if k in song}
                liked_pool[artist].append((age.get(key, len(age)), random.random() * (20 + chance), key,
                                           {**saved, "liked": True, "wave_key": key}))
            if artist in liked_pool:
                liked_pool[artist].sort(key=lambda row: row[:2])
    excluded.update(wave_track_key(track) for tracks in favorites.values() for track in tracks)
    seeds = {key: taste[key][0] for key in selected if taste[key]}
    seeds.update(batch)
    specific = {
        _wave_executor.submit(_similar_recordings, track["artist"], track["title"]): (track["video_id"], "similar")
        for key, track in batch if track["video_id"] not in cached
    }
    discovery = {}
    familiar = {}
    relationships = {}
    related_keys = {}
    related_names = set()
    supporters = defaultdict(dict)
    # Pipeline the second lookup as soon as each artist resolves.
    jobs = specific
    if anchor:
        seed_key = selected[0]
        seed_name = names[seed_key]
        neighbors = SIMILAR_ARTISTS_GRAPH.get(seed_name.casefold(), [])
        if not neighbors:
            neighbors = [a for a, group in SIMILAR_ARTISTS_GRAPH.items()
                         if any(_artist_key(n) == seed_key for n in group)]
        if neighbors:
            offset = (page * 4) % len(neighbors)
            for other in (neighbors[offset:] + neighbors[:offset])[:5]:
                jobs[_api_executor.submit(_apple_songs, other)] = (_artist_key(other), "peer")
        jobs[_api_executor.submit(soundcloud.search_tracks, seed_name, limit=14)] = (seed_key, "sc")
    artist_ids = {}
    def top_songs(aid, limit, depth):
        params = {"limit": limit}
        if depth:
            params["index"] = limit * depth
        return _deezer_rows(f"artist/{aid}/top", **params)

    pending = {_wave_executor.submit(_wave_artist_id, names[k], seeds.get(k), liked_sigs, dis): k
               for k in selected}
    for key, artist_id in _catalog_jobs(pending, 3.4):
        if artist_id:
            artist_ids[key] = artist_id
            jobs[_wave_executor.submit(_deezer_rows, f"artist/{artist_id}/related", limit=24)] = (key, "related")
            jobs[_wave_executor.submit(top_songs, artist_id, 42, expansion)] = (key, "top")
            if anchor:
                jobs[_wave_executor.submit(_deezer_rows, f"artist/{artist_id}/radio", limit=40)] = (key, "radio")
    for key in selected:
        if key not in artist_ids:
            jobs[_wave_executor.submit(_apple_songs, names[key])] = (key, "apple")

    def transferred(links):
        # Different seeds may agree on an artist. Use the strongest evidence
        # per channel without counting the same seed twice or exceeding its budget.
        scores = [0., 0., 0.]
        for seed_key, similarity in links.items():
            for i, value in enumerate(profile.affinity(seed_key)):
                scores[i] = max(scores[i], value * similarity)
        return scores

    # Keep only candidate metadata, never a precomputed second queue. Reapply
    # the current account's filters, feedback and artist spacing on every use.
    reserve_key = (db.current_database(), mode, anchor["video_id"] if anchor else None)
    candidates_by_artist = defaultdict(list)
    origins = {}
    matches = {}

    def collect(track, links, rank_floor=0, source="artist", *, remember=True):
        if not track or track.get("catalog_rank", 0) < rank_floor:
            return
        artist, title = track["artist"], track["title"]
        if mode in ("ru", "foreign") and _wave_language(artist, title) != mode:
            return
        artist_key = _artist_key(artist)
        key = wave_track_key(track)
        if (key in excluded or track["video_id"] in excluded
                or db.normalize_sig(artist, title) in excluded_sigs
                or track["video_id"] in dis["ids"] or db.normalize_artist(artist) in dis["artists"]
                or _recording_versions(title, track.get("catalog_version", ""))
                or re.search(r"\b(tribute|karaoke|трибьют|караоке)\b", _search_key(artist))):
            return
        is_discovery = artist_key not in taste
        pool = (discovery if is_discovery else familiar).setdefault(artist_key, {})
        popularity = track.get("catalog_rank") or 0
        origin = links
        if not is_discovery:
            links = {**links, artist_key: 1.}
        library, recent_bonus, listening = transferred(links)
        artist_vote, origin_vote = model.feedback_points(artist_key, source, listening)
        sound_fit = WAVE_WEIGHTS["sound"] * sonic.fit(track)
        novelty = WAVE_WEIGHTS["explore"] if artist_key not in known_artists else 0
        adjustment = artist_vote + origin_vote + sound_fit
        score = library + recent_bonus + listening + adjustment + novelty
        # For a cold start or track radio, catalogue similarity is the only seed.
        if anchor or not (favorites or listened):
            score += 40 * max(links.values(), default=0.)
        rating = (score, popularity)
        if remember and len(candidates_by_artist[artist_key]) < 4:
            candidates_by_artist[artist_key].append((key, (track, origin, source)))
        track = {**track, "wave_source": source, "wave_delta": round(adjustment, 1),
                 "wave_factors": {
                     "artist": round(artist_vote, 1), "source": round(origin_vote, 1),
                     "sound": round(sound_fit, 1), "direct_sound": track["video_id"] in sonic.by_id,
                 }}
        if key not in pool or rating > pool[key][0]:
            origins[key] = origin
            pool[key] = (rating, {**track, "wave_key": key})

    fresh = {}
    for (key, source), rows in _catalog_jobs(jobs, 3.5):
        if source == "similar":
            fresh[key] = list(_wave_suggestions(rows))
            continue
        if source == "related":
            for position, row in enumerate(rows[:24]):
                artist = row.get("name") or ""
                artist_id, fans = row.get("id"), row.get("nb_fan")
                artist_key = _artist_key(artist)
                if (not artist_key or artist_key in selected or db.normalize_artist(artist) in dis["artists"]
                        or not isinstance(artist_id, int) or not isinstance(fans, int) or fans < (1000 if anchor else 10000)):
                    continue
                related_names.add(artist_key)
                related_keys[artist_id] = artist_key
                supporters[artist_id][key] = max(supporters[artist_id].get(key, 0.), .83 - position * .022)
            continue
        for row in rows:
            if source == "radio":
                collect(_format_deezer_track(row, liked_sigs, dis), {key: .85}, source="related")
                continue
            if source == "peer":
                track = _format_itunes_catalog_item(row, liked_sigs, dis, True)
                if track and _artist_key(track["artist"]) == key:
                    collect(track, {seed_key: .72}, source="related")
                continue
            if source == "sc":
                track = _soundcloud_track(row, liked_sigs, dis)
                if (track and _artist_key(track["artist"]) == key
                        and 60 <= _parse_duration_sec(track["duration"]) <= 540):
                    collect(track, {key: .9})
                continue
            if source == "apple":
                track = _format_itunes_catalog_item(row, liked_sigs, dis, True)
                if not track or _artist_key(track["artist"]) != key:
                    continue
            else:
                track = _format_deezer_track(row, liked_sigs, dis)
                if not track or track["artist_id"] != f"dz_art_{artist_ids[key]}":
                    continue
            collect(track, {key: 1.})

    if fresh:
        if not anchor:
            db.save_wave_neighbors(fresh)
        cached.update(fresh)
    similar_tracks = {}
    links_by_song = defaultdict(dict)
    for seed_key, songs in taste.items():
        for seed in songs:
            for artist, title, rank in cached.get(seed["video_id"], ()):
                if mode in ("ru", "foreign") and _wave_language(artist, title) != mode:
                    continue
                signature = wave_track_key({"artist": artist, "title": title})
                if (signature in excluded or signature in excluded_sigs
                        or db.normalize_artist(artist) in dis["artists"]):
                    continue
                links = links_by_song[signature]
                closeness = .7 + .02 * min(15, max(0, rank))
                if closeness > links.get(seed_key, 0):
                    links[seed_key] = closeness
                    matches[signature, seed_key] = seed["title"]
                similar_tracks[signature] = (artist, title)
    candidates = []
    for sig, (artist, title) in similar_tracks.items():
        links = links_by_song[sig]
        rank = sum(transferred(links)) + 8 * max(links.values()) + min(6, 2 * (len(links)-1))
        rank -= 5 * min(4, recent_counts[_artist_key(artist)])
        candidates.append((rank, artist, title, sig))
    lookups = {}
    chosen_artists = set()
    for _, artist, title, sig in sorted(candidates, reverse=True):
        if _artist_key(artist) in chosen_artists:
            continue
        if len(chosen_artists) >= 8:
            break
        chosen_artists.add(_artist_key(artist))
        job = _wave_executor.submit(_catalog_recording, artist, title, liked_sigs, dis)
        rank_floor = 0 if anchor else (300000 if _artist_key(artist) in related_names else 500000)
        lookups[job] = (links_by_song[sig], rank_floor, "song")
    for aid, links in supporters.items():
        relationships[aid] = sum(transferred(links)) + 8 * max(links.values()) + min(9, 3 * (len(links)-1))
    if relationships:
        # Do not rotate poorly matched artists to the front just because the page changed.
        def related_score(aid):
            key = related_keys[aid]
            return (relationships[aid] + 100 * model.signal(("artist", key))
                    - 12 * min(4, recent_counts[key]) - 24 * (key in last_positions)
                    + random.uniform(0, 6))
        ranked = sorted(relationships, key=related_score, reverse=True)
        offset = min(12 * expansion, len(ranked))
        choices = (ranked[offset:] + ranked[:offset])[:12]
        for artist_id in choices:
            # Start new related artists at their most popular songs.
            depth = expansion if artist_id in ranked[:12] else 0
            job = _wave_executor.submit(top_songs, artist_id, 26, depth)
            lookups[job] = (supporters[artist_id], 0 if anchor else 300000, f"dz_art_{artist_id}")
    for (links, rank_floor, artist_id), result in _catalog_jobs(lookups, 3.4):
        if artist_id == "song":
            collect(result, links, rank_floor, "recording")
            continue
        for row in result:
            track = _format_deezer_track(row, liked_sigs, dis)
            if track and track["artist_id"] == artist_id:
                collect(track, links, rank_floor, "related")

    now = time.monotonic()
    with _cache_lock:
        reserve, expiry = _wave_reserve.get(reserve_key, ({}, 0))
        if now >= expiry:
            reserve = {}
        if candidates_by_artist:
            updated = dict(reserve)
            for entries in candidates_by_artist.values():
                for key, candidate in entries:
                    updated.pop(key, None)
                    updated[key] = candidate
            _cache_page(_wave_reserve, reserve_key, dict(list(updated.items())[-200:]), now + 1800, 4)
    if expansion or len(familiar) + len(discovery) < 5:
        for track, links, source in reserve.values():
            active = {k: v for k, v in links.items() if k in taste}
            if source == "recording":
                # Cached similarities must still have a live, enabled seed.
                active = links_by_song.get(wave_track_key(track), {})
            if active:
                collect(track, active, source=source, remember=False)

    def fresh_pool(pool):
        fresh = {}
        for artist, songs in pool.items():
            choices = {key: value for key, value in songs.items() if key not in recent_keys}
            if choices:
                fresh[artist] = choices
        return fresh

    if mode == "discover":
        # Prioritize unheard artists, then fill short pages with unheard songs.
        new_artists = {key: songs for key, songs in discovery.items() if key not in known_artists}
        tracks = _mix_wave_tracks({}, new_artists, recent_artists, weights, size=size)
        if len(tracks) < size:
            others = {key: songs for key, songs in discovery.items() if key in known_artists}
            tail = _mix_wave_tracks(familiar, others, recent_artists + [t["artist"] for t in tracks], weights, size=size-len(tracks))
            tracks.extend(tail)
    else:
        tracks = _mix_wave_tracks(fresh_pool(familiar), fresh_pool(discovery), recent_artists,
                                  weights, liked_pool, model.discovery_target, size=size, flexible=bool(anchor))
        # A short fresh page is extended by the player. Only retry with older
        # recordings when fresh choices run out, never replace an entire page.
        if not tracks and recent_keys:
            tracks = _mix_wave_tracks(familiar, discovery, recent_artists, weights,
                                      liked_pool, model.discovery_target, size=size, flexible=bool(anchor))
    for track in tracks:
        track["wave_reason"] = _wave_reason(track, origins.get(track["wave_key"]), taste, profile,
                                            names, matches, anchor, mode)
        track.pop("catalog_rank", None)
        track.pop("catalog_version", None)
    # Same snapshot the ranker consumed, even if a new vote arrived during lookup.
    result = {"tracks": tracks, "basis": basis}
    if not anchor:
        result["taste_summary"] = {
            "likes": sum(map(len, favorites.values())), "artists": len(favorites),
            "recent": sum(t.get("recent_like", False) for songs in favorites.values() for t in songs),
            "total": sum(map(len, taste.values())),
            "direct": sum("direct_rank" in t for tracks in taste.values() for t in tracks),
            "weights": WAVE_WEIGHTS,
        }
        result["learning"] = {"seq": feedback[0]["seq"] if feedback else 0, "used": len(feedback)}
    return result


def _duration_tolerance(seconds):
    # Catalogs sometimes include a few seconds of silence around the same song.
    return min(6, max(2, round(seconds * 0.027)))


def _stream_key(video_id, seconds):
    if video_id.startswith("sc_track_"):
        return video_id
    return f"recording-v3:{seconds}:{video_id}"


def _recording_title(title):
    # Keep version labels: "clean", "sped up", "demo" and remix names matter.
    cleaned = _clean_title(title)
    # Catalogues sometimes append the release category to the song name.
    base = re.sub(r"\s*[\[(](?:original (?:motion picture |television )?soundtrack|ost)[\])]\s*$",
                  "", cleaned, flags=re.I)
    base = re.sub(r"[\[(]\s*(русская версия|russian version)\s*[\])]", " Russian Version", base, flags=re.I)
    return _search_key((base or cleaned).replace("&", " and ")).replace(" ", "")


def _credit_keys(credit):
    # A collaboration may be credited in either order. Keep the full band name too.
    names = re.split(r"\s*,\s*|\s+(?:&|\$|x|feat\.?|ft\.?|и|and)\s+", credit or "", flags=re.I)
    return {_artist_key(part) for part in [credit, *names] if part.strip()}


def _matches_recording(artist_key, expected_title, credits, title):
    if not artist_key or not expected_title or not any(
            artist_key in _credit_keys(credit) for credit in credits if isinstance(credit, str)):
        return False
    if _recording_title(title) == expected_title:
        return True
    parts = re.split(r"\s+[-–—]\s+", title, maxsplit=1)
    if len(parts) == 2 and artist_key in _credit_keys(parts[0]):
        title = parts[1]
    # Some sources append "(Album. 2024)" to the original recording.
    if not _recording_versions(title) and not re.search(
            r"\b(?:clean|live|remix|cover|demo|edit|slowed|sped|instrumental|караоке|ремикс|кавер)\b", title, re.I):
        title = re.sub(r"\s*\((?:[^()]{1,100}\.\s*)?(?:19|20)\d{2}\)\s*$", "", title)
    return _recording_title(title) == expected_title


def _recording_candidates(rows, artist_key, title, seconds, groups=()):
    wanted = _recording_title(title)
    for row in rows:
        track_id = str(row.get("id") or "")
        track_title = row.get("title") or ""
        length = row.get("duration")
        if not soundcloud.TRACK_ID.fullmatch(track_id) or not isinstance(length, (int, float)):
            continue
        delta = abs(length - seconds) if seconds else 0
        if not delta <= _duration_tolerance(seconds) or (length <= 31 < seconds) or (not seconds and length < 45):
            continue
        credits = [name for name in (row.get("artists") or []) if isinstance(name, str)]
        if isinstance(row.get("artist"), str):
            credits.append(row["artist"])
        official = any(artist_key in _credit_keys(name) or _artist_key(name) in groups
                       for name in [*credits,row.get("uploader")] if isinstance(name,str))
        # Metadata and reposts can use either order. Never infer identity from
        # duration alone or strip version labels (remix, sped up, live, etc.).
        simple = re.sub(r"\s*[\[(](?:official (?:audio|video)|prod\.? by [^)\]]+)[\])]\s*$",
                        "", track_title, flags=re.I)
        if official and (_recording_title(simple) == wanted or
                         _matches_recording(artist_key, wanted, [*credits,row.get("uploader")], simple)):
            yield (0, delta, track_id)
            continue
        if not seconds:
            # Imported titles can have no clock yet. Require both explicit
            # credits and a full title, in separate fields or in the upload.
            if any(_recording_title(song)==wanted and _artist_key(name)==artist_key
                   for split in re.finditer(r"\s+[-–—|]\s+",simple)
                   for pair in [(simple[:split.start()],simple[split.end():])]
                   for name,song in (pair,pair[::-1])):
                yield (1,0,track_id)
            continue
        if not official and delta > 3:
            continue
        if groups and delta <= 3 and any(_search_key(simple).replace(" ", "") in (g+wanted,wanted+g)
                                         for g in groups):
            yield (int(not official), delta, track_id)
            continue
        for sep in re.finditer(r"\s*[-–—|/]\s*", simple):
            left, right = simple[:sep.start()], simple[sep.end():]
            if any(_recording_title(song) == wanted and
                   (artist_key in _credit_keys(credit) or _search_key(credit).replace(" ","") in groups)
                   for song, credit in ((left,right),(right,left))):
                yield (int(not official), delta, track_id)
                break


def _release_credits(artist, title, seconds):
    # A track from a single-artist catalog can be listed under a joint credit.
    # Expand only when the release title, primary artist and running time agree.
    key = _artist_key(artist)
    for row in _apple_songs(artist + " " + title):
        credit = str(row.get("artistName") or "")
        length = row.get("trackTimeMillis")
        if not isinstance(length,(int,float)) or abs(length/1000-seconds)>3:
            continue
        if key not in _credit_keys(credit) or _recording_title(row.get("trackName") or "") != _recording_title(title):
            continue
        names = re.split(r"\s*,\s*|\s+(?:&|x|и|and)\s+", credit, flags=re.I)
        if 2 <= len(names) <= 4 and any(_artist_key(name)==key for name in names):
            return names
    return []


def soundcloud_matches(artist: str, title: str, duration: str):
    artist_name = _primary_credit(artist)
    artist_key = _artist_key(artist_name)
    title_key = _search_key(_clean_title(title))
    seconds = _parse_duration_sec(duration)
    if not artist_key or not title_key:
        return []

    query = f"{_search_key(artist_name)} {title_key}"
    rows = soundcloud.search_tracks(query, limit=30, playback=True)
    matches = list(_recording_candidates(rows, artist_key, title, seconds, {artist_key}))
    partners = re.split(r"\s+(?:&|x|и|and)\s+", artist_name, flags=re.I)
    if not matches and seconds and len(partners) > 1:
        primary = _artist_key(partners[0])
        matches.extend(_recording_candidates(rows, primary, title, seconds, {primary, artist_key}))
        if not matches:
            more = soundcloud.search_tracks(f"{_search_key(partners[0])} {title_key}", limit=30, playback=True)
            matches.extend(_recording_candidates(more, primary, title, seconds, {primary, artist_key}))
    if not matches:
        names = _release_credits(artist_name,title,seconds) if seconds else []
        groups = {artist_key}
        if names:
            keys = [_search_key(name).replace(" ","") for name in names]
            groups.update(("".join(keys),"".join(reversed(keys))))
            matches.extend(_recording_candidates(rows, artist_key, title, seconds, groups))
        if not matches:
            other = " ".join(names) if names else artist_name
            rows = soundcloud.search_tracks(f"{title_key} {_search_key(other)}", limit=30, playback=True)
            matches.extend(_recording_candidates(rows, artist_key, title, seconds, groups))
    return list(dict.fromkeys(f"sc_track_{row[2]}" for row in sorted(matches)))


def match_soundcloud_track(artist: str, title: str, duration: str) -> str:
    return next(iter(soundcloud_matches(artist, title, duration)), "")


def wave_soundcloud_tracks(artist, mode, excluded):
    # Fill an existing artist slot, retaining the wave's artist spacing and language.
    owner = _artist_key(artist)
    if not owner or "://" in artist:
        return
    liked, dis = db.get_liked_sigs(), db.get_dislike_filters()
    blocked = WaveRanker(db.wave_feedback()).skips | liked | dis["sigs"]
    excluded = set(excluded) | {wave_track_key(t) for t in db.recently_played_tracks()}
    for row in soundcloud.search_tracks(artist, limit=14):
        track = _soundcloud_track(row, liked, dis)
        if not track or _artist_key(track["artist"]) != owner:
            continue
        if owner not in _credit_keys(row.get("uploader") or ""):
            continue
        duration = _parse_duration_sec(track["duration"])
        title = track["title"]
        if (not 60 <= duration <= 540 or _recording_versions(title)
                or re.search(r"\b(snippet|preview|teaser|unreleased|сниппет|отрывок)\b", title, re.I)
                or not _is_valid_full_track(title, track["artist"], duration, dis, True)
                or db.normalize_sig(track["artist"], title) in blocked):
            continue
        if mode in ("ru", "foreign") and _wave_language(track["artist"], title) != mode:
            continue
        key = wave_track_key(track)
        if key in excluded or track["video_id"] in excluded:
            continue
        yield {**track, "wave_key": key}


def _source_group(url):
    host = urllib.parse.urlsplit(url).hostname or ""
    if host.endswith(".muzofond.fm"):
        return "muzofond.fm"
    if any(host == urllib.parse.urlsplit(domain).hostname for domain in HITMO_DOMAINS):
        return "hitmotop"
    return host


def get_candidate_stream_urls(
    video_id: str, artist_hint: str = "", title_hint: str = "", *,
    exclude: list[str] | None = None, prefetch: bool = False, duration: str = "", skip_host: str = "",
) -> list[str]:
    seconds = _parse_duration_sec(duration)
    cache_key = _stream_key(video_id, seconds)
    ignored = set(exclude or [])
    with _cache_lock:
        cached, expires = _stream_candidates.get(cache_key, ([], 0))
        urls = [url for url in cached if url not in ignored] if expires > time.time() else []
    if urls and not skip_host:
        return urls
    if video_id.startswith("sc_track_"):
        urls = [url for url in soundcloud.stream_urls(video_id.removeprefix("sc_track_")) if url not in ignored]
        for url in urls:
            _add_candidate_url(video_id, url)
        return urls

    saved = db.get_cached_stream_url(cache_key)
    if saved and saved not in ignored and not skip_host:
        return [saved]

    raw_query = f"{artist_hint} - {title_hint}" if artist_hint and title_hint else db.lookup_track_query_by_id(video_id)
    if " - " not in raw_query:
        return []
    artist, title = (artist_hint, title_hint) if artist_hint and title_hint else raw_query.split(" - ", 1)
    if title.strip() == "∞":
        title = "Бесконечность" if _title_script(artist) == "cyrillic" else "Infinity"
    signature = db.normalize_sig(artist, title)
    short_query = _clean_search_words(f"{_primary_credit(artist)} {_clean_title(title)}".replace("+", " "))
    if not short_query or signature in {"::", f"{db.normalize_artist(artist)}::"}:
        return []

    executor = _prefetch_sources if prefetch else _playback_sources
    providers = (_hitmotop_search, _muzofond_search, _audius_search_tracks)
    ranked = {}
    expected_title = _recording_title(title)
    # Search handles both as written and as words. The recording checks below
    # still apply to every result, including those from the expanded query.
    variants = [" ".join(short_query.replace("_", " ").split()), short_query]
    if _artist_key(artist) == "artikasti":
        variants.append(_clean_search_words("Артик Асти " + title))
    if re.search(r"[\[(](russian version|русская версия)[\])]", title, flags=re.I):
        variants.append(short_query + " русская версия")
    queries = dict.fromkeys(variants)
    futures = {executor.submit(provider, query, set(), None, False, 20): provider
               for query in queries if query for provider in providers}
    longer = []
    artist_key = _artist_key(artist)
    tolerance = _duration_tolerance(seconds)
    try:
        pending = set(futures)
        deadline = time.monotonic() + 4.5
        while pending:
            done, pending = wait(pending, timeout=max(0, deadline - time.monotonic()), return_when=FIRST_COMPLETED)
            if not done:
                break
            future = done.pop()
            pending.update(done)
            try:
                rows = future.result()
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                continue
            for track in rows:
                url = track.get("_url")
                if not url or url in ignored or not url.startswith(("https://", "http://")):
                    continue
                if skip_host and _source_group(url) == skip_host:
                    continue
                if not _matches_recording(artist_key, expected_title, [track["artist"]], track["title"]):
                    continue
                length = _parse_duration_sec(track.get("duration"))
                delta = abs(length - seconds) if seconds else 0
                if seconds and (not length or delta > tolerance):
                    # Some catalog entries describe a shorter cut. Never accept
                    # a lone outlier, a shorter file, or a loosely matched credit.
                    if (seconds < length <= seconds + min(35, seconds * .22)
                            and _search_key(track["artist"]) == _search_key(artist)
                            and _search_key(track["title"]) == _search_key(title)
                            and not _recording_versions(title)):
                        longer.append((length, futures[future], _source_group(url), url))
                    continue
                # Catalogue times round differently. Treat +/- one second
                # equally so the network response order cannot pick a version.
                rank = (max(0,delta-1), _source_group(url) != "muzofond.fm", delta)
                ranked[url] = min(rank, ranked.get(url, rank))
            if ranked:
                if min(ranked.values())[:2] == (0,False):
                    break
                grace = .45 if min(ranked.values())[0] <= 1 else .6
                deadline = min(deadline, time.monotonic() + (1.5 if prefetch else grace))
    except FuturesTimeoutError:
        pass
    finally:
        for future in futures:
            future.cancel()
    if not ranked:
        # Only use a longer cut when two distinct catalogues and audio hosts
        # agree to within one second. A normal match always takes precedence.
        for length, provider, group, url in longer:
            if group and any(other_provider is not provider and other_group and other_group != group
                             and abs(other_length - length) <= 1
                             for other_length, other_provider, other_group, _ in longer):
                ranked[url] = (length - seconds, group != "muzofond.fm")
    urls = sorted(ranked, key=ranked.get)
    for url in urls:
        _add_candidate_url(cache_key, url)
    return urls


def change_stream_source(video_id, artist, title, duration):
    if not video_id.startswith("q:") or video_id != f"q:{artist} - {title}":
        return False
    key = _stream_key(video_id, _parse_duration_sec(duration))
    previous = db.get_cached_stream_url(key)
    if not previous:
        return False
    urls = get_candidate_stream_urls(video_id, artist, title, duration=duration,
                                     skip_host=_source_group(previous))
    for url in urls[:3]:
        try:
            with open_url_stream(url, extra_headers={"Range": "bytes=0-2047"}, timeout=3) as response:
                if response.status not in (200, 206) or not response.headers.get("Content-Type","").startswith("audio/"):
                    continue
                if not response.read(128):
                    continue
        except (OSError, ValueError):
            continue
        remember_stream(video_id, url, duration)
        return True
    return False


def forget_stream(video_id, url, duration):
    key = _stream_key(video_id, _parse_duration_sec(duration))
    with _cache_lock:
        if key in _stream_candidates:
            urls, expiry = _stream_candidates[key]
            _stream_candidates[key] = ([u for u in urls if u != url], expiry)
    if not video_id.startswith("sc_track_"):
        with db.get_conn() as conn:
            conn.execute("DELETE FROM stream_map WHERE track_key=? AND stream_url=?", (key, url))


def remember_stream(video_id: str, url: str, duration: str = ""):
    video_id = _stream_key(video_id, _parse_duration_sec(duration))
    with _cache_lock:
        if video_id in _stream_candidates:
            candidates, expires = _stream_candidates[video_id]
            _stream_candidates[video_id] = ([url, *(candidate for candidate in candidates if candidate != url)], expires)
    if not video_id.startswith("sc_track_"):
        db.save_cached_stream_url(video_id, url)


def prefetch_streams(video_ids: list[str], durations=None):
    with _cache_lock:
        for video_id in dict.fromkeys(video_ids[:3]):
            if not video_id or len(video_id) > 500 or video_id in _pending_prefetch:
                continue
            if len(_pending_prefetch) >= 4:
                break
            _pending_prefetch.add(video_id)
            _stream_executor.submit(copy_context().run, _safe_prefetch, video_id, (durations or {}).get(video_id, ""))


def _safe_prefetch(video_id: str, duration: str):
    try:
        get_candidate_stream_urls(video_id, prefetch=True, duration=duration)
    finally:
        with _cache_lock:
            _pending_prefetch.discard(video_id)


# Local descriptors are computed from playback, never fetched for undiscovered tracks.
def _sound_vector(row):
    tags = [x**.5 for x in row["tags"]]
    # Collapse overlapping voice synonyms into one small, confidence-gated
    # signal. A legacy intro or a mixed result must not imply "instrumental".
    for i in (13,15,17,18,19,20,21,26,27,28,33,35,36,39,40,44,48,49):
        tags[i] = 0.
    norm = max(.001, sum(x*x for x in tags)**.5)
    return [x/norm for x in tags], row["bass"], row["energy"], row["bpm"], row.get("voice","unknown")


def _sound_similarity(a, b):
    similarity = sum(x*y for x,y in zip(a[0], b[0]))
    tempo = min(abs(a[3]-b[3])/65, 1) if a[3] and b[3] else .4
    if "unknown" not in (a[4],b[4]):
        similarity = .9*similarity + .1*float(a[4]==b[4])
    return .60*similarity + .40 - .15*abs(a[1]-b[1]) - .15*abs(a[2]-b[2]) - .10*tempo


class SonicProfile:
    def __init__(self, taste, library=None):
        self.by_id = {}
        self.by_artist = defaultdict(list)
        self.seeds = []
        if not taste:
            return
        for track, row in (db.sonic_library() if library is None else library):
            v = _sound_vector(row)
            self.by_id[track["video_id"]] = v
            self.by_artist[_artist_key(track["artist"])].append(v)
        seeds = [t for group in taste.values() for t in group if t["video_id"] in self.by_id]
        self.seeds = [self.by_id[t["video_id"]] for t in seeds]
        self.cache = {}

    def fit(self, track):
        if not self.seeds:
            return 0
        key = _artist_key(track["artist"])
        direct = track["video_id"] in self.by_id
        ident = ("track",track["video_id"]) if direct else ("artist",key)
        if ident not in self.cache:
            samples = [self.by_id[track["video_id"]]] if direct else self.by_artist.get(key,[])[:3]
            # An artist's other recordings are only a weak proxy for unheard tracks.
            nearest = [max(_sound_similarity(v,s) for s in self.seeds) for v in samples]
            fit = (sum(nearest) / len(nearest) - .64) / .36 if nearest else 0.
            self.cache[ident] = max(-1., min(1., fit)) * (1. if direct else .35)
        return self.cache[ident]


# Prompt text stays local. Only the mapped music terms are sent to the catalog.
_MOODS = [
    (r"груст|паршив|плохо|хренов|депресс|уныл|меланх|тоск|плак|печал|одинок|разбит|расстав|sad|melanchol", "Грусть", "sad", .38),
    (r"тренир|кача|зал\b|спор[т]|бег|энерг|бодр|агресс|ж[её]стк|мощн|workout|gym|energetic", "Энергия", "workout", .91),
    (r"концент|уч[её]б|работ|фокус|кодинг|читат|focus|study", "Фокус", "focus", .38),
    (r"ноч|дорог|машин|поездк|за рул|night|driv", "Ночная поездка", "night drive", .65),
    (r"уснуть|для сна|перед сном|спать|sleep", "Перед сном", "sleep", .22),
    (r"вес[её]л|радост|счаст|позитив|хорош|солн|летн|поднять|happy|feel good", "Хорошее настроение", "feel good", .78),
    (r"танц|вечерин|тусов|клубн|party|dance", "Танцы", "dance party", .88),
    (r"ностальг|детств|старые хит|ретро|nostalg", "Ностальгия", "nostalgia", .57),
    (r"любов|романти|свидан|влюб|love|romantic", "Романтика", "love", .48),
    (r"спокой|мягк|тих|расслаб|чил|отдых|релакс|устал|тревож|стресс|атмосфер|уют|медлен|нежн|chill|relax|calm", "Спокойствие", "chill", .36),
]
_GENRES = [
    (r"фонк|phonk","phonk",[]), (r"ло[ -]?ф|lo[ -]?fi","lofi",[16,4]),
    (r"хип[ -]?хоп|\bр[эе]п|\brap\b|hip[ -]?hop","rap",[11,41]),
    (r"трэп|треп|trap","trap",[11]), (r"инди|indie","indie",[]),
    (r"метал|metal","metal",[47]), (r"панк|punk","punk",[7]),
    (r"рок|rock","rock",[7,0]),(r"джаз|jazz","jazz",[]),
    (r"классик|классич|classical","classical",[1,4,12]),
    (r"пиан|фортеп|piano","piano",[9]),(r"гитар|guitar","guitar",[0]),
    (r"техно|techno","techno",[3]),(r"хаус|house","house",[6,38]),
    (r"эмбиент|ambient","ambient",[10]),(r"электрон|electronic|edm","electronic",[6,14]),
    (r"драм.{0,6}б[эе]йс|dnb|drum and bass","drum and bass",[5]),
    (r"рнб|аренби|\br&?n?b\b","r&b",[]),(r"\bпоп(?:са|[ -]|\b)|\bpop\b","pop",[29]),
    (r"блюз|blues","blues",[]),(r"регги|reggae","reggae",[]),
    (r"саундтрек|soundtrack","soundtrack",[]),(r"акуст|acoustic","acoustic",[0,9]),
]
_mood_pool = ThreadPoolExecutor(max_workers=5)


def _mood_playlist(term, page=0):
    options = _deezer_rows("search/playlist", q=term, limit=12, index=(page // 12) * 12)
    if not options and page >= 12:
        options = _deezer_rows("search/playlist", q=term, limit=12, index=0)
    candidates = [p for p in options if isinstance(p.get("id"),int) and (p.get("nb_tracks") or 0)>=8]
    if not candidates:
        return []
    words = set(re.findall(r"[a-zа-я0-9]+", term.casefold()))
    candidates.sort(key=lambda p: -len(words & set(re.findall(r"[a-zа-я0-9]+", str(p.get("title","")).casefold()))))
    best = []
    # Rotate through relevant playlists and progressively explore deeper cuts.
    candidates = candidates[:6]
    start = page % len(candidates)
    for chosen in (candidates[start:] + candidates[:start])[:2]:
        pages = max(1, (chosen["nb_tracks"] + 59) // 60)
        offset = (page // len(candidates)) % pages * 60
        rows = _deezer_rows("playlist/"+str(chosen["id"])+"/tracks", limit=60, index=offset)
        # A long playlist can still contain only one artist.
        if len({(r.get("artist") or {}).get("id") for r in rows}) >= 12:
            return rows
        best.extend(rows)
    return best


def mood_mix(prompt, exclude, page=0, recent_artists=None, *, size=RADIO_LIMIT):
    q = " ".join(prompt.casefold().split())
    lang = "foreign" if re.search("зарубеж|иностран|англ|foreign|english",q) else "ru" if re.search("русск|на русском",q) else ""
    mood = next(((name,term,energy) for pattern,name,term,energy in _MOODS if re.search(pattern,q)),None)
    kind, indices = next(((name,tags) for pattern,name,tags in _GENRES if re.search(pattern,q)),("",[]))
    instrumental = bool(re.search(r"без (?:слов|вокал|голос)|инструментал|instrumental",q))
    bass = bool(re.search(r"бас[аыо]?м?и?\b|bass\b",q))
    tempo = re.search(r"\b([6-9]\d|1\d\d)\s*(?:bpm|удар|бпм)",q)
    decade = re.search(r"\b(80|90|00|10|1980|1990|2000|2010)(?:-?[ыех]|s|\b)",q)
    era = (decade[1][-2:]+"s") if decade else ""
    if not any((kind,mood,instrumental,bass,tempo,era,lang)):
        return {"tracks":[], "hint":"Добавь настроение или жанр. Например, «спокойный инди» или «рэп для тренировки»."}
    label,term,target = mood or ("","",.6)
    if instrumental and not kind:
        kind="piano" if term in ("sleep","focus","chill") else "instrumental"
    if not kind and bass:
        kind="bass"
    genre = " ".join(x for x in [kind,era,"instrumental" if instrumental and kind!="instrumental" else "",
                                  "bass" if bass and "bass" not in kind else ""] if x)
    if tempo:
        genre += " "+tempo[1]+" bpm"
    combo = (term+" "+genre).strip()
    dis, liked = db.get_dislike_filters(), db.get_liked_sigs()
    model = WaveRanker(db.wave_feedback())
    _, _, history, _, taste = _taste_groups(db.get_taste_seeds(), db.get_liked_ids(), dis, model, lang)
    taste = taste or history
    affinity = WaveTaste(taste)
    languages = affinity.languages()
    if lang=="ru" or (not lang and languages.get("cyrillic",0)>0):
        russian = {"rap":"рэп","indie":"инди","rock":"рок","pop":"поп","metal":"метал","punk":"панк"}.get(kind,genre)
        localized = {"sad":"грустные песни","workout":"для тренировок","chill":"спокойные песни",
                     "night drive":"в машину","feel good":"для настроения","dance party":"для вечеринки",
                     "love":"песни о любви","nostalgia":"хиты 2000","focus":"для работы"}.get(term,label)
        terms = ["русский "+russian+" "+localized, "русский "+russian, "russian "+combo]
        if not kind:
            terms = [localized+" на русском", "русские "+localized, "russian "+term+" songs",
                     "грустный русский рэп" if term=="sad" else "русские хиты"]
        local_terms = terms
    if lang!="ru":
        terms = [combo, (genre+" "+term).strip(), (genre+" hits").strip() if genre else term+" music"]
        if not combo:
            terms = ["international hits","pop hits"]
        elif instrumental:
            if kind == "piano" and term in ("focus", "chill", "sleep"):
                terms = ["peaceful piano", "instrumental study", "instrumental piano", combo]
            elif kind == "instrumental":
                terms = [combo, "instrumental music", "instrumental hits"]
            else:
                terms = [combo, "instrumental "+kind, kind+" instrumental music"]
        elif kind and bass and kind != "bass":
            terms = [(term+" "+kind).strip(), kind+" bass", kind+" hits"]
        elif not term:
            terms = [combo, combo+" hits", "best of "+combo]
        elif kind:
            terms.insert(2, combo+" music")
        if not lang and languages.get("cyrillic", 0) > 0 and not (instrumental or era or bass or tempo):
            terms.insert(1, local_terms[0])
    jobs = {_mood_pool.submit(_mood_playlist, t, page): ("playlist", i)
            for i,t in enumerate(dict.fromkeys(t.strip() for t in terms if t.strip()))}
    # Keep independent sources running in parallel in case playlist search is down.
    alternates = list(dict.fromkeys(terms))[:2]
    if instrumental and kind in ("piano", "instrumental"):
        alternates = ["peaceful piano", "instrumental piano", "Ludovico Einaudi", "Yiruma"]
    elif lang == "ru" and kind == "rap":
        alternates = ["русский рэп", "Скриптонит", "Big Baby Tape", "OG Buda"]
    elif not lang and not kind and term == "feel good":
        alternates = ["feel good pop", "happy hits", "Dua Lipa", "Bruno Mars"]
    for i, query in enumerate(alternates):
        jobs[_api_executor.submit(_apple_songs, query)] = ("apple", i)
    jobs[_api_executor.submit(soundcloud.search_tracks, terms[0], limit=20)] = ("sc", 0)
    profile = db.sonic_library()
    sound = {t["video_id"]:f for t,f in profile}
    sonic = SonicProfile(taste, profile)
    cooling = {wave_track_key(t) for t in db.recently_played_tracks() if t["cooling"]}
    # A neighbor can boost an on-topic recording, never inject an unrelated one.
    neighbors = db.wave_neighbors() if taste else {}
    similar, related = Counter(), Counter()
    for artist, songs in taste.items():
        strength = sum(affinity.affinity(artist))
        for seed in songs:
            for name, title, rank in neighbors.get(seed["video_id"], ()):
                key = wave_track_key({"artist": name, "title": title})
                weight = (.7 + .02 * min(15, max(0, rank))) * strength
                similar[key] = max(similar[key], weight)
                other = _artist_key(name)
                related[other] = max(related[other], .45 * weight)
    pool = {}
    def consider(t, score):
        artist, title, vid = t["artist"], t["title"], t["video_id"]
        sig=db.normalize_sig(artist,title)
        if (lang and _wave_language(artist,title)!=lang or vid in dis["ids"] or sig in dis["sigs"]
                or db.normalize_artist(artist) in dis["artists"] or _recording_versions(title,t.get("catalog_version",""))
                or re.search(r"\b(karaoke|tribute|cover|кавер|караоке)\b",artist+" "+title,re.I)):
            return
        key, performer = wave_track_key(t), _artist_key(artist)
        if not performer or not key or vid in exclude or key in exclude or sig in model.skips:
            return
        f=sound.get(vid)
        if f:
            tags=f["tags"]
            if instrumental and f.get("voice")=="present":
                return
            score+=20*(.3-abs(f["energy"]-target)) if mood else 0
            score+=18*f["bass"] if bass else 0
            if tempo and f["bpm"]:
                score+=15-min(40,abs(f["bpm"]-int(tempo[1])))
            score+=20*max((tags[i] for i in indices),default=0)
        library, recent, listening = affinity.affinity(performer)
        vote, _ = model.feedback_points(performer, "mood", listening)
        personal = max(library + recent + listening, similar[key], related[performer])
        sound_points = WAVE_WEIGHTS["sound"] * sonic.fit(t)
        score += .65 * personal + vote + sound_points
        score += random.uniform(0, 7) - 48 * (key in cooling)
        if key not in pool or pool[key][0] < score:
            reasons = [f"Подборка по твоему запросу «{prompt.strip()}»."]
            if personal:
                if personal == library + recent + listening:
                    reasons.append("Учтены лайки этого артиста." if library else "Учтены прослушивания этого артиста.")
                else:
                    reasons.append("Песня или артист связаны с музыкой из твоего профиля.")
            if f and tempo and f["bpm"]:
                reasons.append(f"Темп трека — {round(f['bpm'])} ударов в минуту.")
            reasons.extend(_rank_reasons({"artist":round(vote,1), "sound":round(sound_points,1), "direct_sound":bool(f)}))
            pool[key] = (score, {**t, "liked":sig in liked, "wave_key":key, "wave_reason":"\n".join(reasons)[:1950]})
    for (provider, order), rows in _catalog_jobs(jobs,6.2):
        formatter = {"playlist":_format_deezer_track, "apple":_format_itunes_catalog_item,
                     "sc":_soundcloud_track}[provider]
        songs = [track for row in rows if (track := formatter(row, liked, dis))
                 and 45 <= _parse_duration_sec(track["duration"]) <= 720]
        # A collection with several familiar artists also helps rank its unknown artists.
        # Count each artist once so a single album cannot dominate.
        artists = {_artist_key(track["artist"]) for track in songs}
        overlap = sum(min(1., max(sum(affinity.affinity(a)), related[a]) / 24) for a in artists)
        context = min(13., 3.5 * overlap)
        for track in songs:
            base = 32 if provider == "playlist" else 23
            consider(track, base - 4 * order + context + min(8, track.get("catalog_rank", 0) / 110000))
    # Add known matches only when measured features support the requested genre.
    for t,f in profile:
        if era or (kind and not indices and kind not in ("bass","instrumental")):
            continue
        if indices and max(f["tags"][i] for i in indices)<.25:
            continue
        # Energy alone cannot distinguish sadness, romance and focus.
        energy_match = term in ("workout", "chill", "sleep") and _artist_key(t["artist"]) in taste
        if (not indices and not (instrumental or bass or tempo or energy_match)) or (mood and abs(f["energy"]-target)>.20):
            continue
        if instrumental and f.get("voice")!="absent":
            continue
        if bass and f["bass"]<.4 or tempo and abs(f["bpm"]-int(tempo[1]))>10:
            continue
        consider(t,30)
    familiar, discovery, favorites = defaultdict(dict), defaultdict(dict), defaultdict(list)
    for key, (score, track) in pool.items():
        artist = _artist_key(track["artist"])
        if track["liked"]:
            favorites[artist].append((score, random.random(), key, track))
        else:
            group = familiar if artist in taste else discovery
            group[artist][key] = ((score, track.get("catalog_rank", 0)), track)
    for choices in favorites.values():
        choices.sort(key=lambda row: row[:2])
    tracks = _mix_wave_tracks(familiar, discovery, recent_artists or [],
                              {} if lang else languages, favorites, model.discovery_target, size=size, flexible=True)
    if not tracks and not recent_artists and favorites:
        tracks = [max(pool.values(), key=lambda row: row[0])[1]]
    display_genre = {"rap":"Рэп","rock":"Рок","indie":"Инди","piano":"Фортепиано","electronic":"Электроника",
                     "ambient":"Эмбиент","phonk":"Фонк","metal":"Метал","jazz":"Джаз","bass":"Бас","pop":"Поп",
                     "classical":"Классика","instrumental":"Без слов"}.get(kind,kind)
    details = " · ".join(filter(None,[display_genre, "Без слов" if instrumental and kind!="instrumental" else "",
                                      era,tempo[1]+" BPM" if tempo else ""]))
    return {"tracks":tracks,"basis":" · ".join(filter(None,[label,details,{"ru":"Русское","foreign":"Зарубежное"}.get(lang)]))}

