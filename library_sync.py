"""Merge only music data. No credentials, account names, search or stream URLs."""
import hashlib
import json
import secrets
import sqlite3
import time
import zlib

import database as db

# Devices only contribute increments to their own counters. Replayed requests
# and concurrent listening must never multiply the time of the other device.
COUNTERS = {"listening_tracks": (4, 5), "taste_history": (5,), "playback_total": (1,)}
SIZES = {"votes":7, "playlists":2, "playlist_tracks":7, "wave_feedback":9,
         "learning_exclusions":3, "listening_tracks":6, "taste_history":7,
         "wave_history":4, "playback_total":2, "sonic_features":3}
TIME_COL = {"votes":6, "playlists":1, "playlist_tracks":6, "wave_feedback":4,
            "wave_history":3, "taste_history":6}
LIMITS = {"wave_feedback":320, "sonic_features":2000}
MAX_SIZE = 12_000_000


def dump(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(dump(value).encode()).hexdigest()[:32]


def pack(doc):
    value = dump(doc).encode()
    if len(value) > MAX_SIZE:
        raise ValueError("library too large")
    return zlib.compress(value, 3)


def unpack(blob):
    stream = zlib.decompressobj()
    raw = stream.decompress(blob, MAX_SIZE + 1)
    if not stream.eof or len(raw)>MAX_SIZE:
        raise ValueError("bad size")
    return json.loads(raw)


def empty():
    return {t:{} for t in SIZES}


def init(c):
    c.execute("""CREATE TABLE IF NOT EXISTS library_replica(
        id INTEGER PRIMARY KEY CHECK(id=1), device TEXT, doc TEXT, bindings TEXT)""")


def validate(doc):
    if not isinstance(doc, dict) or doc.keys() != SIZES.keys():
        raise ValueError("format")
    for t, rows in doc.items():
        if not isinstance(rows, dict) or len(rows)>50000:
            raise ValueError("rows")
        for key, entry in rows.items():
            stamp, row, counts = entry
            if (not isinstance(entry,list) or len(key)!=32 or type(stamp)!=int or
                    stamp<0 or stamp>int(time.time()*1000)+86400000 or not isinstance(counts,dict)):
                raise ValueError("key")
            if row is None:
                continue
            if not isinstance(row,list) or len(row)!=SIZES[t] or not all(
                    v is None or type(v) in (str,int) for v in row):
                raise ValueError("row")
            if t=="votes" and row[0] not in ("like","dislike"):
                raise ValueError("vote")
            if t=="sonic_features":
                if not all(isinstance(json.loads(v),dict) for v in row[1:]):
                    raise ValueError("sound")
            for component in counts.values():
                if not isinstance(component,list) or len(component)!=len(COUNTERS.get(t,())) or any(
                        type(v)!=int or not 0<=v<=10**14 for v in component):
                    raise ValueError("count")


def _stamp(t, row, fallback):
    if t in TIME_COL:
        import calendar
        try:
            return min(fallback, 1000*calendar.timegm(time.strptime(row[TIME_COL[t]], "%Y-%m-%d %H:%M:%S")))
        except (ValueError,TypeError):
            pass
    return fallback


def _trim(doc):
    for table, limit in LIMITS.items():
        rows = doc[table]
        if len(rows)>limit:
            def order(k):
                ts,row,_ = rows[k]
                return (row[4] if table=="wave_feedback" and row else "",ts,k)
            for k in sorted(rows,key=order)[:-limit]:
                del rows[k]
    for k, (_,row,_) in list(doc["playlist_tracks"].items()):
        if row and not doc["playlists"].get(row[0],[0,None])[1]:
            del doc["playlist_tracks"][k]
    return doc


def merge(left, right):
    result = empty()
    for t in SIZES:
        for key in left[t].keys() | right[t].keys():
            a,b = left[t].get(key),right[t].get(key)
            if not a or not b or a==b:
                result[t][key]=a or b
                continue
            stamp,row,parts=max((a,b),key=lambda e:(e[0], e[1] is None, digest(e[1])))
            if t in COUNTERS and a[1] and b[1]:
                parts=dict(a[2])
                for device,values in b[2].items():
                    parts[device]=[max(x,y) for x,y in zip(parts.get(device,values),values)]
                row=list(row)
                for i,col in enumerate(COUNTERS[t]):
                    row[col]=sum(v[i] for v in parts.values())
            result[t][key]=[stamp,row,parts]
    return _trim(result)


def scan(c,bindings):
    data=empty()
    for t,kind in (("likes","like"),("dislikes","dislike")):
        fields = "*" if kind=="like" else "video_id,title,artist,NULL,NULL,disliked_at"
        for row in c.execute("SELECT "+fields+" FROM "+t+" ORDER BY rowid"):
            key=digest(db.learning_key(row[2],row[1]))
            data["votes"][key]=[kind,*row]
    for pid,name,created in c.execute("SELECT * FROM playlists"):
        uid=bindings.setdefault(str(pid),secrets.token_hex(16))
        data["playlists"][uid]=[name,created]
    for row in c.execute("SELECT * FROM playlist_tracks ORDER BY id"):
        uid=bindings[str(row[1])]
        data["playlist_tracks"][digest([uid,row[2]])]=[uid,*row[2:]]
    for t in SIZES:
        if t in ("votes","playlists","playlist_tracks"):
            continue
        fields = "video_id,artist,title,duration,direct_ms,wave_ms" if t=="listening_tracks" else "*"
        for item in c.execute("SELECT "+fields+" FROM "+t+" ORDER BY rowid"):
            row=list(item)
            key=digest(row[0])
            if t=="wave_feedback":
                key=digest(row[7] or row)
                while key in data[t]:
                    key=digest(key)
            data[t][key]=row
    return data


def capture(c):
    init(c)
    saved=c.execute("SELECT device,doc,bindings FROM library_replica").fetchone()
    device,old,ids=(saved[0],json.loads(saved[1]),json.loads(saved[2])) if saved else (secrets.token_hex(12),empty(),{})
    actual=scan(c,ids)
    now=int(time.time()*1000)
    for t,rows in actual.items():
        last_stamp = -1
        for key,row in rows.items():
            prev,base,counts=old[t].get(key,(0,None,{}))
            if row==base:
                continue
            if t in COUNTERS:
                own=counts.setdefault(device,[0]*len(COUNTERS[t]))
                for i,col in enumerate(COUNTERS[t]):
                    own[i]+=max(0,row[col]-(base[col] if base else 0))
            stamp=max(prev+1,now) if prev or saved else _stamp(t,row,now)
            # SQLite timestamps only have second precision. Preserve insertion
            # order across a batched sync even after JSON sorts the keys.
            if t in ("votes", "wave_feedback") and row and (t != "votes" or row[0]=="like"):
                if last_stamp // 1000 == stamp // 1000:
                    stamp = min(stamp//1000*1000 + 999, max(stamp, last_stamp + 1))
                last_stamp = stamp
            old[t][key]=[stamp,row,counts]
        for key,entry in list(old[t].items()):
            if entry[1] is not None and key not in rows:
                if t in LIMITS:
                    del old[t][key]
                else:
                    old[t][key]=[max(now,entry[0]+1),None,{}]
    return device,_trim(old),ids


def _apply(c,local,doc,ids):
    changed=set()
    lookup={uid:int(pid) for pid,uid in ids.items()}
    for t in SIZES:
        if local[t]==doc[t]:
            continue
        changes={k:v[1] for k,v in doc[t].items() if v[1]!=local[t].get(k,[0,None])[1]}
        if not changes and t not in LIMITS:
            continue
        changed.add(t)
        if t=="wave_feedback":
            c.execute("DELETE FROM wave_feedback")
            rows=sorted((v for v in doc[t].values() if v[1]),key=lambda v:(v[1][4],v[0],digest(v[1])))
            c.executemany("INSERT OR IGNORE INTO wave_feedback VALUES (?,?,?,?,?,?,?,?,?)",[v[1] for v in rows])
            continue
        if t=="sonic_features":
            c.executemany("DELETE FROM sonic_features WHERE video_id=?",
                          [(v[1][0],) for k,v in local[t].items() if k not in doc[t] and v[1]])
        for key,row in sorted(changes.items(),key=lambda x:(doc[t][x[0]][0], x[0])):
            prior=local[t].get(key,[0,None])[1]
            if t=="votes":
                if prior:
                    c.execute("DELETE FROM likes WHERE video_id=?",(prior[1],))
                    c.execute("DELETE FROM dislikes WHERE video_id=?",(prior[1],))
                if row:
                    kind,vid,title,artist,thumb,duration,date=row
                    if kind=="like":
                        c.execute("INSERT OR REPLACE INTO likes VALUES(?,?,?,?,?,?)",row[1:])
                    else:
                        c.execute("INSERT OR REPLACE INTO dislikes VALUES(?,?,?,?,?,?)",
                                  (vid,title,artist,db.normalize_sig(artist,title),db.normalize_artist(artist),date))
            elif t=="playlists":
                if not row:
                    c.execute("DELETE FROM playlists WHERE id=?",(lookup.get(key),))
                elif prior:
                    c.execute("UPDATE playlists SET name=?,created_at=? WHERE id=?",(*row,lookup[key]))
                else:
                    pid=c.execute("INSERT INTO playlists(name,created_at) VALUES(?,?)",row).lastrowid
                    ids[str(pid)]=key
                    lookup[key]=pid
            elif t=="playlist_tracks":
                if row:
                    c.execute("""INSERT OR REPLACE INTO playlist_tracks(playlist_id,video_id,title,artist,thumbnail,duration,added_at)
                                 VALUES(?,?,?,?,?,?,?)""",(lookup[row[0]],*row[1:]))
                elif prior:
                    c.execute("DELETE FROM playlist_tracks WHERE playlist_id=? AND video_id=?",(lookup.get(prior[0]),prior[1]))
            elif not row and prior:
                col={"learning_exclusions":"signature","playback_total":"id"}.get(t,"video_id")
                c.execute(f"DELETE FROM {t} WHERE {col}=?",(prior[0],))
            elif t=="listening_tracks":
                c.execute("""INSERT INTO listening_tracks(video_id,artist,title,duration,direct_ms,wave_ms)
                    VALUES(?,?,?,?,?,?) ON CONFLICT(video_id) DO UPDATE SET direct_ms=excluded.direct_ms,
                    wave_ms=excluded.wave_ms,duration=excluded.duration,artist=excluded.artist,title=excluded.title""",row)
            elif row:
                slots=",".join("?" for _ in row)
                c.execute(f"INSERT OR REPLACE INTO {t} VALUES({slots})",row)
    return sorted(changed)


def checkpoint(path, remote=None):
    """No network inside SQLite transactions. Recapture edits made during the round trip."""
    for attempt in range(5):
        try:
            return _checkpoint(path, remote, attempt == 4)
        except sqlite3.OperationalError as error:
            if attempt == 4 or getattr(error, "sqlite_errorcode", 0) & 255 not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise
            # A play or vote committed since capture. Discard the stale WAL
            # snapshot, never replay a counter against a partially merged doc.
            time.sleep(.025 * (attempt + 1))


def _checkpoint(path, remote, exclusive):
    with db.get_conn(path) as c:
        init(c)
        c.execute("BEGIN IMMEDIATE" if exclusive else "BEGIN")
        device,local,ids=capture(c)
        doc=merge(local,remote) if remote is not None else local
        encoded=dump(doc)
        changed=_apply(c,local,doc,ids) if remote is not None else []
        c.execute("""INSERT INTO library_replica VALUES(1,?,?,?)
                     ON CONFLICT(id) DO UPDATE SET doc=excluded.doc,bindings=excluded.bindings
                     WHERE doc<>excluded.doc OR bindings<>excluded.bindings""",(device,encoded,dump(ids)))
        return doc,changed
