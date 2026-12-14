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
const placeholderCover = "/static/cover-placeholder.svg";
const MAX_RECOVERY_ATTEMPTS = 2;
const MAX_WAVE_SKIPS = 3;

let queue = [];
let shuffleSession = null;
let currentIndex = -1;
let currentTrack = null;
let queueOrigin = "wave";
let savedWave = null;
let repeatOne = false;
let currentMode = "wave";
let activePlaylistId = null;
let trackForPlaylist = null;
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
let waveSkips = 0;
let hlsPlayer = null;
let playbackWanted = false;
let buffering = false;
let resumePosition = 0;
let playbackRecorded = false;
let mediaArtwork;
let waveRequestId = 0;
let waveRequest;
let waveAbortController;
let waveRefreshing = false;
let wavePage = 0;
let waveMode = "all";
let pendingMode = null;
const MIN_WAVE_AHEAD = 15;
let waveExhausted = false;
let refillTimer;
let retryUsed = false;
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
    if (reducedMotion.matches || !window.AudioContext) return;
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
            beatContext.createMediaElementSource(audio).connect(gain);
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
    if (playing && volumeLevel > 0 && beatAnalyser && !reducedMotion.matches) {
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

reducedMotion.addEventListener("change", () => {
    if (reducedMotion.matches) syncBeatLight(false);
    else if (playbackWanted) enableBeatLight();
});
const dockCover = document.getElementById("cover-img");
const artistPhoto = document.getElementById("ap-photo");
for (const image of [dockCover, artistPhoto]) {
    image.addEventListener("error", () => {
        if (image.getAttribute("src") !== placeholderCover) image.src = placeholderCover;
    });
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
                document.getElementById("ambient-art").src = image.src;
                table.style.setProperty("--art", "url(" + JSON.stringify(image.src) + ")");
            }
            if (!reducedMotion.matches) {
                image.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 540, easing: "ease-in-out" });
            }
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
        dockCover.src = artwork;
    }
    mainDeck.setArtwork(artwork);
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
    const isSearching = currentMode === "search" || q.length > 0;
    const exitBtn = document.getElementById("exit-search-btn");
    const drawerExitBtn = document.getElementById("drawer-exit-search-btn");
    if (exitBtn) exitBtn.classList.toggle("hidden", !isSearching || queueOrigin !== "wave");
    if (drawerExitBtn) drawerExitBtn.classList.toggle("hidden", !isSearching);
}

function buildStreamUrl(track) {
    if (!track) return "";
    return `/api/stream?id=${encodeURIComponent(track.video_id || "")}&artist=${encodeURIComponent(track.artist || "")}&title=${encodeURIComponent(track.title || "")}`;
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

function prefetchQueueWindow(idx) {
    if (queue.length < 2) return;
    const ids = [];
    for (let offset = 1; offset <= Math.min(2, queue.length - 1); offset++) {
        const next = idx + offset;
        const t = queue[queueOrigin === "wave" ? next : next % queue.length];
        if (t && t.video_id) ids.push(t.video_id);
    }
    if (ids.length) {
        fetch("/api/prefetch", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ video_ids: ids })
        }).catch(() => {});
    }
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

function failPlayback() {
    playbackWanted = false;
    stopHls();
    audio.pause();
    audio.removeAttribute("src");
    audio.load();
    setBuffering(false);
    updateAllPlayerUI();
    if (queueOrigin === "wave" && waveSkips < MAX_WAVE_SKIPS) {
        waveSkips++;
        showHud("Аудио недоступно. Переключаем трек");
        nextTrack(true);
    } else {
        showHud("Не удалось получить аудио для этого трека");
    }
}

async function findAlternateAudio(track, position) {
    const lookup = new AbortController();
    playbackLookup = lookup;
    audio.pause();
    setBuffering(true);
    let result;
    try {
        const query = new URLSearchParams({artist: track.artist, title: track.title, duration: track.duration || ""});
        result = await requestJson(`/api/soundcloud/match?${query}`, {
            signal: AbortSignal.any([lookup.signal, AbortSignal.timeout(28000)])
        });
    } catch {
        // A failed or timed-out lookup is handled like an unavailable source.
    }
    if (playbackLookup !== lookup) return;
    playbackLookup = null;
    if (!playbackWanted) return;
    if (!/^sc_track_[0-9]{1,20}$/.test(result?.id || "")) {
        failPlayback();
        return;
    }
    alternateStreamId = result.id;
    recoveryAttempts = 0;
    startAudio(position);
}

function recoverPlayback() {
    if (!playbackWanted || !currentTrack || playbackRetryPending || playbackLookup) return;
    cancelPlaybackTimer();
    const position = audio.currentTime || resumePosition;
    if (currentTrack.video_id?.startsWith("q:") && !alternateStreamId) {
        findAlternateAudio(currentTrack, position);
        return;
    }
    if (recoveryAttempts >= (alternateStreamId ? 1 : MAX_RECOVERY_ATTEMPTS)) {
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
    if (!playbackWanted || playbackLookup) return;
    setBuffering(true);
    if (playbackTimer !== undefined) return;
    const request = playRequestId;
    playbackTimer = setTimeout(() => {
        if (request === playRequestId) recoverPlayback();
    }, (alternateStreamId || currentTrack?.video_id)?.startsWith("sc_track_") ? 26000 : 15000);
}

function playAudio() {
    const request = playRequestId;
    playbackWanted = true;
    enableBeatLight();
    watchBuffering();
    audio.play().catch(error => {
        if (request !== playRequestId || !playbackWanted || error.name === "AbortError") return;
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

function startAudio(position = 0) {
    cancelPlaybackTimer();
    stopHls();
    resumePosition = position;
    const streamId = alternateStreamId || currentTrack.video_id;
    const url = buildStreamUrl({...currentTrack, video_id: streamId});
    if (recoveryAttempts === 1 && streamId.startsWith("sc_track_") && window.Hls?.isSupported()) {
        const hls = new window.Hls({enableWorker: false, maxBufferLength: 25});
        hlsPlayer = hls;
        playbackWanted = true;
        watchBuffering();
        hls.on(window.Hls.Events.MANIFEST_PARSED, () => {
            if (hls === hlsPlayer && playbackWanted) playAudio();
        });
        hls.on(window.Hls.Events.ERROR, (_event, data) => {
            if (hls === hlsPlayer && data.fatal) recoverPlayback();
        });
        hls.loadSource("/api/soundcloud/hls/playlist?id=" + encodeURIComponent(streamId));
        hls.attachMedia(audio);
        return;
    }
    audio.src = recoveryAttempts ? `${url}&retry=${recoveryAttempts}` : url;
    playAudio();
}

function pauseAudio() {
    playbackWanted = false;
    if (playbackLookup || (hlsPlayer && audio.readyState === 0) || audio.error) {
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

audio.addEventListener("timeupdate", updateProgress);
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
audio.addEventListener("seeking", watchBuffering);
audio.addEventListener("ended", () => {
    cancelPlaybackTimer();
    updateAllPlayerUI();
    if (playbackWanted && repeatOne && currentTrack && queue[currentIndex]) playAt(currentIndex);
    else if (playbackWanted) nextTrack();
});
audio.addEventListener("pause", updateAllPlayerUI);
audio.addEventListener("error", () => {
    if (audio.error && audio.error.code !== 1) recoverPlayback();
});
audio.addEventListener("playing", () => {
    if (!playbackWanted || playbackLookup) {
        audio.pause();
        return;
    }
    cancelPlaybackTimer();
    waveSkips = 0;
    setBuffering(false);
    updateAllPlayerUI();
    if (!playbackRecorded && currentTrack) {
        playbackRecorded = true;
        fetch(queueOrigin === "wave" ? "/api/history?wave=true" : "/api/history", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(currentTrack)
        }).catch(() => {});
    }
});

function updateAllPlayerUI() {
    renderRail();
    const centerPlayBtn = document.getElementById("play-pause-btn");
    const dockPlayBtn = document.getElementById("dock-play-btn");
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
    const isPlaying = !audio.paused && !!audio.src && !audio.ended;
    const spinning = Boolean(currentTrack && playbackWanted && isPlaying && !buffering);
    mainDeck.setPlaying(spinning);
    syncBeatLight(spinning);
    syncArtistDeck(spinning);
    artistButton.disabled = !currentTrack;

    if (!currentTrack) {
        for (const button of [centerPlayBtn, dockPlayBtn]) {
            button.innerHTML = SVG.play;
            button.classList.remove("buffering");
            button.setAttribute("aria-busy", "false");
            button.setAttribute("aria-label", "Воспроизвести");
        }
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

    const iconHtml = buffering ? SVG.loader : isPlaying ? SVG.pause : SVG.play;
    for (const button of [centerPlayBtn, dockPlayBtn]) {
        button.classList.toggle("buffering", buffering);
        button.setAttribute("aria-label", playbackWanted ? "Пауза" : "Воспроизвести");
        button.setAttribute("aria-busy", String(buffering));
    }
    if (centerPlayBtn) centerPlayBtn.innerHTML = iconHtml;
    if (dockPlayBtn) dockPlayBtn.innerHTML = iconHtml;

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
            mediaArtwork = artwork;
            try {
                session.metadata = new MediaMetadata({
                    title: currentTrack.title,
                    artist: currentTrack.artist,
                    artwork: [{ src: artwork }]
                });
            } catch {
                session.metadata = null;
            }
        }
        session.playbackState = isPlaying ? "playing" : "paused";
    }
}

function playAt(idx, afterUnavailable = false, position = 0) {
    if (idx < 0 || idx >= queue.length) return;
    playRequestId++;
    playbackLookup?.abort();
    playbackLookup = null;
    alternateStreamId = "";
    if (!afterUnavailable) waveSkips = 0;
    recoveryAttempts = 0;
    playbackRecorded = false;
    isDraggingSeek = false;
    currentIndex = idx;
    currentTrack = queue[idx];
    if (queueOrigin === "wave") {
        const key = waveKey(currentTrack);
        waveHistory.delete(key);
        waveHistory.set(key, currentTrack.artist);
        maintainWaveBuffer();
    }
    updateWaveBasis();
    setSeekDisplay(0, "0:00", currentTrack.duration || "0:00", false);
    startAudio(position);
    updateAllPlayerUI();
    prefetchQueueWindow(idx);
    highlightActiveRow();
    syncSearchExitButtons();
}

async function togglePlay() {
    if (playbackWanted) {
        pauseAudio();
    } else if (!queue.length && queueOrigin === "likes") {
        showHud("В «Любимом» пока нет треков");
    } else if (!queue.length) {
        await loadWave(true);
    } else if (queueOrigin === "wave" && (audio.ended || !currentTrack)) {
        await nextTrack();
    } else if (!audio.getAttribute("src") || audio.error || audio.ended) {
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

async function nextTrack(afterUnavailable = false) {
    if (!queue.length && queueOrigin === "likes") return;
    if (!queue.length) {
        await loadWave(true);
        return;
    }
    if (queueOrigin !== "wave") {
        if (shuffleSession && currentIndex === queue.length - 1) {
            const previous = queue;
            queue = shuffleSession.next || shuffledTracks(queue, currentTrack);
            shuffleSession = {previous};
            refreshQueueView();
            playAt(0);
            return;
        }
        playAt((currentIndex + 1) % queue.length);
        return;
    }
    const next = currentIndex + 1;
    if (next < queue.length) {
        playAt(next, afterUnavailable);
        return;
    }
    if (waveAdvance) return;
    const playbackId = playRequestId;
    const waveId = waveRequestId;
    const advance = extendWave();
    waveAdvance = advance;
    if (!waveExhausted) showHud("Загружаем новые треки…");
    try {
        await advance;
        if (queueOrigin !== "wave" || playbackId !== playRequestId || waveId !== waveRequestId) return;
        if (next < queue.length) {
            playAt(next, afterUnavailable);
        } else {
            if (audio.ended) pauseAudio();
            showHud("Новых треков пока нет. Обнови волну позже");
        }
    } catch {
        if (waveId === waveRequestId && playbackId === playRequestId) showHud("Не удалось продолжить волну");
    } finally {
        if (waveAdvance === advance) waveAdvance = null;
    }
}

async function prevTrack(forcePrevious = false) {
    if (!queue.length && queueOrigin === "likes") return;
    if (!queue.length) {
        await loadWave(true);
        return;
    }
    if (forcePrevious !== true && !shuffleSession && audio.currentTime > 4) {
        audio.currentTime = 0;
        return;
    }
    if (queueOrigin === "wave") {
        if (currentIndex > 0) playAt(currentIndex - 1);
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
on("next-btn", "click", () => nextTrack());
on("prev-btn", "click", prevTrack);

on("dock-play-btn", "click", togglePlay);
on("dock-next-btn", "click", () => nextTrack());
on("dock-prev-btn", "click", prevTrack);

function applyVolume(val) {
    volumeLevel = Math.max(0, Math.min(1, val));
    if (volumeLevel > 0) unmutedVolume = volumeLevel;
    if (playbackGain) playbackGain.gain.value = volumeLevel;
    else audio.volume = volumeLevel;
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

const waveModes = document.getElementById("wave-modes");

function renderWaveModes() {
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
        if (pendingMode) invalidateWave();
        return;
    }
    loadWave(true, true, mode);
});

function updateWaveBasis() {
    renderWaveModes();
    document.getElementById("return-wave-btn").classList.toggle("hidden", queueOrigin === "wave");
    document.getElementById("refresh-wave-btn").classList.toggle("hidden", queueOrigin !== "wave");
    const basis = document.getElementById("wave-basis");
    basis.textContent = "";
    if (queueOrigin === "wave") {
        if (waveRefreshing) basis.textContent = "Обновляем волну…";
        else if (waveBasis) basis.textContent = `В основе волны · ${waveBasis}`;
    }
    basis.classList.toggle("hidden", !basis.textContent);
}

function leaveWave() {
    if (queueOrigin === "wave" && currentTrack && currentIndex >= 0) {
        savedWave = {
            tracks: queue, index: currentIndex, page: wavePage, basis: waveBasis,
            position: audio.ended ? 0 : audio.currentTime || resumePosition
        };
    }
    invalidateWave();
}

function invalidateWave() {
    pendingMode = null;
    renderWaveModes();
    clearTimeout(refillTimer);
    retryUsed = false;
    waveRequestId++;
    waveAbortController?.abort();
    waveAbortController = null;
    waveRequest = null;
    waveAdvance = null;
    wavePage = 0;
    waveExhausted = false;
    waveRefreshing = false;
}

async function fetchWaveTracks(existing, stillCurrent, mode = waveMode) {
    const controller = new AbortController();
    waveAbortController = controller;
    const history = new Map(waveHistory);
    for (const track of existing) {
        const key = waveKey(track);
        history.delete(key);
        history.set(key, track.artist);
    }
    const excluded = new Set(history.keys());
    const recentArtists = [...history.values()];
    let basis = "";
    try {
        for (let attempt = 0; attempt < 3 && stillCurrent(); attempt++) {
            const data = await requestJson("/api/recommendations", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ mode, page: wavePage++, exclude: [...excluded], recent_artists: recentArtists }),
                signal: controller.signal
            });
            if (!stillCurrent()) return null;
            basis = data.basis || "";
            const tracks = [];
            for (const track of data.tracks || []) {
                const key = waveKey(track);
                if (excluded.has(key)) continue;
                excluded.add(key);
                tracks.push(track);
            }
            if (tracks.length) return { tracks, basis };
        }
        return { tracks: [], basis };
    } finally {
        if (waveAbortController === controller) waveAbortController = null;
    }
}

function refreshQueueView() {
    renderRail();
    if (queueVisible) {
        renderTrackRowsInto(document.getElementById("tracks-container"), queue, false, queueOrigin);
    }
}

// Keep the first playable result fast. Each successful page can schedule
// another only after its request has released the single-flight lock.
function maintainWaveBuffer() {
    if (queueOrigin !== "wave" || !currentTrack || waveRequest || waveExhausted ||
        queue.length - currentIndex - 1 >= MIN_WAVE_AHEAD) return;
    extendWave().catch(() => {}); // Retry is handled by extendWave.
}

function scheduleWaveRetry() {
    if (retryUsed) return;
    retryUsed = true;
    const generation = waveRequestId;
    refillTimer = setTimeout(() => {
        if (generation !== waveRequestId || queueOrigin !== "wave") return;
        waveExhausted = false;
        maintainWaveBuffer();
    }, 15000);
}

function extendWave() {
    if (queueOrigin !== "wave" || waveExhausted) return Promise.resolve();
    if (waveRequest) return waveRequest;
    const waveId = waveRequestId;
    const stillCurrent = () => waveId === waveRequestId && queueOrigin === "wave";
    let appended = false;
    const request = fetchWaveTracks(queue, stillCurrent).then(data => {
        if (!data || !stillCurrent()) return;
        if (!data.tracks.length) {
            waveExhausted = true;
            scheduleWaveRetry();
            return;
        }
        appended = true;
        clearTimeout(refillTimer);
        retryUsed = false;
        waveBasis = data.basis || waveBasis;
        queue = [...queue, ...data.tracks];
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

async function loadWave(autoPlay = false, refresh = false, mode = waveMode) {
    cancelSearch();
    currentMode = "wave";
    activePlaylistId = null;
    setActiveNav("nav-wave");
    syncSearchExitButtons();

    if (!refresh && queueOrigin === "wave" && queue.length) return;
    if (!refresh && waveRequest) {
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

    const switching = mode !== waveMode;
    if (switching) {
        pendingMode = mode;
        renderWaveModes();
    }
    const previous = refresh && !switching && queueOrigin === "wave" ? queue.filter(track => track !== currentTrack) : [];
    if (currentTrack) previous.push(currentTrack);
    let replaced = false;
    const request = fetchWaveTracks(previous, stillCurrent, mode).then(data => {
        if (!data || !stillCurrent()) return;
        const newTracks = data.tracks.filter(track => track.video_id !== currentTrack?.video_id);
        if (!newTracks.length) {
            if (!currentTrack) document.getElementById("center-title").textContent = "Найди трек в поиске";
            if (autoPlay) showHud("Новых рекомендаций пока нет");
            return;
        }
        for (const track of previous) waveHistory.set(waveKey(track), track.artist);
        savedWave = null;
        waveMode = mode;
        pendingMode = null;
        waveBasis = data.basis;
        shuffleSession = null;
        queueOrigin = "wave";
        queue = newTracks;
        replaced = true;
        if (autoPlay) {
            playAt(0);
        } else if (currentTrack) {
            queue = [currentTrack, ...newTracks];
            currentIndex = 0;
        } else {
            currentIndex = 0;
            currentTrack = queue[0];
            updateAllPlayerUI();
        }
        updateWaveBasis();
        prefetchQueueWindow(currentIndex);
        refreshQueueView();
    }).catch(() => {
        if (!stillCurrent()) return;
        if (!currentTrack) document.getElementById("center-title").textContent = "Не удалось загрузить волну";
        if (autoPlay) showHud("Не удалось загрузить волну");
    }).finally(() => {
        if (waveRequest === request) {
            waveRequest = null;
            pendingMode = null;
            renderWaveModes();
        }
    });
    waveRequest = request;
    await request;
    if (replaced && waveId === waveRequestId) maintainWaveBuffer();
}

function refreshWaveAfterLike() {
    invalidateWave();
    if (queueOrigin !== "wave") return;
    if (!currentTrack) {
        if (currentMode === "wave") loadWave(false, true);
        return;
    }
    queue = queue.slice(0, currentIndex + 1);
    waveBasis = "";
    waveRefreshing = true;
    updateWaveBasis();
    refreshQueueView();
    const refreshId = waveRequestId;
    const playbackId = playRequestId;
    extendWave().then(() => {
        if (refreshId === waveRequestId && playbackId === playRequestId
            && playbackWanted && audio.ended && !waveAdvance) nextTrack();
    }).catch(error => {
        if (error.name !== "AbortError" && refreshId === waveRequestId) {
            showHud("Лайк сохранён. Волну пока не удалось обновить");
        }
    }).finally(() => {
        if (refreshId !== waveRequestId) return;
        waveRefreshing = false;
        updateWaveBasis();
    });
}

async function dislikeTrack(track) {
    if (!track || pendingLikes.has(track.video_id)) return false;
    pendingLikes.add(track.video_id);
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
    }

    if (savedWave) {
        const index = savedWave.tracks.findIndex(item => item.video_id === track.video_id);
        if (index === savedWave.index) savedWave = null;
        else if (index >= 0) {
            savedWave.tracks.splice(index, 1);
            if (index < savedWave.index) savedWave.index--;
        }
    }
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
    if (queueOrigin === "wave") invalidateWave();
    if (currentTrack && !keep(currentTrack)) {
        if (queueOrigin === "likes" && (!queue.length || !playbackWanted)) {
            pauseAudio();
            stopHls();
            audio.removeAttribute("src");
            audio.load();
            currentIndex = queue.length ? nextIndex % queue.length : -1;
            currentTrack = queue[currentIndex] || null;
            setSeekDisplay(0, "0:00", currentTrack?.duration || "0:00", false);
            updateAllPlayerUI();
        } else if (queue.length && (queueOrigin !== "wave" || nextIndex < queue.length)) {
            playAt(nextIndex % queue.length);
        } else {
            pauseAudio();
            stopHls();
            audio.removeAttribute("src");
            audio.load();
            currentIndex = -1;
            currentTrack = null;
            updateAllPlayerUI();
            if (queueOrigin === "wave" && queue.length) {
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

function openDrawer(title, { showPlChips = false, isArtistProfile = false } = {}) {
    shuffleButton.classList.add("hidden");
    shuffleButton.onclick = null;
    likesPlayAll.classList.add("hidden");
    likesPlayAll.onclick = null;
    document.getElementById("drawer-title").textContent = title;
    const request = ++viewRequestId;
    queueVisible = false;
    const panel = document.getElementById("drawer-panel");
    panel.classList.remove("hidden");
    panel.classList.toggle("artist-page", isArtistProfile);
    document.querySelector(".center-stage").inert = true;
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
    document.getElementById("drawer-panel").classList.add("hidden");
    document.querySelector(".center-stage").inert = false;
    setActiveNav(queueOrigin === "wave" ? "nav-wave" : null);
    syncSearchExitButtons();
}

function closeSearch() {
    clearTimeout(searchTimer);
    cancelSearch();
    if (searchInput) searchInput.value = "";
    lastSearchQuery = "";
    viewHistory = [];
    if (clearSearchBtn) clearSearchBtn.classList.add("hidden");
    currentMode = queueOrigin === "wave" ? "wave" : "player";
    syncSearchExitButtons();
    minimizeDrawerToPlayer();

    setActiveNav(queueOrigin === "wave" ? "nav-wave" : null);
    if (queueOrigin === "wave" && !queue.length && !waveRequest) loadWave();
}

function returnToWave() {
    closeSearch();
    currentMode = "wave";
    setActiveNav("nav-wave");
    if (queueOrigin === "wave" || !savedWave) {
        loadWave(queueOrigin !== "wave");
        return;
    }
    invalidateWave();
    const saved = savedWave;
    savedWave = null;
    queue = saved.tracks;
    queueOrigin = "wave";
    shuffleSession = null;
    wavePage = saved.page;
    waveBasis = saved.basis;
    playAt(saved.index, false, saved.position);
    if (saved.refresh) refreshWaveAfterLike();
}

on("close-drawer-btn", "click", minimizeDrawerToPlayer);
on("exit-search-btn", "click", returnToWave);
on("drawer-exit-search-btn", "click", returnToWave);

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

function renderTrackRowsInto(container, tracks, isPlaylist = false, originTag = "search") {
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

    container.innerHTML = tracks.map((t, idx) => `
        <div class="track-item ${currentTrack?.video_id === t.video_id ? 'playing' : ''}" data-idx="${idx}" data-vid="${esc(t.video_id)}">
            <div class="track-item-left">
                ${container.id === "ap-songs-list" ? `<span class="ap-track-index" aria-hidden="true">${idx + 1}</span>` : ""}
                <img loading="lazy" decoding="async" src="${esc(t.thumbnail || placeholderCover)}" alt="">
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
    `).join("");

    container.querySelectorAll(".track-item").forEach(row => {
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
                if (index >= 0) playAt(index);
                return;
            }
            leaveWave();
            const selected = tracks[Number(row.dataset.idx)];
            shuffleSession = null;
            queue = originTag === "release" ? artistSongs() : tracks.slice();
            queueOrigin = originTag === "release" ? "artist" : originTag;
            playAt(queue.indexOf(selected));
        };
    });

    container.querySelectorAll(".track-item-artist").forEach(el => {
        el.onclick = (e) => {
            e.stopPropagation();
            const aName = el.dataset.aid ? el.dataset.artist : el.dataset.artist.split(",")[0].trim();
            openArtistCard(el.dataset.aid, aName, true);
        };
    });

    container.querySelectorAll("[data-like-idx]").forEach(btn => {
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

    container.querySelectorAll("[data-dislike-idx]").forEach(btn => {
        btn.onclick = async () => {
            const idx = Number(btn.dataset.dislikeIdx);
            const track = tracks[idx];
            if (!track) return;
            const view = viewRequestId;
            if (await dislikeTrack(track) && view === viewRequestId && !queueVisible) {
                const index = tracks.indexOf(track);
                if (index >= 0) tracks.splice(index, 1);
                if (originTag === "artist" || originTag === "release") artistPlay.disabled = !artistSongs().length;
                renderTrackRowsInto(container, tracks, isPlaylist, originTag);
            }
        };
    });

    container.querySelectorAll("[data-add-idx]").forEach(btn => {
        btn.onclick = () => {
            openAddModalWithTrack(tracks[Number(btn.dataset.addIdx)]);
        };
    });

    container.querySelectorAll("[data-del-vid]").forEach(btn => {
        btn.onclick = () => removeTrackFromPl(btn.dataset.delVid);
    });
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
const releaseStatus = document.getElementById("ap-load-status");
const artistPlay = document.getElementById("ap-play-all-btn");
let artistMusic;

function artistSongs() {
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

async function loadReleases() {
    const state = artistMusic;
    if (state.loading || state.offset === null) return;
    state.loading = true;
    moreReleases.classList.add("hidden");
    releaseStatus.textContent = "Загружаем музыку…";
    try {
        const params = new URLSearchParams({browse_id: state.id, name: state.name, offset: state.offset, source: state.source || ""});
        const data = await requestJson("/api/artist/discography?" + params, {signal: state.controller.signal});
        if (state.view !== viewRequestId || state !== artistMusic) return;
        for (const release of data.releases) {
            if (!release.tracks.length) continue;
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
        state.offset = data.next;
        artistPlay.disabled = !artistSongs().length;
        releaseStatus.textContent = state.releases.length
            ? (data.total ? "Релизы · " + state.releases.length + " из " + data.total : "Треков · " + state.releases.reduce((count, item) => count + item.tracks.length, 0))
            : "Пока нет доступных релизов";
        moreReleases.textContent = "Показать ещё";
        moreReleases.classList.toggle("hidden", data.next === null);
    } catch (error) {
        if (state.view !== viewRequestId || error.name === "AbortError") return;
        releaseStatus.textContent = "Не удалось загрузить музыку";
        moreReleases.textContent = "Попробовать ещё раз";
        moreReleases.classList.remove("hidden");
    } finally {
        state.loading = false;
    }
}

popularTab.onclick = () => selectArtistTab(false);
allTab.onclick = () => selectArtistTab(true);
moreReleases.onclick = loadReleases;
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
    artistMusic?.controller.abort();
    artistMusic = {id: browseId || "", name: name || "", view, offset: 0, loading: false,
        releases: [], popular: [], controller: new AbortController()};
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
        const res = await fetch(`/api/artist?browse_id=${encodeURIComponent(browseId || "")}&name=${encodeURIComponent(name || "")}`);
        if (!res.ok) throw new Error("Artist load failed");
        const prof = await res.json();
        if (view !== viewRequestId) return;

        window._currentArtistMeta = { browseId: prof.browse_id || browseId, name: prof.name || name };
        document.getElementById("drawer-title").textContent = prof.name || name;
        document.getElementById("ap-name").textContent = prof.name || name;
        document.getElementById("ap-subs").textContent = prof.subscribers || "";
        if (prof.photo) {
            document.getElementById("ap-photo").src = prof.photo;
        }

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
        if (!artistMusic.loading && !artistMusic.releases.length) {
            artistMusic.id = prof.discography_id || prof.browse_id || browseId || "";
        }
        artistMusic.name = prof.name || name;
        artistPlay.disabled = !artistSongs().length;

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
        document.getElementById("ap-songs-list").innerHTML = "<p class='panel-message error'>Не удалось загрузить профиль артиста</p>";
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

function hideRecent() {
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
        if (revision !== historyRevision || profile !== document.body.dataset.profile || action === "save") return;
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
    if (event.key === "Escape") {
        event.stopImmediatePropagation();
        searchInput.focus();
        hideRecent();
    } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        event.stopImmediatePropagation();
        const choices = [searchInput, ...recentList.querySelectorAll("button:first-child")];
        const index = Math.max(0, choices.indexOf(document.activeElement));
        const step = event.key === "ArrowDown" ? 1 : -1;
        choices[(index + step + choices.length) % choices.length].focus();
    }
}, true);

function cancelSearch() {
    hideRecent();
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
    cancelSearch();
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
        const exactTitle = data.tracks.some(track => key(track.title) === key(q));
        if (exactTitle && !direct) {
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
        refreshWaveAfterLike();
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
        shuffleSession = shuffle ? {} : null;
        queue = shuffle ? shuffledTracks(tracks, currentTrack) : tracks.slice();
        queueOrigin = origin;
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

on("nav-wave", "click", returnToWave);
on("return-wave-btn", "click", returnToWave);
on("brand-wave-btn", "click", () => minimizeDrawerToPlayer());

on("refresh-wave-btn", "click", () => {
    if (searchInput) searchInput.value = "";
    lastSearchQuery = "";
    if (clearSearchBtn) clearSearchBtn.classList.add("hidden");
    syncSearchExitButtons();
    minimizeDrawerToPlayer();
    loadWave(true, true);
});
on("nav-likes", "click", openLikesDrawer);
on("nav-playlists", "click", openPlaylistsDrawer);

function toggleQueue() {
    if (!document.getElementById("drawer-panel").classList.contains("hidden")) {
        minimizeDrawerToPlayer();
    } else {
        cancelSearch();
        setActiveNav("nav-queue");
        currentMode = "queue";
        viewHistory = [];
        openDrawer("Текущая очередь", { isArtistProfile: false });
        queueVisible = true;
        renderTrackRowsInto(document.getElementById("tracks-container"), queue, false, queueOrigin);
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
    else if (cmd === "next") nextTrack();
    else if (cmd === "prev") prevTrack();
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
pollMediaCommands();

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
        nextTrack();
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

if ("mediaSession" in navigator) {
    navigator.mediaSession.setActionHandler("play", () => handleGlobalMediaCommand("play"));
    navigator.mediaSession.setActionHandler("pause", () => handleGlobalMediaCommand("pause"));
    navigator.mediaSession.setActionHandler("previoustrack", () => handleGlobalMediaCommand("prev"));
    navigator.mediaSession.setActionHandler("nexttrack", () => handleGlobalMediaCommand("next"));
    navigator.mediaSession.setActionHandler("stop", () => handleGlobalMediaCommand("stop"));
}

function renderRail() {
    const list = document.getElementById("upcoming");
    const info = document.getElementById("metadata");
    const start = Math.max(0, currentIndex);
    const tracks = queue.slice(start, start + (queueOrigin === "wave" ? 20 : 24));
    const first = tracks[0]?.video_id || "";
    const scroll = list.dataset.first === first ? list.scrollTop : 0;
    const signature = JSON.stringify([start, queueOrigin, currentTrack?.video_id, tracks.map(t=>t.video_id)]);
    if (signature === list.dataset.signature) return;
    list.dataset.signature = signature;
    list.dataset.first = first;
    list.replaceChildren();
    info.replaceChildren();
    if (!currentTrack) {
        list.textContent = "Выбери трек для воспроизведения";
        info.textContent = "Трек ещё не выбран";
        return;
    }
    for (const [index, track] of tracks.entries()) {
        const row = document.createElement("button");
        row.className = "up-row";
        row.innerHTML = '<img alt="" loading="lazy"><span><strong></strong><small></small></span><time></time>';
        const image = row.querySelector("img");
        image.onerror = () => {image.onerror = null; image.src = placeholderCover;};
        image.src = track.thumbnail || placeholderCover;
        row.querySelector("strong").textContent = track.title;
        row.querySelector("small").textContent = track.artist;
        if (index) row.querySelector("time").textContent = track.duration || "";
        else {
            row.setAttribute("aria-current", "true");
            row.querySelector("time").innerHTML = "<i></i><i></i><i></i><i></i>";
        }
        row.onclick = () => index ? playAt(start + index) : togglePlay();
        list.append(row);
    }
    list.scrollTop = scroll;
    const source = {wave:"Моя волна",likes:"Любимое",playlist:"Плейлист",artist:"Артист",album:"Альбом",search:"Поиск"};
    for (const [key,value] of [["Название",currentTrack.title],["Исполнитель",currentTrack.artist],["Длительность",currentTrack.duration],["Воспроизведение",source[queueOrigin]],["Источник",currentTrack.source]]) {
        if (!value) continue;
        const label = document.createElement("small");
        label.textContent = key;
        const content = document.createElement("p");
        content.textContent = value;
        info.append(label,content);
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
on("loop-one","click",event=>{
    repeatOne = !repeatOne;
    event.currentTarget.setAttribute("aria-pressed", String(repeatOne));
    showHud(repeatOne ? "Повтор трека включён" : "Повтор выключен");
});
on("mix-tail","click",()=>{
    const tail = queue.slice(currentIndex + 1);
    if (tail.length < 2) return showHud("Для перемешивания нужно ещё два трека");
    const mixed = shuffledTracks(tail, tail[0]);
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
        if (currentTrack && data === "like:" + currentTrack.video_id) {
            toggleLikeTrack(currentTrack);
        }
        if (data === "toggle") togglePlay();
        if (data === "prev") prevTrack(true);
        if (data === "next") nextTrack();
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
