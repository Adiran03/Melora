(() => {
    const byId = id => document.getElementById(id);
    const dialog = byId("account-dialog");
    const player = byId("audio-player");
    const summary = byId("account-summary");
    const stats = byId("account-stats");
    const list = byId("account-list");
    const profileStatus = byId("account-status");
    const welcomeStatus = byId("welcome-status");
    const welcomeLogin = byId("welcome-login");
    const addAccount = byId("account-add");
    const management = byId("account-management");
    const buttons = [welcomeLogin, addAccount];
    let active = null;
    let lastPosition = null;
    let listening = 0;
    let saving = Promise.resolve();
    let operation = 0;
    let timer;

    const root = document.documentElement;
    const initialTheme = root.dataset.theme;
    const picker = byId("own-color");
    const colorStatus = byId("color-status");
    const choices = [
        ["sage", "Шалфей"], ["#44bda8", "Бирюза"], ["#528bfa", "Океан"],
        ["#9865ed", "Лаванда"], ["#ec77af", "Роза"], ["#fa695b", "Коралл"],
        ["#f5ae45", "Янтарь"], ["#939393", "Графит"]
    ];
    let appearanceProfile = null;
    let color = "sage";
    let lastSave = Promise.resolve();
    let revision = 0;

    function paintAppearance() {
        root.classList.toggle("tinted", color !== "sage");
        if (color === "sage") root.style.removeProperty("--chosen");
        else root.style.setProperty("--chosen", color);
        picker.value = color === "sage" ? "#81ad98" : color;
        for (const swatch of byId("palette").children) {
            swatch.setAttribute("aria-pressed", String(swatch.dataset.color === color));
        }
        for (const button of byId("theme-options").children) {
            button.setAttribute("aria-pressed", String(button.dataset.choice === root.dataset.theme));
        }
    }

    function saveAppearance() {
        paintAppearance();
        if (!active) return;
        const id = ++revision;
        const profile = active;
        const body = JSON.stringify({theme: root.dataset.theme, color});
        colorStatus.textContent = "Сохраняем…";
        lastSave = lastSave.then(async () => {
            if (id !== revision) return;
            const result = await fetch("/api/appearance", {
                method: "POST", keepalive: true, body,
                headers: {"Content-Type": "application/json", "X-Melora-Profile": profile}
            });
            if (!result.ok) throw new Error();
            if (id === revision) colorStatus.textContent = "Сохранено";
        }).catch(() => {
            if (id !== revision) return;
            colorStatus.textContent = "Ошибка сохранения";
            if (!dialog.open) showHud("Не удалось сохранить оформление");
        });
    }

    for (const [value,name] of choices) {
        const button = document.createElement("button");
        button.type = "button";
        button.title = name;
        button.setAttribute("aria-label", name);
        button.dataset.color = value;
        button.style.backgroundColor = value === "sage" ? "#81ad98" : value;
        button.onclick = () => { color = value; saveAppearance(); };
        byId("palette").append(button);
    }
    for (const button of byId("theme-options").children) {
        button.onclick = () => { setTheme(button.dataset.choice); saveAppearance(); };
    }
    document.addEventListener("melora-theme-change", saveAppearance);
    picker.oninput = () => {
        root.style.setProperty("--chosen", picker.value);
        root.classList.add("tinted");
    };
    picker.onchange = () => { color = picker.value; saveAppearance(); };
    dialog.addEventListener("close", paintAppearance);
    byId("reset-color").onclick = () => { color = "sage"; saveAppearance(); };

    async function request(path = "", method = "GET") {
        const response = await fetch("/api/accounts" + path, { method, cache: "no-store" });
        const result = await response.json();
        if (!response.ok) throw Object.assign(new Error(result.detail || "Не удалось выполнить действие."), {status:response.status});
        return result;
    }

    let observed = null;
    let lastTick = null;
    const pendingTime = new Map();

    function saveListening() {
        if (!active) return saving;
        if (observed && listening >= 1) {
            const amount = Math.floor(listening);
            listening -= amount;
            const key = JSON.stringify([active, observed.track.video_id, observed.wave]);
            const item = pendingTime.get(key) || {...observed, milliseconds:0, profile:active};
            item.milliseconds += amount;
            pendingTime.set(key, item);
        }
        for (const [key,item] of pendingTime) {
            if (item.profile !== active) continue;
            pendingTime.delete(key);
            const pending = (async()=>{
                while (item.milliseconds>0 && active===item.profile) {
                    const milliseconds=Math.min(30000,item.milliseconds);
                    const response=await fetch("/api/listening-time", {
                        method:"POST", keepalive:true,
                        headers:{"Content-Type":"application/json","X-Melora-Profile":item.profile},
                        body:JSON.stringify({milliseconds, track:item.track, wave:item.wave})
                    });
                    if (!response.ok) throw new Error();
                    item.milliseconds-=milliseconds;
                }
            })().catch(() => {
                if (active !== item.profile) return;
                const retry = pendingTime.get(key) || {...item, milliseconds:0};
                retry.milliseconds += item.milliseconds;
                pendingTime.set(key,retry);
            });
            saving = Promise.all([saving,pending]).then(() => {});
        }
        return saving;
    }

    // One vote per playback. A manual positive claims the vote before any
    // asynchronous work so an immediate Next cannot also record a skip.
    let vote = null, startedAt = null, stalledAt = null;
    let lastBatch = null, missedVotes = 0, pendingVotes = 0;
    window.meloraWaveApplied = (info, tracks, taste) => {
        if (!info || !active) return; // Track radio is independent of the profile.
        lastBatch = {
            profile:active, ...info, taste, at:Date.now(), size:tracks.length,
            adjusted:tracks.filter(t => t.wave_delta).map(t => ({
                name:t.artist + " — " + t.title, artist:t.artist, delta:t.wave_delta,
                source:t.wave_source, factors:t.wave_factors
            })).sort((a,b) => Math.abs(b.delta)-Math.abs(a.delta))
        };
    };
    const quality = [];
    function measurePlayer(type, value = 0) {
        const at = performance.now();
        quality.push({type, value, at});
        if (quality.length > 600) quality.shift();
    }
    // Keep the playback origin even when the drawer closes or the queue changes
    // under a playing track. The artist page is distinct from the wave's artist arm.
    function reactionSource() {
        if (queueOrigin === "artist") return "artist_page";
        if (queueOrigin !== "wave") return queueOrigin;
        if (waveMode === "track") return "track_wave";
        return currentTrack.wave_source || (currentTrack.liked ? "liked" : "wave");
    }
    function reactionGoal() {
        return Number.isFinite(player.duration) && player.duration > 0 ? Math.max(10, player.duration * .75) : 0;
    }
    function sendVote(enjoyed, manual = false) {
        if (!vote || !active || active !== vote.profile || currentTrack !== vote.track) return;
        const retry = manual && vote.manualId && vote.saveState === "failed";
        if (vote.sent && !retry) return;
        if (manual) {
            vote.manualId ??= Array.from(crypto.getRandomValues(new Uint8Array(16)),
                b => b.toString(16).padStart(2,"0")).join("");
            if (retry) missedVotes = Math.max(0, missedVotes - 1);
        }
        vote.sent = true;
        vote.saveState = "pending";
        const submitted = vote;
        submitted.enjoyed = enjoyed;
        const {artist, title} = vote.track;
        const profile = active;
        pendingVotes++;
        syncCreditButtons();
        const body = JSON.stringify({artist, title, source:submitted.source, enjoyed, reason:submitted.reason,
            manual_id:submitted.manualId, manual_video:manual ? submitted.track.video_id : undefined});
        const post = () => fetch("/api/wave-feedback", {
            method:"POST", keepalive:true,
            headers:{"Content-Type":"application/json","X-Melora-Profile":profile}, body
        }).then(async response => {
            if (!response.ok || !(await response.json()).ok) throw new Error();
        });
        const pending = post().catch(error => {
            if (!manual || active !== profile) throw error;
            return post(); // Same manual_id even if the first response was lost.
        }).then(() => {
            submitted.saveState = "saved";
            if (active === profile && !submitted.wave) window.meloraDirectReaction?.();
        }).catch(() => {
            submitted.saveState = "failed";
            if (active === profile) missedVotes++;
        }).finally(() => {
            if (active !== profile) return;
            pendingVotes--;
            syncCreditButtons();
            if (manual && submitted.saveState === "failed") showHud("Не удалось засчитать песню");
            if (learningOpen && admin.open) {
                updateLiveReaction();
                void updateMonitor();
            }
        });
        saving = Promise.all([saving,pending]).then(() => {});
    }
    window.meloraPlayerEvent = event => {
        if (event === "cancel") {
            startedAt = stalledAt = null;
        } else if (event === "start") {
            startedAt = performance.now();
            stalledAt = null;
            vote = {source:reactionSource(), wave:queueOrigin === "wave",
                    track:currentTrack, profile:active, seconds:0, sent:false};
            if (isRadio()) vote.reason = currentTrack.wave_reason;
            syncCreditButtons();
            if (learningOpen && admin.open) updateLiveReaction();
        } else if (event === "failed") {
            startedAt = stalledAt = vote = null;
            syncCreditButtons();
            measurePlayer("failed");
        } else if (event === "skip" && vote && !vote.sent && !vote.explicitLike && !pendingLikes.has(vote.track.video_id) &&
                   vote.source !== "search" && currentTrack === vote.track && playbackWanted &&
                   !player.ended && !player.seeking && !player.error && !player.muted && volumeLevel > 0) {
            // Only an explicit Next during normal startup counts before "playing".
            // Retries, stalls and automatic failover are not music preferences.
            if (!playbackRecorded) {
                if (startedAt !== null && performance.now() - startedAt < 2000 &&
                    !recoveryAttempts && offlinePosition === null &&
                    navigator.onLine && readyAudio(currentTrack)?.via !== "unavailable") sendVote(false);
                return;
            }
            if (player.paused || buffering || stalledAt !== null) return;
            sampleTime();
            if (vote.seconds < 15 && (!Number.isFinite(player.duration) || vote.seconds < player.duration * .3))
                sendVote(false);
        }
    };
    player.addEventListener("waiting", () => {
        if (startedAt === null && stalledAt === null && !player.seeking && !player.paused)
            stalledAt = performance.now();
    });
    player.addEventListener("playing", () => {
        if (!playbackWanted || player.paused || playbackLookup) return;
        const now = performance.now();
        if (startedAt !== null) measurePlayer("start", now-startedAt);
        else if (stalledAt !== null && now-stalledAt >= 500) measurePlayer("stall", now-stalledAt);
        startedAt = stalledAt = null;
    });
    player.addEventListener("pause", () => { stalledAt = null; });
    player.addEventListener("seeking", () => { stalledAt = null; });

    function playedSeconds(from,to) {
        // iOS may suspend JS while the native element keeps playing. Count
        // only intervals the media element actually rendered across a gap.
        let total=0;
        const ranges=player.played;
        for(let i=0;i<ranges.length;i++)
            total+=Math.max(0,Math.min(to,ranges.end(i))-Math.max(from,ranges.start(i)));
        return total;
    }
    function sampleTime() {
        const now = performance.now();
        const position = player.currentTime;
        if (observed && active && volumeLevel > 0 && !player.muted && !player.seeking && lastPosition !== null) {
            const delta = position - lastPosition;
            const elapsed = (now - lastTick) / 1000;
            // Seek jumps must never be treated as listening, even with delayed events.
            if (delta > 0 && delta <= elapsed * Math.max(1,player.playbackRate) + 0.35) {
                const heard=delta<=30 ? delta : playedSeconds(lastPosition,position);
                listening += heard * 1000;
                if (vote && !vote.sent && currentTrack === vote.track && observed.track.video_id === currentTrack.video_id) {
                    vote.seconds += heard;
                    const goal = reactionGoal();
                    if (goal && vote.seconds >= goal) sendVote(true);
                }
            }
            if (listening >= 15000) void saveListening();
        }
        lastPosition = position;
        lastTick = now;
    }
    function finishSegment() {
        if (observed && !player.seeking) sampleTime();
        void saveListening();
        lastPosition = null;
        observed = null;
        listening = 0;
    }
    player.addEventListener("playing", () => {
        if (!currentTrack || player.paused || !active) return;
        finishSegment();
        const {video_id,title,artist,duration} = currentTrack;
        const wave = vote?.track === currentTrack ? vote.wave : queueOrigin === "wave";
        observed = {track:{video_id,title,artist,duration:duration || ""}, wave};
        sampleTime();
    });
    player.addEventListener("timeupdate", () => {
        if (observed && !player.seeking && !player.paused) sampleTime();
    });
    player.addEventListener("seeking", () => { lastPosition = null; });
    document.addEventListener("visibilitychange",()=>{
        if(observed && !player.seeking) sampleTime();
        void saveListening();
    });
    window.addEventListener("online",saveListening);
    for (const event of ["emptied","pause","ended"]) player.addEventListener(event, finishSegment);
    window.addEventListener("pagehide", finishSegment);
    window.flushListening = saveListening;

    window.meloraLikeSignal = (id, liked) => {
        if (vote?.track.video_id === id) vote.explicitLike = liked;
    };

    function resetLogin() {
        operation++;
        clearTimeout(timer);
        welcomeLogin.disabled = false;
        addAccount.disabled = false;
    }

    async function change(path, method) {
        resetLogin();
        try {
            pauseAudio();
            await saveListening();
            await lastSave;
            await request(path, method);
            location.reload();
        } catch (error) {
            profileStatus.textContent = error.message;
        }
    }

    function profileAvatar(profile) {
        const avatar = document.createElement("div");
        avatar.className = "profile-avatar";
        avatar.textContent = Array.from(profile.name)[0]?.toLocaleUpperCase("ru") || "M";
        if (profile.avatar) {
            const photo = document.createElement("img");
            photo.alt = "";
            photo.src = profile.avatar;
            photo.onerror = () => photo.remove();
            avatar.append(photo);
        }
        avatar.setAttribute("aria-hidden", "true");
        return avatar;
    }

    function showIdentity(profile) {
        const avatar = profileAvatar(profile);
        const identity = document.createElement("div");
        const name = document.createElement("strong");
        name.textContent = profile.name;
        const handle = document.createElement("span");
        handle.textContent = profile.username ? "@" + profile.username : "Аккаунт Telegram";
        identity.append(name, handle);
        summary.replaceChildren(avatar, identity);
        byId("account-button").replaceChildren(profileAvatar(profile));
    }

    function metric(value, label) {
        const box = document.createElement("div");
        const number = document.createElement("strong");
        const description = document.createElement("span");
        number.textContent = value;
        description.textContent = label;
        box.append(number, description);
        return box;
    }

    function showDeletion(profile, row, trigger) {
        list.querySelector(".delete-account")?.remove();
        const box = document.createElement("div");
        box.className = "delete-account";
        const title = document.createElement("strong");
        title.textContent = "Удалить профиль «" + profile.name + "» с этого компьютера?";
        const prompt = document.createElement("p");
        prompt.textContent = "Лайки, плейлисты и история этого профиля будут удалены без возможности восстановления. Аккаунт Telegram сохранится.";
        const actions = document.createElement("div");
        actions.className = "profile-confirm";
        const cancel = document.createElement("button");
        cancel.type = "button";
        cancel.textContent = "Отмена";
        cancel.onclick = () => { box.remove(); trigger.focus(); };
        const confirm = document.createElement("button");
        confirm.type = "button";
        confirm.className = "profile-danger";
        confirm.textContent = "Удалить профиль";
        confirm.onclick = () => {
            box.remove();
            change("/" + profile.id, "DELETE");
        };
        actions.append(cancel, confirm);
        box.append(title, prompt);
        if (!byId("share").hidden) {
            const note = document.createElement("p");
            note.textContent = "Если делишься статистикой, её копию можно удалить перед этим в разделе «Конфиденциальность» этого профиля.";
            box.append(note);
        }
        box.append(actions);
        row.append(box);
        cancel.focus({preventScroll:true});
        box.scrollIntoView({block:"nearest"});
    }
    management.ontoggle = () => {
        if (!management.open) list.querySelector(".delete-account")?.remove();
        else management.scrollIntoView({block:"nearest"});
    };

    function render(data) {
        if (active !== data.active) {
            lastBatch = vote = null;
            pendingVotes = missedVotes = 0;
        }
        active = data.active;
        document.body.dataset.profile = active || "";
        document.body.dataset.session = active ? "signed-in" : "signed-out";
        const current = data.profiles.find(profile => profile.id === active);
        resetLogin();
        if (!current) {
            clearTimeout(panelTimer);
            panelGeneration++;
            canCredit = false;
            syncCreditButtons();
            return;
        }
        if (appearanceProfile !== active) {
            appearanceProfile = active;
            const saved = data.appearance;
            color = saved?.color || "sage";
            setTheme(saved?.theme || initialTheme);
            paintAppearance();
        }
        showIdentity(current);
        privacy(data);
        const minutes = Math.floor(data.seconds / 60);
        stats.replaceChildren(
            metric(String(data.likes), "Лайки"),
            metric(`${Math.floor(minutes / 60)} ч ${minutes % 60} мин`, "Время прослушивания")
        );

        list.replaceChildren();
        byId("account-count").textContent = data.profiles.length;
        for (const profile of [current, ...data.profiles.filter(p => p.id !== active)]) {
            const row = document.createElement("li");
            const label = document.createElement("div");
            label.className = "account-name";
            const name = document.createElement("strong");
            name.textContent = profile.name;
            const handle = document.createElement("small");
            handle.textContent = profile.username ? "@" + profile.username : "Telegram";
            label.append(name, handle);
            row.append(profileAvatar(profile), label);
            if (profile.id === active) {
                const state = document.createElement("span");
                state.className = "account-active";
                state.textContent = "Активен";
                row.append(state);
            } else {
                const select = document.createElement("button");
                select.type = "button";
                select.textContent = "Выбрать";
                select.setAttribute("aria-label", "Переключиться на " + profile.name);
                select.onclick = () => change("/" + profile.id + "/switch", "POST");
                row.append(select);
            }
            const remove = document.createElement("button");
            remove.type = "button";
            remove.className = "remove-profile";
            remove.title = "Удалить профиль «" + profile.name + "» с этого компьютера";
            remove.setAttribute("aria-label", remove.title);
            remove.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7m4-7v7"/></svg>';
            remove.onclick = () => showDeletion(profile, row, remove);
            row.append(remove);
            list.append(row);
        }
    }

    window.refreshLibraryStats = async () => {
        try {
            const data = await request();
            if (data.active !== active) return;
            const minutes = Math.floor(data.seconds/60);
            stats.replaceChildren(metric(String(data.likes), "Лайки"),
                metric(Math.floor(minutes/60)+" ч "+minutes%60+" мин", "Время прослушивания"));
        } catch {}
    };
    async function loadProfile(open) {
        if (open) {
            profileStatus.textContent = "";
            management.open = false;
            if (!dialog.open) dialog.showModal();
            dialog.scrollTop = 0;
        }
        try {
            await saveListening();
            render(await request());
            const account = active;
            const first = window.libraryStart(account);
            if (!open && account) {
                await Promise.race([first,new Promise(resolve=>setTimeout(resolve,3500))]);
                if (active===account) void loadWave(false);
            }
        } catch (error) {
            const status = open ? profileStatus : welcomeStatus;
            status.textContent = error.message;
            if (!open) {
                document.body.dataset.session = "signed-out";
                welcomeLogin.disabled = false;
            }
        }
    }

    byId("account-button").addEventListener("click", () => loadProfile(true));
    byId("account-signout").addEventListener("click", () => change("/local/switch", "POST"));
    dialog.addEventListener("close", resetLogin);

    async function signIn() {
        resetLogin();
        const id = operation;
        const status = dialog.open ? profileStatus : welcomeStatus;
        for (const button of buttons) button.disabled = true;
        status.textContent = "Подключаемся к Telegram… Первый запуск сервера может занять минуту.";
        async function telegramRequest(path) {
            const start = performance.now();
            for (const delay of [2000, 4000, 8000, 12000, 16000, 20000, 0]) {
                if (id !== operation) return;
                try {
                    return await request(path, "POST");
                } catch (error) {
                    if (id !== operation) return;
                    if ((error.status !== 503 && error.status !== 502) || !delay ||
                        performance.now() - start + delay > 75000) throw error;
                    status.textContent = "Сервер входа пока не отвечает. Повторим автоматически через " + delay/1000 + " с.";
                    await new Promise(resolve => setTimeout(resolve,delay));
                    if (id === operation) status.textContent = "Повторяем подключение…";
                }
            }
        }
        try {
            await saveListening();
            if (id !== operation) return;
            const login = await telegramRequest("/telegram");
            if (id !== operation) return;
            status.textContent = "Подтверди вход в Telegram. Melora войдёт автоматически.";
            for (const button of buttons) button.disabled = false;

            async function check() {
                try {
                    await saveListening();
                    if (id !== operation) return;
                    const result = await telegramRequest("/telegram/" + login.claim + "/check");
                    if (id !== operation) return;
                    if (result.complete) location.reload();
                    else {
                        status.textContent = "Подтверди вход в Telegram. Melora войдёт автоматически.";
                        timer = setTimeout(check, 2500);
                    }
                } catch (error) {
                    if (id !== operation) return;
                    resetLogin();
                    status.textContent = error.message;
                }
            }
            timer = setTimeout(check, 1500);
        } catch (error) {
            if (id !== operation) return;
            resetLogin();
            status.textContent = error.message;
        }
    }

    for (const button of buttons) button.addEventListener("click", signIn);
    const admin = byId("people");
    const directoryButton = byId("directory");
    const share = byId("share");
    const notice = byId("update-notice");
    let sharing = false, connected = false, adminReady = false, busy = false;
    let generation = 0, syncTimer, expiry;
    let panelGeneration = 0, panelTimer;
    function applyPanel(enabled, data) {
        canCredit = enabled;
        excludedTracks = new Set(data.learning_exclusions || []);
        directoryButton.hidden = !enabled;
        if (!enabled && admin.open) admin.close();
        syncCreditButtons();
    }

    async function renewPanel(profile, version) {
        if (profile !== active || version !== panelGeneration) return;
        let delay = 55000;
        try {
            const response = await fetch("/api/accounts/panel-status", {
                method:"POST", cache:"no-store", headers:{"X-Melora-Profile":profile},
                signal: AbortSignal.timeout(14000)
            });
            if (!response.ok) throw new Error();
            const data = await response.json();
            if (profile !== active || version !== panelGeneration) return;
            applyPanel(data.enabled === true, data);
            if (!data.check) return;
        } catch {
            if (profile !== active || version !== panelGeneration) return;
            applyPanel(false, {});
            delay = 20000;
        }
        panelTimer = setTimeout(()=>renewPanel(profile,version),delay);
    }

    function privacy(data) {
        clearTimeout(panelTimer);
        const version = ++panelGeneration;
        byId("listeners-tab").hidden = true;
        applyPanel(!!(data.owner || data.panel), data);
        if (!data.owner && data.panel_check) void renewPanel(active, version);
        sharing = !!data.sharing;
        connected = !!data.connected;
        adminReady = !!data.admin;
        directoryButton.textContent = "Панель администратора";
        share.textContent = sharing ? "Отключить и удалить копию" : connected ? "Поделиться статистикой" : "Подтвердить профиль в Telegram";
    }

    async function community(action, body = {}) {
        const response = await fetch("/api/accounts/community/" + action, {
            method:"POST", cache:"no-store", body:JSON.stringify(body),
            headers:{"Content-Type":"application/json","X-Melora-Profile":active}
        });
        if (response.status === 403) {
            if (action === "diagnostics" || action === "learning" || action === "learning-track") {
                canCredit = false;
                syncCreditButtons();
                admin.close();
                directoryButton.hidden = true;
                throw new Error("Профиль изменился.");
            }
            if (action === "directory") adminReady = false;
            else connected = false;
            throw new Error("Сеанс истёк. Подтверди вход через Telegram.");
        }
        if (!response.ok) throw new Error("Данные недоступны. Попробуй позже.");
        return response.json();
    }
    async function sync(action) {
        if (busy || !active || (action === "sync" && (!sharing || !connected))) return;
        busy = share.disabled = true;
        try {
            await saveListening();
            const result = await community(action);
            sharing = result.sharing;
            byId("share-status").textContent = sharing ? "Синхронизировано" : "Копия удалена";
        } catch (error) {
            byId("share-status").textContent = error.message;
        } finally {
            busy = share.disabled = false;
            share.textContent = !connected ? "Подтвердить профиль в Telegram" :
                sharing ? "Отключить и удалить копию" : "Поделиться статистикой";
        }
    }
    share.onclick = () => connected ? sync(sharing ? "disable" : "enable") : signIn();
    setInterval(() => sync("sync"), 300000);
    document.addEventListener("melora-like-change", () => {
        clearTimeout(syncTimer);
        syncTimer = setTimeout(() => sync("sync"), 4000);
    });

    const people = byId("people-list");
    const formatDate = stamp => new Date(stamp * 1000).toLocaleString("ru", {dateStyle:"short", timeStyle:"short"});
    const handle = user => user.handle ? "@" + user.handle : "ID " + user.id;
    function label(tag, text) {
        const el = document.createElement(tag);
        el.textContent = text;
        return el;
    }
    let previousOffset = 0;
    const monitor = byId("monitor");
    const content = byId("monitor-content");
    const status = byId("monitor-status");
    const refresh = byId("monitor-refresh");
    let poll;
    const operations = {mood:"Настроение",wave:"Моя волна", search:"Поиск", match:"Подбор аудио", audio:"Аудиопоток",
                        artist:"Артисты", directory:"Слушатели"};
    const latency = ms => ms >= 1000 ? (ms / 1000).toFixed(1) + " с" : Math.round(ms) + " мс";
    let learningOpen = false, liveTimer;
    function selectPanel(show, learning = false) {
        learningOpen = learning;
        clearInterval(liveTimer);
        if (learning) liveTimer = setInterval(updateLiveReaction, 500);
        content.classList.toggle("learning",learning);
        content.replaceChildren();
        status.classList.remove("attention");
        status.textContent = "Обновляем…";
        byId("learning-tab").setAttribute("aria-pressed", String(learning));
        clearTimeout(poll);
        monitor.hidden = !show;
        syncCreditButtons();
        people.hidden = show;
        byId("monitor-tab").setAttribute("aria-pressed", String(show && !learning));
        byId("listeners-tab").setAttribute("aria-pressed", String(!show));
        byId("people-nav").hidden = byId("people-back").hidden = true;
        admin.scrollTop = 0;
    }
    const sourceNames = {
        wave:"Моя волна", track_wave:"Волна по треку", related:"Волна · похожий артист",
        artist:"Волна · знакомый артист", recording:"Волна · похожая песня", liked:"Волна · из любимого",
        search:"Поиск", likes:"Любимое", playlist:"Плейлист", mood:"Настроение",
        artist_page:"Страница артиста", album:"Альбом"
    };
    function element(tag, cls, text = "") {
        const el = label(tag, text);
        el.className = cls;
        return el;
    }
    function reactionLabel(positive, manual) {
        const el = element("span","reaction-pill" + (positive ? "" : " skipped"),
            manual ? "Вручную" : positive ? "Засчитано" : "Пропуск");
        el.title = manual ? "Ты нажал «Засчитать»" : positive ? "Ты прослушал не меньше 75% песни" : "Ты быстро переключил трек";
        return el;
    }

    let writingLearning = false, canCredit = false;
    let excludedTracks = new Set();
    function syncCreditButtons() {
        const main = byId("player-credit");
        const diagnostic = byId("monitor-credit");
        const current = canCredit && vote && vote.profile === active && vote.track === currentTrack ? vote : null;
        main.hidden = !canCredit;
        byId("monitor-credit-row").hidden = !current || learningOpen;
        if (!current) {
            main.disabled = true;
            main.dataset.credited = "false";
            main.title = "Засчитать · сначала включи песню";
            main.onclick = diagnostic.onclick = null;
            return;
        }
        const enabled = !excludedTracks.has(learningKey(current.track));
        const retry = current.manualId && current.saveState === "failed";
        const saved = current.saveState === "saved" && current.enjoyed;
        const caption = !enabled ? "Исключена" : retry ? "Повторить" : saved ? "Засчитано" :
            current.saveState === "pending" ? "Сохраняем…" : current.sent ? "Оценено" : "Засчитать";
        const title = !enabled ? "Песня исключена из обучения" : caption === "Засчитать" ?
            "Засчитать для рекомендаций и продолжить слушать" : caption;
        byId("monitor-song").textContent = current.track.title + " — " + current.track.artist;
        main.dataset.credited = String(!!(enabled && saved));
        main.setAttribute("aria-label", title);
        diagnostic.textContent = caption;
        for (const button of [main,diagnostic,byId("learn-credit")]) {
            if (!button) continue;
            const timer = button.id === "learn-credit";
            if (timer) {
                button.hidden = enabled && current.sent && !retry;
                button.textContent = enabled ? caption : "К исключённым";
            }
            button.disabled = writingLearning || (enabled ? current.sent && !retry : !timer);
            button.title = title;
            button.onclick = () => {
                if (!canCredit || current !== vote || currentTrack !== current.track || writingLearning) return;
                if (!enabled) {
                    byId("learn-filter-excluded")?.click();
                    byId("learn-filter-excluded")?.scrollIntoView({block:"center"});
                    return;
                }
                sendVote(true, true);
                updateLiveReaction();
            };
        }
    }
    function learningKey({artist, title}) {
        const a = artist.split(",")[0].split("feat")[0].split("ft.")[0].toLowerCase().replace(/[^a-zа-яё0-9]+/g,"");
        const t = title.toLowerCase().replace(/[\(\[].*?[\)\]]/g,"").replace(/[^a-zа-яё0-9]+/g,"");
        return (a || artist.trim().toLowerCase())+"::"+(t || title.trim().toLowerCase());
    }

    function reasonText(row) {
        if (row.reason) return row.reason;
        const manual = {search:"из поиска", likes:"из «Любимого»", playlist:"из плейлиста",
            artist_page:"со страницы артиста", album:"из альбома"};
        if (manual[row.source]) return "Песня включена "+manual[row.source]+". Волна её не подбирала.";
        const origins = {related:"Похожий исполнитель.", recording:"Похожая песня.", liked:"Из «Любимого».",
            artist:"Знакомый исполнитель.", mood:"Подборка по настроению.", track_wave:"Волна по треку."};
        return (origins[row.source] || "Моя волна.")+" Подробности этого подбора не сохранились.";
    }

    function explain(box, row) {
        const lines = reasonText(row).split("\n").filter(Boolean);
        const content = element("div","track-reasons");
        for (const line of lines) {
            const score = line.match(/^(.*?) · ([+−-][\d,]+) к оценке$/);
            if (!score) content.append(label("p",line));
            else {
                const item = element("div","learn-score"+(score[2].startsWith("-")?" skipped":""));
                item.append(label("span",score[1]), label("strong",score[2]));
                item.title = "Изменение оценки трека при подборе";
                content.append(item);
            }
        }
        box.append(content);
    }

    function learningSwitch(row, id) {
        const {artist, title} = row;
        const enabled = !excludedTracks.has(learningKey(row));
        const btn = element("button","learn-switch",enabled ? "Учитывать" : "Выключено");
        btn.id = id;
        btn.type = "button";
        btn.setAttribute("role","switch");
        btn.setAttribute("aria-checked", String(enabled));
        btn.setAttribute("aria-label","Учитывать в рекомендациях · "+artist+" — "+title);
        btn.title = enabled ? "Не учитывать эту песню при подборе музыки" : "Снова учитывать эту песню";
        btn.onclick = async () => {
            if (writingLearning) return;
            writingLearning = true;
            syncCreditButtons();
            const profile = active;
            clearTimeout(poll);
            ++generation;
            btn.disabled = refresh.disabled = true;
            try {
                const data = await community("learning-track",{artist,title,enabled:!enabled});
                if (active !== profile) return;
                lastBatch = null;
                window.meloraLearningChanged?.();
                if (admin.open && learningOpen) {
                    paintLearning(data);
                    status.textContent = enabled ? "Песня исключена из обучения. Лайки и история сохранены." :
                        "Песня снова участвует в обучении.";
                }
            } catch (error) {
                if (admin.open && learningOpen && active === profile) {
                    status.classList.add("attention");
                    status.textContent = "Не удалось изменить настройку. Попробуй ещё раз.";
                }
            } finally {
                writingLearning = false;
                syncCreditButtons();
                btn.disabled = refresh.disabled = false;
                if (admin.open && learningOpen) {
                    clearTimeout(poll);
                    poll = setTimeout(updateMonitor, 5000);
                }
            }
        };
        return btn;
    }

    // Display the same elapsed time and save state that the feedback writer uses.
    function updateLiveReaction() {
        if (!learningOpen || !admin.open) return;
        const live = byId("learn-now");
        if (!live) return;
        const visible = vote && vote.profile === active && vote.track === currentTrack;
        live.hidden = !visible;
        const why = byId("learn-current");
        why.hidden = !visible && !(isRadio() && currentTrack && queue[currentIndex] === currentTrack);
        if (why.hidden) return;
        const enabled = !excludedTracks.has(learningKey(currentTrack));
        const context = visible ? vote : currentTrack;
        if (why.context !== context) {
            why.context = context;
            const details = byId("learn-reason");
            details.querySelector(".track-reasons")?.remove();
            details.querySelector("small").textContent = currentTrack.title;
            explain(details,visible ? vote : {source:reactionSource(),reason:currentTrack.wave_reason});
        }
        if (!visible) return;
        const title = byId("learn-song");
        const name = currentTrack.title + " — " + currentTrack.artist + " · " + sourceNames[vote.source];
        title.title = name;
        if (title.textContent !== name) title.textContent = name;
        const art = byId("learn-art");
        const url = byId("cover-img").getAttribute("src") || "/static/cover-placeholder.svg";
        if (art.getAttribute("src") !== url) art.src = url;
        const goal = reactionGoal();
        const left = Math.ceil(goal - vote.seconds);
        const progress = byId("learn-progress");
        const done = vote.saveState === "saved";
        progress.value = done && vote.enjoyed ? 1 : goal ? Math.min(1, vote.seconds / goal) : 0;
        progress.hidden = !enabled;
        const state = !enabled ? "Исключена из обучения" : vote.saveState === "failed" ? "Не удалось сохранить" :
            done ? (vote.manualId ? "Засчитано вручную" : vote.enjoyed ? "Прослушивание засчитано" : "Пропуск сохранён") :
            vote.sent ? "Сохраняем…" : player.error ? "Ошибка воспроизведения" :
            player.paused ? "Пауза" : player.muted || volumeLevel === 0 ? "Звук выключен" :
            buffering || !goal ? "Загрузка…" : "До зачёта " + fmtTime(Math.max(0,left));
        const note = byId("learn-remaining");
        if (note.textContent !== state) note.textContent = state;
    }

    function paintLearning(data) {
        const {seq, recent, outcomes, analyzed, excluded = []} = data.learning;
        excludedTracks = new Set(excluded.map(t=>t.signature));
        const included = recent.filter(r=>r.enabled !== false);
        const batch = lastBatch?.profile === active ? lastBatch : null;
        const pending = batch && (seq !== batch.seq || data.samples !== batch.used);
        const clock = stamp => new Date(stamp).toLocaleTimeString("ru-RU", {hour:"2-digit", minute:"2-digit"});
        const notice = missedVotes ? "Не сохранилось реакций за сеанс — " + missedVotes :
            pendingVotes ? "Сохраняем реакцию…" : !seq && recent.length ? "Все реакции исключены из обучения" :
            !seq ? "Ждём первую реакцию в любом разделе" :
            !batch || pending ? "Реакции сохранены, ждём следующую подборку" :
            "Реакции учтены в последней подборке";
        status.classList.toggle("attention", missedVotes > 0);
        if (status.textContent !== notice) status.textContent = notice;

        const key = JSON.stringify([data,batch]);
        const old = content.firstElementChild;
        if (old?.snapshot === key) return;
        const focusId = content.contains(document.activeElement) ? document.activeElement.id : "";
        const expanded = new Set([...content.querySelectorAll("details[open]")].map(el=>el.id));
        const details = (id, name) => {
            const box = element("details","learn-details");
            box.id = id;
            box.open = expanded.has(id);
            const toggle = label("summary",name);
            toggle.id = id+"-toggle";
            box.append(toggle);
            return box;
        };
        const summary = element("section","learn-summary");
        summary.snapshot = key;
        if (data.samples) {
            const percent = Math.round(100 * data.positive / data.samples);
            const dial = element("strong","learn-dial",percent+"%");
            dial.style.setProperty("--share",percent+"%");
            const stats = element("div","learn-overview");
            stats.append(label("small","Реакций за 30 дней · "+data.samples));
            stats.append(label("h3","Доля положительных реакций"));
            const legend = element("div","learn-legend");
            legend.append(label("span","Засчитано · "+data.positive),label("span","Пропуски · "+(data.samples-data.positive)));
            const bars = element("div","signal-bars");
            bars.title = "Последние реакции по порядку, новые справа";
            bars.setAttribute("aria-hidden","true");
            const last = outcomes.slice(0,20);
            for (let i=last.length-1;i>=0;i--) {
                const mark = element("i",last[i] ? "listen" : "skip");
                const row = included[i];
                if (row) mark.title = [row.artist, row.title, row.enjoyed ? "Засчитано" : "Пропуск"].filter(Boolean).join(" · ");
                bars.append(mark);
            }
            const tip = last.length < 20 ? "Новые реакции справа" : "Последние 20 реакций · новые справа";
            stats.append(legend,bars,label("small",tip));
            summary.append(dial,stats);
        } else {
            summary.classList.add("learn-empty");
            summary.append(label("h3",recent.length ? "Нет активных реакций" : "Как появится первая реакция"),label("p",
                recent.length ? "Включи «Учитывать» у нужных песен в истории." :
                "Нажми «Засчитать» рядом с таймером или дослушай песню до автоматического зачёта."));
        }
        const live = element("div","learn-now");
        live.id = "learn-now";
        live.hidden = true;
        const art = label("img","");
        art.alt = "";
        art.id = "learn-art";
        const title = label("strong","");
        title.id = "learn-song";
        const remaining = label("span","");
        remaining.id = "learn-remaining";
        const credit = element("button","learn-credit","Засчитать");
        credit.id = "learn-credit";
        credit.type = "button";
        const controls = element("div","learn-timer");
        controls.append(remaining,credit);
        const progress = label("progress","");
        progress.id = "learn-progress";
        progress.setAttribute("aria-label","До зачёта прослушивания");
        progress.max = 1;
        live.append(art,title,controls,progress);
        summary.append(live);

        const insight = details("learn-impact","Почему эти треки в волне");
        insight.classList.add("wave-impact");
        const stamp = label("small",batch ? "Учтено реакций · "+batch.used+"   /   "+clock(batch.at) : "Пока нет данных");
        insight.firstChild.append(stamp);
        if (!batch) {
            insight.append(label("p","Здесь появятся примеры из следующей подборки и причины их оценки."));
        } else {
            const raised = batch.adjusted.filter(t=>t.delta>0).length;
            const lowered = batch.adjusted.length-raised;
            if (batch.taste) {
                const {likes, artists, direct, total, recent} = batch.taste;
                const stats = element("div", "taste-stats");
                for (const [title,value] of [["В основе волны",total],["Из любимого",likes],["Артистов в лайках",artists]]) {
                    const item = element("div", "");
                    item.append(label("strong",String(value)),label("small",title));
                    stats.append(item);
                }
                insight.append(stats);
                if (recent) insight.append(label("p","Дополнительный вес у свежих лайков — "+recent+". Они уже входят в общее число."));
                if (direct) insight.append(label("p","Засчитано песен, выбранных тобой в других разделах — "+direct+"."));
            }
            insight.append(label("p","Треков в последней подборке — "+batch.size+". Бонус получили "+raised+
                ", штраф — "+lowered+", без изменений — "+(batch.size-raised-lowered)+"."));
            if (batch.adjusted.length) {
                insight.append(label("p","Ниже — примеры из очереди. Баллы влияют на порядок треков. Твои реакции на артиста учитываются и для его новых песен."));
                const signed = n => (n>0?"+":"")+n.toLocaleString("ru-RU");
                const artists = new Set();
                for (const t of batch.adjusted) {
                    if (artists.has(t.artist)) continue;
                    artists.add(t.artist);
                    const line = element("div","learn-score"+(t.delta<0?" skipped":""));
                    const name = label("span",t.name);
                    name.title = t.name;
                    line.append(name,label("strong",signed(t.delta)));
                    const f = t.factors;
                    if (f) {
                        const reasons = [];
                        if (f.artist) reasons.push("Реакции на артиста "+signed(f.artist));
                        if (f.source) reasons.push((sourceNames[t.source] || "Тип рекомендации").replace("Волна · ","")+ " "+signed(f.source));
                        if (f.sound) reasons.push((f.direct_sound?"звук трека ":"звук других песен артиста ")+signed(f.sound));
                        if (reasons.length) line.append(label("small",reasons.join("  ·  ")));
                    }
                    insight.append(line);
                    if (artists.size===3) break;
                }
            }
        }
        if (outcomes.length>=40) {
            const share = list=>list.filter(Boolean).length*5;
            insight.append(label("p","Доля положительных реакций за последние 20 оценок — "+share(outcomes.slice(0,20))+
                "%, в предыдущих 20 — "+share(outcomes.slice(20,40))+"%."));
        }
        const help = details("learn-help","Что волна учитывает");
        help.classList.add("learn-help");
        if (Number.isInteger(analyzed)) help.firstChild.append(label("small","Треков с анализом звука · "+analyzed));
        const rule = (name, text) => {
            const item = label("p","");
            item.append(label("strong",name+" "), text);
            help.append(item);
        };
        const weights = batch?.taste?.weights;
        if (weights) {
            const bars = element("div","taste-weights");
            for (const [key,name] of [["library","Все лайки"],["recent","Последние 20 лайков"],
                    ["listening","Время и дослушивания"],["sound","Сходство звучания"],["explore","Новые артисты"]]) {
                const amount = weights[key];
                const bar = element("div","");
                bar.style.setProperty("--amount", amount+"%");
                const row = element("div","taste-weight");
                row.append(label("span",name),bar,label("strong",amount+"%"));
                bars.append(row);
            }
            help.append(bars);
            rule("Как читать веса.", "Они показывают вклад каждого признака в оценку трека. Доля таких песен в очереди может отличаться. Пропуски снижают оценку, дизлайки исключают песни.");
        }
        rule("Засчитать.", "Нажми кнопку рядом с таймером и можешь сразу переключить песню. Волна получит одну положительную реакцию. Лайк и время прослушивания не изменятся.");
        rule("Автозачёт.", "Песня засчитывается автоматически после 75% трека и минимум 10 секунд прослушивания.");
        rule("Пропуск.", "Если переключить трек в первые 15 секунд и прослушать меньше 30%, волна временно исключит его. Даже мгновенный пропуск учитывается. Лайк в этом прослушивании важнее пропуска.");
        rule("Поиск.", "Долгие прослушивания идут в зачёт. Быстрые переключения в результатах поиска не считаются пропусками.");
        rule("Без реакции.", "Пауза, перемотка и сбой загрузки не считаются пропуском. При выключенном звуке счётчик стоит.");
        rule("Учитывать.", "Выключи переключатель у песни, чтобы её лайк, прослушивания, пропуски и звучание не влияли на рекомендации. Она останется в библиотеке. Вернуть её можно в разделе «Исключены».");
        rule("Подборка.", "В очереди до 10 песен. Когда остаётся 4, волна добавляет новые. У последних 20 активных лайков чуть больше веса.");
        rule("Звучание.", "Musicnn проверяет до четырёх фрагментов на этом ПК. Если вокал под вопросом, он не влияет на подбор. Старые оценки обновляются при прослушивании.");
        rule("История.", "Здесь хранятся до 320 реакций за 30 дней для этого профиля. Свежие реакции важнее. Прослушивания в волне по треку тоже помогают настроить «Мою волну».");
        const info = element("div","learn-info");
        const why = element("div","learn-current");
        why.id = "learn-current";
        const currentReason = details("learn-reason","Почему эта песня");
        currentReason.firstChild.append(label("small",""));
        why.append(currentReason);
        info.append(insight,help,why);

        const history = element("section","learn-history");
        if (recent.length || excluded.length) {
            const head = element("div","learn-head");
            head.append(label("h3","История реакций"));
            const filters = element("div","learn-filters");
            filters.setAttribute("role","group");
            filters.setAttribute("aria-label","Показать реакции");
            const list = element("div","learn-rows");
            let filter = old?.filter ?? "all";
            let limit = old?.limit ?? 5;
            const more = element("button","learn-more","Показать ещё");
            more.type = "button";
            more.id = "learn-more";
            function showRows() {
                for (const item of list.querySelectorAll("details")) {
                    if (item.open) expanded.add(item.id);
                    else expanded.delete(item.id);
                }
                summary.filter = filter;
                summary.limit = limit;
                const rows = filter==="excluded" ? excluded :
                    recent.filter(row=>filter==="all" || (row.enabled !== false && !!row.enjoyed === (filter==="played")));
                for (const btn of filters.children) btn.setAttribute("aria-pressed",String(btn.dataset.filter===filter));
                list.replaceChildren();
                if (!rows.length) list.append(label("p",filter==="excluded" ? "Все песни участвуют в обучении." :
                    filter==="all" ? "Реакций пока нет." : filter==="played" ? "Засчитанных песен пока нет." : "Быстрых пропусков пока нет."));
                for (const row of rows.slice(0,limit)) {
                    const choice = element("div","learn-choice");
                    if (filter==="excluded") {
                        const track = element("div","learn-track");
                        track.append(label("strong", row.title),label("small", row.artist));
                        choice.append(track,learningSwitch(row,"restore-"+list.childElementCount));
                        list.append(choice);
                        continue;
                    }
                    const id = "reaction-"+(row.seq ?? row.stamp);
                    const entry = details(id,"");
                    entry.classList.add("signal-line");
                    const toggle = entry.firstChild;
                    const text = element("span","learn-track");
                    const name = label("strong",row.title || row.artist);
                    name.title = [row.artist,row.title].filter(Boolean).join(" — ");
                    text.append(name,label("small",[row.title && row.artist,sourceNames[row.source]].filter(Boolean).join(" · ")));
                    const stamp = new Date(row.stamp*1000);
                    const when = stamp.toDateString()===new Date().toDateString() ? clock(stamp) :
                        stamp.toLocaleDateString("ru-RU",{day:"2-digit",month:"2-digit"});
                    const time = label("time",when);
                    time.title=stamp.toLocaleString("ru-RU");
                    toggle.append(text,row.enabled === false ? element("small","muted-reaction",row.manual ? "Вручную" : row.enjoyed ? "Прослушано" : "Пропуск") : reactionLabel(row.enjoyed,row.manual),time);
                    const reason = row.manual ? "Ты нажал «Засчитать». Волна получила положительную реакцию без ожидания таймера." :
                        row.enjoyed ? "Ты прослушал не меньше 75% песни. Волна получила положительную реакцию." :
                        "Ты быстро переключил песню. Волна учла это как пропуск, без дизлайка.";
                    const applied = batch && row.seq <= batch.seq;
                    const state = applied ? "Учтено при подборе в "+clock(batch.at)+"." :
                        batch ? "Сохранено для следующей подборки." : "Реакция сохранена в этом профиле.";
                    entry.append(element("strong","reason-title","Почему эта песня"));
                    explain(entry,row);
                    if (row.enabled === false) entry.append(label("p","Эта песня не влияет на новые подборки."));
                    else entry.append(label("p",reason),label("p",state));
                    choice.append(entry);
                    if (row.title) choice.append(learningSwitch(row,id+"-switch"));
                    list.append(choice);
                }
                more.hidden = rows.length<=limit;
                more.textContent = "Показать ещё · "+Math.max(0,Math.min(10,rows.length-limit));
            }
            for (const [value,name] of [["all","Все"],["played","Засчитано"],["skipped","Пропуски"],["excluded","Исключены · "+excluded.length]]) {
                const btn = label("button",name);
                btn.type = "button";
                btn.dataset.filter = value;
                btn.id = "learn-filter-"+value;
                btn.onclick = () => { filter=value; limit=5; showRows(); };
                filters.append(btn);
            }
            more.onclick = () => {
                const start = limit;
                limit+=10;
                showRows();
                list.children[start]?.querySelector("summary,button")?.focus({preventScroll:true});
            };
            head.append(filters);
            history.append(head,element("p","learn-hint","«Учитывать» действует на все прослушивания песни. Лайки сохраняются."),list,more);
            showRows();
        }
        content.replaceChildren(summary,info,history);
        syncCreditButtons();
        updateLiveReaction();
        if (focusId) byId(focusId)?.focus({preventScroll:true});
    }

    function paintMonitor(data) {
        const samples = quality.filter(x => performance.now()-x.at < 600000);
        const starts = samples.filter(x => x.type === "start").map(x => x.value).sort((a,b)=>a-b);
        const stalls = samples.filter(x => x.type === "stall");
        const failures = samples.filter(x => x.type === "failed").length;
        const stalled = stalledAt !== null && performance.now()-stalledAt > 500;
        const mid = Math.floor(starts.length / 2);
        const launch = starts.length ? (starts[mid] + starts[Math.floor((starts.length-1)/2)]) / 2 : null;
        const groups = Object.values(data.groups);
        const errors = groups.reduce((n,g)=>n+g.errors,0);
        const issues = errors || failures || stalled || stalls.length || launch >= 3000 || groups.some(g=>g.p95 >= 3000);
        const state = issues ? "Есть задержки или ошибки" : groups.length || starts.length ? "Сбоев не замечено" : "Пока нет замеров";
        status.textContent = state + " · " + new Date().toLocaleTimeString("ru-RU");
        status.classList.toggle("attention", Boolean(issues));
        const cards = label("div","");
        cards.className = "monitor-cards";
        for (const [name,value,hint] of [
            ["До звука",launch === null ? "—" : latency(launch),"Медиана · запусков " + starts.length],
            ["Буферизация",stalls.length,stalled ? "Идёт сейчас" : "Пауз от 0,5 с"],
            ["Сбои плеера",failures,"Трек недоступен"],
            ["Ошибки API",errors,"Из " + groups.reduce((n,g)=>n+g.count,0) + " запросов"]
        ]) {
            const card = label("div","");
            card.append(label("span",name),label("strong",value),label("small",hint));
            cards.append(card);
        }
        const table = label("table","");
        const header = table.createTHead().insertRow();
        for (const text of ["Сервис","Запросы","P95","Ошибки"]) header.append(label("th",text));
        const body = table.createTBody();
        for (const [key,name] of Object.entries(operations)) {
            const row = body.insertRow(), g = data.groups[key];
            for (const item of [name,g?.count || "—",g ? latency(g.p95) : "—",g?.errors ?? "—"])
                row.insertCell().textContent = item;
            if (g && (g.p95 >= 3000 || g.errors)) row.className = "attention";
        }
        const logs = label("div","");
        if (data.incidents.length) logs.append(label("h3","Последние ошибки и задержки от 3 с"));
        for (const x of data.incidents) {
            const time = new Date(Date.now()-1000*x.age).toLocaleTimeString("ru-RU");
            logs.append(label("p",time + " · " + operations[x.op] + " · HTTP " + x.status + " · " + latency(x.ms)));
        }
        content.replaceChildren(cards, table,
            label("p","Этот ПК · последние 10 мин. P95 — время, за которое пришли заголовки 95% ответов. Прочерк — нет запросов."),
            logs,label("h3","Обучение волны · мой профиль"),
            label("p","Положительных реакций — " + data.positive + "  ·  Быстрых пропусков — " + (data.samples-data.positive) + ". До 320 последних оценок за 30 дней."));
    }
    async function updateMonitor() {
        if (learningOpen && writingLearning) return;
        clearTimeout(poll);
        const seq = ++generation;
        refresh.disabled = true;
        try {
            const data = await community(learningOpen ? "learning" : "diagnostics");
            if (seq === generation && admin.open) (learningOpen ? paintLearning : paintMonitor)(data);
        } catch (error) {
            if (seq !== generation) return;
            content.replaceChildren();
            status.textContent = error.message;
        } finally {
            if (seq === generation && admin.open) {
                refresh.disabled = false;
                poll = setTimeout(updateMonitor, 5000);
            }
        }
    }
    byId("monitor-tab").onclick = () => {
        selectPanel(true);
        byId("people-title").textContent = "Панель администратора";
        updateMonitor();
    };
    byId("learning-tab").onclick = () => {
        selectPanel(true,true);
        byId("people-title").textContent = "Обучение волны";
        updateMonitor();
    };
    refresh.onclick = updateMonitor;
    byId("listeners-tab").onclick = () => loadPeople();
    async function loadPeople(user = null, offset = 0) {
        selectPanel(false);
        const seq = ++generation;
        if (!user) previousOffset = offset;
        byId("people-title").textContent = user ? handle(user) : "Слушатели";
        byId("people-back").hidden = !user;
        byId("people-nav").hidden = true;
        if (!adminReady) {
            people.replaceChildren();
            const note = label("p", connected ?
                "Чтобы открыть список слушателей, подтверди вход через Telegram." :
                "Общая база слушателей не подключена. Диагностика на этом компьютере доступна без неё.");
            people.append(note);
            if (connected) {
                const confirm = label("button","Подтвердить в Telegram");
                confirm.className = "profile-action";
                confirm.onclick = () => {
                    sessionStorage.setItem("openPeople",active);
                    admin.close();
                    signIn();
                };
                people.append(confirm);
            }
            return;
        }
        people.textContent = "Загружаем…";
        try {
            const data = await community("directory", {uid:user?.id, offset});
            if (seq !== generation || !admin.open) return;
            byId("people-title").textContent += " · " + data.total;
            people.replaceChildren();
            if (!data.items.length) people.textContent = user ? "Лайков пока нет" : "Список пуст";
            for (const item of data.items) {
                const row = label("div", "");
                if (user) {
                    row.append(label("strong", item[1]), label("small", item[0]));
                } else {
                    row.append(label("strong", handle(item)), label("small", "Последний вход " + formatDate(item.login)));
                    if (item.synced) {
                        const minutes = Math.floor(item.seconds / 60);
                        const btn = label("button", "♥ " + item.likes + "  ·  " + Math.floor(minutes / 60) + " ч " + minutes % 60 + " мин  ›");
                        btn.className = "profile-action";
                        btn.title = "Открыть лайки · обновлено " + formatDate(item.synced);
                        btn.onclick = () => loadPeople(item);
                        row.append(btn);
                    } else row.append(label("span", "Статистика скрыта"));
                }
                people.append(row);
            }
            people.scrollTop = 0;
            byId("people-nav").hidden = data.total <= 50;
            byId("people-prev").disabled = !offset;
            byId("people-next").disabled = offset+50 >= data.total;
            byId("people-prev").onclick = () => loadPeople(user, offset-50);
            byId("people-next").onclick = () => loadPeople(user, offset+50);
        } catch (error) {
            if (seq !== generation) return;
            people.textContent = error.message;
        }
    }
    byId("people-back").onclick = () => loadPeople(null, previousOffset);
    directoryButton.onclick = () => {
        if (directoryButton.hidden || admin.open) return;
        admin.showModal();
        expiry = setTimeout(() => admin.close(), 900000);
        byId("monitor-tab").click();
    };
    admin.onclose = () => {
        generation++;
        clearTimeout(expiry);
        clearTimeout(poll);
        clearInterval(liveTimer);
        content.replaceChildren();
        status.textContent = "Собираем показатели…";
        people.replaceChildren();
        byId("people-title").textContent = "";
    };
    async function checkUpdates(manual = false) {
        const button = byId("check-version");
        if (!active || button.disabled) return;
        const status = byId("version-status");
        button.disabled = true;
        status.textContent = "Проверяем обновления…";
        try {
            const data = await requestJson(manual ? "/api/updates?refresh=true" : "/api/updates", {cache:"no-store"});
            if (!data.current) throw new Error();
            byId("version-name").textContent = "Melora " + data.current;
            status.textContent = data.new ? "Доступна версия " + data.latest : "Установлена последняя версия";
            button.querySelector("span").textContent = data.new ? "К релизу" : "Проверить";
            byId("check-version").onclick = data.new ? openUpdate : () => checkUpdates(true);
            if (data.new && sessionStorage.getItem("dismissedRelease") !== data.latest) {
                byId("release-name").textContent = "Вышла Melora " + data.latest;
                notice.hidden = false;
                byId("dismiss-release").onclick = () => {
                    notice.hidden = true;
                    sessionStorage.setItem("dismissedRelease",data.latest);
                };
            }
        } catch {
            status.textContent = "Не удалось проверить обновления";
        } finally {
            button.disabled = false;
        }
    }
    async function openUpdate() {
        try { await requestJson("/api/updates/open", {method:"POST"}); }
        catch { showHud("Не удалось открыть GitHub"); }
    }
    byId("check-version").onclick = () => checkUpdates(true);
    byId("open-release").onclick = openUpdate;



    dialog.addEventListener("close", () => sessionStorage.removeItem("openPeople"));
    void window.miniReady.then(() => loadProfile(false)).then(() => {
        const requested = sessionStorage.getItem("openPeople");
        sessionStorage.removeItem("openPeople");
        if (active && requested === active) {
            dialog.showModal();
            if (!directoryButton.hidden) {
                directoryButton.click();
                byId("listeners-tab").click();
            }
        }

        void sync("sync");
    });
})();

