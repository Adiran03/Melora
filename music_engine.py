from collections import Counter, defaultdict
import html
from contextvars import copy_context
from difflib import SequenceMatcher
import http.cookiejar
import json
import re
import ssl
import time
import threading
import unicodedata
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed, TimeoutError as FuturesTimeoutError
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
        if req.has_header("Range"):
            new_headers["Range"] = req.headers["Range"]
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
_provider_rows_cache: dict[str, tuple[list[dict], float]] = {}

_cache_lock = threading.Lock()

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
    primary = _resolve_alias(query)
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

def _http_get(url: str, timeout: int = 5) -> bytes:
    with open_url_stream(url, timeout=timeout) as resp:
        return resp.read()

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
        if len(_stream_candidates) >= 2048 and vid_key not in _stream_candidates:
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

    seen_sigs = set()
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
        if sig in seen_sigs:
            continue
        seen_sigs.add(sig)

        vid_key = f"q:{artist} - {title}"
        if dis_filters and vid_key in dis_filters["ids"]:
            continue

        _add_candidate_url(vid_key, mp3_url)

        tracks.append({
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

    seen = set()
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
        if vid_key not in seen and len(tracks) >= limit:
            continue
        _add_candidate_url(vid_key, html.unescape(url[1]))
        if vid_key in seen:
            continue
        seen.add(vid_key)
        tracks.append({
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
        raw = _http_get(f"https://discoveryprovider.audius.co/v1/tracks/search?query={q_enc}&app_name=melora", timeout=4)
        data = json.loads(raw.decode("utf-8", errors="ignore"))
        for item in (data.get("data") or [])[:limit]:
            tid = item.get("id")
            dur_sec = int(item.get("duration") or 0)
            title = _clean_title(item.get("title") or "")
            artist = _clean_title((item.get("user") or {}).get("name") or "")
            if not tid or not _is_valid_full_track(title, artist, dur_sec, dis_filters, strict_artist_ban):
                continue
            stream_url = f"https://discoveryprovider.audius.co/v1/tracks/{tid}/stream?app_name=melora"
            art_obj = item.get("artwork") or {}
            thumb = art_obj.get("480x480") or art_obj.get("150x150") or ""
            vid_key = f"q:{artist} - {title}"
            _add_candidate_url(vid_key, stream_url)
            sig = db.normalize_sig(artist, title)
            tracks.append({
                "video_id": vid_key,
                "title": title,
                "artist": artist,
                "artist_id": "",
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
    "edit": {"edit", "sped", "slowed", "nightcore", "spedup"},
}


def _search_key(text):
    text = re.sub(r"(?<=\w)['’‘ʼ`´](?=\w)", "", text)
    text = "".join(char for char in unicodedata.normalize("NFD", text.casefold())
                   if not unicodedata.combining(char) or char == "\u0306")
    return _search_text(unicodedata.normalize("NFC", text))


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
        similarity = SequenceMatcher(None, other, compact, autojunk=False).ratio()
        if len(other) == len(compact):
            edits = [i for i, (a, b) in enumerate(zip(other, compact)) if a != b]
            one_edit = len(edits) == 1 or (len(edits) == 2 and edits[1] == edits[0] + 1
                and other[edits[0]] == compact[edits[1]] and other[edits[1]] == compact[edits[0]])
        else:
            one_edit = abs(len(other) - len(compact)) == 1 and similarity == (
                2 * min(len(other), len(compact)) / (len(other) + len(compact))
            )
        if one_edit:
            score = max(score, 2.86)
        elif min(len(other), len(compact)) >= 7 and similarity >= .81:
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


def _provider_rows(url: str, data_key: str | None = None) -> list[dict]:
    now = time.monotonic()
    with _cache_lock:
        cached = _provider_rows_cache.get(url)
        if cached and now < cached[1]:
            return cached[0]
    try:
        data = json.loads(_http_get(url, timeout=3))
        rows = data.get(data_key, []) if data_key and isinstance(data, dict) else data
        rows = [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
    except (OSError, ValueError):
        rows = []
    with _cache_lock:
        if len(_provider_rows_cache) >= 512 and url not in _provider_rows_cache:
            _provider_rows_cache.pop(next(iter(_provider_rows_cache)))
        _provider_rows_cache[url] = (rows, now + (900 if rows else 20))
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
    cache_key = (str(db.current_database()), kind, *(variant.casefold() for variant in queries))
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
    alias = ARTIST_ALIASES.get(_search_text(query))
    if alias and kind != "artists":
        jobs[_api_executor.submit(_deezer_rows, "search", q=f'artist:"{alias}"', limit=25)] = ("deezer", "song")
    if kind != "tracks":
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

    def artist_quality(name):
        return 3 if _search_key(name) in search_keys else _artist_score(name, queries)

    for (provider, entity), rows in _catalog_jobs(jobs, 4.2):
        for row in rows:
            if entity == "musicArtist":
                name = (row.get("name") if provider == "deezer" else row.get("artistName")) or ""
                quality = _artist_search_score(name, queries)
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
    result = {
        "tracks": _merge_and_deduplicate([matching], limit=50 if best >= 4 else 24),
        "artists": [card for _, card in ranked_artists[:2 if best == 4 else 8]],
    }
    if result["tracks"] or result["artists"]:
        with _cache_lock:
            if len(_search_cache) >= 256 and cache_key not in _search_cache:
                _search_cache.pop(next(iter(_search_cache)))
            _search_cache[cache_key] = (result, now + 600)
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


def _release_tracks(album):
    songs = []
    first_ids = set()
    while True:
        params = urllib.parse.urlencode({"index": len(songs), "limit": 100})
        page = json.loads(_http_get(f"https://api.deezer.com/album/{album['id']}/tracks?{params}", timeout=5))
        rows = page.get("data")
        if not rows or rows[0]["id"] in first_ids:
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
    albums = [row for row in _provider_rows(url, "results")
              if row.get("collectionId") and row.get("collectionName")
              and (str(row.get("artistId")) == selected[1] if selected
                   else _artist_key(row.get("artistName") or "") == _artist_key(name))]
    if not albums:
        raise ValueError("Artist not found")
    batch = albums[offset:offset + 5]
    ids = ",".join(str(album["collectionId"]) for album in batch)
    rows = _provider_rows(f"https://itunes.apple.com/lookup?id={ids}&entity=song&country=RU&limit=200", "results")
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
            raise ValueError("Missing Apple Music tracks")
        releases.append({"title": album["collectionName"], "year": (album.get("releaseDate") or "")[:4],
                         "tracks": tracks})
    return {"releases": releases, "total": len(albums),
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

    selected = re.fullmatch(r"dz_art_([0-9]+)", browse_id)
    if source == "apple":
        return _apple_discography(browse_id, name, offset, liked)
    artist_id = int(selected[1]) if selected else _deezer_artist_id(name)
    if not artist_id:
        return _apple_discography(browse_id, name, offset, liked)
    params = urllib.parse.urlencode({"index": offset, "limit": 5})
    page = json.loads(_http_get(f"https://api.deezer.com/artist/{artist_id}/albums?{params}", timeout=5))
    albums = page["data"]
    if not albums and not offset:
        return _apple_discography(browse_id, name, offset, liked)
    jobs = {_api_executor.submit(_release_tracks, album): album["id"] for album in albums}
    results = dict(_catalog_jobs(jobs, 12))
    releases = []
    for album in albums:
        if album["id"] not in results:
            raise ValueError("Incomplete catalogue page")
        cover = album.get("cover_medium") or album.get("cover_big") or ""
        tracks = [_release_track(row, cover, liked) for row in results[album["id"]]]
        releases.append({
            "title": album["title"], "year": (album.get("release_date") or "")[:4],
            "type": {"single": "Сингл", "ep": "EP", "album": "Альбом",
                     "compile": "Сборник"}.get(album.get("record_type"), "Релиз"),
            "tracks": [track for track in tracks if track],
        })
    return {"releases": releases, "total": page.get("total"),
            "next": offset + len(albums) if albums and page.get("next") else None}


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
    artist_id = int(selected_id[1]) if selected_id else _deezer_artist_id(clean_name)
    params = urllib.parse.urlencode({
        "term": clean_name, "media": "music", "entity": "album", "country": "RU", "limit": 22,
    })
    jobs = {
        _api_executor.submit(_itunes_get, f"https://itunes.apple.com/search?{params}", 3): "albums",
        _api_executor.submit(_apple_songs, clean_name): "apple",
    }
    if artist_id:
        jobs[_api_executor.submit(_artist_portrait, artist_id)] = "portrait"
        for source, limit in (("top", 26), ("related", 12)):
            jobs[_api_executor.submit(_deezer_rows, f"artist/{artist_id}/{source}", limit=limit)] = source
    rows = dict(_catalog_jobs(jobs, 4))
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
    top_songs = _merge_and_deduplicate([profile_songs("top", rows.get("top", [])), apple_songs], limit=18)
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
        supplemental = [profile_songs(source, result) for source, result in _catalog_jobs(fallbacks, 3.3)]
        top_songs = _merge_and_deduplicate([top_songs, *supplemental], limit=18)
    main_genre = next((track["genre"] for track in [*apple_songs, *top_songs] if track.get("genre")), "")
    photo = rows.get("portrait") or ""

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
        "discography_id": f"dz_art_{artist_id}" if artist_id else browse_id,
        "name": clean_name or "Исполнитель",
        "photo": photo,
        "subscribers": main_genre or "Официальный каталог",
        "top_songs": top_songs,
        "albums": albums[:12],
        "similar_artists": similar_artists
    }

    if top_songs:
        with _cache_lock:
            _artist_cache[cache_key] = (profile, time.time() + 900)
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
                _album_cache[cache_key] = (result, time.time() + 900)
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


def _artist_portrait(artist_id):
    artist = json.loads(_http_get(f"https://api.deezer.com/artist/{artist_id}", timeout=3))
    if isinstance(artist, dict) and artist.get("id") == artist_id:
        return artist.get("picture_xl") or artist.get("picture_big") or artist.get("picture_medium") or ""
    return ""


def _deezer_artist_id(name):
    expected = _artist_key(name)
    rows = _deezer_rows("search/artist", q=name, limit=12)
    matches = [row for row in rows if _artist_key(row.get("name") or "") == expected
               and isinstance(row.get("id"), int)]
    if matches:
        return max(matches, key=lambda row: row.get("nb_fan") or 0)["id"]
    return None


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


def _wave_seeds(seed_tracks, liked_ids, disliked_artists):
    names, favorites, history = {}, {}, {}
    for track in seed_tracks:
        name = _primary_credit(track["artist"])
        name = ARTIST_ALIASES.get(_search_text(name), name)
        key = _artist_key(name)
        if not key or name == "Исполнитель" or db.normalize_artist(name) in disliked_artists:
            continue
        names.setdefault(key, name)
        if track.get("liked") or track["video_id"] in liked_ids:
            favorites.setdefault(key, []).append(track)
        elif key not in history:
            history[key] = [track]
    return names, favorites, history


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


def _wave_profile(favorites):
    counts = Counter(_title_script(track["title"]) for tracks in favorites.values() for track in tracks)
    # All likes contribute immediately. Rotate only the expensive network requests.
    weights = {group: count ** 0.5 for group, count in counts.items()}
    return weights, db.rotate_wave_seeds(favorites, batch_size=6)


def _mix_wave_tracks(familiar, discovery, recent_artists, weights=None):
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
    if not pools:
        return []
    artist_limit = max(2, (20 + len(pools) - 1) // len(pools))
    page_plays = Counter()
    discovery_count = 0
    tracks = []
    seen = set()
    while pools and len(tracks) < 20:
        # Keep the page boundary under the same spacing rules as the rest of the queue.
        eligible = [artist for artist in pools
                    if page_plays[artist] < artist_limit and last_seen.get(artist) != len(tracks) - 1]
        if not eligible:
            break
        def balance(key):
            script = _title_script(pools[key][1][-1][2]["title"])
            return -(exposure[script] + 0.5) / weights[script] if script in weights else -100

        want_discovery = discovery_count * 3 < (len(tracks) + 1) * 2
        artist = max(eligible, key=lambda key: (
            min(10, len(tracks) - last_seen.get(key, -100)),
            -page_plays[key],
            -artist_plays[key],
            pools[key][0] == want_discovery,
            balance(key),
            pools[key][1][-1][0],
            key,
        ))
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


def get_personalized_recommendations(
    seed_tracks: list[dict], liked_ids: set, *, page: int = 0, exclude: set[str] | None = None,
    recent_artists: list[str] | None = None, mode: str = "all",
) -> dict:
    liked_sigs = db.get_liked_sigs()
    dis = db.get_dislike_filters()
    seeds_for_mode = seed_tracks
    if mode in ("ru", "foreign"):
        seeds_for_mode = [t for t in seed_tracks if _wave_language(t["artist"], t["title"]) == mode]
    names, favorites, history = _wave_seeds(seeds_for_mode, liked_ids, dis["artists"])
    taste = favorites or history
    recent = list(taste)
    basis = ", ".join(names[key] for key in recent[:3])
    if not recent:
        defaults = ("Земфира", "Баста", "Кино")
        if mode == "foreign":
            defaults = ("The Weeknd", "Arctic Monkeys", "Kendrick Lamar")
        elif mode == "discover":
            defaults += ("The Weeknd", "Arctic Monkeys")
        for name in defaults:
            if db.normalize_artist(name) not in dis["artists"]:
                key = _artist_key(name)
                names[key], taste[key] = name, []
        recent = list(taste)
    if not recent:
        return {"tracks": [], "basis": basis}

    cached = db.wave_neighbors() if favorites else {}
    weights, batch = _wave_profile(favorites)
    if batch:
        selected = list(dict.fromkeys(key for key, _ in batch))
    else:
        offset = page % len(recent)
        selected = (recent[offset:] + recent[:offset])[:4]
    basis = ", ".join(names[key] for key in selected)
    priority = {key: 30 + len(taste[key]) ** 0.5 for key in selected}
    excluded = set(exclude or ())
    played = db.recently_played_tracks()
    # The current queue also contains played songs. Count each recording only once.
    played_artists = {}
    for track in played:
        key = wave_track_key(track)
        if key not in excluded:
            played_artists.setdefault(key, track["artist"])
    recent_keys = set(played_artists)
    known_artists = set()
    if mode == "discover":
        excluded.update(recent_keys)
        excluded.update(wave_track_key(t) for t in seed_tracks)
        known_artists = {_artist_key(t["artist"]) for t in (*played, *seed_tracks)}
    recent_artists = [*reversed(played_artists.values()), *(recent_artists or [])]
    recent_counts = Counter(_artist_key(name) for name in recent_artists)
    excluded_sigs = liked_sigs | dis["sigs"]
    excluded.update(wave_track_key(track) for tracks in favorites.values() for track in tracks)
    seeds = dict(batch) if batch else {key: taste[key][0] for key in selected if taste[key]}
    specific = {
        _wave_executor.submit(_similar_recordings, track["artist"], track["title"]): (track["video_id"], "similar")
        for key, track in batch if track["video_id"] not in cached
    }
    discovery = {}
    familiar = {}
    relationships = {}
    related_keys = {}
    related_names = set()
    artist_ids = {
        key: artist_id for key, artist_id in _catalog_jobs({
            _wave_executor.submit(_wave_artist_id, names[key], seeds.get(key), liked_sigs, dis): key
            for key in selected
        }, 3.4) if artist_id
    }

    def collect(track, score, is_discovery=False, rank_floor=0):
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
                or re.search(r"\b(tribute|karaoke|трибьют|караоке)\b", _search_key(artist))
                or (is_discovery and artist_key in taste)):
            return
        pool = (discovery if is_discovery else familiar).setdefault(artist_key, {})
        rating = (score, track.get("catalog_rank", 0))
        if key not in pool or rating > pool[key][0]:
            pool[key] = (rating, {**track, "wave_key": key})

    jobs = specific
    for key in selected:
        artist_id = artist_ids.get(key)
        if artist_id:
            jobs[_wave_executor.submit(_deezer_rows, f"artist/{artist_id}/top", limit=42)] = (key, "top")
            jobs[_wave_executor.submit(_deezer_rows, f"artist/{artist_id}/related", limit=12)] = (key, "related")
        else:
            jobs[_wave_executor.submit(_apple_songs, names[key])] = (key, "apple")

    fresh = {}
    for (key, source), rows in _catalog_jobs(jobs, 3.5):
        if source == "similar":
            fresh[key] = list(_wave_suggestions(rows))
            continue
        if source == "related":
            for position, row in enumerate(rows[:12]):
                artist = row.get("name") or ""
                artist_id, fans = row.get("id"), row.get("nb_fan")
                artist_key = _artist_key(artist)
                if (not artist_key or artist_key in taste or db.normalize_artist(artist) in dis["artists"]
                        or not isinstance(artist_id, int) or not isinstance(fans, int) or fans < 10000):
                    continue
                related_names.add(artist_key)
                related_keys[artist_id] = artist_key
                score = 85 + priority[key] - position * 3
                relationships[artist_id] = max(score, relationships.get(artist_id, 0))
            continue
        for row in rows:
            if source == "apple":
                track = _format_itunes_catalog_item(row, liked_sigs, dis, True)
                if not track or _artist_key(track["artist"]) != key:
                    continue
            else:
                track = _format_deezer_track(row, liked_sigs, dis)
                if not track or track["artist_id"] != f"dz_art_{artist_ids[key]}":
                    continue
            collect(track, priority[key])

    if fresh:
        db.save_wave_neighbors(fresh)
        cached.update(fresh)
    similar_tracks = {}
    votes = Counter()
    for songs in favorites.values():
        for seed in songs:
            for artist, title, rank in cached.get(seed["video_id"], ()):
                if mode in ("ru", "foreign") and _wave_language(artist, title) != mode:
                    continue
                signature = wave_track_key({"artist": artist, "title": title})
                if signature in excluded or _artist_key(artist) in taste:
                    continue
                votes[signature] += 1
                best = similar_tracks.get(signature)
                if not best or rank > best[0]:
                    similar_tracks[signature] = (rank, artist, title)
    candidates = [(160 + rank + 6 * votes[sig] ** 0.5, artist, title)
                  for sig, (rank, artist, title) in similar_tracks.items()]
    lookups = {}
    chosen_artists = set()
    for score, artist, title in sorted(candidates, reverse=True):
        if _artist_key(artist) in chosen_artists:
            continue
        if len(chosen_artists) >= 8:
            break
        chosen_artists.add(_artist_key(artist))
        job = _wave_executor.submit(_catalog_recording, artist, title, liked_sigs, dis)
        rank_floor = 300000 if _artist_key(artist) in related_names else 500000
        lookups[job] = (score, rank_floor, "song")
    related_ids = sorted(relationships, key=relationships.get, reverse=True)
    if related_ids:
        offset = (page * 3) % len(related_ids)
        rotated = related_ids[offset:] + related_ids[:offset]
        choices = sorted(rotated, key=lambda identifier: recent_counts[related_keys[identifier]])[:12]
        for artist_id in choices:
            job = _wave_executor.submit(_deezer_rows, f"artist/{artist_id}/top", limit=26)
            lookups[job] = (relationships[artist_id], 300000, f"dz_art_{artist_id}")
    for (score, rank_floor, artist_id), result in _catalog_jobs(lookups, 3.4):
        if artist_id == "song":
            collect(result, score, True, rank_floor)
            continue
        for row in result:
            track = _format_deezer_track(row, liked_sigs, dis)
            if track and track["artist_id"] == artist_id:
                collect(track, score, True, rank_floor)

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
        tracks = _mix_wave_tracks({}, new_artists, recent_artists, weights)
        if len(tracks) < 20:
            others = {key: songs for key, songs in discovery.items() if key in known_artists}
            tail = _mix_wave_tracks(familiar, others, recent_artists + [t["artist"] for t in tracks], weights)
            tracks.extend(tail[:20 - len(tracks)])
    else:
        tracks = _mix_wave_tracks(fresh_pool(familiar), fresh_pool(discovery), recent_artists, weights)
    if not tracks and recent_keys and mode != "discover":
        tracks = _mix_wave_tracks(familiar, discovery, recent_artists or [], weights)
    for track in tracks:
        track.pop("catalog_rank", None)
        track.pop("catalog_version", None)
    return {"tracks": tracks, "basis": basis}


def match_soundcloud_track(artist: str, title: str, duration: str) -> str:
    artist_name = _primary_credit(artist)
    artist_key = _artist_key(artist_name)
    title_key = _search_key(_clean_title(title))
    seconds = _parse_duration_sec(duration)
    if not artist_key or not title_key or not seconds:
        return ""

    matches = []
    for row in soundcloud.search_tracks(f"{_search_key(artist_name)} {title_key}"):
        track_id = str(row.get("id") or "")
        track_title = row.get("title") or ""
        length = row.get("duration")
        if not soundcloud.TRACK_ID.fullmatch(track_id) or not isinstance(length, (int, float)):
            continue
        if not abs(length - seconds) <= max(6, seconds * 0.04):
            continue
        credited = artist_key in {_artist_key(name) for name in row.get("artists") or [] if isinstance(name, str)}
        uploader = _artist_key(row.get("uploader") or "")
        if not credited and uploader != artist_key:
            continue
        prefix, separator, suffix = track_title.partition(" - ")
        if separator and _artist_key(prefix) == artist_key:
            track_title = suffix
        if _search_key(_clean_title(track_title)) == title_key:
            matches.append((not credited, abs(length - seconds), track_id))

    return f"sc_track_{min(matches)[2]}" if matches else ""


def get_candidate_stream_urls(
    video_id: str, artist_hint: str = "", title_hint: str = "", *,
    exclude: list[str] | None = None, prefetch: bool = False,
) -> list[str]:
    ignored = set(exclude or [])
    with _cache_lock:
        cached, expires = _stream_candidates.get(video_id, ([], 0))
        urls = [url for url in cached if url not in ignored] if expires > time.time() else []
    if urls:
        return urls
    if video_id.startswith("sc_track_"):
        urls = [url for url in soundcloud.stream_urls(video_id.removeprefix("sc_track_")) if url not in ignored]
        for url in urls:
            _add_candidate_url(video_id, url)
        return urls

    saved = db.get_cached_stream_url(video_id)
    if saved and saved not in ignored:
        return [saved]

    raw_query = f"{artist_hint} - {title_hint}" if artist_hint and title_hint else db.lookup_track_query_by_id(video_id)
    if " - " not in raw_query:
        return []
    artist, title = raw_query.split(" - ", 1)
    signature = db.normalize_sig(artist, title)
    short_query = _clean_search_words(f"{_primary_credit(artist)} {_clean_title(title)}".replace("+", " "))
    if not short_query or signature in {"::", f"{db.normalize_artist(artist)}::"}:
        return []

    executor = _prefetch_sources if prefetch else _playback_sources
    providers = (_hitmotop_search, _muzofond_search, _audius_search_tracks)
    futures = [executor.submit(provider, short_query, set(), None, False, 12) for provider in providers]
    try:
        for future in as_completed(futures, timeout=4.5):
            try:
                rows = future.result()
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                continue
            for track in rows:
                if (db.normalize_sig(track["artist"], track["title"]) != signature
                        or _recording_versions(track["title"]) != _recording_versions(title)):
                    continue
                with _cache_lock:
                    matches, expires = _stream_candidates.get(track["video_id"], ([], 0))
                    if expires > time.time():
                        urls.extend(url for url in matches if url not in ignored and url not in urls)
            if urls:
                for url in urls:
                    _add_candidate_url(video_id, url)
                return urls
    except FuturesTimeoutError:
        pass
    finally:
        for future in futures:
            future.cancel()
    return []


def remember_stream(video_id: str, url: str):
    with _cache_lock:
        if video_id in _stream_candidates:
            candidates, expires = _stream_candidates[video_id]
            _stream_candidates[video_id] = ([url, *(candidate for candidate in candidates if candidate != url)], expires)
    if not video_id.startswith("sc_track_"):
        db.save_cached_stream_url(video_id, url)


def prefetch_streams(video_ids: list[str]):
    with _cache_lock:
        for video_id in dict.fromkeys(video_ids[:3]):
            if not video_id or len(video_id) > 500 or video_id in _pending_prefetch:
                continue
            if len(_pending_prefetch) >= 4:
                break
            _pending_prefetch.add(video_id)
            _stream_executor.submit(copy_context().run, _safe_prefetch, video_id)


def _safe_prefetch(video_id: str):
    try:
        get_candidate_stream_urls(video_id, prefetch=True)
    finally:
        with _cache_lock:
            _pending_prefetch.discard(video_id)
