const SVG = {
    play: '<svg class="ico ico-fill" viewBox="0 0 24 24"><path d="M8 5v14l11-7z"/></svg>',
    pause: '<svg class="ico ico-fill" viewBox="0 0 24 24"><rect x="6" y="5" width="4" height="14" rx="1"/><rect x="14" y="5" width="4" height="14" rx="1"/></svg>',
    loader: '<svg class="ico" viewBox="0 0 24 24"><path d="M12 3v3M12 18v3M4.9 4.9l2.1 2.1M17 17l2.1 2.1M3 12h3M18 12h3M4.9 19.1 7 17M17 7l2.1-2.1"/></svg>',
    heart: '<svg class="ico" viewBox="0 0 24 24"><path d="M12 20.5s-7-4.4-9-8.8C1.4 8.2 3.8 4.5 7.5 4.5c2 0 3.6 1 4.5 2.4.9-1.4 2.5-2.4 4.5-2.4 3.7 0 6.1 3.7 4.5 7.2-2 4.4-9 8.8-9 8.8Z"/></svg>',
    heartFill: '<svg class="ico ico-fill" viewBox="0 0 24 24"><path d="M12 20.5s-7-4.4-9-8.8C1.4 8.2 3.8 4.5 7.5 4.5c2 0 3.6 1 4.5 2.4.9-1.4 2.5-2.4 4.5-2.4 3.7 0 6.1 3.7 4.5 7.2-2 4.4-9 8.8-9 8.8Z"/></svg>',
    dislike: '<svg class="ico" viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="m5.7 5.7 12.6 12.6"/></svg>',
    plus: '<svg class="ico" viewBox="0 0 24 24"><path d="M12 5v14M5 12h14"/></svg>',
    volOn: '<svg class="ico" viewBox="0 0 24 24"><path d="M11 5 6 9H3v6h3l5 4V5ZM15.5 8.5a5 5 0 0 1 0 7M18.5 6a8.5 8.5 0 0 1 0 12"/></svg>',
    volOff: '<svg class="ico" viewBox="0 0 24 24"><path d="M11 5 6 9H3v6h3l5 4V5ZM22 9l-6 6M16 9l6 6"/></svg>'
};

const audio = document.getElementById("audio-player");
const nativeHls = Boolean(audio.canPlayType("application/vnd.apple.mpegurl")) &&
    (/iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1)
        || !window.Hls?.isSupported());
let nativeLookup = false, triedNative = false, nativeManifest = "";
const placeholderCover = "/static/cover-placeholder.svg";
const MAX_RECOVERY_ATTEMPTS = 2;
const MAX_WAVE_SKIPS = 3;

let queue = [];
let shuffleSession = null;
let currentIndex = -1;
let currentTrack = null;
let queueOrigin = "wave";
let moodSession = null;
function isRadio() {
    return queueOrigin === "wave" || (queueOrigin === "mood" && !!moodSession);
}
let savedWave = null;
let likeRefreshTimer = null;
window.meloraDirectReaction = () => {
    // Don't resume the old recommendations after a deliberate library listen.
    if (savedWave) savedWave.refresh = true;
};
window.meloraLearningChanged = () => {
    if (savedWave) savedWave.refresh = true;
    if (queueOrigin !== "wave" || pendingMode || waveMode === "track") return;
    clearTimeout(likeRefreshTimer);
    likeRefreshTimer = setTimeout(refreshWaveAfterLike, 650);
};
let repeatOne = false;
let currentMode = "wave";
let activePlaylistId = null;
let trackForPlaylist = null;
let smartTransition = null;
let volumeLevel = 0.8;
let unmutedVolume = volumeLevel;
try {
    const saved = JSON.parse(localStorage.getItem("melora-volume"));
    if (Number.isFinite(saved?.level) && saved.level >= 0 && saved.level <= 1) {
        volumeLevel = saved.level;
        if (saved.last > 0 && saved.last <= 1) unmutedVolume = Number(saved.last);
    }
} catch {}
audio.volume = volumeLevel;
let isDraggingSeek = false;
let playRequestId = 0;
let recoveryAttempts = 0;
let playbackTimer;
let playbackRetryPending = false;
let playbackLookup = null;
let alternateStreamId = "";
let preferDirectStream = "";
let waveSkips = 0;
let hlsPlayer = null;
let playbackWanted = false;
let buffering = false;
let resumePosition = 0;
let playbackRecorded = false;
let recoveryDeadline;
let offlinePosition = null;
let pausedRecovery = null;
let switchedDirectly = false;
let extraMatches = [];
let retriedMatch = false;
let autoAdvance = false;
let lastAudiblePosition = 0;
const failedSequence = new Set();
let mediaArtwork;
let waveRequestId = 0;
let waveRequest;
let waveAbortController;
let waveRefreshing = false;
let wavePage = 0;
let waveMode = "all";
let waveSeed = null;
let pendingMode = null;
const RADIO_LIMIT = 10; // Includes the current song.
const REFILL_AT = 4;
let wavePast = [];

function radioPast() {
    return queueOrigin === "mood" ? moodSession.past : wavePast;
}

// Back navigation is separate from the live queue, including after a jump.
function advanceRadio(index) {
    const past = radioPast();
    const history = queueOrigin === "mood" ? moodSession.history : waveHistory;
    for (const track of queue.splice(0, index)) {
        const key = waveKey(track);
        history.delete(key);
        history.set(key, track.artist);
        if (!failedSequence.has(track.video_id) && readyAudio(track)?.via !== "unavailable") past.push(track);
    }
    if (past.length > 200) past.splice(0, past.length - 200);
    while (history.size > 2000) history.delete(history.keys().next().value);
    queue.splice(RADIO_LIMIT);
}
let refillTimer;
let refillFailures = 0;
let waveAdvance;
let waveBasis = "";
let queueVisible = false;
const waveHistory = new Map();
let viewRequestId = 0;

let hudTimeout = null;
let searchTimer = null;
let searchAbortController = null;
let lastMediaHotkeyAt = 0;
let lastMediaAction = null;
let lastPolledSeq = -1;
let lastSearchQuery = "";
let viewHistory = [];

function on(id, event, handler) {
    const el = document.getElementById(id);
    if (el) el.addEventListener(event, handler);
}

const themeButton = document.getElementById("theme-btn");

function setTheme(theme) {
    document.documentElement.dataset.theme = theme;
    const label = theme === "dark" ? "Включить светлую тему" : "Включить тёмную тему";
    themeButton.setAttribute("aria-label", label);
    themeButton.title = label;
}

setTheme(document.documentElement.dataset.theme);
themeButton.addEventListener("click", () => {
    const theme = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    setTheme(theme);
    document.dispatchEvent(new Event("melora-theme-change"));
});

const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
const beatLight = document.getElementById("beat-light");
let beatContext;
let beatAnalyser;
let playbackGain;
let beatBins;
let beatFrame = 0;
let lastBeatSample = 0;
let bassAverage = 0;
let beatLevel = 0;

async function enableBeatLight() {
    // Connecting a native HLS element to Web Audio can mute it in WKWebView.
    if (nativeHls || !window.AudioContext) return;
    try {
        beatContext ??= new AudioContext();
        if (beatContext.state !== "running") await beatContext.resume();
        if (!beatAnalyser && beatContext.state === "running") {
            const analyser = beatContext.createAnalyser();
            const gain = beatContext.createGain();
            analyser.fftSize = 1024;
            analyser.smoothingTimeConstant = 0.62;
            gain.gain.value = volumeLevel;
            gain.connect(analyser);
            analyser.connect(beatContext.destination);
            const source = beatContext.createMediaElementSource(audio);
            source.connect(gain);
            window.meloraSoundSource?.(source);
            smartTransition?.attachPrimary(source);
            playbackGain = gain;
            audio.volume = 1;
            beatAnalyser = analyser;
            beatBins = new Uint8Array(analyser.frequencyBinCount);
        }
        syncBeatLight(playbackWanted && !audio.paused && !audio.ended && !buffering);
    } catch {
        // The native player can still play if the visualizer isn't available.
    }
}

function sampleBeat(time) {
    if (time - lastBeatSample >= 32) {
        lastBeatSample = time;
        beatAnalyser.getByteFrequencyData(beatBins);
        const upper = Math.ceil(195 * beatAnalyser.fftSize / beatContext.sampleRate);
        let bass = 0;
        for (let bin = 1; bin <= upper; bin++) bass += beatBins[bin];
        bass /= 255 * upper;
        bassAverage += (bass - bassAverage) * 0.09;
        const pulse = Math.max(0, bass - bassAverage) * 2.4 + bass * 0.14;
        beatLevel = Math.min(1, Math.max(pulse, beatLevel * 0.86));
        beatLight.style.setProperty("--beat-level", beatLevel.toFixed(3));
        document.getElementById("visualizer").style.setProperty("--bass", beatLevel.toFixed(2));
    }
    beatFrame = requestAnimationFrame(sampleBeat);
}

function syncBeatLight(playing) {
    if (playing && !document.hidden && !beatLight.closest("[inert]") && volumeLevel > 0 && beatAnalyser && !reducedMotion.matches) {
        if (!beatFrame) beatFrame = requestAnimationFrame(sampleBeat);
    } else if (beatFrame) {
        cancelAnimationFrame(beatFrame);
        beatFrame = 0;
        bassAverage = 0;
        beatLevel = 0;
        beatLight.style.removeProperty("--beat-level");
        document.getElementById("visualizer").style.removeProperty("--bass");
    }
}

document.addEventListener("visibilitychange", () => {
    syncBeatLight(playbackWanted && !audio.paused && !audio.ended && !buffering);
    if (!document.hidden) refreshPlayerArt();
});
reducedMotion.addEventListener("change", () => {
    if (reducedMotion.matches) syncBeatLight(false);
    else if (playbackWanted) enableBeatLight();
});
const dockCover = document.getElementById("cover-img");
const artistPhoto = document.getElementById("ap-photo");
for (const image of [dockCover, artistPhoto]) {
    image.addEventListener("error", () => {
        if (image === dockCover && image.onerror) return;
        if (image === artistPhoto && image.dataset.fallback) {
            image.src = image.dataset.fallback;
            delete image.dataset.fallback;
            return;
        }
        if (image.getAttribute("src") !== placeholderCover) image.src = placeholderCover;
    });
}

function paintAmbient(image) {
    const canvas = document.getElementById("ambient-art");
    const ctx = canvas.getContext("2d", {willReadFrequently: true});
    if (!ctx) return;
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    if (!image.naturalWidth) return;
    ctx.imageSmoothingEnabled = true;
    ctx.imageSmoothingQuality = "high";
    ctx.drawImage(image, -5, -5, canvas.width + 10, canvas.height + 10);
}

function setThumbnail(image, artwork) {
    const full = artwork || placeholderCover;
    let small = full;
    if (!/[?#]/.test(full)) {
        if (/^https:\/\/[^/]+\.mzstatic\.com\//i.test(full)) small = full.replace(/\/\d{3,4}x\d{3,4}bb\./, "/100x100bb.");
        if (/^https:\/\/[^/]+\.dzcdn\.net\//i.test(full)) small = full.replace(/\/(500x500|1000x1000)-/, "/56x56-");
        if (/^https:\/\/[^/]+\.sndcdn\.com\//i.test(full)) small = full.replace(/-t500x500\./, "-large.");
    }
    image.onerror = () => {
        if (image.getAttribute("src") !== full) image.src = full;
        else { image.onerror = null; image.src = placeholderCover; }
    };
    image.src = small;
}

function createTurntable(id) {
    const table = document.getElementById(id);
    table.append(document.getElementById("turntable-template").content.cloneNode(true));
    const rotor = table.querySelector(".deck-rotor");
    let front = rotor.querySelector(".deck-art-front");
    let back = rotor.querySelector(".deck-art:not(.deck-art-front)");
    let requested = placeholderCover;
    let displayed = placeholderCover;
    return {
        setPlaying(playing) {
            table.classList.toggle("is-spinning", playing);
        },
        async setArtwork(artwork) {
            if (requested === artwork) return;
            requested = artwork;
            if (displayed === artwork) return;
            const image = new Image();
            image.alt = "";
            image.src = artwork;
            try {
                await image.decode();
            } catch {
                image.src = placeholderCover;
                await image.decode().catch(() => {});
            }
            if (requested !== artwork || displayed === artwork) return;
            front.getAnimations().forEach(animation => animation.cancel());
            back.replaceWith(image);
            front.classList.remove("deck-art-front");
            image.className = "deck-art deck-art-front";
            back = front;
            front = image;
            displayed = artwork;
            if (id === "hero-cover-btn") {
                paintAmbient(image);
                table.style.setProperty("--art", "url(" + JSON.stringify(image.src) + ")");
            }
            const previous = back;
            if (!reducedMotion.matches && !document.hidden && !table.closest("[inert]")) {
                const fade = image.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 540, easing: "ease-in-out" });
                await fade.finished.catch(() => {});
            }
            if (previous === back) previous.removeAttribute("src");
        }
    };
}

const mainDeck = createTurntable("hero-cover-btn");
const artistDeck = createTurntable("artist-turntable");
let featuredArtist = null;
let displayedTrack;

function syncArtistDeck(playing) {
    if (!featuredArtist) return;
    const sameArtist = currentTrack && (featuredArtist.id && featuredArtist.id === currentTrack.artist_id ||
        (currentTrack.artist || "").split(",")[0].trim().toLowerCase() === featuredArtist.name);
    artistDeck.setArtwork(sameArtist && currentTrack.thumbnail || featuredArtist.artwork);
    artistDeck.setPlaying(Boolean(sameArtist && playing));
}

function setPlayerCover(artwork) {
    if (dockCover.dataset.artwork !== artwork) {
        dockCover.dataset.artwork = artwork;
        if (document.hidden || beatLight.closest("[inert]")) setThumbnail(dockCover, artwork);
        else {
            dockCover.onerror = null;
            dockCover.src = artwork;
        }
    }
    if (!document.hidden && !beatLight.closest("[inert]")) mainDeck.setArtwork(artwork);
}

function refreshPlayerArt() {
    if (document.hidden || beatLight.closest("[inert]")) return;
    mainDeck.setArtwork(currentTrack?.thumbnail || placeholderCover);
    renderRail();
}

function esc(str) {
    return String(str || "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

function fmtTime(sec) {
    if (!Number.isFinite(sec) || sec <= 0) return "0:00";
    const m = Math.floor(sec / 60);
    const s = Math.floor(sec % 60).toString().padStart(2, "0");
    return `${m}:${s}`;
}

function showHud(text) {
    const hud = document.getElementById("hud-toast");
    if (!hud) return;
    hud.textContent = text;
    hud.classList.remove("hidden");
    clearTimeout(hudTimeout);
    hudTimeout = setTimeout(() => hud.classList.add("hidden"), text.length > 36 ? 3400 : 1900);
}

function syncSearchExitButtons() {
    const inp = document.getElementById("search-input");
    const q = inp ? inp.value.trim() : "";
    const isSearching = queueOrigin === "search" || currentMode === "search" || q.length > 0;
    const exitBtn = document.getElementById("exit-search-btn");
    const drawerExitBtn = document.getElementById("drawer-exit-search-btn");
    if (exitBtn) exitBtn.classList.toggle("hidden", !isSearching);
    if (drawerExitBtn) drawerExitBtn.classList.toggle("hidden", !isSearching);
}

function buildStreamUrl(track) {
    if (!track) return "";
    return `/api/stream?media=${window.miniAudio}&id=${encodeURIComponent(track.video_id || "")}&artist=${encodeURIComponent(track.artist || "")}&title=${encodeURIComponent(track.title || "")}&duration=${encodeURIComponent(track.duration || "")}`;
}

function showCustomDialog({ title, placeholder = "", text = "", isPrompt = false }) {
    return new Promise((resolve) => {
        const modal = document.getElementById("custom-dialog");
        const titleEl = document.getElementById("dialog-title");
        const inputEl = document.getElementById("dialog-input");
        const textEl = document.getElementById("dialog-text");
        const okBtn = document.getElementById("dialog-ok-btn");
        const cancelBtn = document.getElementById("dialog-cancel-btn");

        titleEl.textContent = title;
        if (isPrompt) {
            inputEl.value = "";
            inputEl.placeholder = placeholder;
            inputEl.classList.remove("hidden");
            textEl.classList.add("hidden");
        } else {
            textEl.textContent = text;
            textEl.classList.remove("hidden");
            inputEl.classList.add("hidden");
        }

        modal.classList.remove("hidden");
        const previousFocus = document.activeElement;
        (isPrompt ? inputEl : cancelBtn).focus();
        const onEscape = event => {
            if (event.key !== "Escape") return;
            event.stopPropagation();
            cleanup(null);
        };
        modal.addEventListener("keydown", onEscape);

        const cleanup = (val) => {
            modal.classList.add("hidden");
            okBtn.onclick = null;
            cancelBtn.onclick = null;
            inputEl.onkeydown = null;
            modal.removeEventListener("keydown", onEscape);
            previousFocus?.focus();
            resolve(val);
        };

        okBtn.onclick = () => cleanup(isPrompt ? inputEl.value.trim() : true);
        cancelBtn.onclick = () => cleanup(null);
        inputEl.onkeydown = (e) => {
            if (e.key === "Enter") cleanup(inputEl.value.trim());
        };
    });
}

// Only prepare a short moving window. A late reply cannot mutate a new queue.
const preparedAudio = new WeakMap();
// The search list collapses duplicates, but the second result can still
// supply the same recording without a fresh artist/title search.
const searchStreams = new Map();
function recordingKey(t) {
    return [t.artist,t.title].map(s=>String(s||"").normalize("NFKC").toLowerCase()
        .replace(/[^\p{L}\p{N}]+/gu,"")).join(":");
}
function durationSeconds(value) {
    const match = /^(\d+):([0-5]\d)$/.exec(value || "");
    return match ? Number(match[1])*60+Number(match[2]) : 0;
}
function rememberSearchStreams(tracks) {
    for (const t of tracks) {
        if (!/^sc_track_\d{1,20}$/.test(t.video_id) || durationSeconds(t.duration) < 45) continue;
        const key = recordingKey(t);
        if (key.startsWith(":") || key.endsWith(":")) continue;
        searchStreams.set(key,{id:t.video_id, seconds:durationSeconds(t.duration)});
        if (searchStreams.size > 80) searchStreams.delete(searchStreams.keys().next().value);
    }
}
const unavailableWave = new Map();
let lastWarm = 0;
let waveDrops = 0;

function readyAudio(track) {
    const item = preparedAudio.get(track);
    return item?.until > Date.now() ? item : null;
}

function coolDown(track) {
    unavailableWave.set(waveKey(track), Date.now() + 10 * 60000);
    if (unavailableWave.size > 200) unavailableWave.delete(unavailableWave.keys().next().value);
}

function untouchedWave() {
    return !playbackWanted && !audio.getAttribute("src") && !audio.srcObject &&
        !playbackRecorded && !pausedRecovery && !failedSequence.has(currentTrack.video_id);
}

function pruneWave() {
    if (!isRadio() || currentIndex < 0 || !currentTrack || waveDrops >= RADIO_LIMIT) return;
    const idle = untouchedWave();
    const start = idle ? currentIndex : currentIndex + 1;
    const tail = queue.slice(start);
    // Keep an outage from draining the queue. Require a verified replacement.
    const playable = tail.findIndex(t => readyAudio(t)?.id);
    if (playable < 0) {
        // All upcoming probes failed. Keep the current player intact and
        // try one fresh batch, never loop through a provider outage.
        if (tail.length && !waveDrops && !waveRequest && !waveAdvance &&
                tail.every(t=>readyAudio(t)?.via==="unavailable")) {
            tail.forEach(coolDown);
            waveDrops=1;
            void extendWave(true).catch(()=>{});
        }
        return;
    }
    const dropped = new Set(tail.filter(t => readyAudio(t)?.via === "unavailable").slice(0, RADIO_LIMIT-waveDrops));
    if (!dropped.size) return;
    const head = queue.slice(0, start);
    const kept = spacedWaveTail(head, tail.filter(t => !dropped.has(t)));
    if (!kept.length) return;
    dropped.forEach(coolDown);
    waveDrops += dropped.size;
    queue = head.concat(kept);
    if (idle && dropped.has(currentTrack)) {
        currentTrack = queue[currentIndex];
        if (queueOrigin === "wave" && waveMode !== "track") rememberOpening(currentTrack);
        setSeekDisplay(0, "0:00", currentTrack.duration || "0:00", false);
        updateAllPlayerUI();
    }
    refreshQueueView();
    maintainWaveBuffer();
    prefetchQueueWindow(currentIndex);
}

const warming = new Set();
let warmRetry;
function prefetchQueueWindow(idx) {
    if (!queue.length || idx < 0) return;
    const includeCurrent = !playbackWanted && !audio.getAttribute("src");
    const start = includeCurrent ? 0 : 1;
    // Reserve capacity for the next tap even if the current lookup is slow.
    // Drop obsolete lookups when the user switches lists or skips quickly.
    const windowTracks = [];
    const budget = playbackWanted && buffering ? 1 : 3;
    for (let offset = start; offset < queue.length && windowTracks.length < budget+1-start; offset++) {
        const t = queue[isRadio() ? idx+offset : (idx+offset) % queue.length];
        if (isRadio() && readyAudio(t)?.via === "unavailable") continue;
        if (t) windowTracks.push(t);
    }
    for (const job of warming) {
        if (job.track !== currentTrack && !windowTracks.includes(job.track) &&
                !queue.slice(idx,idx+4).includes(job.track)) {
            job.controller.abort();
            preparedAudio.delete(job.track);
            warming.delete(job);
        }
    }
    for (const t of windowTracks) {
        if (warming.size >= 2) break;
        if (!t?.video_id || readyAudio(t) || failedSequence.has(t.video_id)) continue;
        const job = {track:t,controller:new AbortController()};
        warming.add(job);
        const pending = {until: Date.now()+26500};
        preparedAudio.set(t, pending);
        requestJson("/api/prepare", {
            method:"POST", headers:{"Content-Type":"application/json"},
            body:JSON.stringify(t), signal:AbortSignal.any([job.controller.signal,AbortSignal.timeout(26000)])
        }).then(result => {
            if (preparedAudio.get(t) !== pending) return;
            if (!result.id && result.via !== "unavailable") {
                pending.until = Date.now()+2500;
                clearTimeout(warmRetry);
                warmRetry=setTimeout(()=>prefetchQueueWindow(currentIndex),2650);
                return;
            }
            preparedAudio.set(t, {...result, until:Date.now()+(result.id?165000:60000)});
            warmNextFile();
            if (queue.includes(t)) pruneWave();
        }).catch(() => {
            if (preparedAudio.get(t) !== pending) return;
            pending.until = Date.now()+10000;
            clearTimeout(warmRetry);
            warmRetry=setTimeout(()=>prefetchQueueWindow(currentIndex),10100);
        }).finally(() => {
            warming.delete(job);
            prefetchQueueWindow(currentIndex);
        });
    }
}
audio.addEventListener("timeupdate", () => {
    if (!playbackWanted || audio.paused || !(audio.duration - audio.currentTime < 45)
            || Date.now() - lastWarm < 15000) return;
    lastWarm = Date.now();
    prefetchQueueWindow(currentIndex);
});

// Only exchange a future, unsaved artist slot for a verified recording by
// that same artist. Slow catalog replies never block the current player.
async function enrichWave(tracks) {
    if (waveMode === "track" || queueOrigin !== "wave") return;
    const generation = waveRequestId;
    const minAhead = tracks.length >= 7 ? 4 : 2;
    const slots = tracks.filter(t => !t.liked && t.video_id?.startsWith("q:")
        && ["artist","related"].includes(t.wave_source) && queue.indexOf(t) >= currentIndex+minAhead);
    if (!slots.length) return;
    const choices = [slots[0]];
    const other = slots.find(t => t.artist !== slots[0].artist);
    if (other) choices.push(other);
    try {
        const data = await requestJson("/api/wave-soundcloud", {
            method:"POST", headers:{"Content-Type":"application/json"},
            body:JSON.stringify({artists:choices.map(t=>t.artist), mode:waveMode,
                exclude:[...waveHistory.keys(), ...queue.map(waveKey)]}),
            signal:AbortSignal.timeout(46000)
        });
        if (generation !== waveRequestId || queueOrigin !== "wave") return;
        const old = choices[data.index], t = data.track;
        const i = queue.indexOf(old);
        if (!old || old.liked || pendingLikes.has(old.video_id) || !t || i < currentIndex+2 || t.liked || !t.video_id.startsWith("sc_track_")
            || waveHistory.has(waveKey(t)) || unavailableWave.get(waveKey(t)) > Date.now()
            || queue.some(item => item.video_id===t.video_id || waveKey(item)===waveKey(t))) return;
        t.wave_source = old.wave_source;
        // Only the artist choice transfers to the replacement, not the sound score.
        t.wave_reason = [old.wave_reason?.split("\n")[0],
            "Для этого исполнителя волна нашла запись на SoundCloud."].filter(Boolean).join("\n");
        preparedAudio.set(t, {id:t.video_id,via:data.via,until:Date.now()+165000});
        queue[i] = t;
        refreshQueueView();
        pruneWave();
    } catch { /* The original artist slot remains playable. */ }
}

const seekControls = [
    ["seek-bar", "cur-time", "tot-time"],
    ["hero-seek-bar", "hero-cur-time", "hero-tot-time"]
].map(ids => ids.map(id => document.getElementById(id)));

function setSeekDisplay(percent, elapsed, duration, enabled) {
    document.getElementById("visualizer").style.setProperty("--progress", String(percent));
    for (const [slider, current, total] of seekControls) {
        slider.value = percent;
        slider.style.setProperty("--seek-fill", `${percent}%`);
        slider.disabled = !enabled;
        current.textContent = elapsed;
        total.textContent = duration;
    }
}

for (const [slider] of seekControls) {
    slider.disabled = true;
    slider.addEventListener("input", () => {
        if (!Number.isFinite(audio.duration)) return;
        isDraggingSeek = true;
        const percent = Number(slider.value);
        setSeekDisplay(percent, fmtTime(percent * audio.duration / 100), fmtTime(audio.duration), true);
    });
    slider.addEventListener("change", () => {
        isDraggingSeek = false;
        if (Number.isFinite(audio.duration)) {
            audio.currentTime = Number(slider.value) * audio.duration / 100;
        }
    });
    slider.addEventListener("pointercancel", () => {
        isDraggingSeek = false;
        updateProgress();
    });
}

function updateProgress() {
    if (isDraggingSeek || !Number.isFinite(audio.duration) || audio.duration <= 0) return;
    setSeekDisplay(audio.currentTime * 100 / audio.duration, fmtTime(audio.currentTime),
        fmtTime(audio.duration), audio.seekable.length > 0);
}

function cancelPlaybackTimer() {
    clearTimeout(playbackTimer);
    playbackTimer = undefined;
    playbackRetryPending = false;
}

function setBuffering(value) {
    if (buffering === value) return;
    buffering = value;
    updateAllPlayerUI();
}

function checkpoint() {
    return resumePosition || audio.currentTime || lastAudiblePosition || 0;
}

function stopRecovery() {
    clearTimeout(recoveryDeadline);
    recoveryDeadline = undefined;
    cancelPlaybackTimer();
    playbackLookup?.abort();
    playbackLookup = null;
}

function waitForConnection() {
    if (!playbackWanted || !currentTrack || offlinePosition !== null) return;
    offlinePosition = checkpoint();
    stopRecovery();
    stopHls();
    audio.pause();
    audio.removeAttribute("src");
    audio.load();
    setBuffering(true);
    showHud("Нет сети. Продолжим, когда связь вернётся");
}
window.addEventListener("offline", () => {
    if (!waveAdvance && (buffering || playbackLookup)) waitForConnection();
});
window.addEventListener("online", () => {
    if (isRadio() && playbackWanted && (waveAdvance || refillFailures)) retryWave();
    if (offlinePosition === null || !playbackWanted || !currentTrack) return;
    const pos = offlinePosition;
    offlinePosition = null;
    recoveryAttempts = 0;
    startAudio(pos);
    prefetchQueueWindow(currentIndex);
});

function guardPlayback() {
    if (recoveryDeadline !== undefined || offlinePosition !== null) return;
    const request = playRequestId;
    const started = Date.now();
    const check = () => {
        if (request !== playRequestId || !playbackWanted) return;
        if (!navigator.onLine) return waitForConnection();
        if (Date.now() - started >= 30000) return failPlayback(true);
        recoveryDeadline = setTimeout(check, 500);
    };
    recoveryDeadline = setTimeout(check, 500);
}

function failPlayback(deadline=false) {
    if (!navigator.onLine) return waitForConnection();
    // A fatal media error may arrive before the seekable copy. Only a
    // pause, new selection or the overall deadline should cancel both.
    if (!deadline && fileRescue && playbackWanted) {
        fileRescue.waiting = true;
        cancelPlaybackTimer();
        stopHls();
        setBuffering(true);
        return;
    }
    cancelRescue();
    const position = playbackRecorded ? checkpoint() : 0;
    stopRecovery();
    if (currentTrack) {
        preparedAudio.delete(currentTrack);
        if (isRadio()) coolDown(currentTrack);
    }
    window.meloraPlayerEvent?.("failed");
    playbackWanted = false;
    stopHls();
    audio.pause();
    audio.removeAttribute("src");
    audio.load();
    setBuffering(false);
    updateAllPlayerUI();
    if (currentTrack) failedSequence.add(currentTrack.video_id);
    // A user-selected track stays selected. Only continue unattended radio
    // when the next recording has actually passed the audio preflight.
    const next = queue[nextPlayable(currentIndex + 1)];
    if (autoAdvance && !playbackRecorded && isRadio() && readyAudio(next)?.id &&
            waveSkips < MAX_WAVE_SKIPS && !repeatOne) {
        waveSkips++;
        nextTrack(true);
    } else {
        pausedRecovery = {track: currentTrack, position, retry:true};
        showHud("Не удалось загрузить запись. Нажми ▶, чтобы повторить");
    }
}

let localStream = "", triedFile = false;
let nextFile, rescueTimer, fileRescue, triedBuffer = false;
async function mobileFile(track, source, signal) {
    if (!source?.id) throw Error("No source");
    const item = {...track,video_id:source.id};
    if (source.via === "direct") return (await fetchAudioFile(item,signal)).blob;
    const res = await fetch("/api/audio-buffer", {
        method:"POST", headers:{"Content-Type":"application/json"},
        signal,body:JSON.stringify(item)
    });
    const size = Number(res.headers.get("content-length"));
    if (res.status!==200 || !/^audio\/(mpeg|mp4)/.test(res.headers.get("content-type")) ||
            !(size>1024 && size<=10*1024*1024)) {
        res.body?.cancel().catch(()=>{});
        throw Error("No mobile buffer");
    }
    const blob = await res.blob();
    if (blob.size!==size) throw Error("Short read");
    return blob;
}

// Keep exactly one next recording in RAM. No file URLs or audio in storage.
function warmNextFile() {
    if (!playbackRecorded || !playbackWanted || buffering || audio.paused ||
            repeatOne || navigator.connection?.saveData) return;
    const t = queue[nextPlayable(currentIndex+1)];
    if (nextFile?.track===t) return;
    nextFile?.controller.abort();
    nextFile = null;
    const source = t && readyAudio(t);
    if (!source?.id || t===currentTrack || durationSeconds(t.duration)>420) return;
    const job = nextFile = {track:t,controller:new AbortController()};
    job.pending = mobileFile(t,source,AbortSignal.any([job.controller.signal,AbortSignal.timeout(20000)]))
        .then(blob=>job.blob=blob).catch(()=>null);
}

function cancelRescue() {
    clearTimeout(rescueTimer);
    fileRescue?.abort();
    fileRescue = null;
}
function playBuffered(blob,position) {
    stopRecovery();
    cancelRescue();
    stopHls();
    releaseLocalStream();
    nativeLookup=false;
    nativeManifest="";
    resumePosition=position;
    triedBuffer=true;
    localStream=URL.createObjectURL(blob);
    audio.src=localStream;
    playAudio();
}

// Media requests in Telegram can stall without an error event. Race the
// existing transport with a complete, seekable file of the same recording.
async function rescuePlayer(warm) {
    if (fileRescue || triedBuffer || !playbackWanted || !currentTrack || !buffering ||
            !navigator.onLine || localStream || offlinePosition !== null) return;
    const track=currentTrack, request=playRequestId;
    const controller=fileRescue=warm?.controller || new AbortController();
    const signal=AbortSignal.any([controller.signal,AbortSignal.timeout(21000)]);
    try {
        if (warm) {
            const blob=await warm.pending;
            if (controller!==fileRescue || request!==playRequestId || !playbackWanted ||
                    offlinePosition!==null || !buffering || currentTrack!==track) return;
            if (blob) return playBuffered(blob,resumePosition);
        }
        const id=alternateStreamId || track.video_id;
        const source=id.startsWith("sc_track_") ? {id,via:preferDirectStream===id?"direct":"hls"} :
            await requestJson("/api/resolve",{method:"POST",headers:{"Content-Type":"application/json"},
                signal,body:JSON.stringify(track)});
        const blob=await mobileFile(track,source,signal);
        if (controller===fileRescue && request===playRequestId && playbackWanted &&
            offlinePosition===null && buffering && currentTrack===track)
            playBuffered(blob,playbackRecorded ? checkpoint() : resumePosition);
    } catch { /* Leave the primary transport running. */ }
    finally {
        if (controller===fileRescue) {
            fileRescue=null;
            if (controller.waiting && request===playRequestId && playbackWanted &&
                    offlinePosition===null && buffering && currentTrack===track) failPlayback();
        }
    }
}
function releaseLocalStream() {
    if (localStream) URL.revokeObjectURL(localStream);
    localStream = "";
}
async function fetchAudioFile(track, signal) {
    // Native media requests in a webview can fail before the first byte range.
    // Fetch once with the authenticated client, only for bounded audio files.
    const response = await fetch(buildStreamUrl(track), {signal,cache:"no-store"});
    const size = Number(response.headers.get("content-length"));
    if (response.status !== 200 || !/^audio\//i.test(response.headers.get("content-type")) ||
            !(size > 0 && size <= 16*1024*1024)) {
        response.body?.cancel().catch(()=>{});
        throw Error("No complete audio file");
    }
    const blob = await response.blob();
    if (blob.size !== size) throw Error("Incomplete audio file");
    return {blob};
}

async function findAlternateAudio(track, position) {
    const lookup = new AbortController();
    playbackLookup = lookup;
    audio.pause();
    setBuffering(true);
    guardPlayback();
    const attempts = [];
    if (!triedFile && !playbackRecorded && audio.error?.code !== 3) {
        triedFile = true;
        attempts.push(fetchAudioFile(track, AbortSignal.any([lookup.signal, AbortSignal.timeout(14500)])));
    }
    // A stream which started and then failed may have another matching CDN.
    if (!switchedDirectly && (playbackRecorded || audio.error?.code === 3)) {
        switchedDirectly = true;
        attempts.push(requestJson("/api/stream/change", {
            method:"POST", headers:{"Content-Type":"application/json"},body:JSON.stringify(track),
            signal:AbortSignal.any([lookup.signal, AbortSignal.timeout(6000)])
        }).then(data => {
            if (!data.changed) throw new Error("No other direct source");
            return {direct:true};
        }));
    }
    const query = new URLSearchParams({artist:track.artist,title:track.title,duration:track.duration || ""});
    const failed = new Set([track.video_id,alternateStreamId]);
    const valid = id => /^sc_track_[0-9]{1,20}$/.test(id || "");
    attempts.push(requestJson("/api/soundcloud/match?" + query, {
        signal:AbortSignal.any([lookup.signal, AbortSignal.timeout(18000)])
    }).then(data => {
        const [id,...alternatives] = [data?.id,...(data?.alternatives || [])]
            .filter(value=>valid(value) && !failed.has(value));
        if (!id) throw new Error("No exact match");
        return {id, alternatives};
    }));
    const result = await Promise.any(attempts).catch(() => null);
    if (playbackLookup !== lookup) return;
    playbackLookup = null;
    lookup.abort();
    if (!playbackWanted) return;
    if (!result) return failPlayback();
    if (result.blob) {
        stopHls();
        releaseLocalStream();
        resumePosition = position;
        localStream = URL.createObjectURL(result.blob);
        audio.src = localStream;
        playAudio();
        return;
    }
    if (!result.direct) {
        alternateStreamId = result.id;
        extraMatches = (result.alternatives || []).filter(valid).slice(0,3);
    }
    recoveryAttempts = 0;
    startAudio(position, !!result.direct);
}

function recoverPlayback() {
    smartTransition?.cancel();
    if (!playbackWanted || !currentTrack || playbackRetryPending || playbackLookup || fileRescue?.waiting) return;
    cancelPlaybackTimer();
    if (!navigator.onLine) return waitForConnection();
    if (offlinePosition !== null) return;
    if (localStream && triedBuffer) {
        releaseLocalStream();
        startAudio(checkpoint());
        return;
    }
    void rescuePlayer();
    guardPlayback();
    const position = checkpoint();
    if (nativeManifest && window.Hls?.isSupported()) {
        const manifest = nativeManifest;
        nativeManifest = "";
        resumePosition = position;
        attachHls(manifest);
        return;
    }
    if (nativeLookup) {
        nativeLookup = false;
        startAudio(position, true);
        return;
    }
    if (alternateStreamId.startsWith("q:") && preferDirectStream === alternateStreamId
            && currentTrack.video_id.startsWith("sc_track_")) {
        // A preflight fallback can expire. Retry the original SC transport once.
        preferDirectStream = alternateStreamId = "";
        recoveryAttempts = 0;
        startAudio(position);
        return;
    }
    if (!currentTrack.video_id?.startsWith("sc_track_") && !alternateStreamId) {
        findAlternateAudio(currentTrack, position);
        return;
    }
    if (recoveryAttempts === 1 && currentTrack.video_id?.startsWith("sc_track_")
            && !alternateStreamId && currentTrack.artist && currentTrack.title && currentTrack.duration) {
        // Both SC transports failed. Ask the exact-recording resolver once.
        alternateStreamId = "q:" + currentTrack.artist + " - " + currentTrack.title;
        recoveryAttempts = 0;
    }
    if (recoveryAttempts >= (alternateStreamId ? 1 : MAX_RECOVERY_ATTEMPTS)) {
        if (extraMatches.length) {
            alternateStreamId = extraMatches.shift();
            recoveryAttempts = 0;
            startAudio(position);
            return;
        }
        if (!retriedMatch && currentTrack.video_id.startsWith("sc_track_") && currentTrack.duration) {
            retriedMatch = true;
            triedFile = true;
            switchedDirectly = true;
            findAlternateAudio(currentTrack, position);
            return;
        }
        // A preloaded SC fallback may have expired while queued.
        if (alternateStreamId.startsWith("sc_track_") && !currentTrack.video_id.startsWith("sc_track_")
                && (readyAudio(currentTrack)?.id === alternateStreamId ||
                    searchStreams.get(recordingKey(currentTrack))?.id === alternateStreamId)) {
            searchStreams.delete(recordingKey(currentTrack));
            preparedAudio.delete(currentTrack);
            alternateStreamId = "";
            recoveryAttempts = 0;
            startAudio(position, true);
            return;
        }
        failPlayback();
        return;
    }
    recoveryAttempts++;
    const request = playRequestId;
    setBuffering(true);
    playbackRetryPending = true;
    playbackTimer = setTimeout(() => {
        playbackRetryPending = false;
        if (request === playRequestId && playbackWanted) startAudio(position);
    }, 300);
}

function watchBuffering() {
    if (!playbackWanted || playbackLookup || offlinePosition !== null) return;
    guardPlayback();
    setBuffering(true);
    if (playbackTimer !== undefined) return;
    if (playbackRecorded && !localStream && !fileRescue) {
        clearTimeout(rescueTimer);
        rescueTimer=setTimeout(rescuePlayer,3500);
    }
    const request = playRequestId;
    playbackTimer = setTimeout(() => {
        if (request === playRequestId) recoverPlayback();
    }, nativeLookup ? 24500 : hlsPlayer ? 15500 : 8000);
}

function playAudio() {
    const request = playRequestId;
    const source = audio.src, activeHls = hlsPlayer;
    playbackWanted = true;
    enableBeatLight();
    watchBuffering();
    audio.play().catch(error => {
        if (request !== playRequestId || source !== audio.src || activeHls !== hlsPlayer ||
                !playbackWanted || error.name === "AbortError") return;
        if (error.name === "NotAllowedError") {
            pauseAudio();
            showHud("Нажми «Воспроизвести», чтобы запустить трек");
        } else if (!audio.error) {
            recoverPlayback();
        }
    });
}

function stopHls() {
    const previous = hlsPlayer;
    hlsPlayer = null;
    previous?.destroy();
}

function attachHls(manifest) {
    stopHls();
    // ManagedMediaSource can attach via a child <source>. A stale src wins
    // over that child in WebKit, so clear the failed URL first.
    audio.removeAttribute("src");
    audio.load();
    const hls = new window.Hls({xhrSetup:window.miniXHR,enableWorker:false, maxBufferLength:25,
        maxMaxBufferLength:40, maxBufferSize:1024*1024, backBufferLength:10,
        manifestLoadingTimeOut:15000, manifestLoadingMaxRetry:0, fragLoadingMaxRetry:2});
    hlsPlayer = hls;
    playbackWanted = true;
    watchBuffering();
    hls.on(window.Hls.Events.MANIFEST_PARSED, () => {
        if (hls === hlsPlayer && playbackWanted) playAudio();
    });
    hls.on(window.Hls.Events.ERROR, (_event, data) => {
        if (hls === hlsPlayer && data.fatal) recoverPlayback();
    });
    hls.loadSource(manifest);
    hls.attachMedia(audio);
}

async function resolveForPlayer(position) {
    const lookup = new AbortController();
    playbackLookup = lookup;
    playbackWanted = true;
    audio.pause();
    audio.removeAttribute("src");
    audio.load();
    setBuffering(true);
    guardPlayback();
    const timeout = setTimeout(()=>lookup.abort(), 24500);
    const source = await requestJson("/api/resolve", {
        method:"POST", headers:{"Content-Type":"application/json"},
        body: JSON.stringify({...currentTrack,duration:currentTrack.duration || ""}),
        signal: lookup.signal
    }).catch(()=>null);
    clearTimeout(timeout);
    if (lookup !== playbackLookup) return;
    playbackLookup = null;
    if (!playbackWanted) return;
    if (source?.id) {
        alternateStreamId = source.id === currentTrack.video_id ? "" : source.id;
        preferDirectStream = source.via === "direct" ? source.id : "";
        recoveryAttempts = 0;
        return startAudio(position);
    }
    startAudio(position, true);
}

function startAudio(position = 0, changed = false) {
    nativeManifest = "";
    releaseLocalStream();
    smartTransition?.startAudio();
    cancelPlaybackTimer();
    stopHls();
    resumePosition = position;
    const streamId = alternateStreamId || currentTrack.video_id;
    const url = buildStreamUrl({...currentTrack, video_id: streamId}) + (changed ? "&switch=" + Date.now() : "");
    const directFirst = preferDirectStream === streamId;
    const needsLookup = !triedNative && !changed && !directFirst && !alternateStreamId &&
        !streamId.startsWith("sc_track_") && Boolean(currentTrack.artist && currentTrack.title);
    nativeLookup = nativeHls && needsLookup;
    if (needsLookup) {
        triedNative = true;
        if (!nativeHls) return resolveForPlayer(position);
        const {artist,title,duration=""} = currentTrack;
        const params = new URLSearchParams({media:window.miniAudio,artist,title,duration:duration || ""});
        nativeManifest = "/api/radio.m3u8?" + params;
        // Keep the original iOS play gesture while the server selects the
        // verified stream. hls.js recovery always requests an HLS playlist.
        audio.src = "/api/play?" + params;
        playAudio();
        return;
    }
    if (nativeHls && streamId.startsWith("sc_track_") && recoveryAttempts === (directFirst ? 1 : 0)) {
        nativeManifest = "/api/soundcloud/hls/playlist.m3u8?" + new URLSearchParams({media:window.miniAudio,id:streamId});
        audio.src = nativeManifest;
        playAudio();
        return;
    }
    if (streamId.startsWith("sc_track_") && recoveryAttempts === (directFirst ? 1 : 0) && window.Hls?.isSupported()) {
        attachHls("/api/soundcloud/hls/playlist?id=" + encodeURIComponent(streamId));
        return;
    }
    audio.src = recoveryAttempts ? `${url}&retry=${recoveryAttempts}` : url;
    playAudio();
}

function pauseAudio() {
    cancelRescue();
    smartTransition?.cancel();
    waveAdvance = null;
    window.meloraPlayerEvent?.("cancel");
    playbackWanted = false;
    clearTimeout(recoveryDeadline);
    recoveryDeadline = undefined;
    if (offlinePosition !== null || playbackRetryPending || playbackLookup || (hlsPlayer && audio.readyState === 0) || audio.error) {
        pausedRecovery = {track: currentTrack, position: offlinePosition ?? checkpoint()};
        offlinePosition = null;
        stopHls();
        playbackLookup?.abort();
        playbackLookup = null;
        audio.removeAttribute("src");
        audio.load();
    }
    cancelPlaybackTimer();
    audio.pause();
    setBuffering(false);
    updateAllPlayerUI();
}

audio.addEventListener("timeupdate", () => {
    paintTransport();
    if (!audio.seeking && !audio.error && audio.currentTime > 0 && !audio.ended) {
        lastAudiblePosition = audio.currentTime;
    }
    updateProgress();
});
audio.addEventListener("durationchange", updateProgress);
audio.addEventListener("progress", updateProgress);
audio.addEventListener("loadedmetadata", () => {
    if (resumePosition && Number.isFinite(audio.duration) && resumePosition < audio.duration) {
        audio.currentTime = resumePosition;
    }
    resumePosition = 0;
    updateProgress();
});
audio.addEventListener("waiting", watchBuffering);
audio.addEventListener("seeking", () => { smartTransition?.seek(); watchBuffering(); });
audio.addEventListener("ended", () => {
    if (!audio.ended || offlinePosition !== null || playbackLookup || playbackRetryPending) return;
    const clock = /^(\d+):(\d{2})$/.exec(currentTrack?.duration || "");
    const expected = clock ? Number(clock[1])*60 + Number(clock[2]) : 0;
    if (playbackWanted && expected > 50 && audio.currentTime < 32) {
        lastAudiblePosition = resumePosition = 0;
        playbackRecorded = false;
        if (retriedMatch) return failPlayback();
        retriedMatch = true;
        nativeLookup = false;
        nativeManifest = "";
        triedFile = currentTrack.video_id.startsWith("sc_track_");
        findAlternateAudio(currentTrack, 0);
        return;
    }
    stopRecovery();
    updateAllPlayerUI();
    if (playbackWanted && repeatOne && currentTrack && queue[currentIndex]) playAt(currentIndex);
    else if (playbackWanted) nextTrack(false, true);
});
audio.addEventListener("play", paintTransport);
audio.addEventListener("pause", () => {
    if (audio.paused && playbackRecorded && !buffering && !audio.ended && !audio.error &&
        !playbackLookup && !playbackRetryPending && offlinePosition === null && !waveAdvance) playbackWanted = false;
    updateAllPlayerUI();
});
audio.addEventListener("error", () => {
    if (audio.error && audio.error.code !== 1) recoverPlayback();
});
audio.addEventListener("playing", () => {
    if (!playbackWanted || playbackLookup || offlinePosition !== null) {
        audio.pause();
        return;
    }
    cancelRescue();
    smartTransition?.playing();
    bindMediaControls();
    mediaArtwork = null;
    stopRecovery();
    if (refillFailures) maintainWaveBuffer();
    failedSequence.clear();
    waveSkips = 0;
    waveDrops = 0;
    if (currentTrack) {
        unavailableWave.delete(waveKey(currentTrack));
        if (readyAudio(currentTrack)?.via === "unavailable") preparedAudio.delete(currentTrack);
    }
    setBuffering(false);
    updateAllPlayerUI();
    prefetchQueueWindow(currentIndex);
    if (!playbackRecorded && currentTrack) {
        playbackRecorded = true;
        warmNextFile();
        const expected = /^(\d+):(\d{2})$/.exec(currentTrack.duration || "");
        if (expected && Number.isFinite(audio.duration) && audio.duration > Number(expected[1])*60 + Number(expected[2]) + 7) {
            showHud(currentTrack.title + " · более длинная версия " + fmtTime(audio.duration));
        }
        fetch(queueOrigin === "wave" ? "/api/history?wave=true" : "/api/history", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(currentTrack)
        }).catch(() => {});
    }
});

function paintTransport() {
    // MediaSource may be attached via srcObject or a <source> child on iOS.
    const playing = Boolean(currentTrack && !audio.paused && !audio.ended);
    const busy = Boolean(currentTrack && playbackWanted && buffering && !playing);
    const state = playing ? "pause" : busy ? "loader" : "play";
    for (const id of ["play-pause-btn", "dock-play-btn"]) {
        const button = document.getElementById(id);
        if (button.dataset.transport === state) continue;
        button.dataset.transport = state;
        button.classList.toggle("buffering", busy);
        button.setAttribute("aria-label", playing || busy ? "Пауза" : "Воспроизвести");
        button.setAttribute("aria-busy", String(busy));
        button.innerHTML = SVG[state];
    }
    return playing;
}

function publishMetadata(track, artwork) {
    if (!navigator.mediaSession || typeof MediaMetadata === "undefined") return;
    const original = new URL(artwork, location.href);
    const fallback = new URL("/static/melora-mark.png", location.href).href;
    const meta = {title:track.title,artist:track.artist,album:track.album || "Melora"};
    const apply = (src, sizes, type) => {
        if (currentTrack !== track || mediaArtwork !== artwork) return;
        try {
            navigator.mediaSession.metadata = new MediaMetadata({...meta, artwork:[{src,sizes,type}]});
        } catch { /* Optional on older WebViews */ }
    };
    mediaArtwork = artwork;
    if (artwork === placeholderCover) return apply(fallback,"any","image/png");
    const image = new Image();
    const isCDN = /^https:\/\/(?:is\d+(-ssl)?\.mzstatic\.com|cdn-images(?:-\d+)?\.dzcdn\.net|i\d+\.sndcdn\.com)\//i.test(original.href);
    const local = new URL("/api/cover.jpg",location.href);
    local.search = new URLSearchParams({media:window.miniAudio,src:original.origin + original.pathname});
    const useProxy = isCDN && /\.jpe?g$/i.test(original.pathname) && window.miniAudio;
    const url = useProxy ? local.href : original.href;
    apply(url,"any", useProxy ? "image/jpeg" : "");
    image.onload = () => apply(image.src, image.naturalWidth+"x"+image.naturalHeight,
        /\.jpe?g$/i.test(original.pathname) ? "image/jpeg" : "");
    image.onerror = () => {
        if (image.src !== original.href) image.src = original.href;
        else apply(fallback, "any", "image/png");
    };
    image.src = url;
}

function updateAllPlayerUI() {
    const isPlaying = paintTransport();
    syncTrackWave();
    renderRail();
    const likeBtn = document.getElementById("like-btn");
    const dockLike = document.getElementById("dock-like-btn");
    const liked = Boolean(currentTrack?.liked);
    dockLike.disabled = !currentTrack;
    dockLike.classList.toggle("liked", liked);
    dockLike.innerHTML = liked ? SVG.heartFill : SVG.heart;
    dockLike.title = liked ? "Убрать из Любимого" : "Добавить в Любимое";
    dockLike.setAttribute("aria-label", dockLike.title);
    dockLike.setAttribute("aria-pressed", String(liked));
    likeBtn.setAttribute("aria-pressed", String(liked));
    const artistButton = document.getElementById("center-artist");
    const spinning = Boolean(currentTrack && playbackWanted && isPlaying && !buffering);
    mainDeck.setPlaying(spinning);
    syncBeatLight(spinning);
    syncArtistDeck(spinning);
    artistButton.disabled = !currentTrack;

    if (!currentTrack) {
        setPlayerCover(placeholderCover);
        likeBtn.classList.remove("liked");
        likeBtn.innerHTML = `${SVG.heart}<span>Нравится</span>`;
        document.getElementById("center-title").textContent = "Выбери трек";
        document.getElementById("center-artist").textContent = "Melora";
        document.getElementById("dock-title").textContent = "Melora";
        document.getElementById("dock-artist").textContent = "Выбери трек";
        displayedTrack = null;
        setSeekDisplay(0, "0:00", "0:00", false);
        if ("mediaSession" in navigator) {
            navigator.mediaSession.metadata = null;
            navigator.mediaSession.playbackState = "none";
        }
        return;
    }

    const title = document.getElementById("center-title");
    title.textContent = currentTrack.title;
    title.title = currentTrack.title;
    artistButton.textContent = currentTrack.artist;
    if (displayedTrack !== currentTrack.video_id) {
        displayedTrack = currentTrack.video_id;
        if (!reducedMotion.matches) {
            for (const element of [title, artistButton]) {
                element.getAnimations().forEach(animation => animation.cancel());
                element.animate([{ opacity: 0.35, transform: "translateY(4px)" }, { opacity: 1, transform: "none" }],
                    { duration: 360, easing: "ease-out" });
            }
        }
    }

    document.getElementById("dock-title").textContent = currentTrack.title;
    document.getElementById("dock-artist").textContent = currentTrack.artist;
    const artwork = currentTrack.thumbnail || placeholderCover;
    setPlayerCover(artwork);

    if (likeBtn) {
        likeBtn.classList.toggle("liked", !!currentTrack.liked);
        likeBtn.innerHTML = `${currentTrack.liked ? SVG.heartFill : SVG.heart}<span>${currentTrack.liked ? "В любимом" : "Нравится"}</span>`;
    }

    if ("mediaSession" in navigator) {
        const session = navigator.mediaSession;
        if (session.metadata?.title !== currentTrack.title ||
            session.metadata?.artist !== currentTrack.artist ||
            mediaArtwork !== artwork) {
            try { publishMetadata(currentTrack, artwork); } catch { /* Malformed image URL */ }
        }
        session.playbackState = isPlaying ? "playing" : "paused";
    }
}

function playAt(idx, afterUnavailable = false, position = 0, automatic = false) {
    if (idx < 0 || idx >= queue.length) return;
    if (smartTransition) position=smartTransition.take(idx,automatic,afterUnavailable,position);
    waveAdvance = null;
    if (isRadio()) {
        advanceRadio(idx);
        idx = 0;
    }
    playRequestId++;
    cancelRescue();
    triedBuffer=false;
    stopRecovery();
    if (!afterUnavailable) failedSequence.clear();
    autoAdvance = automatic || afterUnavailable;
    pausedRecovery = offlinePosition = null;
    switchedDirectly = false;
    retriedMatch = false;
    triedFile = false;
    triedNative = false;
    extraMatches = [];
    lastAudiblePosition = position;
    alternateStreamId = "";
    if (!afterUnavailable) waveSkips = 0;
    const ready = readyAudio(queue[idx]);
    if (ready?.id && ready.id !== queue[idx].video_id) alternateStreamId = ready.id;
    if (!ready?.id && !queue[idx].video_id.startsWith("sc_track_")) {
        const known = searchStreams.get(recordingKey(queue[idx]));
        if (known && Math.abs(known.seconds-durationSeconds(queue[idx].duration)) <= 2)
            alternateStreamId = known.id;
    }
    preferDirectStream = ready?.via === "direct" ? ready.id : "";
    lastWarm = 0;
    recoveryAttempts = 0;
    playbackRecorded = false;
    isDraggingSeek = false;
    currentIndex = idx;
    currentTrack = queue[idx];
    window.meloraPlayerEvent?.("start");
    if (isRadio()) {
        const history = queueOrigin === "wave" ? waveHistory : moodSession.history;
        const key = waveKey(currentTrack);
        history.delete(key);
        history.set(key, currentTrack.artist);
    }
    if (isRadio()) maintainWaveBuffer();
    updateWaveBasis();
    setSeekDisplay(0, "0:00", currentTrack.duration || "0:00", false);
    const warm = nextFile?.track===currentTrack ? nextFile : null;
    if (!warm) nextFile?.controller.abort();
    nextFile=null;
    if (warm?.blob) playBuffered(warm.blob,position);
    else {
        startAudio(position);
        if (warm) void rescuePlayer(warm);
        else rescueTimer=setTimeout(rescuePlayer,3500);
    }
    updateAllPlayerUI();
    prefetchQueueWindow(idx);
    if (isRadio()) refreshQueueView();
    highlightActiveRow();
    syncSearchExitButtons();
}

async function togglePlay() {
    if (playbackWanted) {
        pauseAudio();
    } else if (!queue.length && queueOrigin === "likes") {
        showHud("В «Любимом» пока нет треков");
    } else if (!queue.length && queueOrigin === "mood") {
        await nextTrack();
    } else if (!queue.length) {
        await loadWave(true);
    } else if (currentTrack && pausedRecovery?.track === currentTrack && queue[currentIndex] === currentTrack) {
        const {position:pos, retry} = pausedRecovery;
        pausedRecovery = null;
        if (retry) return playAt(currentIndex, false, pos);
        startAudio(pos);
    } else if (isRadio() && (audio.ended || !currentTrack)) {
        await nextTrack();
    } else if ((!audio.getAttribute("src") && !audio.currentSrc && !audio.srcObject && !hlsPlayer) || audio.error || audio.ended) {
        playAt(Math.max(currentIndex, 0));
    } else {
        playAudio();
    }
}

function shuffledTracks(tracks, previous) {
    const result = tracks.slice();
    for (let i = result.length - 1; i > 0; i--) {
        const j = Math.floor(Math.random() * (i + 1));
        [result[i], result[j]] = [result[j], result[i]];
    }
    if (result.length > 1 && result[0].video_id === previous?.video_id) {
        const other = 1 + Math.floor(Math.random() * (result.length - 1));
        [result[0], result[other]] = [result[other], result[0]];
    }
    return result;
}

function userNext() {
    smartTransition?.cancel();
    window.meloraPlayerEvent?.("skip");
    return nextTrack();
}

function chooseQueuedTrack(index) {
    if (!queue[index]) return;
    if (index > currentIndex) window.meloraPlayerEvent?.("skip");
    playAt(index);
}

// Skip only a confirmed failure when another track has actually been
// prepared. Never remove anything from saved playlists or search results.
function nextPlayable(index) {
    if (isRadio() && (readyAudio(queue[index])?.via === "unavailable" || failedSequence.has(queue[index]?.video_id))) {
        let fallback = -1;
        for (let i=index+1; i<queue.length; i++) {
            if (failedSequence.has(queue[i].video_id) || readyAudio(queue[i])?.via === "unavailable") continue;
            if (readyAudio(queue[i])?.id) return i;
            if (fallback < 0) fallback = i;
        }
        return fallback < 0 ? index : fallback;
    }
    let candidate = index;
    for (let n=0; n<queue.length && candidate<queue.length; n++) {
        const track = queue[candidate];
        if (!failedSequence.has(track.video_id) && readyAudio(track)?.via !== "unavailable") {
            if (candidate === index || readyAudio(track)?.id || failedSequence.has(queue[index]?.video_id))
                return candidate;
            break;
        }
        candidate++;
        if (candidate === queue.length && !isRadio() && !shuffleSession) candidate = 0;
        if (candidate === currentIndex) break;
    }
    return index;
}

async function nextTrack(afterUnavailable = false, automatic = false) {
    if (!queue.length && queueOrigin === "likes") return;
    if (!queue.length && !(queueOrigin === "mood" && moodSession)) {
        await loadWave(true);
        return;
    }
    if (!isRadio()) {
        if (shuffleSession && currentIndex === queue.length - 1) {
            const previous = queue;
            queue = shuffleSession.next || shuffledTracks(queue, currentTrack);
            shuffleSession = {previous};
            refreshQueueView();
            playAt(nextPlayable(0), afterUnavailable, 0, automatic);
            return;
        }
        playAt(nextPlayable((currentIndex + 1) % queue.length), afterUnavailable, 0, automatic);
        return;
    }
    const next = currentIndex + 1;
    if (next < queue.length) {
        playAt(nextPlayable(next), afterUnavailable, 0, automatic);
        return;
    }
    // Keep the intent to advance across empty pages, but never across a pause,
    // a queue change or a new selection. Share any prefetch already in flight.
    if (waveAdvance && waveRequest) return;
    clearTimeout(refillTimer);
    refillTimer = null;
    const playbackId = playRequestId;
    const waveId = waveRequestId;
    const advance = waveAdvance = {afterUnavailable, automatic};
    playbackWanted = true;
    if (audio.ended || afterUnavailable || !currentTrack) setBuffering(true);
    await extendWave().catch(() => {}); // Retry below, including failed refreshes.
    if (waveAdvance !== advance || !isRadio() || !playbackWanted ||
        playbackId !== playRequestId || waveId !== waveRequestId) return;
    if (currentIndex + 1 < queue.length) {
        playAt(nextPlayable(currentIndex + 1), afterUnavailable, 0, automatic);
    } else {
        scheduleWaveRetry();
    }
}

async function prevTrack(forcePrevious = false) {
    smartTransition?.cancel();
    if (!queue.length && (queueOrigin === "likes" || queueOrigin === "mood")) return;
    if (!queue.length) {
        await loadWave(true);
        return;
    }
    if (forcePrevious !== true && !shuffleSession && audio.currentTime > 4) {
        if (waveAdvance) {
            playAt(currentIndex);
            return;
        }
        audio.currentTime = 0;
        return;
    }
    if (isRadio()) {
        const previous = radioPast().pop();
        if (previous) {
            queue.unshift(previous);
            playAt(0);
        }
        return;
    }
    if (currentIndex === 0 && shuffleSession?.previous) {
        const next = queue;
        queue = shuffleSession.previous;
        shuffleSession = {next};
        refreshQueueView();
    }
    playAt(currentIndex < 0 ? 0 : (currentIndex - 1 + queue.length) % queue.length);
}

on("play-pause-btn", "click", togglePlay);
on("next-btn", "click", userNext);
on("prev-btn", "click", prevTrack);

on("dock-play-btn", "click", togglePlay);
on("dock-next-btn", "click", userNext);
on("dock-prev-btn", "click", prevTrack);

function applyVolume(val) {
    volumeLevel = Math.max(0, Math.min(1, val));
    if (volumeLevel > 0) unmutedVolume = volumeLevel;
    if (playbackGain) playbackGain.gain.value = volumeLevel;
    else audio.volume = volumeLevel;
    smartTransition?.apply();
    syncBeatLight(playbackWanted && !audio.paused && !audio.ended && !buffering);
    const vb = document.getElementById("volume-bar");
    if (vb) vb.value = Math.round(volumeLevel * 100);
    const mb = document.getElementById("mute-btn");
    if (mb) {
        mb.innerHTML = volumeLevel === 0 ? SVG.volOff : SVG.volOn;
        mb.setAttribute("aria-label", volumeLevel === 0 ? "Включить звук" : "Выключить звук");
    }
    try {
        localStorage.setItem("melora-volume", JSON.stringify({level: volumeLevel, last: unmutedVolume}));
    } catch {}
}

applyVolume(volumeLevel);
on("volume-bar", "input", (e) => applyVolume(e.target.value / 100));
on("mute-btn", "click", () => {
    applyVolume(volumeLevel > 0 ? 0 : unmutedVolume);
    showHud(volumeLevel === 0 ? "Звук выключен" : `Громкость ${Math.round(volumeLevel * 100)}%`);
});

function waveKey(track) {
    return track.wave_key || track.video_id;
}

// An impression is not a play. Keep it out of listening time and learning.
function openingKey(mode) {
    return "melora:first:v1:" + document.body.dataset.profile + ":" + mode;
}
function recentOpenings(mode) {
    try {
        const rows = JSON.parse(localStorage.getItem(openingKey(mode)));
        return Array.isArray(rows) ? rows.filter(r=>typeof r?.artist==="string" && r.key).slice(-8) : [];
    } catch { return []; }
}
function rememberOpening(track) {
    if (!document.body.dataset.profile || !track) return;
    const rows = recentOpenings(waveMode);
    const key = waveKey(track);
    if (rows.at(-1)?.key === key) return;
    rows.push({key, artist:track.artist || ""});
    try { localStorage.setItem(openingKey(waveMode),JSON.stringify(rows.slice(-8))); } catch {}
}
function varyOpening(tracks, mode) {
    const recent = recentOpenings(mode).reverse();
    if (!recent.length || tracks.length < 2) return tracks;
    const cost = t => {
        const i = recent.findIndex(r=>r.key===waveKey(t));
        const j = recent.findIndex(r=>r.artist.toLowerCase()===(t.artist||"").toLowerCase());
        return (i<0 ? 0 : 20-i) + (j<0 ? 0 : 8-j);
    };
    // Move one song forward. Keep the ranking of all others, including
    // the two discovery slots between liked tracks.
    let best = tracks, score = cost(tracks[0]);
    for (let i=1; score && i<tracks.length; i++) {
        const t = tracks[i];
        if (cost(t)>=score) continue;
        const order = [t,...tracks.slice(0,i),...tracks.slice(i+1)];
        if (spacedWaveTail([],order).length!==order.length) continue;
        if (order[0].artist===order[1].artist && tracks.some(x=>x.artist!==t.artist)) continue;
        if (tracks[i-1].artist===tracks[i+1]?.artist) continue;
        best=order; score=cost(t);
    }
    return best;
}

const waveModes = document.getElementById("wave-modes");

function syncTrackWave() {
    const button = document.getElementById("track-wave");
    const enabled = queueOrigin === "wave" && waveMode === "track";
    const busy = pendingMode === "track";
    button.disabled = !currentTrack || busy;
    button.setAttribute("aria-busy", String(busy));
    button.setAttribute("aria-pressed", String(enabled));
    button.title = busy ? "Подбираем похожие треки…" :
        enabled ? "Вернуться к обычной волне" :
        currentTrack ? "Волна по музыке · " + currentTrack.title : "Сначала выбери песню";
    button.setAttribute("aria-label", button.title);
}

function renderWaveModes() {
    syncTrackWave();
    document.getElementById("resume-wave").classList.toggle("hidden", queueOrigin === "wave");
    waveModes.classList.toggle("hidden", queueOrigin !== "wave");
    waveModes.setAttribute("aria-busy", String(pendingMode !== null));
    for (const button of waveModes.querySelectorAll("button")) {
        button.setAttribute("aria-pressed", String(button.dataset.mode === waveMode));
        button.classList.toggle("pending", button.dataset.mode === pendingMode);
    }
}

waveModes.addEventListener("click", event => {
    const mode = event.target.closest("button")?.dataset.mode;
    if (!mode || mode === pendingMode || queueOrigin !== "wave") return;
    if (mode === waveMode && queue.length) {
        if (pendingMode) {
            invalidateWave();
            resumeWaveBuffer();
        }
        return;
    }
    loadWave(true, true, mode);
});

function updateWaveBasis() {
    renderWaveModes();
    document.getElementById("return-wave-btn").classList.toggle("hidden", queueOrigin === "wave");
    const refresh = document.getElementById("refresh-wave-btn");
    refresh.classList.toggle("hidden", queueOrigin !== "wave");
    refresh.title = waveMode === "track" ? "Вернуться к обычной волне" : "Обновить рекомендации";
    const basis = document.getElementById("wave-basis");
    basis.textContent = "";
    if (queueOrigin === "wave") {
        if (waveRefreshing) basis.textContent = "Обновляем волну…";
        else if (waveBasis) basis.textContent = `В основе волны · ${waveBasis}`;
    }
    if (queueOrigin === "mood" && moodSession) basis.textContent = "По настроению · " + moodSession.basis;
    basis.classList.toggle("hidden", !basis.textContent);
}

function leaveWave() {
    if (queueOrigin === "wave" && currentTrack && currentIndex >= 0) {
        savedWave = {
            tracks: queue, index: currentIndex, page: wavePage, basis: waveBasis,
            refresh: Boolean(likeRefreshTimer || waveRefreshing),
            position: audio.ended ? 0 : audio.currentTime || resumePosition
        };
    }
    invalidateWave();
}

function invalidateWave() {
    clearTimeout(likeRefreshTimer);
    likeRefreshTimer = null;
    pendingMode = null;
    renderWaveModes();
    clearTimeout(refillTimer);
    refillTimer = null;
    refillFailures = 0;
    waveRequestId++;
    waveAbortController?.abort();
    waveAbortController = null;
    waveRequest = null;
    waveAdvance = null;
    wavePage = 0;
    waveRefreshing = false;
}

// The catalog may contain duplicates. Check spacing after filtering, also
// across the page boundary and after removing a skipped song.
function spacedWaveTail(prefix, tail) {
    const result = [];
    let gap = prefix.at(-1)?.liked ? 0 : prefix.at(-2)?.liked ? 1 : 2;
    for (const track of tail) {
        if (track.liked && gap < 2) continue;
        result.push(track);
        gap = track.liked ? 0 : gap + 1;
    }
    return result;
}

async function fetchWaveTracks(existing, stillCurrent, mode = waveMode, seed = waveSeed, mood = null, size = RADIO_LIMIT, opening = false) {
    if (window.flushListening) {
        await Promise.race([window.flushListening(), new Promise(resolve => setTimeout(resolve, 350))]);
        if (!stillCurrent()) return null;
    }
    const controller = new AbortController();
    waveAbortController = controller;
    const history = new Map(mood ? mood.history : waveHistory);
    for (const track of existing) {
        const key = waveKey(track);
        history.delete(key);
        history.set(key, track.artist);
    }
    const excluded = new Set(history.keys());
    for (const [key, until] of unavailableWave) {
        if (until > Date.now()) excluded.add(key);
    }
    for (const id of failedSequence) excluded.add(id);
    const recentArtists = [...history.values()];
    if (opening) recentArtists.push(...recentOpenings(mode).map(row=>row.artist));
    let basis = "";
    try {
        for (let attempt = 0; attempt < 3 && stillCurrent(); attempt++) {
            const data = mood ? await mood.pageRequest(excluded, recentArtists, controller.signal, size)
                : await requestJson("/api/recommendations", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ size, mode: mode === "track" ? "all" : mode,
                    seed: mode === "track" ? seed : undefined, page: wavePage++,
                    expansion: attempt, exclude: [...excluded].slice(-2000),
                    recent_artists: recentArtists.slice(-60) }),
                signal: AbortSignal.any([controller.signal,AbortSignal.timeout(14000)])
            });
            if (!stillCurrent()) return null;
            basis = data.basis || "";
            const tracks = [];
            for (const track of data.tracks || []) {
                const key = waveKey(track);
                if (excluded.has(key) || excluded.has(track.video_id) || unavailableWave.get(key) > Date.now()) continue;
                excluded.add(key);
                tracks.push(track);
            }
            const spaced = spacedWaveTail(existing, tracks).slice(0, size);
            if (spaced.length) return { tracks: spaced, basis, learning: data.learning, taste: data.taste_summary };
            if ((mode === "track" || mood) && tracks.length) return {tracks:tracks.slice(0,1), basis};
        }
        return { tracks: [], basis };
    } finally {
        if (waveAbortController === controller) waveAbortController = null;
    }
}

function refreshQueueView() {
    renderRail();
    if (queueOrigin === "mood") moodSession?.sync();
    if (queueVisible) {
        renderTrackRowsInto(document.getElementById("tracks-container"), queue, false, queueOrigin);
    }
}

// Keep the first playable result fast. Each successful page can schedule
// another only after its request has released the single-flight lock.
function maintainWaveBuffer() {
    if (!isRadio() || !currentTrack || waveRequest || refillTimer != null ||
        queue.length > REFILL_AT) return;
    extendWave().catch(() => {}); // Retry is handled by extendWave.
}

// A manual refresh can supersede an end-of-song request and itself fail.
// In that case the existing queue still owns playback.
function resumeWaveBuffer() {
    if (!isRadio() || !currentTrack || !queue.length || waveAdvance) return;
    if (playbackWanted && audio.ended) void nextTrack(false, true);
    else maintainWaveBuffer();
}

function retryWave() {
    clearTimeout(refillTimer);
    refillTimer = null;
    if (!isRadio() || !playbackWanted || !navigator.onLine) return;
    if (waveAdvance) {
        void nextTrack(waveAdvance.afterUnavailable, waveAdvance.automatic);
    } else {
        maintainWaveBuffer();
    }
}

function scheduleWaveRetry() {
    if (refillTimer != null || !isRadio() || queue.length > REFILL_AT) return;
    const generation = waveRequestId;
    const delays = [2000, 5000, 10000, 20000, 45000];
    const delay = delays[Math.min(refillFailures++, delays.length - 1)];
    refillTimer = setTimeout(() => {
        if (generation === waveRequestId) retryWave();
    }, delay);
}

function extendWave(refreshTail = false) {
    if (!isRadio() || (!refreshTail && queue.length >= RADIO_LIMIT)) return Promise.resolve();
    if (waveRequest) return waveRequest;
    const waveId = waveRequestId;
    const origin = queueOrigin;
    const mood = origin === "mood" ? moodSession : null;
    const stillCurrent = () => waveId === waveRequestId && queueOrigin === origin;
    let appended = false;
    // Keep the playable queue while a new tail is being requested after a like.
    const prefix = refreshTail ? queue.slice(0, 1) : queue.slice();
    const request = fetchWaveTracks(prefix, stillCurrent, waveMode, waveSeed, mood, RADIO_LIMIT - prefix.length).then(data => {
        if (!data || !stillCurrent()) return;
        // Recheck available space and duplicates after navigation during the request.
        const keep = refreshTail ? queue.slice(0, 1) : queue;
        const seen = new Set(keep.map(waveKey));
        const recent = mood ? mood.history : waveHistory;
        const fresh = data.tracks.filter(t => !seen.has(waveKey(t)) && !recent.has(waveKey(t)));
        const added = spacedWaveTail(keep, fresh).slice(0, RADIO_LIMIT - keep.length);
        if (!added.length) {
            if (queue.length > REFILL_AT) return;
            scheduleWaveRetry();
            return;
        }
        appended = true;
        clearTimeout(refillTimer);
        refillTimer = null;
        refillFailures = 0;
        queue = [...keep, ...added];
        if (!mood) {
            waveBasis = data.basis || waveBasis;
            window.meloraWaveApplied?.(data.learning, added, data.taste);
            void enrichWave(added);
        }
        prefetchQueueWindow(currentIndex);
        updateWaveBasis();
        refreshQueueView();
    }).catch(error => {
        if (stillCurrent() && error.name !== "AbortError") scheduleWaveRetry();
        throw error;
    }).finally(() => {
        if (waveRequest === request) {
            waveRequest = null;
            if (appended) maintainWaveBuffer();
        }
    });
    waveRequest = request;
    return request;
}

async function loadWave(autoPlay = false, refresh = false, mode = waveMode, seed = waveSeed, replacePreview = false) {
    cancelSearch();
    currentMode = "wave";
    activePlaylistId = null;
    setActiveNav("nav-wave");
    syncSearchExitButtons();

    if (!refresh && queueOrigin === "wave" && queue.length) return;
    if (!refresh && waveRequest && queueOrigin === "wave") {
        try { await waveRequest; } catch { return; }
        if (autoPlay && currentMode === "wave" && queueOrigin === "wave" && queue.length && !playbackWanted) {
            playAt(Math.max(currentIndex, 0));
        }
        return;
    }
    invalidateWave();
    const waveId = waveRequestId;
    const playbackId = playRequestId;
    const stillCurrent = () => waveId === waveRequestId && playbackId === playRequestId && currentMode === "wave";
    if (autoPlay) showHud("Загружаем волну…");

    const switching = mode !== waveMode || (mode === "track" && seed !== waveSeed);
    if (switching) {
        pendingMode = mode;
        renderWaveModes();
    }
    const previous = [];
    if (refresh && !replacePreview && !switching && queueOrigin === "wave") {
        // The visible tracks should carry more recency than the unseen queue tail.
        const upcoming = queue.slice(currentIndex + 1, currentIndex + 6);
        previous.push(...queue.slice(0, currentIndex), ...queue.slice(currentIndex + 6), ...upcoming.reverse());
    }
    if (currentTrack) previous.push(currentTrack);
    let replaced = false;
    const keepPlaying = !autoPlay && !!currentTrack && !replacePreview;
    const opening = !keepPlaying && mode !== "track";
    const request = fetchWaveTracks(previous, stillCurrent, mode, seed, null, RADIO_LIMIT - Number(keepPlaying), opening).then(data => {
        if (!data || !stillCurrent()) return;
        const newTracks = data.tracks.filter(track => track.video_id !== currentTrack?.video_id);
        if (!newTracks.length) {
            if (!currentTrack) document.getElementById("center-title").textContent = "Найди трек в поиске";
            if (mode === "track") showHud("Похожих треков пока нет");
            else if (autoPlay || switching) showHud("Новых рекомендаций пока нет");
            return;
        }
        for (const track of previous) {
            waveHistory.delete(waveKey(track));
            waveHistory.set(waveKey(track), track.artist);
        }
        savedWave = null;
        waveMode = mode;
        waveSeed = mode === "track" ? seed : null;
        pendingMode = null;
        waveBasis = data.basis;
        shuffleSession = null;
        queueOrigin = "wave";
        syncSearchExitButtons();
        wavePast = [];
        waveDrops = 0;
        queue = opening ? varyOpening(newTracks,mode) : newTracks;
        if (opening) rememberOpening(queue[0]);
        window.meloraWaveApplied?.(data.learning, queue, data.taste);
        replaced = true;
        if (autoPlay) {
            playAt(0);
        } else if (keepPlaying) {
            queue = [currentTrack, ...newTracks];
            currentIndex = 0;
        } else {
            currentIndex = 0;
            currentTrack = queue[0];
            setSeekDisplay(0,"0:00",currentTrack.duration || "0:00",false);
            updateAllPlayerUI();
        }
        updateWaveBasis();
        prefetchQueueWindow(currentIndex);
        void enrichWave(newTracks);
        refreshQueueView();
    }).catch(() => {
        if (!stillCurrent()) return;
        if (!currentTrack) document.getElementById("center-title").textContent = "Не удалось загрузить волну";
        if (autoPlay || switching) showHud("Не удалось загрузить волну");
    }).finally(() => {
        if (waveRequest === request) {
            waveRequest = null;
            pendingMode = null;
            renderWaveModes();
        }
    });
    waveRequest = request;
    await request;
    if (waveId === waveRequestId && (replaced || playbackId === playRequestId)) {
        resumeWaveBuffer();
        return replaced;
    }
    return false;
}

function refreshSyncedWave() {
    if (queueOrigin!=="wave" || waveMode==="track" || pendingMode || waveAdvance) return;
    if (currentMode==="wave" && (currentTrack ? untouchedWave() : !!waveRequest)) {
        void loadWave(false,true,waveMode,null,true);
    } else if (currentTrack) refreshWaveAfterLike();
}

function refreshWaveAfterLike() {
    invalidateWave();
    if (queueOrigin !== "wave") return;
    if (!currentTrack) {
        if (currentMode === "wave") loadWave(false, true);
        return;
    }
    waveRefreshing = true;
    updateWaveBasis();
    refreshQueueView();
    const refreshId = waveRequestId;
    const playbackId = playRequestId;
    extendWave(true).catch(error => {
        if (error.name !== "AbortError" && refreshId === waveRequestId) {
            showHud("Изменения сохранены. Волну пока не удалось обновить");
        }
    }).finally(() => {
        if (refreshId !== waveRequestId) return;
        waveRefreshing = false;
        updateWaveBasis();
        if (playbackId === playRequestId) resumeWaveBuffer();
    });
}

async function dislikeTrack(track) {
    if (!track || pendingLikes.has(track.video_id)) return false;
    pendingLikes.add(track.video_id);
    document.dispatchEvent(new Event("melora-like-change"));
    try {
        await requestJson("/api/dislikes", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(track)
        });
    } catch {
        showHud("Не удалось сохранить дизлайк");
        return false;
    } finally {
        pendingLikes.delete(track.video_id);
        document.dispatchEvent(new Event("melora-like-change"));
    }

    hintLibrary = null;
    if (savedWave) {
        const index = savedWave.tracks.findIndex(item => item.video_id === track.video_id);
        if (index === savedWave.index) savedWave = null;
        else if (index >= 0) {
            savedWave.tracks.splice(index, 1);
            if (index < savedWave.index) savedWave.index--;
        }
    }
    wavePast = wavePast.filter(t => t.video_id !== track.video_id);
    moodSession?.remove(track.video_id);
    await removeQueuedTrack(track);
    if (currentMode === "likes" && !document.getElementById("drawer-panel").classList.contains("hidden")) {
        openLikesDrawer();
    }
    showHud("Дизлайк сохранён");
    return true;
}

async function removeQueuedTrack(track) {
    const keep = item => item.video_id !== track.video_id;
    const nextIndex = queue.slice(0, Math.max(0, currentIndex)).filter(keep).length;
    queue = queue.filter(keep);
    if (shuffleSession) shuffleSession = {};
    if (isRadio()) {
        invalidateWave();
        const cut = nextIndex + (currentTrack && keep(currentTrack) ? 1 : 0);
        const prefix = queue.slice(0, cut);
        queue = prefix.concat(spacedWaveTail(prefix, queue.slice(cut)));
    }
    if (currentTrack && !keep(currentTrack)) {
        if (queueOrigin === "likes" && (!queue.length || !playbackWanted)) {
            pauseAudio();
            pausedRecovery = null;
            stopHls();
            audio.removeAttribute("src");
            audio.load();
            currentIndex = queue.length ? nextIndex % queue.length : -1;
            currentTrack = queue[currentIndex] || null;
            setSeekDisplay(0, "0:00", currentTrack?.duration || "0:00", false);
            updateAllPlayerUI();
        } else if (queue.length && (!isRadio() || nextIndex < queue.length)) {
            playAt(nextIndex % queue.length);
        } else {
            pauseAudio();
            pausedRecovery = null;
            stopHls();
            audio.removeAttribute("src");
            audio.load();
            currentIndex = -1;
            currentTrack = null;
            updateAllPlayerUI();
            if (isRadio() && (queue.length || queueOrigin === "mood")) {
                currentIndex = queue.length - 1;
                await nextTrack();
            } else {
                await loadWave(true);
            }
        }
    } else {
        currentIndex = queue.findIndex(item => item.video_id === currentTrack?.video_id);
    }
    refreshQueueView();
    maintainWaveBuffer();
}

on("dislike-btn", "click", () => {
    if (currentTrack) dislikeTrack(currentTrack);
});

function releaseDrawerContent() {
    pageObserver.disconnect();
    for (const id of ["tracks-container", "artists-row", "playlists-chips", "ap-discography",
        "ap-songs-list", "ap-albums-grid", "ap-similar-row"]) {
        document.getElementById(id).replaceChildren();
    }
    likesPlayAll.onclick = shuffleButton.onclick = null;
    if (!artistMusic) return;
    artistMusic.controller.abort();
    artistMusic = null;
    featuredArtist = null;
    delete artistPhoto.dataset.fallback;
    artistPhoto.src = placeholderCover;
    artistDeck.setPlaying(false);
    artistDeck.setArtwork(placeholderCover);
}

function openDrawer(title, { showPlChips = false, isArtistProfile = false } = {}) {
    releaseDrawerContent();
    document.getElementById("mood").hidden = currentMode !== "mood" || title !== "По настроению";
    shuffleButton.classList.add("hidden");
    shuffleButton.onclick = null;
    likesPlayAll.classList.add("hidden");
    likesPlayAll.onclick = null;
    document.getElementById("drawer-title").textContent = title;
    const request = ++viewRequestId;
    queueVisible = false;
    const panel = document.getElementById("drawer-panel");
    panel.classList.toggle("show-queue", currentMode === "queue");
    panel.classList.remove("hidden");
    panel.classList.toggle("artist-page", isArtistProfile);
    document.querySelector(".center-stage").inert = true;
    syncBeatLight(false);
    panel.scrollTop = 0;

    document.getElementById("standard-view").classList.toggle("hidden", isArtistProfile);
    document.getElementById("artist-profile-view").classList.toggle("hidden", !isArtistProfile);

    document.getElementById("playlists-chips").classList.toggle("hidden", !showPlChips);
    document.getElementById("drawer-create-pl-btn").classList.toggle("hidden", !showPlChips);
    document.getElementById("drawer-delete-pl-btn").classList.add("hidden");
    document.getElementById("artists-block").classList.add("hidden");
    document.getElementById("drawer-back-btn").classList.toggle("hidden", viewHistory.length === 0);
    syncSearchExitButtons();
    return request;
}

function minimizeDrawerToPlayer() {
    queueVisible = false;
    cancelSearch();
    viewRequestId++;
    releaseDrawerContent();
    document.getElementById("drawer-panel").classList.add("hidden");
    document.querySelector(".center-stage").inert = false;
    refreshPlayerArt();
    syncBeatLight(playbackWanted && !audio.paused && !audio.ended && !buffering);
    setActiveNav(queueOrigin === "wave" || queueOrigin === "search" ? "nav-wave" : null);
    syncSearchExitButtons();
}

function clearSearchView() {
    clearTimeout(searchTimer);
    cancelSearch();
    if (searchInput) searchInput.value = "";
    lastSearchQuery = "";
    viewHistory = [];
    if (clearSearchBtn) clearSearchBtn.classList.add("hidden");
    currentMode = queueOrigin === "wave" ? "wave" : "player";
    syncSearchExitButtons();
    minimizeDrawerToPlayer();

    setActiveNav(queueOrigin === "wave" || queueOrigin === "search" ? "nav-wave" : null);
    if (queueOrigin === "wave" && !queue.length && !waveRequest) loadWave();
}

function resumePersonalWave() {
    // Drop the temporary queue immediately. A delayed or empty response must
    // never bring back search results or the previous recording seed.
    const saved = waveMode === "all" && !savedWave?.refresh ? savedWave : null;
    savedWave = null;
    waveMode = "all";
    waveSeed = null;
    currentMode = "wave";
    queueOrigin = "wave";
    activePlaylistId = null;
    shuffleSession = null;
    invalidateWave();
    setActiveNav("nav-wave");
    if (!currentTrack) {
        queue = [];
        currentIndex = -1;
        loadWave(false, true, "all", null);
        return;
    }
    const song = currentTrack;
    const tail = saved ? saved.tracks.slice(saved.index).filter(t =>
        t.video_id !== song.video_id && waveKey(t) !== waveKey(song)) : [];
    wavePast = [];
    queue = [song, ...spacedWaveTail([song], tail)].slice(0, RADIO_LIMIT);
    currentIndex = 0;
    waveBasis = saved?.basis || "";
    wavePage = saved?.page || 0;
    syncSearchExitButtons();
    waveHistory.set(waveKey(song), song.artist);
    updateWaveBasis();
    refreshQueueView();
    if (queue.length > 1) {
        prefetchQueueWindow(0);
        maintainWaveBuffer();
        showHud("Дальше — Моя волна");
        return;
    }
    showHud("Возвращаем обычную волну…");
    const generation = waveRequestId;
    extendWave().then(() => {
        if (generation !== waveRequestId || currentTrack !== song) return;
        showHud(queue.length > 1 ? "Дальше — Моя волна" : "Новых рекомендаций пока нет");
    }).catch(error => {
        if (generation === waveRequestId && error.name !== "AbortError")
            showHud("Не удалось загрузить волну. Попробуем ещё раз");
    });
}

function closeSearch() {
    clearSearchView();
    if (queueOrigin === "search") resumePersonalWave();
}

function returnToWave() {
    if (queueOrigin === 'search') return closeSearch();
    clearSearchView();
    currentMode = "wave";
    setActiveNav("nav-wave");
    if (queueOrigin !== "wave" && savedWave?.refresh) {
        resumePersonalWave();
        return;
    }
    if (queueOrigin === "wave" || !savedWave) {
        loadWave(queueOrigin !== "wave");
        return;
    }
    invalidateWave();
    const saved = savedWave;
    savedWave = null;
    const prefix = saved.tracks.slice(0, saved.index + 1);
    queue = prefix.concat(spacedWaveTail(prefix, saved.tracks.slice(saved.index + 1)));
    queueOrigin = "wave";
    shuffleSession = null;
    wavePage = saved.page;
    waveBasis = saved.basis;
    playAt(saved.index, false, saved.position);
}

on("close-drawer-btn", "click", minimizeDrawerToPlayer);
on("exit-search-btn", "click", closeSearch);
on("drawer-exit-search-btn", "click", closeSearch);

on("drawer-back-btn", "click", () => {
    const prev = viewHistory.pop();
    if (!prev) {
        minimizeDrawerToPlayer();
        return;
    }
    if (prev.type === "search") {
        executeSearch(prev.query, false);
    } else if (prev.type === "artists") {
        document.getElementById("nav-artists").click();
    } else if (prev.type === "likes") {
        openLikesDrawer();
    } else if (prev.type === "playlists") {
        openPlaylistsDrawer();
    } else if (prev.type === "queue") {
        minimizeDrawerToPlayer();
        toggleQueue();
    } else if (prev.type === "album") {
        openAlbumView(prev.browseId, prev.title, prev.artist, false);
    } else if (prev.type === "artist") {
        openArtistCard(prev.browseId, prev.name, false);
    }
});

// Keep one queue for playback. Only nearby blocks need images, SVGs and handlers.
const pageObserver = new IntersectionObserver(entries => {
    for (const {target, isIntersecting} of entries) {
        if (!target.isConnected) continue;
        if (isIntersecting) target.mountRows();
        else if (target.childElementCount && !target.contains(document.activeElement)) {
            target.style.height = target.offsetHeight + "px";
            target.replaceChildren();
            target.tabIndex = 0;
        }
    }
}, {root:document.getElementById("drawer-panel"), rootMargin:"480px 0px"});

function renderTrackRowsInto(container, tracks, isPlaylist = false, originTag = "search") {
    for (const page of container.querySelectorAll(".track-page")) pageObserver.unobserve(page);
    if (!tracks.length && !queueVisible && ["likes", "playlist"].includes(originTag)) {
        const empty = document.createElement("p");
        empty.className = "library-empty";
        empty.textContent = originTag === "likes"
            ? "Нажми на сердечко рядом с треком, чтобы добавить его в «Любимое»."
            : "Плейлист пуст. Добавляй треки кнопкой «+» рядом с названием.";
        container.replaceChildren(empty);
        return;
    }
    if (!tracks.length) {
        container.innerHTML = container.id === "ap-songs-list"
            ? "<p class='panel-message'>В каталогах пока нет доступных треков этого артиста.</p>"
            : "<p class='panel-message'>Ничего не найдено...</p>";
        return;
    }

    if (tracks.length < 48 || container.id !== "tracks-container") {
        mount(container, 0, tracks.length);
        return;
    }
    container.replaceChildren();
    const pageSize = 12;
    for (let start = 0; start < tracks.length; start += pageSize) {
        const count = Math.min(pageSize, tracks.length - start);
        const page = document.createElement("div");
        page.className = "tracks-container track-page";
        page.style.height = (count * 68 - 4) + "px";
        page.tabIndex = 0;
        page.mountRows = () => {
            if (page.childElementCount) return;
            page.tabIndex = -1;
            page.style.height = "";
            mount(page, start, count);
        };
        page.onfocus = event => {
            const reverse = event.relatedTarget && (page.compareDocumentPosition(event.relatedTarget) & Node.DOCUMENT_POSITION_FOLLOWING);
            page.mountRows();
            (reverse ? page.lastElementChild : page.firstElementChild)?.focus();
        };
        container.append(page);
        pageObserver.observe(page);
        if (!start) page.mountRows();
    }

    function mount(block, start, count) {
        block.innerHTML = tracks.slice(start, start + count).map((t, i) => {
            const idx = start + i;
            return `
            <div class="track-item ${currentTrack?.video_id === t.video_id ? 'playing' : ''}" data-idx="${idx}" data-vid="${esc(t.video_id)}">
                <div class="track-item-left">
                    ${container.id === "ap-songs-list" ? `<span class="ap-track-index" aria-hidden="true">${idx + 1}</span>` : ""}
                    <img loading="lazy" decoding="async" alt="">
                    <div class="track-item-meta">
                        <div class="track-item-title">${esc(t.title)}</div>
                        <div class="track-item-artist" data-artist="${esc(t.artist)}" data-aid="${esc(t.artist_id || '')}">${esc(t.artist)}${t.source === "SoundCloud" ? ' <small class="track-source">· SoundCloud</small>' : ""}</div>
                    </div>
                </div>
                <div class="track-item-right" onclick="event.stopPropagation()">
                    <span class="track-dur">${esc(t.duration || '')}</span>
                    <button class="row-btn ${t.liked ? 'liked' : ''}" data-like-idx="${idx}" title="Нравится">
                        ${t.liked ? SVG.heartFill : SVG.heart}
                    </button>
                    <button class="row-btn dislike-row-btn" data-dislike-idx="${idx}" title="Дизлайк — скрыть трек">
                        ${SVG.dislike}
                    </button>
                    <button class="row-btn" data-add-idx="${idx}" title="В плейлист">
                        ${SVG.plus}
                    </button>
                    ${isPlaylist ? `<button class="row-btn" data-del-vid="${esc(t.video_id)}" title="Удалить">✕</button>` : ''}
                </div>
            </div>
            `;
        }).join("");

        block.querySelectorAll(".track-item").forEach(row => {
            setThumbnail(row.querySelector("img"), tracks[Number(row.dataset.idx)].thumbnail);
            row.tabIndex = 0;
            row.onkeydown = event => {
                if (event.target !== row || !["Enter", " "].includes(event.key)) return;
                event.preventDefault();
                event.stopPropagation();
                if (!event.repeat) row.click();
            };
            row.onclick = () => {
                if (queueVisible) {
                    const index = queue.findIndex(track => track === tracks[Number(row.dataset.idx)]);
                    if (index >= 0) chooseQueuedTrack(index);
                    return;
                }
                const selected = tracks[Number(row.dataset.idx)];
                if (originTag === "mood" && queueOrigin === "mood" && queue.includes(selected)) {
                    chooseQueuedTrack(queue.indexOf(selected));
                    return;
                }
                leaveWave();
                shuffleSession = null;
                queue = originTag === "release" ? artistSongs() : tracks.slice();
                queueOrigin = originTag === "release" ? "artist" : originTag;
                playAt(queue.indexOf(selected));
            };
        });

        block.querySelectorAll(".track-item-artist").forEach(el => {
            el.onclick = (e) => {
                e.stopPropagation();
                const aName = el.dataset.aid ? el.dataset.artist : el.dataset.artist.split(",")[0].trim();
                openArtistCard(el.dataset.aid, aName, true);
            };
        });

        block.querySelectorAll("[data-like-idx]").forEach(btn => {
            btn.onclick = async () => {
                const track = tracks[Number(btn.dataset.likeIdx)];
                if (!track) return;
                const view = viewRequestId;
                btn.disabled = true;
                if (await toggleLikeTrack(track) && view === viewRequestId) {
                    if (!queueVisible && originTag === "likes" && !track.liked) {
                        renderTrackRowsInto(container, tracks.filter(item => item.liked), isPlaylist, originTag);
                    } else {
                        btn.classList.toggle("liked", track.liked);
                        btn.innerHTML = track.liked ? SVG.heartFill : SVG.heart;
                    }
                }
                btn.disabled = false;
            };
        });

        block.querySelectorAll("[data-dislike-idx]").forEach(btn => {
            btn.onclick = async () => {
                const idx = Number(btn.dataset.dislikeIdx);
                const track = tracks[idx];
                if (!track) return;
                const view = viewRequestId;
                if (await dislikeTrack(track) && view === viewRequestId && !queueVisible) {
                    const index = tracks.indexOf(track);
                    if (index >= 0) tracks.splice(index, 1);
                    if (originTag === "mood" && queueOrigin === "mood") return;
                    if (originTag === "artist" || originTag === "release") artistPlay.disabled = !artistSongs().length;
                    renderTrackRowsInto(container, tracks, isPlaylist, originTag);
                }
            };
        });

        block.querySelectorAll("[data-add-idx]").forEach(btn => {
            btn.onclick = () => {
                openAddModalWithTrack(tracks[Number(btn.dataset.addIdx)]);
            };
        });

        block.querySelectorAll("[data-del-vid]").forEach(btn => {
            btn.onclick = () => removeTrackFromPl(btn.dataset.delVid);
        });
    }
}

function highlightActiveRow() {
    const activeVid = currentTrack?.video_id;
    document.querySelectorAll(".track-item").forEach(el => {
        el.classList.toggle("playing", el.dataset.vid === activeVid);
    });
}

const artistExpandButtons = [...document.querySelectorAll("[data-expand]")];
function setArtistSection(button, expandable, expanded = false) {
    button.classList.toggle("hidden", !expandable);
    button.setAttribute("aria-expanded", String(expanded));
    button.textContent = expanded ? "Свернуть" : button.dataset.label;
    document.getElementById(button.dataset.expand).classList.toggle("ap-preview", expandable && !expanded);
}
for (const button of artistExpandButtons) {
    button.addEventListener("click", () => setArtistSection(button, true, button.getAttribute("aria-expanded") !== "true"));
}

const popularTab = document.getElementById("ap-popular");
const allTab = document.getElementById("ap-all");
const discography = document.getElementById("ap-discography");
const moreReleases = document.getElementById("ap-load-more");
const retryPage = document.getElementById("ap-retry-page");
const releaseStatus = document.getElementById("ap-load-status");
const artistPlay = document.getElementById("ap-play-all-btn");
let artistMusic;

function artistSongs() {
    if (!artistMusic) return [];
    if (artistMusic.failed && !artistMusic.releases.length) return artistMusic.popular;
    return artistMusic.all ? artistMusic.releases.flatMap(release => release.tracks) : artistMusic.popular;
}

function selectArtistTab(all) {
    artistMusic.all = all;
    popularTab.setAttribute("aria-pressed", String(!all));
    allTab.setAttribute("aria-pressed", String(all));
    document.getElementById("ap-popular-panel").classList.toggle("hidden", all);
    document.getElementById("ap-all-panel").classList.toggle("hidden", !all);
    artistPlay.disabled = !artistSongs().length;
    if (all && !artistMusic.releases.length) loadReleases();
}

function showAvailableSongs(state) {
    if (!state.failed || state.releases.length || !state.popular.length) return;
    releaseStatus.textContent = "Пока доступны популярные треки. Попробуй загрузить остальные ещё раз.";
    discography.replaceChildren();
    renderTrackRowsInto(discography, state.popular, false, "artist");
    artistPlay.disabled = false;
}

async function loadReleases(retry = false) {
    const state = artistMusic;
    if (!state || state.loading) return;
    const offset = retry ? state.missing.values().next().value : state.offset;
    if (offset == null) return;
    state.loading = true;
    retryPage.classList.add("hidden");
    moreReleases.classList.add("hidden");
    releaseStatus.textContent = "Загружаем музыку…";
    try {
        const params = new URLSearchParams({browse_id: state.id, name: state.name, offset, source: state.source || ""});
        const data = await requestJson("/api/artist/discography?" + params, {signal: state.controller.signal});
        if (state.view !== viewRequestId || state !== artistMusic) return;
        if (!data.releases.some(r => r.tracks.length) && data.next == null) throw new Error("Empty catalogue");
        if (!state.releases.length) discography.replaceChildren();
        state.failed = false;
        if (data.browse_id) {
            state.id = data.browse_id;
            const id = /^dz_art_(\d+)$/.exec(state.id);
            if (id && artistPhoto.getAttribute("src") === placeholderCover)
                artistPhoto.src = "https://api.deezer.com/artist/" + id[1] + "/image?size=big";
        }
        if (data.partial) state.missing.add(offset);
        else state.missing.delete(offset);
        for (const release of data.releases) {
            if (!release.tracks.length) continue;
            if (release.id && state.releases.some(r => r.id === release.id)) continue;
            const heading = document.createElement("h2");
            heading.className = "release-heading";
            heading.textContent = release.title;
            const detail = document.createElement("small");
            detail.textContent = [release.type, release.year].filter(Boolean).join(" · ");
            heading.append(detail);
            const list = document.createElement("div");
            list.className = "tracks-container";
            discography.append(heading, list);
            state.releases.push(release);
            renderTrackRowsInto(list, release.tracks, false, "release");
        }
        state.source = data.source;
        if (!retry) state.offset = data.next;
        artistPlay.disabled = !artistSongs().length;
        releaseStatus.textContent = state.releases.length
            ? (data.total ? "Релизы · " + state.releases.length + " из " + data.total : "Треков · " + state.releases.reduce((count, item) => count + item.tracks.length, 0))
            : "Пока нет доступных релизов";
        moreReleases.textContent = "Показать ещё";
        if (state.missing.size) releaseStatus.textContent += " · Часть релизов пока недоступна";
    } catch (error) {
        if (state.view !== viewRequestId || error.name === "AbortError") return;
        releaseStatus.textContent = "Не удалось загрузить музыку";
        state.failed = true;
        showAvailableSongs(state);
        moreReleases.textContent = retry ? "Показать ещё" : "Попробовать ещё раз";
    } finally {
        state.loading = false;
        if (state === artistMusic && state.view === viewRequestId) {
            retryPage.classList.toggle("hidden", !state.missing.size);
            moreReleases.classList.toggle("hidden", state.offset == null);
        }
    }
}

popularTab.onclick = () => selectArtistTab(false);
allTab.onclick = () => selectArtistTab(true);
moreReleases.onclick = () => loadReleases();
retryPage.onclick = () => loadReleases(true);
artistPlay.onclick = () => {
    const songs = artistSongs();
    if (!songs.length) return;
    leaveWave();
    queue = songs.slice();
    shuffleSession = null;
    queueOrigin = "artist";
    playAt(0);
};

async function openArtistCard(browseId, name, pushHistory = true) {
    if (!name && !browseId) return;

    if (pushHistory && !document.getElementById("drawer-panel").classList.contains("hidden")) {
        if (currentMode === "search" && lastSearchQuery) {
            viewHistory.push({ type: "search", query: lastSearchQuery });
        } else if (["likes", "playlists", "queue", "artists"].includes(currentMode)) {
            viewHistory.push({type: currentMode});
        } else if (currentMode === "album" && currentAlbum) {
            viewHistory.push(currentAlbum);
        } else if (currentMode === "artist" && window._currentArtistMeta) {
            viewHistory.push({ type: "artist", browseId: window._currentArtistMeta.browseId, name: window._currentArtistMeta.name });
        }
    }

    currentMode = "artist";
    window._currentArtistMeta = { browseId, name };
    setActiveNav(null);
    cancelSearch();
    const view = openDrawer(name || "Исполнитель", { isArtistProfile: true });
    artistMusic = {id: browseId || "", name: name || "", view, offset: 0, loading: false,
        releases: [], popular: [], missing: new Set(), controller: new AbortController()};
    retryPage.classList.add("hidden");
    discography.replaceChildren();
    releaseStatus.textContent = "";
    moreReleases.classList.add("hidden");
    selectArtistTab(false);
    featuredArtist = null;
    artistDeck.setPlaying(false);
    artistDeck.setArtwork(placeholderCover);
    for (const button of artistExpandButtons) setArtistSection(button, false);

    document.getElementById("ap-name").textContent = name || "Загрузка...";
    document.getElementById("ap-subs").textContent = "";
    document.getElementById("ap-photo").src = placeholderCover;
    document.getElementById("ap-songs-list").innerHTML = "<p class='panel-message'>Загружаем популярные песни, альбомы и похожих артистов...</p>";
    document.getElementById("ap-albums-grid").innerHTML = "";
    document.getElementById("ap-similar-row").innerHTML = "";
    document.getElementById("ap-albums-section").classList.add("hidden");
    document.getElementById("ap-similar-section").classList.add("hidden");

    try {
        const res = await fetch(`/api/artist?browse_id=${encodeURIComponent(browseId || "")}&name=${encodeURIComponent(name || "")}`,
            {signal: artistMusic.controller.signal});
        if (!res.ok) throw new Error("Artist load failed");
        const prof = await res.json();
        if (view !== viewRequestId) return;

        window._currentArtistMeta = { browseId: prof.browse_id || browseId, name: prof.name || name };
        document.getElementById("drawer-title").textContent = prof.name || name;
        document.getElementById("ap-name").textContent = prof.name || name;
        document.getElementById("ap-subs").textContent = prof.subscribers || "";
        if (prof.photo && prof.photo_fallback) artistPhoto.dataset.fallback = prof.photo_fallback;
        if (prof.photo || prof.photo_fallback) artistPhoto.src = prof.photo || prof.photo_fallback;

        const songs = prof.top_songs || [];
        const albums = prof.albums || [];
        featuredArtist = {
            id: prof.browse_id || browseId,
            name: (prof.name || name || "").trim().toLowerCase(),
            artwork: songs.find(song => song.thumbnail)?.thumbnail ||
                albums.find(album => album.thumbnail)?.thumbnail || placeholderCover
        };
        syncArtistDeck(playbackWanted && !audio.paused && !audio.ended && !buffering);
        renderTrackRowsInto(document.getElementById("ap-songs-list"), songs, false, "artist");
        setArtistSection(artistExpandButtons[0], songs.length > 4);
        setArtistSection(artistExpandButtons[1], albums.length > 3);

        artistMusic.popular = songs;
        showAvailableSongs(artistMusic);
        if (!artistMusic.loading && !artistMusic.releases.length) {
            artistMusic.id = prof.discography_id || prof.browse_id || browseId || "";
        }
        artistMusic.name = prof.name || name;
        artistPlay.disabled = !artistSongs().length;
        if (!songs.length) showArtistRetry();

        const albumsSec = document.getElementById("ap-albums-section");
        const albumsGrid = document.getElementById("ap-albums-grid");
        if (albums.length > 0) {
            albumsSec.classList.remove("hidden");
            albumsGrid.innerHTML = albums.map(alb => `
                <button type="button" class="album-card" data-aid="${esc(alb.browse_id)}" data-title="${esc(alb.title)}" data-artist="${esc(alb.artist || prof.name || name)}">
                    <img loading="lazy" decoding="async" src="${esc(alb.thumbnail || placeholderCover)}" alt="">
                    <span class="album-card-title" title="${esc(alb.title)}">${esc(alb.title)}</span>
                    <span class="album-card-sub">${esc([alb.type, alb.year].filter(Boolean).join(" • "))}</span>
                </button>
            `).join("");
            albumsGrid.querySelectorAll(".album-card").forEach(card => {
                card.onclick = () => openAlbumView(card.dataset.aid, card.dataset.title, card.dataset.artist);
            });
        } else {
            albumsSec.classList.add("hidden");
        }

        const similar = prof.similar_artists || [];
        const simSec = document.getElementById("ap-similar-section");
        const simRow = document.getElementById("ap-similar-row");
        if (similar.length > 0) {
            simSec.classList.remove("hidden");
            simRow.innerHTML = similar.map(sa => `
                <div class="artist-pill-card" data-bid="${esc(sa.browse_id || '')}" data-name="${esc(sa.name)}">
                    <img loading="lazy" decoding="async" src="${esc(sa.thumbnail || placeholderCover)}" alt="">
                    <span>${esc(sa.name)}</span>
                </div>
            `).join("");
            simRow.querySelectorAll(".artist-pill-card").forEach(card => {
                card.onclick = () => openArtistCard(card.dataset.bid, card.dataset.name, true);
            });
        } else {
            simSec.classList.add("hidden");
        }
    } catch {
        if (view !== viewRequestId) return;
        showArtistRetry();
    }

    function showArtistRetry() {
        const retry = document.createElement("button");
        retry.className = "mini-icy-btn";
        retry.textContent = "Загрузить популярные треки ещё раз";
        retry.onclick = () => openArtistCard(browseId, name, false);
        document.getElementById("ap-songs-list").replaceChildren(retry);
        if (!artistMusic.all) selectArtistTab(true);
    }
}

let currentAlbum = null;
async function openAlbumView(browseId, title, artist = "", pushHistory = true) {
    if (!browseId) return;
    currentAlbum = {type: "album", browseId, title, artist};
    if (pushHistory && currentMode === "artist" && window._currentArtistMeta) {
        viewHistory.push({ type: "artist", browseId: window._currentArtistMeta.browseId, name: window._currentArtistMeta.name });
    }
    currentMode = "album";
    const view = openDrawer(`Альбом: ${title}`, { isArtistProfile: false });
    const container = document.getElementById("tracks-container");
    container.innerHTML = "<p class='panel-message'>Загружаем треки альбома...</p>";

    try {
        const res = await fetch(`/api/album/${encodeURIComponent(browseId)}?title=${encodeURIComponent(title || "")}&artist=${encodeURIComponent(artist || "")}`);
        if (!res.ok) throw new Error("Album load failed");
        const alb = await res.json();
        if (view !== viewRequestId) return;
        document.getElementById("drawer-title").textContent = `${alb.title} — ${alb.artist}${alb.year ? ` (${alb.year})` : ""}`;
        renderTrackRowsInto(container, alb.tracks || [], false, "album");
    } catch {
        if (view !== viewRequestId) return;
        container.innerHTML = "<p class='panel-message error'>Ошибка загрузки альбома</p>";
    }
}

const searchInput = document.getElementById("search-input");
const clearSearchBtn = document.getElementById("clear-search-btn");

const recentPanel = document.getElementById("recent-searches");
const recentList = document.getElementById("recent-list");
let historyWrites = Promise.resolve();
let historyRevision = 0;
let pendingQuery = "";
let historyTimer;

let hintSession = null;
let recentQueries = [];
const hintKey = value => String(value || "").normalize("NFKC").toLowerCase()
    .replace(/ё/g, "е").replace(/[^\p{L}\p{N}]+/gu, "");

function hintScore(value, query) {
    const text = hintKey(value);
    if (text === query) return 5;
    if (text.startsWith(query)) return 4;
    if (text.includes(query)) return 3;
    // Allow one typo or a swapped pair in a prefix.
    if (query.length < 4) return 0;
    let i = 0;
    while (i < query.length && text[i] === query[i]) i++;
    if (i === 0 && text[1] !== query[0]) return 0;
    const rest = query.slice(i + 1);
    return text.startsWith(rest, i + 1) || text.startsWith(rest, i)
        || text.startsWith(query.slice(i), i + 1)
        || (query[i] === text[i + 1] && query[i + 1] === text[i]
            && text.startsWith(query.slice(i + 2), i + 2)) ? 2 : 0;
}

function renderHints(session) {
    if (!session || session !== hintSession || session.q !== searchInput.value.trim()
        || document.activeElement !== searchInput) return;
    const query = hintKey(session.q);
    const matches = new Map();
    function add(label, detail, value, score) {
        if (!score || !label || value.length > searchInput.maxLength) return;
        const id = hintKey(value);
        if (!matches.has(id) || matches.get(id).score < score)
            matches.set(id, {label, detail, value, score});
    }
    const {artists = [], tracks = []} = session.data;
    for (const [i, name] of session.spellings.entries()) add(name, "Артист", name, 7 - i);
    for (const {name} of artists) add(name, "Артист", name, hintScore(name, query) || 1);
    for (const {artist, title} of [...tracks, ...queue, ...session.likes]) {
        if (!title || !artist) continue;
        add(artist, "Артист", artist, hintScore(artist, query));
        const score = Math.max(hintScore(title, query), hintScore(artist + title, query),
            hintScore(title + artist, query), hintScore(artist, query) - 2);
        add(title, artist, artist + " " + title, score);
    }
    for (const item of recentQueries) {
        if (hintKey(item) !== query) add(item, "Из истории", item, hintScore(item, query));
    }
    const items = [...matches.values()].sort((a,b) => b.score - a.score).slice(0, 6);
    recentList.replaceChildren();
    for (const {label, detail, value} of items) {
        const button = document.createElement("button");
        button.className = "search-hint";
        button.type = "button";
        button.title = value;
        const name = document.createElement("span");
        const meta = document.createElement("small");
        name.textContent = label;
        meta.textContent = detail;
        button.append(name, meta);
        button.onclick = () => {
            searchInput.value = value;
            searchInput.focus();
            executeSearch(value);
        };
        recentList.append(button);
    }
    recentPanel.querySelector("strong").textContent = "Возможно, вы искали";
    document.getElementById("clear-recent").classList.add("hidden");
    recentPanel.setAttribute("aria-label", "Подсказки поиска");
    recentPanel.classList.toggle("hidden", !items.length);
    recentList.scrollTop = 0;
}

let hintLibrary;
function startHints(q) {
    if (!hintKey(q) || /^https?:/i.test(q)) return;
    const session = hintSession = {q, data: {}, likes: [], spellings: []};
    renderHints(session);
    if (q.length >= 2) {
        session.timer = setTimeout(async () => {
            if (session !== hintSession) return;
            try {
                const data = await requestJson("/api/search/hints?" + new URLSearchParams({q}));
                if (session !== hintSession) return;
                session.spellings = data.artists || [];
                renderHints(session);
            } catch { /* Catalogue and library suggestions remain available. */ }
        }, 65);
    }
    hintLibrary ??= requestJson("/api/likes").then(data => (data.tracks || []).map(({title, artist}) => ({title, artist})))
        .catch(() => { hintLibrary = null; return []; });
    hintLibrary.then(likes => {
        session.likes = likes;
        renderHints(session);
    });
}

function hideRecent() {
    clearTimeout(hintSession?.timer);
    hintSession = null;
    historyRevision++;
    recentPanel.classList.add("hidden");
}

function updateRecent(action, query = "") {
    const profile = document.body.dataset.profile;
    if (!profile) return;
    const revision = ++historyRevision;
    historyWrites = historyWrites.then(async () => {
        const items = await requestJson("/api/search-history", {
            method: "POST",
            headers: {"Content-Type": "application/json", "X-Melora-Profile": profile},
            body: JSON.stringify({action, query})
        });
        if (profile === document.body.dataset.profile) {
            recentQueries = items;
            renderHints(hintSession);
        }
        if (revision !== historyRevision || profile !== document.body.dataset.profile || action === "save") return;
        recentPanel.querySelector("strong").textContent = "История поиска";
        recentPanel.setAttribute("aria-label", "История поиска");
        document.getElementById("clear-recent").classList.remove("hidden");
        recentList.replaceChildren();
        for (const item of items) {
            const row = document.createElement("div");
            row.className = "recent-row";
            const repeat = document.createElement("button");
            repeat.type = "button";
            repeat.textContent = repeat.title = item;
            repeat.onclick = () => {
                searchInput.value = item;
                clearSearchBtn.classList.remove("hidden");
                executeSearch(item);
            };
            const remove = document.createElement("button");
            remove.type = "button";
            remove.textContent = "✕";
            remove.setAttribute("aria-label", "Удалить из истории: " + item);
            remove.onclick = () => updateRecent("remove", item);
            row.append(repeat, remove);
            recentList.append(row);
        }
        recentPanel.classList.toggle("hidden", !items.length);
        if (action === "list") recentList.scrollTop = 0;
    }).catch(() => {
        if (revision === historyRevision) hideRecent();
    });
}

function commitTypedQuery() {
    if (pendingQuery) updateRecent("save", pendingQuery);
    pendingQuery = "";
    clearTimeout(historyTimer);
}

function showRecent() {
    if (!searchInput.value.trim() && recentPanel.classList.contains("hidden")) updateRecent("list");
}
searchInput.addEventListener("focus", showRecent);
searchInput.addEventListener("click", showRecent);
on("clear-recent", "click", () => updateRecent("clear"));
document.addEventListener("click", event => {
    if (event.target.closest("#drawer-panel .track-item, #artists-row .artist-pill-card")) commitTypedQuery();
}, true);
for (const eventName of ["pointerdown", "focusin"]) {
    document.addEventListener(eventName, event => {
        if (!event.target.closest(".dock-search-zone")) hideRecent();
    });
}
document.addEventListener("keydown", event => {
    if (recentPanel.classList.contains("hidden")) return;
    if (event.key === "Enter" && event.target.matches(".search-hint")) {
        event.preventDefault();
        event.stopImmediatePropagation();
        event.target.click();
        return;
    }
    if (event.key === "Escape") {
        event.stopImmediatePropagation();
        searchInput.focus();
        hideRecent();
    } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        event.stopImmediatePropagation();
        const choices = [searchInput, ...recentList.querySelectorAll(".recent-row button:first-child, .search-hint")];
        const index = Math.max(0, choices.indexOf(document.activeElement));
        const step = event.key === "ArrowDown" ? 1 : -1;
        choices[(index + step + choices.length) % choices.length].focus();
    }
}, true);

function cancelSearch(keepHints = false) {
    if (!keepHints) hideRecent();
    pendingQuery = "";
    clearTimeout(historyTimer);
    clearTimeout(searchTimer);
    searchAbortController?.abort();
}

async function requestJson(url, options) {
    const response = await fetch(url, options);
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    return response.json();
}

async function executeSearch(q, resetHistory = true, typed = false) {
    cancelSearch(typed);
    const hints = typed ? hintSession : null;
    searchAbortController = new AbortController();
    if (typed) {
        pendingQuery = q;
        historyTimer = setTimeout(commitTypedQuery, 1200);
    } else if (resetHistory) {
        updateRecent("save", q);
    }

    if (resetHistory) viewHistory = [];
    currentMode = "search";
    lastSearchQuery = q;
    setActiveNav("nav-search");
    const view = openDrawer(`Поиск: «${q}»`, { isArtistProfile: false });
    syncSearchExitButtons();

    const container = document.getElementById("tracks-container");
    container.innerHTML = "<p class='panel-message'>Ищем...</p>";

    const options = {signal: searchAbortController.signal};
    const params = new URLSearchParams({q});
    const direct = /^https:\/\/(?:www\.|m\.)?soundcloud\.com\//i.test(q);
    const results = {catalog: null, soundcloud: null};
    let renderedTracks = "";
    let renderedArtists = "";
    const key = value => String(value || "").normalize("NFKC").toLowerCase().replace(/[^\p{L}\p{N}]+/gu, "");
    function combine(items, identity) {
        const seen = new Set();
        return items.filter(item => {
            const id = identity(item);
            if (seen.has(id)) return false;
            seen.add(id);
            return true;
        });
    }

    function render() {
        if (view !== viewRequestId || options.signal.aborted) return;
        const entries = Object.values(results);
        const pending = entries.includes(null);
        const available = entries.filter(Boolean);
        rememberSearchStreams(results.soundcloud?.tracks || []);
        if (!pending && !available.length) {
            container.textContent = "Поиск временно недоступен";
            return;
        }
        const data = {
            tracks: combine(available.flatMap(item => item.tracks || []), track => key(track.artist) + ":" + key(track.title)),
            artists: combine(available.flatMap(item => item.artists || []), artist => key(artist.name))
        };
        const artistsBlock = document.getElementById("artists-block");
        const artistsRow = document.getElementById("artists-row");
        if (hints) {
            hints.data = data;
            renderHints(hints);
        }
        const matched = key(results.catalog?.matched_artist);
        const exactTitle = data.tracks.some(track => key(track.title) === key(q));
        if (matched && !direct && data.artists.some(a => key(a.name) === matched)) {
            data.artists = data.artists.filter(a => key(a.name) === matched);
            data.tracks.sort((a,b) => Number(key(b.artist) === matched) - Number(key(a.artist) === matched));
        } else if (exactTitle && !direct) {
            data.tracks.sort((a, b) => Number(key(b.title) === key(q)) - Number(key(a.title) === key(q)));
            data.artists = data.artists.filter(artist => key(artist.name) === key(q)).slice(0, 2);
        }
        const artistIds = JSON.stringify(data.artists.map(artist => [artist.browse_id, artist.name]));
        if (artistIds !== renderedArtists) {
            renderedArtists = artistIds;
            artistsBlock.classList.toggle("hidden", !data.artists.length);
            artistsRow.innerHTML = data.artists.map(a => `
                <button type="button" class="artist-pill-card" data-bid="${esc(a.browse_id || '')}" data-name="${esc(a.name)}">
                    <img loading="lazy" decoding="async" src="${esc(a.thumbnail || placeholderCover)}" alt="">
                    <span>${esc(a.name)}</span>
                </button>
            `).join("");
            artistsRow.querySelectorAll(".artist-pill-card").forEach(card => {
                card.onclick = () => openArtistCard(card.dataset.bid, card.dataset.name, true);
            });
        }

        const trackIds = JSON.stringify(data.tracks.map(track => track.video_id));
        if (data.tracks.length && trackIds !== renderedTracks) {
            renderedTracks = trackIds;
            renderTrackRowsInto(container, data.tracks, false, "search");
        } else if (!data.tracks.length) {
            container.textContent = pending ? "Ищем…" : "Песни не найдены";
        }
    }

    async function load(type, path) {
        try {
            results[type] = await requestJson(`${path}?${params}`, options);
        } catch {
            results[type] = false;
        }
        render();
    }

    if (direct) results.catalog = false;
    const catalog = direct ? Promise.resolve() : load("catalog", "/api/search");
    if (typed && !direct) await new Promise(resolve => setTimeout(resolve, 220));
    if (options.signal.aborted) return;
    await Promise.all([catalog, load("soundcloud", "/api/soundcloud/search")]);
}

if (searchInput) {
    searchInput.addEventListener("input", (e) => {
        const q = e.target.value.trim();
        if (clearSearchBtn) clearSearchBtn.classList.toggle("hidden", !q);
        cancelSearch();

        if (!q) {
            closeSearch();
            showRecent();
            return;
        }
        currentMode = "search";
        syncSearchExitButtons();
        startHints(q);
        searchTimer = setTimeout(() => executeSearch(q, true, true), 350);
    });

    searchInput.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
            e.preventDefault();
            clearTimeout(searchTimer);
            const q = searchInput.value.trim();
            if (q) executeSearch(q, true);
        }
    });
}

on("search-btn-ico", "click", () => {
    const q = searchInput.value.trim();
    if (q) executeSearch(q, true);
    else searchInput.focus();
});


on("clear-search-btn", "click", closeSearch);

function openCurrentTrackArtist() {
    if (!currentTrack || !currentTrack.artist || currentTrack.artist === "Melora") return;
    const name = currentTrack.artist_id ? currentTrack.artist : currentTrack.artist.split(",")[0].trim();
    openArtistCard(currentTrack.artist_id || "", name, false);
}
on("center-artist", "click", openCurrentTrackArtist);
on("dock-artist", "click", openCurrentTrackArtist);

const pendingLikes = new Set();

async function toggleLikeTrack(track) {
    if (!track || pendingLikes.has(track.video_id)) return false;
    pendingLikes.add(track.video_id);
    document.dispatchEvent(new Event("melora-like-change"));
    try {
        const data = await requestJson("/api/likes/toggle", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(track)
        });
        hintLibrary = null;
        track.liked = data.liked;
        if (savedWave) {
            savedWave.refresh = true;
            for (const item of savedWave.tracks) {
                if (item.video_id === track.video_id) item.liked = data.liked;
            }
        }
        for (const item of queue) {
            if (item.video_id === track.video_id) item.liked = data.liked;
        }
        window.meloraLikeSignal?.(track.video_id, data.liked);
        for (const t of wavePast) if (t.video_id === track.video_id) t.liked = data.liked;
        if (currentTrack?.video_id === track.video_id) currentTrack.liked = data.liked;
        updateAllPlayerUI();
        for (const row of document.querySelectorAll(".track-item")) {
            if (row.dataset.vid !== track.video_id) continue;
            const button = row.querySelector("[data-like-idx]");
            button.classList.toggle("liked", data.liked);
            button.innerHTML = data.liked ? SVG.heartFill : SVG.heart;
        }
        if (queueOrigin === "likes") {
            if (!data.liked) await removeQueuedTrack(track);
            else if (!queue.some(item => item.video_id === track.video_id)) {
                queue.push(track);
                if (shuffleSession) shuffleSession = {};
                refreshQueueView();
            }
        }
        if (currentMode === "likes" && !document.getElementById("drawer-panel").classList.contains("hidden")) {
            openLikesDrawer();
        }
        moodSession?.setLike(track.video_id, data.liked);
        if (queueOrigin === "wave" && !pendingMode) {
            clearTimeout(likeRefreshTimer);
            likeRefreshTimer = setTimeout(refreshWaveAfterLike, 650);
        }
        showHud(data.liked ? "Добавлено в Любимое" : "Убрано из Любимого");
        return true;
    } catch {
        showHud("Не удалось изменить Любимое");
        return false;
    } finally {
        pendingLikes.delete(track.video_id);
        document.dispatchEvent(new Event("melora-like-change"));
    }
}

on("like-btn", "click", () => toggleLikeTrack(currentTrack));
on("dock-like-btn", "click", () => toggleLikeTrack(currentTrack));

function openLibrary(mode, title, options) {
    cancelSearch();
    searchInput.value = "";
    clearSearchBtn.classList.add("hidden");
    lastSearchQuery = "";
    viewHistory = [];
    currentMode = mode;
    setActiveNav(`nav-${mode}`);
    const view = openDrawer(title, options);
    document.getElementById("tracks-container").textContent = "Загрузка…";
    return view;
}

const likesPlayAll = document.getElementById("likes-play-all");
const shuffleButton = document.getElementById("library-shuffle");

function showLibraryTracks(view, tracks, origin) {
    const isPlaylist = origin === "playlist";
    renderTrackRowsInto(document.getElementById("tracks-container"), tracks, isPlaylist, origin);
    function start(shuffle) {
        if (view !== viewRequestId || !tracks.length) return;
        leaveWave();
        shuffleSession = shuffle && origin !== "mood" ? {} : null;
        queue = shuffle ? shuffledTracks(tracks, currentTrack) : tracks.slice();
        queueOrigin = origin;
        if (origin === "mood") moodSession?.sync();
        playAt(0);
        if (shuffle) showHud("Случайный порядок");
    }
    likesPlayAll.disabled = !tracks.length;
    likesPlayAll.classList.remove("hidden");
    likesPlayAll.onclick = () => start(false);
    shuffleButton.disabled = tracks.length < 2;
    shuffleButton.classList.remove("hidden");
    shuffleButton.onclick = () => start(true);
}

async function openLikesDrawer() {
    const view = openLibrary("likes", "Любимое");
    try {
        const data = await requestJson("/api/likes");
        if (view !== viewRequestId) return;
        showLibraryTracks(view, data.tracks, "likes");
    } catch {
        if (view === viewRequestId) document.getElementById("tracks-container").textContent = "Не удалось загрузить Любимое";
    }
}

async function openPlaylistsDrawer() {
    const view = openLibrary("playlists", "Плейлисты", { showPlChips: true });
    const chips = document.getElementById("playlists-chips");
    const container = document.getElementById("tracks-container");
    chips.replaceChildren();
    try {
        const data = await requestJson("/api/playlists");
        if (view !== viewRequestId) return;
        if (!data.playlists.length) {
            activePlaylistId = null;
            container.textContent = "Плейлистов пока нет";
            return;
        }
        chips.innerHTML = data.playlists.map(p => `
            <button class="pl-chip" data-id="${p.id}" data-name="${esc(p.name)}">
                ${esc(p.name)} (${p.track_count})
            </button>
        `).join("");
        chips.querySelectorAll(".pl-chip").forEach(btn => {
            btn.onclick = () => loadPlaylistTracks(Number(btn.dataset.id), btn.dataset.name);
        });
        const target = data.playlists.find(p => p.id === activePlaylistId) || data.playlists[0];
        await loadPlaylistTracks(target.id, target.name);
    } catch {
        if (view === viewRequestId) container.textContent = "Не удалось загрузить плейлисты";
    }
}

async function loadPlaylistTracks(plId, plName) {
    const view = ++viewRequestId;
    likesPlayAll.classList.add("hidden");
    shuffleButton.classList.add("hidden");
    const container = document.getElementById("tracks-container");
    activePlaylistId = plId;
    document.getElementById("drawer-title").textContent = `Плейлист: ${plName}`;
    document.getElementById("drawer-delete-pl-btn").classList.remove("hidden");
    document.querySelectorAll(".pl-chip").forEach(c => c.classList.toggle("active", Number(c.dataset.id) === plId));
    container.textContent = "Загрузка…";
    try {
        const data = await requestJson(`/api/playlists/${plId}/tracks`);
        if (view === viewRequestId) showLibraryTracks(view, data.tracks, "playlist");
    } catch {
        if (view === viewRequestId) container.textContent = "Не удалось загрузить треки плейлиста";
    }
}

async function createPlaylist(placeholder) {
    const name = await showCustomDialog({ title: "Новый плейлист", placeholder, isPrompt: true });
    if (!name) return null;
    try {
        return await requestJson("/api/playlists", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ name })
        });
    } catch {
        showHud("Не удалось создать плейлист");
        return null;
    }
}

on("drawer-create-pl-btn", "click", async () => {
    const view = viewRequestId;
    const created = await createPlaylist("Например: Ночной вайб");
    if (created && view === viewRequestId) {
        activePlaylistId = created.id;
        openPlaylistsDrawer();
    }
});

on("drawer-delete-pl-btn", "click", async () => {
    const id = activePlaylistId;
    const view = viewRequestId;
    if (!id) return;
    const ok = await showCustomDialog({ title: "Удалить плейлист?", text: "Все треки из этого плейлиста будут убраны." });
    if (!ok) return;
    try {
        await requestJson(`/api/playlists/${id}`, { method: "DELETE" });
        if (view === viewRequestId) {
            activePlaylistId = null;
            openPlaylistsDrawer();
        }
    } catch {
        showHud("Не удалось удалить плейлист");
    }
});

async function removeTrackFromPl(videoId) {
    if (!activePlaylistId) return;
    const view = viewRequestId;
    try {
        await requestJson(`/api/playlists/${activePlaylistId}/tracks/${encodeURIComponent(videoId)}`, { method: "DELETE" });
        if (view === viewRequestId) openPlaylistsDrawer();
    } catch {
        showHud("Не удалось убрать трек");
    }
}

async function openAddModalWithTrack(track) {
    if (!track) return;
    trackForPlaylist = track;
    try {
        const data = await requestJson("/api/playlists");
        if (trackForPlaylist !== track) return;
        const list = document.getElementById("modal-pl-list");
        list.innerHTML = data.playlists.map(p =>
            `<button class="modal-pl-item" data-id="${p.id}">${esc(p.name)}</button>`
        ).join("");
        if (!data.playlists.length) list.textContent = "Плейлистов пока нет";
        list.querySelectorAll("button").forEach(button => {
            button.onclick = () => confirmAddPl(Number(button.dataset.id), track);
        });
        document.getElementById("playlist-modal").classList.remove("hidden");
    } catch {
        showHud("Не удалось загрузить плейлисты");
    }
}

on("add-pl-btn", "click", () => openAddModalWithTrack(currentTrack));

async function confirmAddPl(plId, track) {
    try {
        await requestJson(`/api/playlists/${plId}/tracks`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(track)
        });
        if (trackForPlaylist === track) closeAddModal();
        if (currentMode === "playlists" && !document.getElementById("drawer-panel").classList.contains("hidden")) {
            openPlaylistsDrawer();
        }
        showHud("Трек в плейлисте");
    } catch {
        showHud("Не удалось добавить трек");
    }
}

on("modal-new-pl-btn", "click", async () => {
    const track = trackForPlaylist;
    closeAddModal();
    const created = await createPlaylist("Введите название");
    if (created && track) await confirmAddPl(created.id, track);
});

function closeAddModal() {
    trackForPlaylist = null;
    document.getElementById("playlist-modal").classList.add("hidden");
}

on("modal-close-btn", "click", closeAddModal);

function setActiveNav(id) {
    document.querySelectorAll(".pill-btn").forEach(b => b.classList.toggle("active", b.id === id));
}

on("nav-wave", "click", () => {
    // Opening the player is navigation. Only the explicit return controls
    // should restore a saved wave while a library mix is playing.
    if (currentTrack && (queueOrigin === "likes" || queueOrigin === "mood")) {
        clearSearchView();
        searchInput.blur();
        setActiveNav("nav-wave");
        return;
    }
    // Opening the player from search must not restore or restart another queue.
    if (queueOrigin === "search" || currentMode === "search" || searchInput.value.trim()) {
        minimizeDrawerToPlayer();
        searchInput.blur();
        setActiveNav("nav-wave");
        return;
    }
    returnToWave();
});
on("return-wave-btn", "click", returnToWave);
on("brand-wave-btn", "click", () => minimizeDrawerToPlayer());

on("refresh-wave-btn", "click", () => {
    clearSearchView();
    if (waveMode === "track" || pendingMode === "track" || queueOrigin === "search") {
        resumePersonalWave();
        return;
    }
    loadWave(true, true, waveMode, null);
});
on("nav-likes", "click", openLikesDrawer);
on("nav-playlists", "click", openPlaylistsDrawer);

// The queue and its two information tabs belong to the cover drawer.
const queuePanel = document.querySelector(".rail");
document.getElementById("standard-view").prepend(queuePanel);
function toggleQueue() {
    if (queueVisible) {
        minimizeDrawerToPlayer();
    } else {
        cancelSearch();
        setActiveNav("nav-queue");
        currentMode = "queue";
        viewHistory = [];
        openDrawer("Текущая очередь", { isArtistProfile: false });
        queueVisible = true;
        queuePanel.querySelector('[data-panel="upcoming"]').click();
        refreshQueueView();
    }
}

on("dock-cover-btn", "click", toggleQueue);
on("hero-cover-btn", "click", toggleQueue);

function handleGlobalMediaCommand(cmd) {
    if (document.body.dataset.session !== "signed-in") return;
    const now = Date.now();
    const action = ["toggle", "play", "pause"].includes(cmd) ? "playback" : cmd;
    if (action === lastMediaAction && now - lastMediaHotkeyAt < 500) return;
    lastMediaHotkeyAt = now;
    lastMediaAction = action;

    if (cmd === "toggle" || (cmd === "play" && !playbackWanted)) togglePlay();
    else if (cmd === "pause") pauseAudio();
    else if (cmd === "next") userNext();
    else if (cmd === "prev") prevTrack(true);
    else if (cmd === "stop") {
        pauseAudio();
        if (Number.isFinite(audio.duration)) audio.currentTime = 0;
    }
}

async function pollMediaCommands() {
    try {
        if (document.body.dataset.session !== "signed-in") return;
        const res = await fetch("/api/media-poll");
        if (!res.ok) return;
        const data = await res.json();
        if (lastPolledSeq === -1) {
            lastPolledSeq = data.seq;
        } else if (data.seq !== lastPolledSeq) {
            lastPolledSeq = data.seq;
            if (data.action) handleGlobalMediaCommand(data.action);
        }
    } catch {}
    finally { setTimeout(pollMediaCommands, 300); }
}

document.addEventListener("keydown", (e) => {
    if (document.body.dataset.session !== "signed-in" || document.getElementById("account-dialog").open) return;
    if (e.repeat && !(e.code === "ArrowUp" || e.code === "ArrowDown")) return;
    if (e.code === "MediaPlayPause") { e.preventDefault(); return handleGlobalMediaCommand("toggle"); }
    if (e.code === "MediaTrackNext") { e.preventDefault(); return handleGlobalMediaCommand("next"); }
    if (e.code === "MediaTrackPrevious") { e.preventDefault(); return handleGlobalMediaCommand("prev"); }

    const isTyping = document.activeElement === searchInput || document.activeElement === document.getElementById("dialog-input");

    if (e.key === "Escape") {
        if (!document.getElementById("playlist-modal").classList.contains("hidden")) {
            closeAddModal();
            return;
        }
        if (document.activeElement === searchInput) searchInput.blur();
        minimizeDrawerToPlayer();
        closeAddModal();
        return;
    }

    if ((e.ctrlKey && e.code === "KeyK") || (!isTyping && e.key === "/")) {
        e.preventDefault();
        searchInput.focus();
        return;
    }

    if (isTyping || e.ctrlKey || e.altKey || e.metaKey ||
        !document.getElementById("playlist-modal").classList.contains("hidden") ||
        !document.getElementById("custom-dialog").classList.contains("hidden") ||
        e.target.matches("input, textarea, [contenteditable]") ||
        (e.code === "Space" && e.target.matches("button"))) return;

    if (e.code === "Space") {
        e.preventDefault();
        togglePlay();
    } else if (e.code === "ArrowRight") {
        e.preventDefault();
        userNext();
    } else if (e.code === "ArrowLeft") {
        e.preventDefault();
        prevTrack();
    } else if (e.code === "ArrowUp") {
        e.preventDefault();
        applyVolume(volumeLevel + 0.05);
        showHud(`Громкость: ${Math.round(volumeLevel * 100)}%`);
    } else if (e.code === "ArrowDown") {
        e.preventDefault();
        applyVolume(volumeLevel - 0.05);
        showHud(`Громкость: ${Math.round(volumeLevel * 100)}%`);
    } else if (e.code === "KeyL") {
        toggleLikeTrack(currentTrack);
    } else if (e.code === "KeyD") {
        if (currentTrack) dislikeTrack(currentTrack);
    } else if (e.code === "KeyM") {
        applyVolume(volumeLevel > 0 ? 0 : unmutedVolume);
        showHud(volumeLevel === 0 ? "Звук выключен" : `Громкость: ${Math.round(volumeLevel * 100)}%`);
    }
});

function bindMediaControls() {
    if (!navigator.mediaSession) return;
    for (const action of ["seekbackward","seekforward"]) {
        try { navigator.mediaSession.setActionHandler(action, null); } catch {}
    }
    for (const [action, command] of Object.entries({play:"play",pause:"pause",previoustrack:"prev",nexttrack:"next",stop:"stop"})) {
        try { navigator.mediaSession.setActionHandler(action, () => handleGlobalMediaCommand(command)); }
        catch { /* Optional action unsupported by this webview. */ }
    }
}
bindMediaControls();
document.addEventListener("visibilitychange", bindMediaControls);

function renderRail() {
    if (document.hidden || !queueVisible) return;
    const list = document.getElementById("upcoming");
    const info = document.getElementById("metadata");
    const start = Math.max(0, currentIndex);
    const tracks = queue.slice(start, start + (isRadio() ? RADIO_LIMIT : 24));
    const first = tracks[0]?.video_id || "";
    const scroll = list.dataset.first === first ? list.scrollTop : 0;
    const streamId = alternateStreamId || currentTrack?.video_id || "";
    const signature = JSON.stringify([start, queueOrigin, streamId, nativeLookup, tracks.map(t=>[t.video_id, Boolean(t.liked), t.thumbnail])]);
    if (signature === list.dataset.signature) return;
    list.dataset.signature = signature;
    list.dataset.first = first;
    info.replaceChildren();
    if (!currentTrack) {
        list.textContent = "Выбери трек для воспроизведения";
        info.textContent = "Трек ещё не выбран";
        return;
    }
    // Reuse the elements that move up by one song, including their decoded images.
    const available = new Map();
    for (const child of list.children) {
        const key = child.dataset.key;
        if (!available.has(key)) available.set(key, []);
        available.get(key).push(child);
    }
    if (!list.childElementCount) list.replaceChildren();
    for (const [index, track] of tracks.entries()) {
        const key = JSON.stringify([track.video_id, track.thumbnail, track.title, track.artist, track.duration,
            Boolean(track.liked), index === 0, index ? null : streamId]);
        const reused = available.get(key)?.shift();
        if (reused) {
            reused.onclick = () => index ? chooseQueuedTrack(start + index) : togglePlay();
            if (list.children[index] !== reused) list.insertBefore(reused, list.children[index] || null);
            continue;
        }
        const row = document.createElement("button");
        row.dataset.key = key;
        row.className = "up-row";
        row.innerHTML = '<img alt="" loading="lazy"><span><strong></strong><small></small></span><span class="up-heart" role="img"></span><time></time>';
        const image = row.querySelector("img");
        setThumbnail(image, track.thumbnail);
        row.querySelector("strong").textContent = track.title;
        row.querySelector("small").textContent = track.artist;
        if ((index ? track.video_id : streamId)?.startsWith("sc_track_")) {
            const badge = document.createElement("b");
            badge.textContent = "SC";
            badge.className = "sc-mark";
            badge.title = "SoundCloud";
            badge.setAttribute("aria-label", "SoundCloud");
            row.querySelector("small").prepend(badge);
        }
        const heart = row.querySelector(".up-heart");
        heart.title = track.liked ? "В любимом" : "Нет в любимом";
        heart.setAttribute("aria-label", heart.title);
        heart.innerHTML = track.liked ? SVG.heartFill : SVG.heart;
        if (index) row.querySelector("time").textContent = track.duration || "";
        else {
            row.setAttribute("aria-current", "true");
            row.querySelector("time").innerHTML = "<i></i><i></i><i></i><i></i>";
        }
        row.onclick = () => index ? chooseQueuedTrack(start + index) : togglePlay();
        list.insertBefore(row, list.children[index] || null);
    }
    while (list.childElementCount > tracks.length) list.lastElementChild.remove();
    list.scrollTop = scroll;
    const source = {mood:"По настроению",wave:"Моя волна",likes:"Любимое",playlist:"Плейлист",artist:"Артист",album:"Альбом",search:"Поиск"};
    for (const [key,value] of [["Название",currentTrack.title],["Исполнитель",currentTrack.artist],["Длительность",currentTrack.duration],["Воспроизведение",source[queueOrigin]],["Источник",streamId.startsWith("sc_track_") ? "SoundCloud" : (nativeLookup || alternateStreamId ? "" : currentTrack.source)]]) {
        if (!value) continue;
        const label = document.createElement("small");
        label.textContent = key;
        const content = document.createElement("p");
        content.textContent = value;
        info.append(label,content);
    }
    const analysisLabel = document.createElement("small");
    analysisLabel.textContent = "Звучание · Musicnn";
    const note = document.createElement("p");
    note.id = "sound-note";
    info.append(analysisLabel,note);
    window.meloraSoundInfo?.();
    if (currentTrack.video_id?.startsWith("q:")) {
        const button = document.createElement("button");
        button.className = "mini-icy-btn";
        button.id = "change-source";
        button.textContent = "Сменить источник";
        button.onclick = async () => {
            if (!playbackWanted || audio.paused || buffering || playbackLookup) {
                showHud("Сначала включи трек");
                return;
            }
            const request = playRequestId;
            button.disabled = true;
            button.textContent = "Ищем другую запись…";
            try {
                const result = await requestJson("/api/stream/change", {
                    method:"POST", headers:{"Content-Type":"application/json"},
                    body:JSON.stringify(currentTrack), signal:AbortSignal.timeout(16000)
                });
                if (request !== playRequestId || !playbackWanted || audio.paused || playbackLookup) return;
                if (!result.changed) {
                    showHud("Другой подходящей записи пока нет");
                    return;
                }
                alternateStreamId = "";
                recoveryAttempts = 0;
                startAudio(audio.currentTime, true);
            } catch {
                if (request === playRequestId) showHud("Не удалось сменить источник");
            } finally {
                button.disabled = false;
                button.textContent = "Сменить источник";
            }
        };
        info.append(button);
    }
}

for (const tab of document.querySelectorAll(".rail-tabs button")) {
    tab.onclick = () => {
        for (const item of document.querySelectorAll(".rail-tabs button")) {
            item.setAttribute("aria-pressed", String(item === tab));
            document.getElementById(item.dataset.panel).classList.toggle("hidden", item !== tab);
        }
    };
}
on("resume-wave","click",returnToWave);
on("nav-search","click",()=>{searchInput.focus(); searchInput.select();});
on("nav-queue","click",()=>{
    if (!queueVisible) minimizeDrawerToPlayer();
    toggleQueue();
});
on("nav-artists","click",async ()=>{
    const view = openLibrary("artists", "Артисты из любимого");
    const container = document.getElementById("tracks-container");
    try {
        const data = await requestJson("/api/likes");
        if (view !== viewRequestId) return;
        const names = new Map(data.tracks.map(t=>[t.artist.toLowerCase(), t]));
        container.replaceChildren();
        const grid = document.createElement("div");
        grid.className = "artist-index";
        for (const t of [...names.values()].sort((a,b)=>a.artist.localeCompare(b.artist,"ru"))) {
            const button = document.createElement("button");
            button.textContent = t.artist;
            button.onclick = ()=>openArtistCard(t.artist_id || "", t.artist);
            grid.append(button);
        }
        if (names.size) container.append(grid);
        else container.textContent = "Здесь появятся исполнители понравившихся песен.";
    } catch {
        if (view === viewRequestId) container.textContent = "Не удалось загрузить артистов";
    }
});
const deckButton = document.getElementById("nav-deck");
function setDeckStyle(vinyl) {
    document.getElementById("hero-cover-btn").classList.toggle("stack", !vinyl);
    deckButton.setAttribute("aria-pressed", String(vinyl));
    deckButton.title = vinyl ? "Показать обложку" : "Показать пластинку";
    deckButton.querySelector("span").textContent = vinyl ? "Обложка" : "Пластинка";
}
try { setDeckStyle(localStorage.getItem("melora-deck") === "vinyl"); } catch { setDeckStyle(false); }
deckButton.onclick = ()=>{
    const vinyl = deckButton.getAttribute("aria-pressed") !== "true";
    setDeckStyle(vinyl);
    try { localStorage.setItem("melora-deck", vinyl ? "vinyl" : "stack"); } catch {}
};
on("track-wave", "click", async () => {
    if (!currentTrack || pendingMode === "track") return;
    const {video_id, artist, title} = currentTrack;
    clearSearchView();
    if (queueOrigin === "wave" && waveMode === "track") {
        resumePersonalWave();
        return;
    }
    showHud("Подбираем похожие треки…");
    const changed = await loadWave(false, true, "track", {video_id, artist, title});
    if (!changed) return;
    if (repeatOne) {
        repeatOne = false;
        document.getElementById("loop-one").setAttribute("aria-pressed", "false");
    }
    document.querySelector('[data-panel="upcoming"]')?.click();
    document.getElementById("upcoming").scrollTop = 0;
    showHud("Волна по треку · «" + title + "» · Подборка в «Далее»");
});
on("loop-one","click",event=>{
    repeatOne = !repeatOne;
    event.currentTarget.setAttribute("aria-pressed", String(repeatOne));
    showHud(repeatOne ? "Повтор трека включён" : "Повтор выключен");
});
on("mix-tail","click",()=>{
    const tail = queue.slice(currentIndex + 1);
    if (tail.length < 2) return showHud("Для перемешивания нужно ещё два трека");
    let mixed;
    if (isRadio()) {
        // Preserve the favorite slots while shuffling songs within each group.
        const liked = shuffledTracks(tail.filter(t => t.liked), tail[0]).reverse();
        const other = shuffledTracks(tail.filter(t => !t.liked), tail[0]).reverse();
        mixed = tail.map(t => t.liked ? liked.pop() : other.pop());
    } else {
        mixed = shuffledTracks(tail, tail[0]);
    }
    queue = [...queue.slice(0,currentIndex+1), ...mixed];
    refreshQueueView();
    prefetchQueueWindow(currentIndex);
    showHud("Следующие треки перемешаны");
});
for (let i=0; i<52; i++) {
    const bar=document.createElement("i");
    bar.style.setProperty("--step", String(i * 100 / 52));
    bar.style.height = (4 + Math.abs(Math.sin(i*3.8)*Math.cos(i*.41))*19) + "px";
    document.getElementById("visualizer").append(bar);
}


if (window.chrome?.webview) {
    const bridge = window.chrome.webview;
    const button = document.getElementById("mini-toggle");
    button.classList.remove("hidden");
    button.onclick = () => bridge.postMessage("mini");
    let opened = false;
    let last = "";
    function syncMini() {
        if (!opened || document.body.dataset.session !== "signed-in") return;
        const style = getComputedStyle(document.documentElement);
        const state = JSON.stringify({
            title: currentTrack?.title || "Выбери трек",
            artist: currentTrack?.artist || "Melora",
            cover: dockCover.src,
            trackId: currentTrack?.video_id || "",
            liked: Boolean(currentTrack?.liked),
            savingLike: pendingLikes.has(currentTrack?.video_id),
            playing: playbackWanted && !audio.ended,
            elapsed: seekControls[0][1].textContent,
            total: seekControls[0][2].textContent,
            percent: Number(seekControls[0][0].value),
            seekable: !seekControls[0][0].disabled,
            theme: document.documentElement.dataset.theme,
            colors: ["surface","text-main","text-sub","accent","on-accent","line","seek-track"]
                .map(key=>style.getPropertyValue("--"+key).trim())
        });
        if (last !== state) bridge.postMessage("state:" + state);
        last = state;
    }
    bridge.addEventListener("message", ({data}) => {
        if (data === "ready" || data === "closed") {
            opened = data === "ready";
            button.setAttribute("aria-pressed", String(opened));
            last = "";
        }
        if (data === "mini-error") showHud("Не удалось открыть мини-плеер");
        if (!opened || document.body.dataset.session !== "signed-in") return;
        if (currentTrack && data === "dislike:" + currentTrack.video_id) {
            void dislikeTrack(currentTrack);
        }
        if (currentTrack && data === "like:" + currentTrack.video_id) {
            toggleLikeTrack(currentTrack);
        }
        if (data === "toggle") togglePlay();
        if (data === "prev") prevTrack(true);
        if (data === "next") userNext();
        if (typeof data === "string" && data.startsWith("seek:")) {
            const percent = Number(data.slice(5));
            if (percent >= 0 && percent <= 100 && !seekControls[0][0].disabled && Number.isFinite(audio.duration)) {
                audio.currentTime = audio.duration * percent / 100;
                updateProgress();
            }
        }
        syncMini();
    });
    for (const event of ["play","pause","timeupdate","loadedmetadata","emptied","ended","seeked"])
        audio.addEventListener(event, syncMini);
    document.addEventListener("melora-like-change", syncMini);
    new MutationObserver(syncMini).observe(document.documentElement, {attributes:true});
    new MutationObserver(syncMini).observe(document.getElementById("center-title"), {childList:true});
}

/* Optional local transition controller. No changes to queue/recommendation/history logic. */
function transitionRms(samples){
    if(!samples.length)return 0;
    let sum=0;for(const value of samples)sum+=value*value;
    return Math.sqrt(sum/samples.length);
}
function transitionLevel(rms,previous){
    if(!Number.isFinite(rms)||rms<.025)return previous;
    const target=Math.max(.35,Math.min(1,.17/rms));
    return previous+(target-previous)*.08;
}
function transitionMix(progress){
    const t=Math.max(0,Math.min(1,progress));
    // Equal-power curves attenuated slightly in the overlap for headroom.
    const headroom=1-.12*Math.sin(Math.PI*t);
    return [Math.cos(t*Math.PI/2)*headroom,Math.sin(t*Math.PI/2)*headroom];
}
function createSmartTransition(){
    const fadeSwitch=document.getElementById("smart-fade-enabled");
    const levelSwitch=document.getElementById("smart-level-enabled");
    const seconds=document.getElementById("smart-fade-seconds");
    const display=document.getElementById("smart-fade-value");
    const status=document.getElementById("smart-fade-status");
    const clamp=v=>Math.max(0,Math.min(1,v));
    let state=null, primarySource=null, primaryAnalyser=null, primarySamples=null;
    let primaryLevel=1, timer=null, ownerProfile="", primaryTrack=null;
    let settings={fade:false,level:false,seconds:5};
    let failedRequest=-1;
    const profile=()=>document.body.dataset.profile||"";
    const key=()=> "melora-transitions-v1:"+profile();
    const shortcut=document.getElementById("fade-toggle");
    function renderSwitch(){
        shortcut.setAttribute("aria-pressed",String(settings.fade));
        shortcut.title=(settings.fade?"Выключить плавный переход ("+settings.seconds+" с)":"Включить плавный переход")+" · Длительность в профиле";
        seconds.disabled=!settings.fade;
        display.textContent=settings.seconds+" с";
    }
    shortcut.addEventListener("click",()=>{
        fadeSwitch.checked=!fadeSwitch.checked;
        writeSettings();
        showHud(settings.fade?"Плавный переход включён · "+settings.seconds+" с":"Плавный переход выключен");
    });
    function syncSettings(){
        settings={fade:false,level:false,seconds:5};
        if(profile()){
            try{
                const old=JSON.parse(localStorage.getItem(key()));
                if(old)settings={fade:old.fade===true,level:old.level===true,seconds:Math.max(2,Math.min(10,Number(old.seconds)||5))};
            }catch{}
        }
        ownerProfile=profile();fadeSwitch.checked=settings.fade;levelSwitch.checked=settings.level;
        seconds.value=settings.seconds;renderSwitch();
        cancel();schedule();
    }
    function writeSettings(){
        settings={fade:fadeSwitch.checked,level:levelSwitch.checked,seconds:Number(seconds.value)};
        renderSwitch();
        if(profile())try{localStorage.setItem(key(),JSON.stringify(settings));}catch{}
        cancel();schedule();
    }
    function apply(){
        const a=state?.primaryFactor??1;
        const mainVolume=clamp(volumeLevel*(settings.level?primaryLevel:1)*a);
        if(playbackGain)playbackGain.gain.value=mainVolume;
        else audio.volume=mainVolume;
        if(state){
            const s=clamp(volumeLevel*(settings.level?state.level:1)*state.secondaryFactor);
            if(state.gain)state.gain.gain.value=s;else state.deck.volume=s;
        }
    }
    function attachPrimary(source){primarySource=source;}
    function setupPrimaryMeter(){
        if(primaryAnalyser||!primarySource||!beatContext||beatContext.state!=="running")return;
        try{primaryAnalyser=beatContext.createAnalyser();primaryAnalyser.fftSize=2048;primarySamples=new Float32Array(2048);primarySource.connect(primaryAnalyser);}catch{primaryAnalyser=null;}
    }
    function meter(analyser,samples,level){
        if(!analyser)return level;
        try{analyser.getFloatTimeDomainData(samples);return transitionLevel(transitionRms(samples),level);}catch{return level;}
    }
    function cancel(){
        if(state){
            const old=state;state=null;
            try{old.hls?.destroy();}catch{}
            try{old.deck.pause();old.deck.removeAttribute("src");old.deck.load();}catch{}
            try{old.source?.disconnect();old.gain?.disconnect();}catch{}
        }
        apply();
        status.textContent=settings.fade?"Если следующий трек загружен и поддерживает переход, он плавно вступит в конце текущего.":"Следующий трек начнётся после окончания текущего.";
    }
    function schedule(){
        if(settings.fade||settings.level){if(timer===null)timer=setInterval(tick,100);}
        else if(timer!==null){clearInterval(timer);timer=null;}
        if(!settings.level)primaryLevel=1;
        apply();
    }
    function candidate(){
        if (nativeHls && !beatContext) return null;
        if(!queue.length||!currentTrack||repeatOne||currentIndex<0)return null;
        const i=currentIndex+1;
        if(i>=queue.length)return null; // No prediction across refill, wrap or shuffle.
        const index=nextPlayable(i);
        const t=queue[index],r=t&&readyAudio(t);
        if(!t||t===currentTrack||!r?.id)return null;
        const hls=r.via==="hls"&&r.id.startsWith("sc_track_")&&window.Hls?.isSupported();
        if(!hls&&r.via!=="direct")return null;
        return {track:t,index,id:r.id,hls};
    }
    function prepare(next){
        try{
            const deck=new Audio();
            deck.preload="auto";deck.volume=0;
            const s={deck,track:next.track,id:next.id,from:currentTrack,request:playRequestId,origin:queueOrigin,profile:profile(),phase:"ready",primaryFactor:1,secondaryFactor:0,level:1,gain:null,analyser:null,samples:null,source:null};
            state=s;
            if(beatContext?.state==="running"){
                const source=beatContext.createMediaElementSource(deck);
                const gain=beatContext.createGain();gain.gain.value=0;
                source.connect(gain);gain.connect(beatContext.destination);
                const analyser=beatContext.createAnalyser();analyser.fftSize=2048;source.connect(analyser);
                Object.assign(s,{source,gain,analyser,samples:new Float32Array(2048)});deck.volume=1;
            }
            deck.addEventListener("error",()=>{if(state===s){failedRequest=playRequestId;cancel();}});
            if(next.hls){
                s.hls=new window.Hls({xhrSetup:window.miniXHR,enableWorker:false,maxBufferLength:14,maxMaxBufferLength:24,
                    maxBufferSize:512*1024,backBufferLength:0,manifestLoadingMaxRetry:0,fragLoadingMaxRetry:1});
                s.hls.on(window.Hls.Events.ERROR,(_,data)=>{
                    if(state===s&&data.fatal){failedRequest=playRequestId;cancel();}
                });
                s.hls.loadSource("/api/soundcloud/hls/playlist?id="+encodeURIComponent(next.id));
                s.hls.attachMedia(deck);
            }else{
                deck.src=buildStreamUrl({...next.track,video_id:next.id});
                deck.load();
            }
        }catch{failedRequest=playRequestId;cancel();}
    }
    function tick(){
        if(profile()!==ownerProfile){syncSettings();return;}
        if(currentTrack!==primaryTrack){primaryTrack=currentTrack;primaryLevel=1;}
        if(settings.level&&playbackWanted&&!audio.paused&&!audio.ended){
            setupPrimaryMeter();primaryLevel=meter(primaryAnalyser,primarySamples,primaryLevel);
        }else if(!settings.level)primaryLevel=1;
        if(state?.phase==="handoff"){
            if(!playbackWanted||state.profile!==profile()||state.expected!==playRequestId||currentTrack!==state.track||Date.now()>state.deadline){
                cancel();return;
            }
            if(settings.level&&!state.deck.paused)state.level=meter(state.analyser,state.samples,state.level);
            if(state.primaryReady&&!state.mixStart&&!audio.seeking&&audio.readyState>=3)state.mixStart=Date.now();
            if(state.mixStart){
                const t=Math.max(0,Math.min(1,(Date.now()-state.mixStart)/180));
                // Both decks now play the same recording: linear blend avoids boost.
                state.primaryFactor=t;state.secondaryFactor=1-t;
                apply();if(t>=1)cancel();
            }else apply();
            return;
        }
        if(!settings.fade||!playbackWanted||audio.paused||audio.seeking||audio.ended||audio.error||buffering||
            !Number.isFinite(audio.duration)||audio.duration<=settings.seconds*2||repeatOne||failedRequest===playRequestId){
            if(state)cancel();else apply();
            return;
        }
        const left=audio.duration-audio.currentTime;
        const next=candidate();
        if(state&&(!next||next.track!==state.track||next.id!==state.id||state.from!==currentTrack||state.request!==playRequestId||state.origin!==queueOrigin||left>settings.seconds+10)){
            cancel();return;
        }
        if(!state&&next&&left<=settings.seconds+8&&left>1)prepare(next);
        if(!state){apply();return;}
        const s=state;
        if(s.phase==="ready"&&left<=settings.seconds&&left>.65&&s.deck.readyState>=3&&s.deck.duration>left+.5){
            s.phase="starting";
            s.deck.play().then(()=>{
                if(state!==s||s.request!==playRequestId||!playbackWanted){try{s.deck.pause();}catch{};return;}
                const remaining=audio.duration-audio.currentTime;
                if(remaining<.4){cancel();return;}
                s.length=Math.min(settings.seconds,remaining);
                s.start=audio.currentTime;s.phase="crossfade";
                status.textContent="Плавный переход…";
            }).catch(()=>{if(state===s){failedRequest=playRequestId;cancel();}});
        }
        if(s.phase==="crossfade"){
            if(s.deck.paused||s.deck.readyState<2){failedRequest=playRequestId;cancel();return;}
            if(settings.level)s.level=meter(s.analyser,s.samples,s.level);
            [s.primaryFactor,s.secondaryFactor]=transitionMix((audio.currentTime-s.start)/s.length);
        }
        apply();
    }
    function take(index,automatic,unavailable,position){
        const s=state;
        if(!s||s.phase!=="crossfade"||!automatic||unavailable||position||
            s.track!==queue[index]||s.from!==currentTrack||s.request!==playRequestId||
            s.origin!==queueOrigin||s.profile!==profile()||s.deck.paused||
            !Number.isFinite(s.deck.currentTime)||s.deck.currentTime<.2){
            cancel();return position;
        }
        s.phase="handoff";s.expected=playRequestId+1;s.deadline=Date.now()+5500;
        s.primaryFactor=0;s.secondaryFactor=1;
        apply();
        return s.deck.currentTime;
    }
    function startAudio(){
        if(state?.phase==="handoff"&&state.expected===playRequestId&&state.track===currentTrack)return;
        cancel();
    }
    function playing(){
        if(state?.phase!=="handoff"||state.expected!==playRequestId||state.track!==currentTrack)return;
        state.primaryReady=true;
        const t=state.deck.currentTime;
        if(!state.aligned&&Math.abs(audio.currentTime-t)>.45&&audio.seekable.length&&t<audio.duration-.3){
            state.aligned=true;
            try{audio.currentTime=t;return;}catch{}
        }
        if(!state.mixStart)state.mixStart=Date.now();
    }
    function seek(){
        if(state&&state.phase!=="handoff"){failedRequest=playRequestId;cancel();}
    }
    for(const input of [fadeSwitch,levelSwitch,seconds])input.addEventListener("change",writeSettings);
    seconds.addEventListener("input",()=>{display.textContent=seconds.value+" с";});
    new MutationObserver(()=>{if(profile()!==ownerProfile)syncSettings();}).observe(document.body,{attributes:true,attributeFilter:["data-profile"]});
    syncSettings();
    return {apply,attachPrimary,cancel,take,startAudio,playing,seek};
}
smartTransition=createSmartTransition();
