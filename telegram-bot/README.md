# Бот входа Melora

Используется вместе с Melora 0.1.3. На экране приветствия нажмите «Войти через Telegram». В чате с ботом нажмите «Запустить», затем «Подтвердить вход». При первом входе Melora создаст локальный профиль. Повторный вход в тот же Telegram открывает тот же профиль на этом компьютере.

Бот использует python-telegram-bot 22.8. FastAPI обслуживает запросы Melora.

## Запуск на Windows

1. В @BotFather отзовите опубликованный токен и получите новый. Для одного бота держите запущенным только один экземпляр сервиса.
2. Запустите Melora-Telegram-Bot.exe. Вставьте токен в скрытое поле и оставьте окно открытым.
3. Чтобы тестировать локальный сервис, сохраните адрес http://127.0.0.1:8781 в файле %LOCALAPPDATA%/Melora/telegram-gateway-url.txt. Затем откройте Melora 0.1.3 и пройдите вход.

Для запуска из исходников откройте PowerShell в папке с архивом после распаковки. Нужен Python 3.11 или новее.

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe telegram_bot.py
```

## Размещение на Render

1. Загрузите telegram_bot.py и requirements.txt в отдельный репозиторий. Токен храните в настройках Render.
2. В Render создайте Web Service, подключите этот репозиторий и выберите среду Python.
3. В поле Build Command укажите `pip install -r requirements.txt`.
4. Если используете основной репозиторий Melora, укажите папку `telegram-bot` в поле Root Directory. В поле Start Command укажите `uvicorn telegram_bot:app --host 0.0.0.0 --port $PORT --workers 1 --no-access-log`.
5. В Environment добавьте переменную MELORA_TELEGRAM_BOT_TOKEN с новым токеном. Остановите локальный EXE бота, если он ещё запущен с тем же токеном. Затем запустите Deploy.
6. Скопируйте HTTPS-адрес сервиса, например https://melora-login.onrender.com, и сохраните его одной строкой в файле %LOCALAPPDATA%/Melora/telegram-gateway-url.txt. Откройте Melora и проверьте регистрацию. Для распространения приложения этот адрес можно добавить в сборку, чтобы пользователи сразу могли войти.

Сервису нужен один экземпляр. Заявки на вход живут три минуты в памяти и сбрасываются при перезапуске. Лайки, история и плейлисты по-прежнему хранятся на компьютере, где установлена Melora. Бесплатный Render засыпает при простое. Для постоянно доступного входа используйте тариф без сна.

[Документация Render для FastAPI](https://render.com/docs/deploy-fastapi)
[Ограничения бесплатного Render](https://render.com/docs/free)
