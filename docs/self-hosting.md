# Запуск своего экземпляра

Одна установка обслуживает одного владельца. Используй свой бот, сессию и новую базу. Для этой инструкции нужен Linux-хост с Git, Make, OpenSSL, Docker Engine и Docker Compose v2. Для Mini App укажи публичный DNS-адрес этого хоста и открой входящие TCP-порты 80 и 443 для Caddy. Postgres и внутренние API остаются в сети Compose. [Установка Docker Engine](https://docs.docker.com/engine/install/) · [HTTPS в Caddy](https://caddyserver.com/docs/automatic-https)

## 1. Настройки

Задай `REPO_URL` адресом репозитория и выполни на сервере.

```bash
git clone "$REPO_URL" diane
cd diane
install -m 600 .env.example .env
instance_suffix=$(openssl rand -hex 8)
printf '\nCOMPOSE_PROJECT_NAME=diane-%s\nDIANE_IMAGE=diane:%s\n' "$instance_suffix" "$instance_suffix" >> .env
sudo install -d -m 700 -o 1000 -g 1000 secrets
```

Имя Compose и тег образа выделяют этой установке свои контейнеры, сеть, тома и образ.
Базовая установка занимает порты 80 и 443. Если они уже заняты, нужен отдельный хост
или общий HTTPS-прокси с отдельным адресом для каждого API.

Контейнер читает и записывает файл сессии от UID 1000. Если задашь свой каталог в `DIANE_SECRETS_DIR`, создай его с теми же правами. Если копируешь проект на другой хост, начни с пустого каталога сессии.

Впиши в `.env` свои значения.

| Переменная | Что указать |
|---|---|
| `POSTGRES_PASSWORD` | Новый пароль, например из `openssl rand -hex 32` |
| `DATABASE_URL` | `postgresql+asyncpg://diane:ПАРОЛЬ@postgres:5432/diane` с тем же паролем |
| `ENVIRONMENT` | `prod` |
| `DIANE_DOMAIN` | Твой DNS-адрес, например `diane.example.com` |
| `WEBAPP_URL` | Тот же домен, например `https://diane.example.com/app/` |
| `OWNER_NAME`, `OWNER_ALIASES` | Имя и JSON-массив вариантов имени. Например, `Лена` и `["Elena","@example"]` |
| `CLIENT_CHAT_FOLDER_NAME` | Название папки в Telegram. Пустое значение выключает синхронизацию и снимает прежние клиентские метки при запуске reader |
| `TIMEZONE`, `REPORT_TIME` | Свой часовой пояс IANA и время итога. Например, `Europe/Berlin` и `21:00` |

Создай отдельного бота командой `/newbot` у BotFather. Получи `api_id` и `api_hash` для своего аккаунта в API development tools. Запусти `make secrets` и введи значения скрытым вводом. На первом запуске оставь ключ OpenRouter пустым, если хочешь проверить работу без отправки текста модели. [Документация BotFather](https://core.telegram.org/bots/features#botfather) · [Как получить Telegram API ID](https://core.telegram.org/api/obtaining_api_id)

## 2. Вход и запуск

```bash
docker compose config --quiet
docker compose build api
make migrate
docker compose run --rm --no-deps login
```

В Telegram на телефоне открой **Настройки → Устройства → Подключить устройство** и отсканируй QR-код из терминала. Введи пароль 2FA, если он включён. Команда покажет ID вошедшего аккаунта. Запиши это число в `OWNER_TELEGRAM_ID` в `.env`. Если уже указал ID, команда проверит совпадение до записи сессии. Для входа по коду доступен `docker compose run --rm --no-deps login --method code`.

```bash
docker compose up -d
docker compose ps
docker compose logs --tail=80 reader bot
curl -fsS "https://diane.example.com/health"
```

Подставь свой домен. Открой своего бота в Telegram, отправь `/start` и затем `/status`. Reader сверяет аккаунт сессии с `OWNER_TELEGRAM_ID` до чтения чатов. Он начнёт загрузку истории с задержками и сообщит о прогрессе. Держи один reader на один файл сессии.

Чтобы включить разбор моделью, задай `OPENROUTER_API_KEY`, бюджет `LLM_DAILY_BUDGET_USD` и `LLM_MONTHLY_BUDGET_USD`, затем выставь `ANALYSIS_ENABLED=true` и снова выполни `docker compose up -d`. Флаг включает фоновый разбор эпизодов. Ключ отдельно позволяет вызывать модель
из бота, API и при формировании итогов. При вызове части переписки уходят настроенному провайдеру.
Управлять отслеживанием можно через `/chats`.

## 3. Первый итог и Mini App

- Запусти `make report` на хосте. Бот пришлёт итог сейчас. Это сдвигает окно следующего итога. Команда бота `/today` покажет текущий итог без сдвига окна.
- Открой кнопку «Дайана» в меню своего бота. Если кнопки нет, проверь `WEBAPP_URL`, HTTPS и `docker compose logs bot`.
- Проверь, что `/app/` отдаёт страницу, а запрос к `/api/v1/app/me` обычным curl возвращает 401. Mini App открывает данные по подписанному Telegram `initData` своего владельца.

## Обновление и бэкапы

На сервере выполни `git pull --ff-only` и `make deploy-local`. Команда собирает образ, применяет миграции и запускает сервисы. Чтобы делать то же по SSH, задай `DEPLOY_HOST=user@host` и `DEPLOY_DIR=/путь/к/клону` для `make deploy`. Команды `make secrets`, `make tg-login` и команды логов принимают те же переменные. При пустом `DEPLOY_HOST` команды работают в текущем клоне.

Для повторного входа используй `make tg-login ARGS=--force`. Он остановит reader перед входом и запустит его снова. Для диагностики используй `docker compose ps`, `make reader-logs` и `make worker-logs`.

При желании настрой зашифрованные бэкапы. Укажи `BACKUP_AGE_RECIPIENT` с публичным ключом age и `S3_BUCKET`, `S3_ACCESS_KEY`, `S3_SECRET_KEY` своего бакета. Для совместимого S3 задай `S3_ENDPOINT` и `S3_REGION` по данным провайдера. Храни приватный ключ age отдельно от хоста. Когда задан `S3_BUCKET`, worker следит за свежестью бэкапов. Ручной бэкап запускается командой `docker compose run --rm api python -m diane.ops.backup run`. Проверяй восстановление в пустой тестовой базе.

Не передавай `.env`, каталог сессии и дампы в Git, образы или PR. У каждого экземпляра должны быть отдельные каталог сессии, база и бот.
