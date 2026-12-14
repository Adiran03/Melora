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
        if (!response.ok) throw new Error(result.detail || "Не удалось выполнить действие.");
        return result;
    }

    function saveListening() {
        const milliseconds = Math.min(30000, Math.round(listening));
        if (!active || milliseconds < 1) return saving;
        const profile = active;
        listening = Math.max(0, listening - milliseconds);
        const pending = fetch("/api/listening-time", {
            method: "POST",
            headers: {"Content-Type": "application/json", "X-Melora-Profile": active},
            body: JSON.stringify({milliseconds}),
            keepalive: true
        }).then(response => {
            if (!response.ok && response.status !== 409 && active === profile) listening += milliseconds;
        }).catch(() => {
            if (active === profile) listening += milliseconds;
        });
        saving = Promise.all([saving, pending]).then(() => {});
        return saving;
    }

    player.addEventListener("timeupdate", () => {
        const position = player.currentTime;
        if (active && !player.seeking && !player.paused && lastPosition !== null) {
            const delta = position - lastPosition;
            if (delta > 0 && delta <= 4) listening += delta * 1000;
            if (listening >= 15000) void saveListening();
        }
        lastPosition = position;
    });
    for (const event of ["seeking", "emptied", "playing", "pause", "ended"]) {
        player.addEventListener(event, () => {
            lastPosition = null;
            if (event === "pause" || event === "ended") void saveListening();
        });
    }
    window.addEventListener("pagehide", saveListening);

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

    function showIdentity(profile) {
        const avatar = document.createElement("div");
        avatar.className = "profile-avatar";
        avatar.textContent = Array.from(profile.name)[0]?.toLocaleUpperCase("ru") || "M";
        if (profile.avatar) {
            const photo = document.createElement("img");
            photo.alt = "";
            photo.src = "data:image/jpeg;base64," + profile.avatar;
            photo.onerror = () => photo.remove();
            avatar.append(photo);
        }
        const identity = document.createElement("div");
        const name = document.createElement("strong");
        name.textContent = profile.name;
        const handle = document.createElement("span");
        handle.textContent = profile.username ? "@" + profile.username : "Аккаунт Telegram";
        identity.append(name, handle);
        summary.replaceChildren(avatar, identity);
        byId("account-button").replaceChildren(avatar.cloneNode(true));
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

    function showDeletion(profile) {
        profileStatus.replaceChildren();
        const prompt = document.createElement("p");
        prompt.textContent = "Удалить профиль «" + profile.name + "» и его данные с этого компьютера?";
        const actions = document.createElement("div");
        actions.className = "profile-confirm";
        const cancel = document.createElement("button");
        cancel.type = "button";
        cancel.textContent = "Отмена";
        cancel.onclick = () => profileStatus.replaceChildren();
        const confirm = document.createElement("button");
        confirm.type = "button";
        confirm.className = "profile-danger";
        confirm.textContent = "Удалить профиль";
        confirm.onclick = () => change("/" + profile.id, "DELETE");
        actions.append(cancel, confirm);
        profileStatus.append(prompt, actions);
    }

    function render(data) {
        active = data.active;
        document.body.dataset.profile = active || "";
        document.body.dataset.session = active ? "signed-in" : "signed-out";
        const current = data.profiles.find(profile => profile.id === active);
        resetLogin();
        if (!current) return;
        if (appearanceProfile !== active) {
            appearanceProfile = active;
            const saved = data.appearance;
            color = saved?.color || "sage";
            setTheme(saved?.theme || initialTheme);
            paintAppearance();
        }
        showIdentity(current);
        const minutes = Math.floor(data.seconds / 60);
        stats.replaceChildren(
            metric(String(data.likes), "Лайки"),
            metric(`${Math.floor(minutes / 60)} ч ${minutes % 60} мин`, "Время прослушивания")
        );

        list.replaceChildren();
        for (const profile of data.profiles) {
            const row = document.createElement("li");
            const label = document.createElement("span");
            label.textContent = profile.id === active ? "Текущий аккаунт" : profile.name;
            row.append(label);
            if (profile.id !== active) {
                const select = document.createElement("button");
                select.type = "button";
                select.textContent = "Выбрать";
                select.onclick = () => change("/" + profile.id + "/switch", "POST");
                row.append(select);
            }
            const remove = document.createElement("button");
            remove.type = "button";
            remove.textContent = "Удалить";
            remove.onclick = () => showDeletion(profile);
            row.append(remove);
            list.append(row);
        }
    }

    async function loadProfile(open) {
        if (open) {
            profileStatus.textContent = "";
            management.open = false;
            if (!dialog.open) dialog.showModal();
        }
        try {
            await saveListening();
            render(await request());
            if (!open && active) void loadWave(false);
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
        status.textContent = "Подключаемся к Telegram…";
        try {
            await saveListening();
            if (id !== operation) return;
            const login = await request("/telegram", "POST");
            if (id !== operation) return;
            status.textContent = "Подтверди вход в Telegram. Melora войдёт автоматически.";
            for (const button of buttons) button.disabled = false;

            async function check() {
                try {
                    await saveListening();
                    if (id !== operation) return;
                    const result = await request("/telegram/" + login.claim + "/check", "POST");
                    if (id !== operation) return;
                    if (result.complete) location.reload();
                    else timer = setTimeout(check, 2500);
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
    void loadProfile(false);
})();

