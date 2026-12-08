.PHONY: install lint format typecheck test check eval

install:  ## зависимости и pre-commit
	uv sync
	uv run pre-commit install

lint:  ## ruff: ошибки и форматирование
	uv run ruff check src tests migrations
	uv run ruff format --check src tests migrations

format:  ## отформатировать код
	uv run ruff check --fix src tests migrations
	uv run ruff format src tests migrations

typecheck:  ## mypy --strict
	uv run mypy src

test:  ## pytest (db-тесты — только с TEST_DATABASE_URL)
	uv run pytest

check: lint typecheck test  ## всё сразу

eval:  ## качество разбора, «Главного» итога, карточек, ответов агента, черновиков и пунктов из пересылок на выдуманных кейсах evals/ (OpenRouter, ~$0.02; нужен OPENROUTER_API_KEY в окружении или .env)
	uv run python -m diane.evals --suite all

.PHONY: webapp-install webapp-check webapp-dev

webapp-install:  ## зависимости Mini App (pnpm)
	cd webapp && pnpm install --frozen-lockfile

webapp-check:  ## Mini App: линтер, типы, тесты, сборка
	cd webapp && pnpm lint && pnpm typecheck && pnpm test && pnpm build

webapp-dev:  ## Mini App на http://localhost:5173/app/?mock — выдуманные данные, без Telegram
	cd webapp && pnpm dev

.PHONY: up down logs migrate

up:  ## поднять postgres + api + reader + worker + bot + caddy (нужен .env)
	docker compose up -d --build

down:  ## остановить
	docker compose down

logs:  ## логи всех сервисов
	docker compose logs -f --tail=100

migrate:  ## применить миграции
	docker compose run --rm api alembic upgrade head

.PHONY: deploy deploy-local secrets tg-login reader-logs worker-logs bot-logs worker-stats items eval-server report people-stats weekly api-tokens api-token-revoke embed-status

BRANCH ?= main
ARGS ?=
DEPLOY_HOST ?=
DEPLOY_DIR ?= /opt/diane
deploy_current = docker compose build api && docker compose run --rm api alembic upgrade head && docker compose up -d

# При пустом DEPLOY_HOST команды работают с Compose в текущей папке.
at_instance = $(if $(strip $(DEPLOY_HOST)),ssh $(strip $(2)) -- "$(DEPLOY_HOST)" 'cd "$(DEPLOY_DIR)" && { $(1); }',$(1))

deploy:  ## выкатить ветку BRANCH (по умолчанию main) на сервер: сборка, миграции, перезапуск
	$(call at_instance,git fetch origin && git switch "$(BRANCH)" && git merge --ff-only "origin/$(BRANCH)" && $(deploy_current))

secrets:  ## ввести секреты Telegram и OpenRouter (скрытый ввод) и записать в .env на сервере
	DEPLOY_HOST="$(DEPLOY_HOST)" DEPLOY_DIR="$(DEPLOY_DIR)" deploy/set-secrets.sh

tg-login:  ## войти в Telegram на сервере (телефон, код, 2FA); повторный вход: make tg-login ARGS=--force. reader запускается в любом случае
	$(call at_instance,trap : INT; docker compose stop reader && { docker compose run --rm --no-deps login $(ARGS); rc=$$?; docker compose up -d reader || exit $$?; exit $$rc; },-t)

deploy-local:  ## собрать образ, применить миграции и запустить экземпляр в этой папке
	$(deploy_current)

reader-logs:  ## логи reader
	$(call at_instance,docker compose logs -f --tail=100 reader)

worker-logs:  ## логи worker на сервере
	$(call at_instance,docker compose logs -f --tail=100 worker)

bot-logs:  ## логи бота на сервере
	$(call at_instance,docker compose logs -f --tail=100 bot)

worker-stats:  ## эпизоды, пункты и траты на модель (числа, без текстов)
	$(call at_instance,docker compose exec -T worker python -m diane.worker stats)

people-stats:  ## пересчитать статистику людей сейчас (числа, без имён)
	$(call at_instance,docker compose exec -T worker python -m diane.worker people-stats)

weekly:  ## недельная сводка сейчас (слот воскресенья не сдвигается)
	$(call at_instance,docker compose exec -T worker python -m diane.worker weekly)

items:  ## открытые пункты С ТЕКСТАМИ — только для владельца в его терминале; агент эту команду не запускает
	$(call at_instance,docker compose exec -T worker python -m diane.worker items --limit 30)

eval-server:  ## evals на сервере, в контейнере worker (ключ OpenRouter из .env сервера, ~$0.02)
	$(call at_instance,docker compose run --rm --no-deps worker python -m diane.evals --suite all)

report:  ## итог дня сейчас: собрать и отправить владельцу (окно от прошлого итога до сейчас, сдвигается)
	$(call at_instance,docker compose exec -T worker python -m diane.worker report)

api-tokens:  ## токены агентов на сервере: имя, права, даты (без хешей). Выдать токен — docs/runbook.md, «API для агентов»
	$(call at_instance,docker compose exec -T api python -m diane.api.tokens list)

api-token-revoke:  ## отозвать токен агента: make api-token-revoke NAME=hermes (действует сразу)
	@test -n "$(NAME)" || { echo "нужно NAME=имя"; exit 2; }
	$(call at_instance,docker compose exec -T api python -m diane.api.tokens revoke $(NAME))

embed-status:  ## векторы для поиска: сколько эпизодов и сообщений готово и ждёт (числа)
	$(call at_instance,docker compose exec -T embedder python -m diane.embedder status)
