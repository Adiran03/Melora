(() => {
    const byId = id => document.getElementById(id);
    const input = byId("mood-text"), status = byId("mood-status"), submit = byId("mood-submit");
    const rows = byId("tracks-container"), ideas = byId("mood-ideas");
    const intro = status.textContent;
    let pending = null;
    function cancelPending() {
        if (!pending) return;
        pending.abort();
        pending = null;
        updateControls();
        status.textContent = moodSession?.basis || intro;
    }
    // Choosing an existing song takes priority over a prompt still in flight.
    byId("drawer-panel").addEventListener("click", event => {
        if (event.target.closest(".track-item, #likes-play-all, #library-shuffle")) cancelPending();
    }, true);

    function updateControls() {
        const value = input.value.trim();
        for (const chip of ideas.children) chip.classList.toggle("chosen", chip.textContent === value);
        submit.disabled = !!pending;
        submit.textContent = pending ? "Подбираем…" :
            value && value === moodSession?.prompt ? "Обновить волну" : "Запустить волну";
    }

    function display() {
        if (currentMode !== "mood" || queueVisible || byId("mood").hidden) return;
        const tracks = moodSession?.tracks || [];
        if (tracks.length) showLibraryTracks(viewRequestId, tracks, "mood");
        else {
            rows.replaceChildren();
            likesPlayAll.classList.add("hidden");
            shuffleButton.classList.add("hidden");
        }
        status.textContent = pending ? "Подбираем музыку под твой вкус…" :
            tracks.length ? moodSession.basis + " · Новые треки добавляются автоматически" : intro;
        updateControls();
    }

    function createSession(prompt, profile) {
        const previous = moodSession?.prompt.toLowerCase() === prompt.toLowerCase() ? moodSession : null;
        const history = new Map(previous?.history);
        for (const song of previous?.tracks || []) history.set(waveKey(song), song.artist);
        while (history.size > 1500) history.delete(history.keys().next().value);
        let page = previous?.page || 0;
        return {
            profile, prompt, history, basis: "", tracks: [], past: [],
            get page() { return page; },
            async pageRequest(excluded, recent, signal, size = RADIO_LIMIT) {
                const data = await requestJson("/api/mood", {
                    method:"POST", headers:{"Content-Type":"application/json","X-Melora-Profile":profile},
                    signal:AbortSignal.any([signal, AbortSignal.timeout(16000)]),
                    body:JSON.stringify({prompt, page, size, exclude:[...excluded].slice(-2000),
                        recent_artists:recent.slice(-60)})
                });
                if (!signal.aborted) page++;
                return data;
            },
            sync() {
                this.tracks = queue.slice();
                display();
            },
            setLike(id, liked) {
                for (const track of [...this.past, ...this.tracks]) if (track.video_id === id) track.liked = liked;
            },
            remove(id) {
                this.past = this.past.filter(t => t.video_id !== id);
                this.tracks = this.tracks.filter(t => t.video_id !== id);
            }
        };
    }

    byId("nav-mood").onclick = () => {
        pending?.abort();
        pending = null;
        if (moodSession && moodSession.profile !== document.body.dataset.profile) {
            input.value = "";
            moodSession = null;
        }
        openLibrary("mood", "По настроению");
        display();
        input.focus();
    };
    input.oninput = () => {
        pending?.abort();
        pending = null;
        updateControls();
        status.textContent = intro;
    };
    ideas.onclick = event => {
        if (event.target.tagName !== "BUTTON") return;
        input.value = event.target.textContent;
        byId("mood-form").requestSubmit();
    };
    byId("mood-form").onsubmit = async event => {
        event.preventDefault();
        const prompt = input.value.trim();
        if (!prompt || currentMode !== "mood") return;
        input.blur();
        const view = viewRequestId, profile = document.body.dataset.profile;
        pending?.abort();
        const request = pending = new AbortController();
        const session = createSession(prompt, profile);
        const valid = () => pending === request && view === viewRequestId && profile === document.body.dataset.profile;
        updateControls();
        status.textContent = "Подбираем музыку под твой вкус…";
        // Keep playing until a replacement is ready. Stale responses never take over.
        try {
            if (window.flushListening) await Promise.race([window.flushListening(), new Promise(r=>setTimeout(r,350))]);
            if (!valid()) return;
            const excluded = new Set(session.history.keys());
            if (currentTrack) excluded.add(waveKey(currentTrack));
            const data = await session.pageRequest(excluded, [...session.history.values()], request.signal);
            if (!valid()) return;
            const tracks = (data.tracks || []).filter(t => {
                const key = waveKey(t);
                if (excluded.has(key) || t.video_id === currentTrack?.video_id || unavailableWave.get(key) > Date.now()) return false;
                excluded.add(key);
                return true;
            });
            if (!tracks.length) {
                status.textContent = data.hint || "Не нашли новых треков. Попробуй другое настроение.";
                return;
            }
            leaveWave();
            moodSession = session;
            session.basis = data.basis || prompt;
            queueOrigin = "mood";
            queue = tracks.slice(0, RADIO_LIMIT);
            shuffleSession = null;
            repeatOne = false;
            byId("loop-one").setAttribute("aria-pressed", "false");
            session.tracks = queue.slice();
            clearSearchView();
            setActiveNav("nav-mood");
            playAt(0);
            showHud("По настроению · " + session.basis);
        } catch {
            if (valid()) status.textContent = "Подборка недоступна. Попробуй ещё раз.";
        } finally {
            if (request === pending) {
                pending = null;
                updateControls();
            }
        }
    };
})();
