"""Offline checks for authenticated Telegram media requests and thin catalogs."""
import io
import unittest
from unittest.mock import patch

from test_telegram import TestClient, app, signed
import main
import music_engine as engine


class MiniPlayback(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        session = self.client.post("/api/telegram/session", json={"initData": signed(675)}).json()
        self.headers = {"X-Melora-Session": session["session"]}
        self.url = "/api/stream?id=q:test&media=" + session["audio"]
        self.data = b"ID3" + bytes(range(256)) * 100
        self.source = "https://example.test/test.mp3"
        self.mock("get_candidate_stream_urls", return_value=[self.source])
        self.mock("remember_stream")
        self.mock("forget_stream")
        self.mock("open_url_stream", side_effect=self.origin)
        self.status = 200
        self.addCleanup(main._heads.clear)

    def mock(self, name, **options):
        p = patch.object(engine, name, **options)
        self.addCleanup(p.stop)
        return p.start()

    def origin(self, url, extra_headers, timeout):
        data = self.data
        start = 0
        if self.status == 206:
            start = int(extra_headers["Range"].split("=")[1].split("-")[0])
        remote = io.BytesIO(data[start:])
        remote.status = self.status
        remote.headers = {"Content-Type":"audio/mpeg", "Content-Length":str(len(data)-start)}
        if self.status == 206:
            remote.headers["Content-Range"] = f"bytes {start}-{len(data)-1}/{len(data)}"
        remote.geturl = lambda: url
        return remote

    def test_mobile_prepared_recording_same_bytes(self):
        song = dict(artist="Band", title="Song", video_id="q:test", duration="3:00")
        url = self.url + "&mobile=1&artist=Band&title=Song&duration=3:00"
        self.addCleanup(main._packed_files.clear)
        source = {"via":"hls", "id":"sc_track_782"}
        packed = main.Response(self.data, media_type="audio/mp4")
        with patch.object(main, "_desktop_source", return_value=source) as pick, \
                patch.object(main.soundcloud_hls, "playback_buffer", return_value=packed) as pack:
            self.assertEqual(self.client.post("/api/prepare", headers=self.headers, json=song).json(),source)
            self.assertEqual(self.client.head(url).headers["content-length"], str(len(self.data)))
            for h, first, last in [("0-1",0,1), ("2-101",2,101), ("-20",len(self.data)-20,len(self.data)-1)]:
                r = self.client.get(url, headers={"Range":"bytes="+h,"Origin":"null"})
                self.assertEqual(r.status_code,206)
                self.assertEqual(r.headers["content-range"], f"bytes {first}-{last}/{len(self.data)}")
                self.assertEqual(r.content,self.data[first:last+1])
            self.assertEqual(self.client.get(url, headers={"Range":"bytes=99999-"}).status_code,416)
            self.assertEqual(self.client.get(url).content,self.data)
            self.assertEqual(self.client.post("/api/audio-buffer", headers=self.headers,
                                              json={**song,"video_id":source["id"]}).content, self.data)
            pick.assert_called_once()
            pack.assert_called_once()

    def test_learning_from_native_player(self):
        song = dict(artist="Band", title="Wave", video_id="q:Band - Wave", duration="2:00")
        profile = self.client.get("/api/accounts", headers=self.headers).json()["active"]
        def post(path, **data):
            res = self.client.post("/api/"+path, headers=self.headers, json=data)
            self.assertEqual(res.status_code, 200)
            return res.json()
        post("listening-time", track=song, wave=True, milliseconds=26000)
        post("wave-feedback", artist="Band", title="Wave", source="related", enjoyed=True)
        post("wave-feedback", artist="Other", title="Skip", source="artist", enjoyed=False)
        self.assertFalse(post("wave-feedback", artist="Other", title="Browse", source="search", enjoyed=False)["recorded"])
        post("sonic", track=song, offsets=[4], tags=[.2]*50, bpm=100, bass=.65, energy=.5)
        db = main.db
        scope = db.profile_database.set(main.tg.path_for(profile))
        try:
            ranker = engine.WaveRanker(db.wave_feedback())
            self.assertIn(db.normalize_sig("Other","Skip"), ranker.skips)
            self.assertNotIn(db.normalize_sig("Other","Browse"), ranker.skips)
            self.assertGreater(ranker.discovery_target, 2/3)
            seed = next(t for t in db.get_taste_seeds() if t["video_id"]==song["video_id"])
            self.assertEqual(seed["wave_ms"],26000)
            self.assertGreater(engine.SonicProfile({"band":[seed]}).fit(song), .9)
        finally:
            db.profile_database.reset(scope)

    def test_mobile_direct_no_redirect(self):
        url = self.url + "&mobile=1&artist=Band&title=Song"
        with patch.object(main, "_desktop_source", return_value={"via":"direct","id":"q:Band - Song"}) as pick:
            r = self.client.get(url, headers={"Range":"bytes=0-1"}, follow_redirects=False)
            self.assertEqual((r.status_code, r.content), (206,self.data[:2]))
            self.assertEqual(self.client.get(url).content, self.data)
            pick.assert_called_once()

    def test_mobile_probe_and_seek(self):
        for self.status in (200, 206):
            for interval, start, end in [("0-1",0,2),("3-9270",3,9271),("8192-",8192,len(self.data))]:
                response = self.client.get(self.url, headers={"Range":"bytes="+interval, "Origin":"null"})
                self.assertEqual(response.status_code, 206)
                self.assertEqual(response.content, self.data[start:end])
                self.assertEqual(response.headers["content-range"], f"bytes {start}-{end-1}/{len(self.data)}")
                self.assertEqual(int(response.headers["content-length"]), end-start)

    def test_full_and_suffix(self):
        self.assertEqual(self.client.head(self.url).headers["content-length"], str(len(self.data)))
        self.assertEqual(self.client.get(self.url, headers={"Range":"bytes=-5"}).content, self.data[-5:])
        self.assertEqual(self.client.get("/api/stream?id=q:test",headers=self.headers).content, self.data)
        self.assertEqual(self.client.get(self.url,headers={"Range":"bytes=99999-"}).status_code,416)
        self.assertEqual(self.client.get("/api/stream?id=q:test",headers={"Origin":"null"}).status_code,401)
        self.assertEqual(self.client.get(self.url,headers={"Origin":"https://other.invalid"}).status_code,403)

    def test_warm_head(self):
        main._heads[self.source] = (float("inf"), self.data[:8192], len(self.data), "audio/mpeg", "etag")
        response = self.client.get(self.url,headers={"Range":"bytes=0-1"})
        self.assertEqual(response.content, self.data[:2])
        engine.open_url_stream.assert_not_called()

    def test_native_playlist_scope(self):
        manifest = main.Response('#EXTM3U\n#EXT-X-MAP:URI="/api/soundcloud/hls/part/init"\n'
                                 '#EXTINF:4,\n/api/soundcloud/hls/part/first\n',
                                 media_type="application/vnd.apple.mpegurl")
        key = self.url.split("media=")[1]
        self.mock("soundcloud_matches",return_value=["sc_track_123"])
        url = "/api/radio.m3u8?artist=Band&title=Song&duration=3:00"
        with patch.object(main.soundcloud_hls, "prepare", return_value=manifest):
            self.assertEqual(self.client.get(url).status_code,401)
            self.assertEqual(self.client.get("/api/likes?media="+key).status_code,401)
            result = self.client.get(url+"&media="+key,headers={"Origin":"null"})
            self.assertEqual(result.status_code,200)
            self.assertEqual(result.text.count("?media="+key),2)
            self.assertNotIn(key, manifest.body.decode())
            self.assertEqual(self.client.get(result.text.splitlines()[-1]).status_code,404)
            self.assertEqual(self.client.get("/api/soundcloud/hls/part/first").status_code,401)

    def test_explicit_repost_credit(self):
        rows = [dict(id="123",title="Test Band - My Song",duration=180,uploader="Someone"),
                dict(id="124",title="Test Band - My Song (Remix)",duration=180,uploader="Someone"),
                dict(id="125",title="My Song",duration=180,uploader="Someone")]
        with patch.object(engine.soundcloud, "search_tracks", return_value=rows):
            self.assertEqual(engine.soundcloud_matches("Test Band","My Song","3:00"), ["sc_track_123"])

    def test_reverse_credit_and_preview(self):
        rows = [dict(id="1",title="God's Plan - Drake",duration=199.2),
                dict(id="2",title="Drake - God's Plan (Slowed)",duration=198),
                dict(id="3",title="God's Plan",artists=["Drake"],duration=30)]
        with patch.object(engine.soundcloud,"search_tracks", return_value=rows):
            self.assertEqual(engine.soundcloud_matches("Drake","God's Plan","3:18"), ["sc_track_1"])
        clip = main.Response("#EXTM3U\n#EXTINF:30.0,\npart\n#EXT-X-ENDLIST")
        self.assertFalse(main._full_playlist(clip,"3:18"))
        self.assertTrue(main._full_playlist(clip,"0:30"))

    def test_shared_preparation(self):
        from threading import Event
        from concurrent.futures import ThreadPoolExecutor
        started = Event()
        release = Event()
        track = main.TrackModel(video_id="q:Band - Song",artist="Band",title="Song")
        def find(t):
            started.set()
            release.wait(3)
            return {"via":"direct", "id":t.video_id}
        with patch.object(main, "_desktop_source",side_effect=find) as race, ThreadPoolExecutor(2) as pool:
            first=pool.submit(main._prepare_audio, track)
            self.assertTrue(started.wait(1))
            shared = next(iter(main._resolving.values()))
            wait = shared.result
            def joined(timeout):
                release.set()
                return wait(timeout)
            with patch.object(shared,"result",side_effect=joined):
                second=pool.submit(main.resolve_recording,track)
                self.assertEqual(first.result(), second.result())
            self.assertEqual(race.call_count,1)
            self.assertFalse(main._resolving)

    def test_desktop_recording_has_priority(self):
        track = main.TrackModel(video_id="q:Band - Song",artist="Band",title="Song",duration="3:00")
        with patch.object(main,"_probe_direct",return_value=True), patch.object(engine,"soundcloud_matches") as search:
            self.assertEqual(main._prepare_audio(track), {"via":"direct", "id":track.video_id})
            search.assert_not_called()

    def test_preflight_prefers_better_mp3_and_retains_working_fallback(self):
        alt="https://example.test/other.mp3"
        engine.get_candidate_stream_urls.return_value=[self.source,alt]
        song=main.TrackModel(video_id="q:Band - Song",artist="Band",title="Song",duration="3:00")
        for second,wanted in [(320,alt),(128,self.source),(None,self.source)]:
            def open_copy(url,extra_headers,timeout):
                if url==alt and not second:
                    raise OSError()
                response=self.origin(url,extra_headers,timeout)
                response.headers["Content-Length"]=str(180*125*(second if url==alt else 128))
                return response
            engine.open_url_stream.side_effect=open_copy
            engine.remember_stream.reset_mock()
            self.assertTrue(main._probe_direct(song.video_id,song))
            engine.remember_stream.assert_called_once_with(song.video_id,wanted,song.duration)

    def test_mismatched_playlist_durations(self):
        for length,expected in [(30,False),(83,False),(178,True),(183,True),(255,False)]:
            body=main.Response(f"#EXTM3U\n#EXTINF:{length},\n/audio\n#EXT-X-ENDLIST")
            self.assertEqual(main._full_playlist(body,"3:00"),expected)

    def test_catalog_direct(self):
        self.mock("soundcloud_matches",return_value=[])
        key = self.url.split("media=")[1]
        url = "/api/play?artist=Band&title=Song&duration=3:00"
        self.assertEqual(self.client.get(url).status_code,401)
        head = self.client.head(url+"&media="+key, headers={"Origin":"null"})
        self.assertEqual(head.status_code,200)
        self.assertEqual(head.headers["content-type"],"audio/mpeg")
        response = self.client.get(url+"&media="+key,headers={"Range":"bytes=0-1","Origin":"null"})
        self.assertEqual(response.status_code,206)
        self.assertEqual(response.content,self.data[:2])
        self.assertEqual(response.url.path,"/api/stream")
        self.assertEqual(response.url.params["id"],"q:Band - Song")

    def test_catalog_fallback(self):
        self.mock("soundcloud_matches",return_value=["sc_track_1","sc_track_2"])
        key = self.url.split("media=")[1]
        url = "/api/play?artist=Band&title=Song&duration=3:00&media="+key
        def manifest(ident, **kw):
            return main.Response("#EXTM3U\n#EXTINF:"+("30" if ident=="1" else "180")+
                    ",\n/api/soundcloud/hls/part/test\n#EXT-X-ENDLIST", media_type="application/vnd.apple.mpegurl")
        with patch.object(main,"_probe_direct",return_value=False), patch.object(main.soundcloud_hls,"prepare",side_effect=manifest):
            result = self.client.get(url, headers={"Origin":"null"})
            self.assertEqual(result.status_code,200)
            self.assertEqual(result.url.params["id"],"sc_track_2")
            self.assertIn("?media="+key, result.text)
            for path in ("/api/prepare","/api/resolve"):
                r = self.client.post(path,json=dict(video_id="q:Band - Song",artist="Band",title="Song",duration="3:00"),headers=self.headers)
                self.assertEqual(r.json(), {"id":"sc_track_2","via":"hls"})

    def test_progressive_after_hls_failure_skips_preview(self):
        self.mock("soundcloud_matches",return_value=["sc_track_1","sc_track_2"])
        preview = main.Response("#EXTM3U\n#EXTINF:30,\npreview\n#EXT-X-ENDLIST")
        with patch.object(main.soundcloud_hls,"prepare",side_effect=[preview,OSError()]), \
                patch.object(main,"_probe_direct",side_effect=lambda vid,track: vid.startswith("sc_track_")) as probe:
            response = self.client.post("/api/prepare",json=dict(video_id="q:Band - Song",
                artist="Band",title="Song",duration="3:00"),headers=self.headers)
            self.assertEqual(response.json(), {"id":"sc_track_2","via":"direct"})
            self.assertNotIn("sc_track_1",[c.args[0] for c in probe.call_args_list])

    def test_missing_duration_and_collaboration(self):
        rows = [dict(id="1",title="Song",artists=["Band"],duration=180),
                dict(id="2",title="Song",artists=["Band"],duration=30),
                dict(id="3",title="Song Live",artists=["Band"],duration=180)]
        with patch.object(engine.soundcloud,"search_tracks",return_value=rows):
            self.assertEqual(engine.soundcloud_matches("Band","Song",""),["sc_track_1"])
            self.assertEqual(engine.soundcloud_matches("Band & Singer","Song","3:00"),["sc_track_1"])

    def test_shortcut_scoped_add_only(self):
        entry = main.tg.sessions[self.headers["X-Melora-Session"]]
        data = {"key":"a"*64}
        path = "/shortcuts/like"
        link = "/api/shortcut/link"
        track = dict(video_id="q:Band - Song",artist="Band",title="Song",duration="3:00")
        self.assertEqual(self.client.post(link,json=data).status_code,401)
        self.assertEqual(self.client.post(link,json=data,headers=self.headers).status_code,200)
        entry.pop("current",None)
        self.assertEqual(self.client.post(path,json=data).status_code,409)
        self.assertEqual(self.client.post("/api/history",json=track,headers=self.headers).status_code,200)
        self.assertEqual(self.client.post(path,json={"key":"b"*64}).status_code,403)
        for _ in range(2):
            entry.pop("last_action",None)
            self.assertTrue(self.client.post(path,json={**data,"title":"Other"}).json()["ok"])
        votes=self.client.get("/api/likes",headers=self.headers).json()["tracks"]
        self.assertEqual([x["title"] for x in votes],["Song"])
        other=self.client.post("/api/telegram/session",json={"initData":signed(687)}).json()
        h={"X-Melora-Session":other["session"]}
        self.assertEqual(self.client.post(link,json=data,headers=h).status_code,409)
        self.assertEqual(self.client.get("/api/likes",headers=h).json()["tracks"],[])
        self.client.post(link,json={"key":""},headers=self.headers)
        self.assertEqual(self.client.post(path,json=data).status_code,403)

    def test_hls_warm_range(self):
        hls=main.soundcloud_hls
        data=main.Response(self.data,media_type="audio/mp4")
        url="https://cf-media.sndcdn.com/part"
        with patch.dict(hls._warm,{url:(float("inf"),data)}),patch.object(hls._http,"open") as upstream:
            for value, expected in (("bytes=0-1",self.data[:2]),("bytes=-18",self.data[-18:]),
                                    ("bytes=200-",self.data[200:])):
                result=hls._fetch(url,byte_range=value)
                self.assertEqual(result.status_code,206)
                self.assertEqual(result.body,expected)
                self.assertEqual(result.headers["accept-ranges"],"bytes")
            upstream.assert_not_called()

    def test_full_after_ignored_range(self):
        self.data*=15
        def fake(url,extra_headers,timeout):
            res=self.origin(url,extra_headers,timeout)
            res.headers["ETag"]="same"
            return res
        engine.open_url_stream.side_effect=fake
        self.status=200
        self.assertTrue(main._probe_direct("q:test",main.TrackModel(video_id="q:test",artist="a",title="b")))
        self.assertNotIn(self.source,main._heads)
        main._heads[self.source]=(float("inf"),self.data[:65536],len(self.data),"audio/mpeg","same")
        self.assertEqual(self.client.get(self.url,headers={"Range":"bytes=0-"}).content,self.data)

    def test_no_buffer_with_media_only_token(self):
        item=dict(video_id="sc_track_1",artist="a",title="b")
        self.assertEqual(self.client.post("/api/audio-buffer?media="+self.url.split("media=")[1],json=item).status_code,401)
        self.assertEqual(self.client.post("/api/audio-buffer",json={**item,"video_id":"https://example.test"},headers=self.headers).status_code,400)

    def test_mobile_buffer_decodes_after_remux(self):
        import av
        hls=main.soundcloud_hls
        data=io.BytesIO()
        opts={"movflags":"empty_moov+default_base_moof+frag_keyframe","frag_duration":"500000"}
        with av.open(data,mode="w",format="mp4",options=opts) as dst:
            stream=dst.add_stream("aac",rate=44100)
            for _ in range(90):
                frame=av.AudioFrame(format="fltp",layout="stereo",samples=1024)
                frame.sample_rate=44100
                for plane in frame.planes:
                    plane.update(bytes(plane.buffer_size))
                for packet in stream.encode(frame):
                    dst.mux(packet)
            for packet in stream.encode():
                dst.mux(packet)
        raw=data.getvalue()
        split=raw.index(b"moof")-4
        parts={"init":raw[:split],"first":raw[split:]}
        manifest=main.Response('#EXTM3U\n#EXT-X-MAP:URI="/api/soundcloud/hls/part/init"\n'
                               '#EXTINF:2.1,\n/api/soundcloud/hls/part/first\n#EXT-X-ENDLIST')
        item=dict(video_id="sc_track_1",artist="a",title="b",duration="0:02")
        with patch.object(hls,"prepare",return_value=manifest),patch.object(hls,"_buffer_part",side_effect=parts.get):
            res=self.client.post("/api/audio-buffer",json=item,headers=self.headers)
            self.assertEqual(res.status_code,200)
            self.assertEqual(res.headers["content-type"],"audio/mp4")
            with av.open(io.BytesIO(res.content)) as src:
                self.assertGreater(sum(f.samples for f in src.decode(audio=0)),88000)
            item["duration"]="2:40"
            self.assertEqual(self.client.post("/api/audio-buffer",json=item,headers=self.headers).status_code,404)

    def test_cover(self):
        from urllib.parse import quote
        url = "/api/cover.jpg?media=" + self.url.split("media=")[1] + "&src="
        data = b"\xff\xd8\xffimage"
        with patch.object(main._cover_http,"open", return_value=io.BytesIO(data)) as get:
            for bad in ["https://i1.sndcdn.com.evil.example/a.jpg","https://127.0.0.1/a.jpg",
                        "https://i1.sndcdn.com@other.example/a.jpg"]:
                self.assertEqual(self.client.get(url+quote(bad)).status_code,400)
            get.assert_not_called()
            response = self.client.get(url+quote("https://i1.sndcdn.com/a-t500x500.jpg"))
            self.assertEqual(response.content,data)
            self.assertEqual(response.headers["content-type"],"image/jpeg")

    def test_collaboration_requires_correct_release(self):
        self.mock("_apple_songs", return_value=[
            dict(artistName="Big Baby Tape & kizaru",trackName="Windows",trackTimeMillis=173000)])
        rows = [dict(id="13", title="WINDOWS BIG BABY TAPE KIZARU",duration=173),
                dict(id="14", title="Big Baby Tape Kizaru - Windows Remix",duration=173)]
        with patch.object(engine.soundcloud, "search_tracks", return_value=rows):
            self.assertEqual(engine.soundcloud_matches("Big Baby Tape","Windows","2:53"), ["sc_track_13"])
            self.assertEqual(engine.soundcloud_matches("Big Baby Tape","Windows","3:50"), [])

    def catalogs(self):
        self.mock("_deezer_rows", return_value=[])
        self.mock("_wave_artist_id", return_value=None)
        self.mock("_similar_recordings", return_value=[])
        self.mock("_mood_playlist", return_value=[])
        p = patch.object(engine.soundcloud,"search_tracks",return_value=[])
        self.addCleanup(p.stop)
        p.start()
        self.mock("_apple_songs",side_effect=lambda name: [
            dict(wrapperType="track", trackName=title, artistName=name, trackTimeMillis=200000)
            for title in ("Numb","Show Me How","Sugar")])

    def test_mood_no_playlist_catalog(self):
        self.catalogs()
        for prompt in ("Для работы без слов", "Веселое"):
            response = self.client.post("/api/mood", json={"prompt":prompt},headers=self.headers)
            self.assertEqual(response.status_code,200)
            tracks = response.json()["tracks"]
            self.assertTrue(tracks)
            self.assertLessEqual(len(tracks),10)
            self.assertEqual(len({t["wave_key"] for t in tracks}),len(tracks))

    def test_track_radio(self):
        self.catalogs()
        for name in ("Men I Trust", "Unknown Band"):
            seed = {"artist":name, "title":"Numb", "video_id":f"q:{name} - Numb"}
            result = self.client.post("/api/recommendations",headers=self.headers,
                json={"seed":seed,"recent_artists":[name],"size":9})
            self.assertEqual(result.status_code,200)
            tracks = result.json()["tracks"]
            self.assertTrue(tracks)
            self.assertTrue(all(t["video_id"] != seed["video_id"] for t in tracks))
            if name == "Men I Trust":
                self.assertTrue(any(t["artist"] != name for t in tracks))
