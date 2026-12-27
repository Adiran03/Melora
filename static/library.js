(() => {
    const mini = !!window.miniReady;
    const find = id => document.getElementById(id);
    const panel = document.createElement("details");
    panel.className = "profile-management sync-panel";
    panel.innerHTML = '<summary><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 9a9 9 0 0 1 16-3l2 3m0-6v6h-6m6 6a9 9 0 0 1-16 3l-2-3m0 6v-6h6"/></svg>Синхронизация <small id="sync-state">Проверяем</small></summary>'+
        '<div class="sync-body"><p id="sync-note"></p><form id="sync-form"><input id="sync-pin" type="text" autocomplete="off" autocapitalize="characters" spellcheck="false" aria-label="Код из Telegram" placeholder="Код из Telegram" maxlength="16"><button class="profile-action" id="sync-action"></button></form>'+
        '<output id="sync-display" hidden></output><span role="status" id="sync-message"></span><button class="profile-action" type="button" id="sync-stop" hidden>Отключить синхронизацию</button></div>';
    find("account-management").before(panel);
    const message=find("sync-message"), state=find("sync-state"), display=find("sync-display"),
        input=find("sync-pin"), action=find("sync-action"), stop=find("sync-stop");
    let profile="", connected=false, task=null, timer, expires=0, disconnectUntil=0, again=false;
    const raw=window.fetch.bind(window);
    let lastSaved="", retryStatus=false;
    async function call(op, body={}) {
        const response=await raw("/api/library/"+op,{method:"POST",headers:{"X-Melora-Profile":profile,
            "Content-Type":"application/json"},body:JSON.stringify(body),
            signal:AbortSignal.timeout(op==="status"?10000:30000)});
        if (!response.ok) throw Object.assign(Error(),{status:response.status});
        return response.json();
    }
    function render() {
        state.textContent=connected?"Включена":"Не подключено";
        panel.classList.toggle("linked",connected);
        input.hidden=mini||connected;
        action.textContent=connected?"Обновить сейчас":mini?"Получить код для ПК":"Связать";
        stop.hidden=!connected;
        find("sync-note").textContent=connected ?
            "Лайки, плейлисты и данные для «Моей волны» общие на ПК и в Telegram. Текущая очередь остаётся на устройстве." :
            (mini?"Получи код и введи его на ПК в профиле Melora → Синхронизация. ":
            "В мини-приложении @test_melora_bot открой профиль → Синхронизация → Получить код для ПК. ")+
            "Для одного аккаунта объединим лайки, плейлисты, историю прослушиваний и реакции в облаке.";
    }
    function schedule(ms) {
        clearTimeout(timer);
        if (profile && (connected || retryStatus || expires>Date.now()) && (!document.hidden || !audio.paused))
            timer=setTimeout(()=>run("sync"),ms);
    }
    async function refresh(changes, start) {
        if (!changes.length) return;
        const id=profile;
        if (changes.includes("votes")) {
            hintLibrary=null;
            const data=await requestJson("/api/likes");
            if (id!==profile) return;
            const liked=new Set(data.tracks.map(t=>t.video_id));
            for (const t of [...queue,...wavePast,...(savedWave?.tracks||[]),currentTrack]) {
                if (t) t.liked=liked.has(t.video_id);
            }
            updateAllPlayerUI();
            refreshQueueView();
            document.dispatchEvent(new Event("melora-like-change"));
            if (currentMode==="likes") await openLikesDrawer();
        }
        if (currentMode==="playlists" && changes.some(k=>k.startsWith("playlist"))) await openPlaylistsDrawer();
        if (id!==profile) return;
        if (changes.some(k=>["votes","wave_feedback","learning_exclusions","listening_tracks",
                "taste_history","wave_history","sonic_features"].includes(k))) {
            if (savedWave) savedWave.refresh=true;
            refreshSyncedWave();
        }
        if (find("account-dialog").open) window.refreshLibraryStats?.();
    }
    window.refreshShortcutLikes = async () => {
        await refresh(["votes"],false);
        window.saveLibraryCopy?.();
        if (connected) await run("sync");
    };
    function run(mode) {
        if (!profile) return;
        if (task) {again=true; return task;}
        const id=profile;
        task=(async()=>{
            action.disabled=stop.disabled=true;
            clearTimeout(timer);
            if (mode!=="sync") message.textContent="Соединяемся…";
            try {
                if (mode==="stop") {
                    await call("stop");
                    if (profile!==id) return;
                    retryStatus=false;connected=false;render();
                    message.textContent="Связь отключена. Копии библиотеки сохранены.";
                    return;
                }
                if (mode==="pair" && !connected) {
                    if (mini) {
                        const result=await call("code");
                        if (profile!==id) return;
                        expires=Date.now()+300000;
                        display.hidden=false;display.textContent=result.code.match(/.{4}/g).join(" ");
                        message.textContent="Код действует 5 минут. Не отправляй его другим.";
                        return;
                    }
                    await call("link",{code:input.value.replace(/[\s-]/g,"").toUpperCase()});
                    if (profile!==id) return;
                    input.value="";connected=true;render();
                }
                if (!connected || mode==="start") {
                    const status=await call("status");
                    if (profile!==id) return;
                    retryStatus=false;
                    connected=status.connected;
                    render();
                    if (!connected) {
                        if (!expires) message.textContent="";
                        if (expires && Date.now()>expires) {
                            display.hidden=true;message.textContent="Код истёк. Получи новый.";expires=0;
                        }
                        return;
                    }
                }
                display.hidden=true;expires=0;
                const result=await call("sync");
                if (profile!==id) return;
                state.textContent="Включена";
                const time=new Date().toLocaleTimeString("ru-RU",{hour:"2-digit",minute:"2-digit"});
                message.textContent="Синхронизировано в "+time;
                if (mini && result.revision!==lastSaved) {
                    window.saveLibraryCopy?.();
                    lastSaved=result.revision;
                }
                await refresh(result.changed,mode==="start");
            } catch(error) {
                if(profile!==id) return;
                if(error.status===403) {
                    retryStatus=false;
                    connected=false;render();
                    message.textContent="Проверь, что на ПК и в Telegram один аккаунт. Получи новый код.";
                } else {
                    if(!connected && (mode==="start" || mode==="sync")) retryStatus=true;
                    state.textContent="Нет связи";
                    message.textContent="Локальные данные сохранены. Попробуй ещё раз.";
                }
            } finally {
                action.disabled=stop.disabled=false;
                task=null;
                if (id===profile) schedule(again?450:expires?3500:retryStatus?10000:30000);
                again=false;
            }
        })();
        return task;
    }
    window.libraryStart=async id=>{
        if (!id || id!==profile) {
            clearTimeout(timer);
            profile=id||"";connected=false;retryStatus=false;expires=0;display.hidden=true;
            panel.open=false;input.value="";message.textContent="";render();
            if (task) await task;
            if (id && profile===id) await run("start");
        } else if (task) await task;
        else if (connected) await run("sync");
    };
    find("sync-form").onsubmit=e=>{
        e.preventDefault();
        if (!connected&&!mini&&!/^[A-F0-9]{12}$/i.test(input.value.replace(/[\s-]/g,""))) {
            message.textContent="Введи все 12 символов кода.";return;
        }
        run("pair");
    };
    stop.onclick=()=>{
        if (disconnectUntil<Date.now()) {
            disconnectUntil=Date.now()+5000;stop.textContent="Подтвердить отключение";
            setTimeout(()=>{stop.textContent="Отключить синхронизацию";},5000);
        } else { disconnectUntil=0;run("stop"); }
    };
    panel.ontoggle=()=>{if(panel.open && !connected && !task) run("start");};
    window.fetch=async (url,options={})=>{
        const res=await raw(url,options);
        if(connected && res.ok && /POST|DELETE/i.test(options.method||"") &&
           /^\/api\/(likes|dislikes|history|playlists|wave-feedback|listening-time|sonic|accounts\/community\/learning-track)\b/.test(String(url))) {
            if(task) again=true;
            else schedule(750);
        }
        return res;
    };
    new MutationObserver(()=>{
        const id=document.body.dataset.profile||"";
        if (profile!==id) void window.libraryStart(id);
    }).observe(document.body,{attributes:true,attributeFilter:["data-profile"]});
    document.addEventListener("visibilitychange",()=>{if(connected||expires||retryStatus)run("sync");});
    window.addEventListener("online",()=>{if(profile)run("start");});
})();
