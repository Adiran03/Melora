"""Run one instance of this service for the Melora Telegram bot."""
from contextlib import asynccontextmanager
from dataclasses import dataclass
import asyncio
import community
import base64
import hmac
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
        self.key = hmac.digest(token.encode(), b"melora/local-panel/v1", "sha256")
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
        # Proof of a confirmed Telegram login, never proof of a current grant.
        value = f"{uid}.{int(time.time()) + 30*86400}"
        return value + "." + hmac.digest(self.key, value.encode(), "sha256").hex()

    def verify(self, ticket):
        value, _, mac = ticket.rpartition(".")
        if not secrets.compare_digest(mac, hmac.digest(self.key, value.encode(), "sha256").hex()):
            raise HTTPException(403, "Invalid login")
        uid, expires = map(int, value.split("."))
        if expires <= time.time():
            raise HTTPException(403, "Login expired")
        return uid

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
                text += ("\nПанель доступна. Войди заново через Telegram в Melora 0.1.55 или новее."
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
            result = "Доступ выдан. Пользователю нужно заново войти через Telegram в Melora 0.1.55 или новее."
        else:
            result = "Доступ отозван. В открытом приложении права отключатся в течение 90 секунд."
        await cb.edit_message_text(f"Telegram ID {uid}\n{result}")


@dataclass
class Login:
    claim: str
    expires: float
    requested_by: int | None = None
    user: dict | None = None
    panel_ticket: str | None = None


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
        if login.panel_ticket:
            sessions["panel_ticket"] = login.panel_ticket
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
        ticket = None
        if self.access and not community.owner(sender.id):
            self.access.remember(sender)
            try:
                async with asyncio.timeout(5):
                    if await self.access.granted(sender.id):
                        ticket = self.access.ticket(sender.id)
            except (TelegramError, TimeoutError):
                pass  # A permission lookup must not block ordinary sign-in.
        with self.lock:
            if login.expires > time.monotonic():
                login.panel_ticket = ticket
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


async def publish_ruby_avatar(bot):
    from telegram import InputFile, InputProfilePhotoStatic
    if bot.username.lower() != "melora_register_bot":
        return
    try:
        async def current():
            pictures = await bot.get_user_profile_photos(bot.id, limit=1)
            return pictures.photos[0][-1].file_unique_id if pictures.photos else None
        before = await current()
        picture = base64.b64decode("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")
        photo = InputProfilePhotoStatic(InputFile(picture, filename="Melora-Ruby.jpg", attach=True))
        if await bot.set_my_profile_photo(photo=photo):
            print("Melora Ruby avatar accepted", flush=True)
            await asyncio.sleep(2)
            after = await current()
            if after and before != after:
                print("Melora Ruby avatar verified", flush=True)
    except Exception as error:
        print("Melora Ruby avatar error", type(error).__name__, flush=True)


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
    secret = hmac.digest(token.encode(), b"melora/telegram/webhook/v1", "sha256").hex()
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
            telegram.create_task(publish_ruby_avatar(telegram.bot))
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
            enabled = await access.granted(uid)
    except (TimeoutError, TelegramError):
        raise HTTPException(503, "Role check unavailable") from None
    return {"uid": uid, "enabled": enabled}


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
