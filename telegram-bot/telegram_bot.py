"""Run one instance of this service for the Melora Telegram bot."""
from contextlib import asynccontextmanager
from dataclasses import dataclass
import asyncio
import community
import base64
import logging
import os
import re
import secrets
import threading
import time

from fastapi import FastAPI, HTTPException, Response
from pydantic import BaseModel, Field
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatType
from telegram.error import InvalidToken, TelegramError
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, filters

log = logging.getLogger(__name__)
CODE = r"[A-Za-z0-9_-]{32}"
LIFETIME = 180


@dataclass
class Login:
    claim: str
    expires: float
    requested_by: int | None = None
    user: dict | None = None


class LoginRequests:
    def __init__(self, username):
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
            sessions = community.register(login.user)
        except Exception as error:
            log.warning("Community registration unavailable (%s)", type(error).__name__)
            sessions = {}
        return {"user": login.user, **sessions}

    async def offer(self, update, context):
        message, sender = update.effective_message, update.effective_user
        if not message or not sender or sender.is_bot or message.chat_id != sender.id:
            return
        code = context.args[0] if len(context.args) == 1 else ""
        with self.lock:
            login = self.pending.get(code)
            valid = (login and login.expires > time.monotonic() and not login.user
                     and login.requested_by in (None, sender.id))
            if valid:
                login.requested_by = sender.id
        if not valid:
            await message.reply_text("Чтобы войти, откройте «Аккаунты» в Melora и нажмите «Добавить через Telegram».")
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
            if (await telegram.bot.get_webhook_info()).url:
                raise RuntimeError("У бота уже настроен вебхук. Для этого сервиса нужен бот без вебхука.")
            requests = LoginRequests(telegram.bot.username)
            app.state.bot = requests
            telegram.add_handler(CommandHandler("start", requests.offer, filters.ChatType.PRIVATE))
            telegram.add_handler(CallbackQueryHandler(requests.confirm, pattern=f"^{CODE}$"))
            telegram.add_error_handler(report_telegram_error)
            await telegram.updater.start_polling(allowed_updates=[Update.MESSAGE, Update.CALLBACK_QUERY])
            await telegram.start()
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
