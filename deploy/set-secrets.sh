#!/usr/bin/env bash
# Спрашивает секреты скрытым вводом и пишет их в .env экземпляра.
# Значения не печатаются и не попадают в историю. Пустой ввод — пропустить ключ.
set -euo pipefail

KEYS=(TELEGRAM_API_ID TELEGRAM_API_HASH TELEGRAM_BOT_TOKEN OPENROUTER_API_KEY)

payload=""
for key in "${KEYS[@]}"; do
  read -rsp "${key} (Enter — пропустить): " value
  echo
  if [[ -n "${value}" ]]; then
    payload+="${key}=${value}"$'\n'
  fi
done

if [[ -z "${payload}" ]]; then
  echo "Нечего обновлять."
  exit 0
fi

if [[ -n "${DEPLOY_HOST:-}" ]]; then
  printf '%s' "${payload}" | ssh -- "${DEPLOY_HOST}" "cd \"${DEPLOY_DIR:-/opt/diane}\" && python3 deploy/server/update_env.py .env"
else
  printf '%s' "${payload}" | python3 deploy/server/update_env.py .env
fi
