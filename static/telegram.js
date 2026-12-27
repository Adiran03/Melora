(() => {
    const tg = window.Telegram?.WebApp;
    // Older iOS Telegram webviews lack AbortSignal.any.
    AbortSignal.timeout ??= ms => {
        const c = new AbortController();
        setTimeout(() => c.abort(new DOMException("Timeout", "TimeoutError")), ms);
        return c.signal;
    };
    AbortSignal.any ??= signals => {
        const c = new AbortController();
        const stop = ({target}) => {
            for (const s of signals) s.removeEventListener("abort", stop);
            c.abort(target.reason);
        };
        for (const s of signals) {
            if (s.aborted) { stop({target:s}); break; }
            s.addEventListener("abort", stop, {once:true});
        }
        return c.signal;
    };
    const original = window.fetch.bind(window);
    const el = id => document.getElementById(id);
    const status = el("welcome-status");
    let session, key, dirty = false, saving = false, timer;
    function notice(text) {
        const warning = el("mini-warning");
        warning.hidden = false;
        warning.textContent = text;
    }
    const label = document.createElement("div");
    label.id = "mini-warning";
    label.hidden = true;
    label.setAttribute("role","status");
    document.body.append(label);
    async function save() {
        clearTimeout(timer);
        if (!dirty || saving || !session) return;
        dirty = false;
        saving = true;
        try {
            const response = await original("/api/telegram/save", {headers: {"X-Melora-Session":session}});
            if (!response.ok) throw Error();
            const data = await response.json();
            if (!data.copy || data.copy.length > 4500000) throw Error();
            localStorage.setItem(key, data.copy);
            label.hidden = true;
        } catch {
            dirty = true;
            notice("Копия библиотеки не обновилась. Проверь интернет и свободное место.");
        } finally {
            saving = false;
            if (dirty) timer = setTimeout(save, 4000);
        }
    }
    window.saveLibraryCopy = () => { dirty=true; clearTimeout(timer); timer=setTimeout(save,180); };
    window.miniXHR = (xhr, url) => {
        if (new URL(url, location.href).origin === location.origin)
            xhr.setRequestHeader("X-Melora-Session", session);
    };
    window.fetch = async (input, options={}) => {
        const url = new URL(input instanceof Request ? input.url : input, location.href);
        if (url.origin !== location.origin || !url.pathname.startsWith("/api/")) return original(input, options);
        if (!session) await window.miniReady;
        const headers = new Headers(options.headers || input.headers);
        headers.set("X-Melora-Session", session);
        let result = await original(input, {...options, headers});
        if (result.status === 503 && result.headers.get("X-Melora-Rollback") === "1" &&
                typeof options.body === "string" && !(input instanceof Request)) {
            await new Promise(resolve => setTimeout(resolve, 350));
            if (session === headers.get("X-Melora-Session") && !options.signal?.aborted)
                result = await original(input, {...options, headers});
        }
        if (result.status === 401) notice("Сессия истекла. Открой Melora заново из меню бота.");
        if (result.ok && /POST|DELETE|PUT/i.test(options.method || input.method || "") &&
            /^\/api\/(likes|dislikes|playlists|history|listening-time|wave-feedback|sonic|appearance|search-history|accounts\/community\/learning-track)\b/.test(url.pathname)) {
            dirty = true;
            clearTimeout(timer);
            timer = setTimeout(save, 180);
        }
        return result;
    };
    document.addEventListener("visibilitychange", () => { if(document.hidden) void save(); });
    window.addEventListener("pagehide",save);
    function landing(message) {
        document.body.dataset.session = "signed-out";
        status.textContent = message;
        const button = el("welcome-login");
        button.disabled = false;
        button.textContent = tg?.initData ? "Попробовать снова" : "Открыть в Telegram";
        button.addEventListener("click", event => {
            event.stopImmediatePropagation();
            if (tg?.initData) location.reload();
            else location.assign("/open");
        }, {capture:true});
        return new Promise(()=>{});
    }
    window.miniReady = (async () => {
        try {
            tg?.ready();
            if (!tg?.initData) return landing("");
            tg.expand();
            if (tg.isVersionAtLeast("7.7")) tg.disableVerticalSwipes();
            if (tg.isVersionAtLeast("6.1")) {
                const drawer = el("drawer-panel");
                const back = tg.BackButton;
                back.onClick(()=>el("close-drawer-btn").click());
                new MutationObserver(()=>drawer.classList.contains("hidden") ? back.hide() : back.show())
                    .observe(drawer, {attributes:true, attributeFilter:["class"]});
            }
            status.textContent = "Загружаем твою библиотеку…";
            let copy = "";
            try { copy = localStorage.getItem("melora-tg-v1:"+tg.initDataUnsafe.user.id) || ""; } catch {}
            const response = await original("/api/telegram/session", {method:"POST",
                headers:{"Content-Type":"application/json"}, body:JSON.stringify({initData:tg.initData,copy})});
            const data = await response.json();
            if (!response.ok) return landing(typeof data.detail==="string" ? data.detail : "Не удалось войти через Telegram.");
            session = data.session;
            window.miniAudio = data.audio;
            key = "melora-tg-v1:"+data.user;
        } catch {
            return landing("Нет соединения с Melora. Попробуй ещё раз.");
        }
    })();
    window.miniReady.then(() => {
        if (!session || !el("shortcut-panel")) return;
        const storage = key + ":shortcut";
        const audioPlayer = el("audio-player");
        const note = el("shortcut-note"), manual = el("shortcut-manual");
        let token = "", revision = 0, pending, checking = false;
        const post = (part,data) => fetch("/api/shortcut/"+part, {
            method:"POST", headers:{"Content-Type":"application/json"},body:JSON.stringify(data)
        });
        function playing() {
            clearTimeout(pending);
            if (!token) return;
            pending = setTimeout(()=>{
                const active = !audioPlayer.paused && !audioPlayer.ended && audioPlayer.readyState >= 2;
                post("current",active ? currentTrack : null).catch(()=>{});
            }, 200);
        }
        async function link(value) {
            try {
                if (!(await post("link",{key:value})).ok) throw Error();
                token = value;
                if (token) localStorage.setItem(storage,token);
                else localStorage.removeItem(storage);
                manual.value = "";
                manual.hidden = true;
                el("shortcut-enable").hidden = !!token;
                el("shortcut-steps").hidden = !token;
                note.textContent = token ? "" : "Ключ отключён";
                playing();
            } catch {
                note.textContent = "Не удалось настроить кнопку. Проверь соединение и открой Melora снова.";
            }
        }
        async function copy(value) {
            try {
                await navigator.clipboard.writeText(value);
                note.textContent = "Скопировано";
            } catch {
                manual.hidden = false;
                manual.value = value;
                manual.select();
                note.textContent = "Выдели и скопируй вручную";
            }
        }
        el("shortcut-panel").ontoggle = () => { manual.value=""; manual.hidden=true; };
        el("shortcut-enable").onclick = () => link(Array.from(crypto.getRandomValues(new Uint8Array(32)),
            b=>b.toString(16).padStart(2,"0")).join(""));
        el("shortcut-copy").onclick = () => copy(token);
        el("shortcut-url").onclick = () => copy(location.origin+"/shortcuts/like");
        el("shortcut-off").onclick = () => link("");
        async function check() {
            if (!token || document.hidden || checking || !window.refreshShortcutLikes) return;
            checking = true;
            try {
                const response = await fetch("/api/shortcut/status");
                if (!response.ok) return;
                const data = await response.json();
                if (revision !== data.revision) {
                    await window.refreshShortcutLikes();
                    revision = data.revision;
                }
            } catch {} finally { checking=false; }
        }
        for (const event of ["playing","pause","ended","emptied"]) audioPlayer.addEventListener(event,playing);
        document.addEventListener("visibilitychange",check);
        window.addEventListener("focus",check);
        window.addEventListener("pageshow",check);
        try {
            const prior = localStorage.getItem(storage);
            if (prior) link(prior);
        } catch {}
    });
    const info = document.createElement("p");
    info.className = "mini-info";
    info.textContent = "Melora для Telegram · Тестовая версия. Копия библиотеки сохраняется на устройстве.";
    el("account-management").before(info);
    const nav = document.querySelector(".top-pills");
    const viewport = window.visualViewport;
    const mobile = matchMedia("(max-width:850px)");
    const viewHeight = () => Math.min(innerHeight, viewport?.height || innerHeight, tg?.viewportHeight || innerHeight);
    let fullHeight = viewHeight(), shrunk = false;
    function adjustKeyboard() {
        const editing = mobile.matches && document.activeElement?.matches(
            'input:not([type]),input[type=text],input[type=search],textarea,[contenteditable=true]');
        const height = viewHeight();
        if (!editing) {
            shrunk = false;
            fullHeight = height;
        } else if (fullHeight - height > 100) shrunk = true;
        const open = Boolean(editing && (!shrunk || fullHeight - height > 80));
        document.body.classList.toggle("keyboard-open", open);
        document.body.style.setProperty("--keyboard-inset", Math.max(0, innerHeight-height-(viewport?.offsetTop || 0))+"px");
        if (open) nav.classList.remove("expanded");
    }
    document.addEventListener("focusin", adjustKeyboard);
    document.addEventListener("focusout", () => requestAnimationFrame(adjustKeyboard));
    window.addEventListener("resize", adjustKeyboard);
    viewport?.addEventListener("resize", adjustKeyboard);
    tg?.onEvent?.("viewportChanged", adjustKeyboard);
    el("drawer-exit-search-btn").setAttribute("aria-label","Выйти из поиска");
    el("search-input").setAttribute("enterkeyhint","search");
    el("search-input").placeholder = "Поиск музыки";
    el("search-input").addEventListener("keydown", event=>{
        if (event.key === "Enter" && matchMedia("(max-width:850px)").matches) event.currentTarget.blur();
    });
    const more = document.createElement("button");
    more.className = "pill-btn mini-more";
    more.innerHTML = '<svg class="ico" viewBox="0 0 24 24"><path d="M4 6h16M4 12h16M4 18h16"/></svg><span>Ещё</span>';
    more.setAttribute("aria-expanded", "false");
    nav.append(more);
    document.addEventListener("click", event => {
        const open = more.contains(event.target) && !nav.classList.contains("expanded");
        nav.classList.toggle("expanded", open);
        more.setAttribute("aria-expanded", String(open));
    });
    nav.addEventListener("click", event => {
        const button = event.target.closest("button");
        if (!button) return;
        if (button.id!=="nav-deck") document.querySelector(".center-stage").scrollTop = 0;
        if (button.id==="nav-search") el("search-input").focus();
    });
})();
