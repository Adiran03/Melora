"""Run one instance of this service for the Melora Telegram bot."""
from contextlib import asynccontextmanager
from dataclasses import dataclass
import asyncio
import community
from guard import TrafficGuard
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
import base64
import logging
import os
import re
import secrets
import threading
import time

from fastapi import FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, Field
from telegram import (BotCommand, BotCommandScopeAllPrivateChats, BotCommandScopeChat,
                      InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton,
                      KeyboardButtonRequestUsers, MenuButtonCommands, ReplyKeyboardMarkup,
                      ReplyKeyboardRemove, Update)
from telegram.constants import ChatType
from telegram.error import InvalidToken, TelegramError
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, MessageHandler, filters

log = logging.getLogger(__name__)
CODE = r"[A-Za-z0-9_-]{32}"
LIFETIME = 180
PANEL = BotCommand("melora_panel", "Проверить доступ к панели Melora")
PUBLIC_MENU = (BotCommand("id", "Узнать свой Telegram ID"),
               BotCommand("start", "Как войти в Melora"))
PANEL_MENU = (PANEL, *PUBLIC_MENU)
OWNER_MENU = (BotCommand("admin", "Выдать доступ к панели по нику или ID"),
              BotCommand("unadmin", "Отозвать доступ к панели по нику или ID"),
              *PANEL_MENU, BotCommand("cancel", "Отменить изменение прав"))
MENU_NAMES = {c.command for c in OWNER_MENU}
ROLE_ACTION = r"^role:(?:yes|no):[A-Za-z0-9_-]{24}$"
HOOK_PATH = "/telegram/updates"
RENDER_ORIGIN = "https://melora-login.onrender.com"
UPDATES = [Update.MESSAGE, Update.CALLBACK_QUERY]


@dataclass(frozen=True)
class TargetRequest:
    deadline: float
    grant: bool
    request_id: int
    handle: str | None


class PanelAccess:
    """Local diagnostics only. The owner and remote directory roles never change."""
    def __init__(self, bot, token):
        self.bot = bot
        # The bot credential never doubles as the key for desktop privileges.
        self.sessions = {}
        self.lock = threading.Lock()
        self.handles = {}
        self.confirmations = {}
        self.awaiting = None
        self.owner_ready = False

    async def install_menu(self, uid=None):
        if uid is not None and (self.owner_ready or not community.owner(uid)):
            return
        scope = BotCommandScopeChat(uid) if uid else BotCommandScopeAllPrivateChats()
        try:
            previous = await self.bot.get_my_commands(scope=scope)
            extra = tuple(c for c in previous if c.command not in MENU_NAMES)
            commands = (OWNER_MENU if uid else PUBLIC_MENU) + extra
            if tuple(previous) != commands:
                await self.bot.set_my_commands(commands, scope=scope)
            await self.bot.set_chat_menu_button(chat_id=uid, menu_button=MenuButtonCommands())
            actual = await self.bot.get_my_commands(scope=scope)
            button = await self.bot.get_chat_menu_button(chat_id=uid)
            if tuple(actual) != commands or not isinstance(button, MenuButtonCommands):
                log.warning("Melora command menu verification failed")
                return
            if uid:
                self.owner_ready = True
            print("Melora command menu verified", "owner" if uid else "private", flush=True)
        except TelegramError as error:
            log.warning("Melora command menu unavailable (%s)", type(error).__name__)

    async def setup_menus(self):
        uid = os.environ.get("MELORA_MENU_OWNER_ID", "").strip()
        jobs = [self.install_menu()]
        if re.fullmatch(r"[1-9][0-9]{0,15}", uid):
            jobs.append(self.install_menu(int(uid)))
        await asyncio.gather(*jobs)

    def reset_action(self):
        self.awaiting = None
        self.confirmations.clear()

    def remember(self, user):
        if user.username:
            handle = user.username.lower()
            self.handles.pop(handle, None)
            self.handles[handle] = user.id
            if len(self.handles) > 4096:
                self.handles.pop(next(iter(self.handles)))

    async def commands(self, uid):
        # Query the exact private chat scope from Telegram. Sending the command
        # or setting a public command with the same name cannot confer access.
        return await self.bot.get_my_commands(scope=BotCommandScopeChat(uid))

    async def granted(self, uid):
        return any(c.command == PANEL.command and c.description == PANEL.description
                   for c in await self.commands(uid))

    def ticket(self, uid):
        now = int(time.time())
        proof = f"{uid}.{now+86400}.{secrets.token_hex(32)}"
        with self.lock:
            while self.sessions and (len(self.sessions)>=4096 or next(iter(self.sessions.values()))[1]+86400<=now):
                self.sessions.pop(next(iter(self.sessions)))
            self.sessions[community.digest(proof)] = (uid, now)
        return proof

    def verify(self, ticket, fresh=False):
        with self.lock:
            item = self.sessions.get(community.digest(ticket))
        if not item or item[1]+(600 if fresh else 86400) <= time.time():
            raise HTTPException(403, "Login expired")
        return item[0]

    def revoke(self, uid):
        with self.lock:
            self.sessions = {key:v for key,v in self.sessions.items() if v[0]!=uid}
        self.handles = {k:v for k,v in self.handles.items() if v!=uid}

    @staticmethod
    def private(message, sender):
        return (message and sender and not sender.is_bot and message.chat.type == ChatType.PRIVATE
                and message.chat.id == sender.id)

    async def identity(self, update, context):
        message, sender = update.effective_message, update.effective_user
        if not self.private(message, sender):
            return
        self.remember(sender)
        text = f"Твой Telegram ID — {sender.id}"
        if community.owner(sender.id):
            self.reset_action()
            await self.install_menu(sender.id)
            text += "\nТы владелец Melora.\n/admin @ник или ID — выдать доступ\n/unadmin @ник или ID — отозвать"
        elif message.text.split("@")[0].split()[0] == "/melora_panel":
            try:
                previous = await self.commands(sender.id)
                enabled = PANEL in previous
                if enabled and not all(cmd in previous for cmd in PANEL_MENU):
                    # Older grants used a one-item private menu.
                    extra = [c for c in previous if c.command not in MENU_NAMES]
                    await self.bot.set_my_commands([*extra, *PANEL_MENU], scope=BotCommandScopeChat(sender.id))
            except TelegramError:
                text += "\nНе удалось проверить доступ. Попробуй позже."
            else:
                text += ("\nПанель доступна. Войди заново через Telegram в Melora 0.1.63 или новее."
                         if enabled else "\nДоступ к панели не выдан.")
        await message.reply_text(text, reply_markup=ReplyKeyboardRemove() if community.owner(sender.id) else None)

    async def prompt(self, message, grant, handle=None, reason=""):
        request_id = secrets.randbelow(2**31 - 1) + 1
        self.awaiting = TargetRequest(time.monotonic() + 120, grant, request_id, handle)
        picker = KeyboardButton("Выбрать пользователя", request_users=KeyboardButtonRequestUsers(
            request_id=request_id, user_is_bot=False, max_quantity=1, request_username=True))
        rows = [[picker]]
        if handle:
            rows.append([KeyboardButton(f"Проверить @{handle}")])
            hint = (f"Выбери @{handle} через кнопку ниже или пришли его Telegram ID. "
                    "Если человек ещё не запускал бота, попроси его отправить /start, затем нажми «Проверить».")
        else:
            hint = "Выбери человека в Telegram или пришли @ник либо числовой Telegram ID."
        question = "Кому выдать доступ к панели?" if grant else "У кого отозвать доступ к панели?"
        await message.reply_text((reason or question) + "\n" + hint + "\nНа выбор есть 2 минуты. Отмена — /cancel",
                                 reply_markup=ReplyKeyboardMarkup(rows, resize_keyboard=True, one_time_keyboard=True))

    async def manage(self, update, context):
        message, sender = update.effective_message, update.effective_user
        if not self.private(message, sender) or not community.owner(sender.id):
            return
        self.reset_action()
        command = message.text.split()[0].split("@")[0].lower()
        if command == "/cancel":
            await message.reply_text("Отменено. Права не изменились.", reply_markup=ReplyKeyboardRemove())
            return
        grant = command == "/admin"
        if not context.args:
            await self.prompt(message, grant)
            return
        raw = context.args[0] if len(context.args) == 1 else ""
        await self.prepare(message, grant, raw)

    async def target(self, update, context):
        message, sender = update.effective_message, update.effective_user
        if not self.private(message, sender) or not community.owner(sender.id):
            return
        shared = getattr(message, "users_shared", None)
        request = self.awaiting
        if not request or request.deadline <= time.monotonic():
            self.awaiting = None
            if request or shared or (message.text or "").startswith("Проверить @"):
                await message.reply_text("Запрос устарел. Выбери команду в меню ещё раз.", reply_markup=ReplyKeyboardRemove())
            return
        if shared:
            if shared.request_id != request.request_id or len(shared.users) != 1:
                await message.reply_text("Это другой запрос. Используй последнюю кнопку выбора.")
                return
            raw = str(shared.users[0].user_id)
        else:
            raw = message.text.strip()
            if request.handle and raw == f"Проверить @{request.handle}":
                raw = "@" + request.handle
        self.awaiting = None
        await self.prepare(message, request.grant, raw, request.handle, from_prompt=True)

    async def prepare(self, message, grant, raw, handle=None, from_prompt=False):
        if re.fullmatch(r"[1-9][0-9]{0,15}", raw) and int(raw) < 2**52:
            uid = int(raw)
        elif re.fullmatch(r"@?[A-Za-z][A-Za-z0-9_]{2,31}", raw):
            if handle and handle != raw.lstrip("@").lower():
                await self.prompt(message, grant, handle, "Ник отличается. Для другого человека начни новую команду.")
                return
            handle = raw.lstrip("@").lower()
            uid = self.handles.get(handle)
            if not uid:
                await self.prompt(message, grant, handle, f"Нужен Telegram ID для @{handle}.")
                return
        else:
            await self.prompt(message, grant, handle, "Не получилось распознать ник или ID.")
            return
        if community.owner(uid):
            await message.reply_text("Права владельца изменить нельзя.", reply_markup=ReplyKeyboardRemove())
            return
        label = f"Telegram ID {uid}"
        if grant or handle:
            try:
                chat = await self.bot.get_chat(uid)
            except TelegramError:
                await self.prompt(message, grant, handle, "Telegram не дал проверить аккаунт. Попроси человека открыть этот бот и нажать «Запустить».")
                return
            if chat.type != ChatType.PRIVATE or chat.id != uid or (handle and (chat.username or "").lower() != handle):
                if handle and self.handles.get(handle) == uid:
                    self.handles.pop(handle, None)
                await self.prompt(message, grant, handle, "Аккаунт не совпадает с запросом. Права не изменились.")
                return
            if chat.username:
                self.remember(chat)
                label += f" · @{chat.username}"
        if from_prompt:
            await message.reply_text("Проверь данные перед подтверждением.", reply_markup=ReplyKeyboardRemove())
        nonce = secrets.token_urlsafe(18)
        # One outstanding confirmation. A newer intent supersedes old buttons.
        self.confirmations = {nonce: (time.monotonic()+120, uid, handle, grant)}
        action = "Выдать" if grant else "Отозвать"
        markup = InlineKeyboardMarkup([[
            InlineKeyboardButton(action, callback_data="role:yes:"+nonce),
            InlineKeyboardButton("Отмена", callback_data="role:no:"+nonce)]])
        await message.reply_text(f"{action} доступ к панели Melora?\n{label}\nТолько диагностика и обучение своего профиля. Управлять правами можешь только ты.", reply_markup=markup)

    async def confirm(self, update, context):
        cb = update.callback_query
        if not self.private(cb.message, cb.from_user) or not community.owner(cb.from_user.id):
            await cb.answer("Нет доступа.")
            return
        _, choice, nonce = cb.data.split(":")
        item = self.confirmations.pop(nonce, None)
        if not item or item[0] <= time.monotonic():
            await cb.answer("Подтверждение устарело. Повтори команду.", show_alert=True)
            return
        try:
            await cb.answer()
        except TelegramError:
            # The callback spinner can expire while the free service wakes.
            # The owner's private, single-use confirmation is checked above.
            pass
        if choice != "yes":
            await cb.edit_message_text("Отменено. Права не изменились.")
            return
        _, uid, handle, grant = item
        if community.owner(uid):
            return
        try:
            if handle:
                chat = await self.bot.get_chat(uid)
                if chat.id != uid or chat.type != ChatType.PRIVATE or (chat.username or "").lower() != handle:
                    await cb.edit_message_text("Ник изменился. Права не изменились.")
                    return
            scope = BotCommandScopeChat(uid)
            previous = await self.commands(uid)
            commands = [c for c in previous if c.command not in MENU_NAMES]
            if grant:
                commands.extend(PANEL_MENU)
            elif commands:
                commands.extend(PUBLIC_MENU)
            if commands:
                await self.bot.set_my_commands(commands, scope=scope)
            elif previous:
                await self.bot.delete_my_commands(scope=scope)
            verified = await self.granted(uid) == grant
        except TelegramError:
            verified = False
        if not verified:
            result = "Не удалось подтвердить изменение. Повтори команду по ID."
        elif grant:
            result = "Доступ выдан. Пользователю нужно заново войти через Telegram в Melora 0.1.63 или новее."
        else:
            self.revoke(uid)
            result = "Доступ отозван. Для нового доступа потребуется повторный вход."
        await cb.edit_message_text(f"Telegram ID {uid}\n{result}")


@dataclass
class Login:
    claim: str
    expires: float
    requested_by: int | None = None
    user: dict | None = None


class LoginRequests:
    def __init__(self, username, access=None):
        self.access = access
        self.username = username
        self.lock = threading.Lock()
        self.pending = {}

    def create(self):
        with self.lock:
            now = time.monotonic()
            self.pending = {code: login for code, login in self.pending.items() if login.expires > now}
            if len(self.pending) >= 500:
                raise HTTPException(429, "Too many pending logins")
            code, claim = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
            self.pending[code] = Login(claim, now + LIFETIME)
            return {"code": code, "claim": claim, "url": f"https://t.me/{self.username}?start={code}"}

    def status(self, code, claim):
        with self.lock:
            login = self.pending.get(code)
            if not login or login.expires <= time.monotonic() or not secrets.compare_digest(login.claim, claim):
                raise HTTPException(410, "Login expired")
            if not login.user:
                return {"user": None}
            del self.pending[code]
        try:
            sessions = dict(community.register(login.user))
        except Exception as error:
            log.warning("Community registration unavailable (%s)", type(error).__name__)
            sessions = {}
        if self.access:
            sessions["panel_ticket"] = self.access.ticket(login.user["id"])
        return {"user": login.user, **sessions}

    async def offer(self, update, context):
        message, sender = update.effective_message, update.effective_user
        if not message or not sender or sender.is_bot or message.chat_id != sender.id:
            return
        if self.access:
            self.access.remember(sender)
            if community.owner(sender.id):
                self.access.reset_action()
                await self.access.install_menu(sender.id)
        code = context.args[0] if len(context.args) == 1 else ""
        with self.lock:
            login = self.pending.get(code)
            valid = (login and login.expires > time.monotonic() and not login.user
                     and login.requested_by in (None, sender.id))
            if valid:
                login.requested_by = sender.id
        if not valid:
            text = "Чтобы войти, откройте «Аккаунты» в Melora и нажмите «Добавить через Telegram».\nУзнать свой Telegram ID — /id."
            if community.owner(sender.id):
                text += "\n\nУправление доступом\n/admin @ник или ID — выдать\n/unadmin @ник или ID — отозвать"
            await message.reply_text(text)
            return
        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("Подтвердить вход", callback_data=code)]])
        await message.reply_text("Подтвердите вход, если сами начали его в Melora. Сервис сохраняет Telegram ID, юзернейм и даты входа. Лайки и время прослушивания доступны администратору только с вашего согласия.", reply_markup=keyboard)

    async def confirm(self, update, context):
        callback = update.callback_query
        sender = callback.from_user
        chat = callback.message.chat if callback.message else None
        with self.lock:
            login = self.pending.get(callback.data)
            valid = (login and login.expires > time.monotonic() and not login.user
                     and chat and chat.type == ChatType.PRIVATE and chat.id == sender.id
                     and login.requested_by == sender.id and not sender.is_bot)
        if not valid:
            await callback.answer("Ссылка устарела. Начните вход в Melora.")
            return
        try:
            await callback.answer("Вход подтверждён. Вернитесь в Melora.")
        except TelegramError:
            pass
        profile = {"id": sender.id, "first_name": sender.first_name,
                   "last_name": sender.last_name, "username": sender.username}
        try:
            async with asyncio.timeout(10):
                photo = await self.profile_photo(context.bot, sender.id)
                if photo:
                    profile["avatar"] = photo
        except (TelegramError, TimeoutError):
            pass
        if self.access:
            self.access.remember(sender)
        with self.lock:
            if login.expires > time.monotonic():
                login.user = profile


    @staticmethod
    async def profile_photo(bot, user_id):
        photos = await bot.get_user_profile_photos(user_id, limit=1)
        if photos.photos:
            thumbnail = min(photos.photos[0], key=lambda photo: photo.width * photo.height)
            file_id = thumbnail.file_id
        else:
            chat = await bot.get_chat(user_id)
            if not chat.photo:
                return None
            file_id = chat.photo.small_file_id
        file = await bot.get_file(file_id)
        if file.file_size and file.file_size > 131072:
            return None
        image = bytes(await file.download_as_bytearray())
        if len(image) <= 131072 and image.startswith(bytes.fromhex("ffd8ff")):
            return base64.b64encode(image).decode("ascii")
        return None


async def report_telegram_error(update, context):
    log.warning("Ошибка Telegram Bot API (%s)", type(context.error).__name__)


async def start_delivery(app, telegram, token):
    origin = os.environ.get("RENDER_EXTERNAL_URL", "").rstrip("/")
    info = await telegram.bot.get_webhook_info()
    app.state.hook_secret = None
    if not origin:
        if info.url:
            raise RuntimeError("У бота уже настроен вебхук. Локальный опрос отключён.")
        await telegram.updater.start_polling(allowed_updates=UPDATES)
        return
    # Never redirect a live bot to a preview service or a host from a request.
    url = RENDER_ORIGIN + HOOK_PATH
    if origin != RENDER_ORIGIN or (info.url and info.url != url):
        raise RuntimeError("Проверь адрес сервиса и текущий вебхук Telegram.")
    secret = secrets.token_urlsafe(36)
    await telegram.bot.set_webhook(url=url, secret_token=secret, max_connections=4,
                                   allowed_updates=UPDATES, drop_pending_updates=False)
    if (await telegram.bot.get_webhook_info()).url != url:
        raise RuntimeError("Telegram не подтвердил адрес вебхука.")
    app.state.telegram = telegram
    app.state.recent_updates = {}
    app.state.hook_secret = secret
    # Keep the webhook registered on shutdown, including when Render idles.
    print("Melora Telegram webhook verified", flush=True)


@asynccontextmanager
async def lifespan(app):
    token = os.environ.get("MELORA_TELEGRAM_BOT_TOKEN", "").strip()
    if not re.fullmatch(r"[0-9]{5,}:[A-Za-z0-9_-]{20,}", token):
        raise RuntimeError("Укажите токен через MELORA_TELEGRAM_BOT_TOKEN.")
    if community.DATABASE or community.LOCAL:
        try:
            await asyncio.to_thread(community.initialize)
        except Exception as error:
            log.warning("Community setup failed (%s)", type(error).__name__)
    telegram = Application.builder().token(token).build()
    # HTTPX request URLs contain the bot token.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        try:
            await telegram.initialize()
            access = PanelAccess(telegram.bot, token)
            requests = LoginRequests(telegram.bot.username, access)
            app.state.bot = requests
            telegram.add_handler(CommandHandler("start", requests.offer, filters.ChatType.PRIVATE))
            telegram.add_handler(CommandHandler(["id", "melora_panel"], access.identity, filters.ChatType.PRIVATE))
            telegram.add_handler(CommandHandler(["admin", "unadmin", "cancel"], access.manage, filters.ChatType.PRIVATE))
            telegram.add_handler(MessageHandler(filters.ChatType.PRIVATE
                                                & ((filters.TEXT & ~filters.COMMAND) | filters.StatusUpdate.USERS_SHARED)
                                                & filters.UpdateType.MESSAGE, access.target))
            telegram.add_handler(CallbackQueryHandler(access.confirm, pattern=ROLE_ACTION))
            telegram.add_handler(CallbackQueryHandler(requests.confirm, pattern=f"^{CODE}$"))
            telegram.add_error_handler(report_telegram_error)
            await start_delivery(app, telegram, token)
            await telegram.start()
            telegram.create_task(access.setup_menus())
        except InvalidToken:
            raise RuntimeError("Telegram отклонил токен бота.") from None
        except TelegramError as error:
            raise RuntimeError(f"Не удалось подключиться к Telegram ({type(error).__name__}).") from None
        yield
    finally:
        if telegram.updater.running:
            await telegram.updater.stop()
        if telegram.running:
            await telegram.stop()
        await telegram.shutdown()


app = FastAPI(title="Melora Telegram", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


app.include_router(community.router)
app.add_middleware(TrafficGuard)
_session_lock = threading.Lock()


@app.exception_handler(RequestValidationError)
async def invalid_request(request, error):
    return JSONResponse({"detail":"Invalid request"}, status_code=422)


@app.get("/health")
def health():
    return {"ready":True,"version":"0.1.63"}


@app.post(HOOK_PATH)
async def telegram_update(request: Request):
    state = request.app.state
    secret = getattr(state, "hook_secret", None)
    supplied = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if not secret or not secrets.compare_digest(supplied.encode(), secret.encode()):
        raise HTTPException(403, "Forbidden")
    try:
        data = await request.json()
        if not isinstance(data, dict) or type(data.get("update_id")) is not int:
            raise ValueError
        update = Update.de_json(data, state.telegram.bot)
    except (ValueError, KeyError, TypeError, AttributeError):
        raise HTTPException(400, "Invalid update") from None
    # Telegram may retry the same POST after a cold start. Queue only once,
    # then let PTB serialize messages and callbacks as it does with polling.
    recent = state.recent_updates
    if update.update_id not in recent:
        queue = state.telegram.update_queue
        if queue.qsize() >= 512:
            raise HTTPException(503, "Busy")
        queue.put_nowait(update)
        recent[update.update_id] = None
        if len(recent) > 4096:
            recent.pop(next(iter(recent)))
    return Response(status_code=200)


class PanelCheck(BaseModel):
    ticket: str = Field(pattern=r"^[1-9][0-9]{0,15}\.[0-9]{10}\.[0-9a-f]{64}$")


@app.post("/panel/status")
async def panel_status(data: PanelCheck, response: Response):
    response.headers["Cache-Control"] = "no-store"
    access = app.state.bot.access
    uid = access.verify(data.ticket)
    try:
        async with asyncio.timeout(6):
            enabled = community.owner(uid) or await access.granted(uid)
    except (TimeoutError, TelegramError):
        raise HTTPException(503, "Role check unavailable") from None
    access.verify(data.ticket)
    return {"uid": uid, "enabled": enabled, "owner": community.owner(uid)}


@app.post("/sessions/revoke")
@app.post("/sessions/erase")
def revoke(data: PanelCheck, request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    access = app.state.bot.access
    erase = request.url.path.endswith("/erase")
    with _session_lock:
        uid = access.verify(data.ticket,fresh=erase)
        community.invalidate(uid,erase)
        access.revoke(uid)
        with app.state.bot.lock:
            app.state.bot.pending = {k:v for k,v in app.state.bot.pending.items()
                                     if v.requested_by != uid and (v.user or {}).get("id") != uid}
    return {"ok":True,"erased":erase}


class Claim(BaseModel):
    code: str = Field(pattern=f"^{CODE}$")
    claim: str = Field(pattern=f"^{CODE}$")


@app.post("/login")
def login(response: Response):
    response.headers["Cache-Control"] = "no-store"
    return app.state.bot.create()


@app.post("/login/status")
def status(data: Claim, response: Response):
    response.headers["Cache-Control"] = "no-store"
    with _session_lock:
        return app.state.bot.status(data.code, data.claim)

if __name__ == "__main__":
    import getpass
    import uvicorn

    if not os.environ.get("MELORA_TELEGRAM_BOT_TOKEN"):
        os.environ["MELORA_TELEGRAM_BOT_TOKEN"] = getpass.getpass("Токен Telegram-бота: ").strip()
    try:
        uvicorn.run(app, host="127.0.0.1", port=8781, access_log=False)
    finally:
        os.environ.pop("MELORA_TELEGRAM_BOT_TOKEN", None)
