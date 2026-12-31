"""Начальная настройка из корня нового клона. Требуется Python 3.9+."""

import argparse
import os
import re
import secrets
from pathlib import Path

from update_env import update_env


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("domain", help="DNS-имя без схемы и пути")
    domain = parser.parse_args().domain.lower()
    labels = domain.split(".")
    if (
        len(domain) > 253
        or len(labels) < 2
        or labels[-1].isdigit()
        or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", s) for s in labels)
    ):
        parser.error("Укажи домен вида diane.example.org")
    if os.path.lexists("secrets") or not Path(".env.example").is_file():
        parser.error("Нужен новый клон с .env.example и без каталога secrets")
    password = secrets.token_hex(32)
    suffix = secrets.token_hex(8)
    config = update_env(
        Path(".env.example").read_text(encoding="utf-8"),
        {
            "COMPOSE_PROJECT_NAME": f"diane-{suffix}",
            "DIANE_IMAGE": f"diane:{suffix}",
            "POSTGRES_PASSWORD": password,
            "DATABASE_URL": f"postgresql+asyncpg://diane:{password}@postgres:5432/diane",
            "ENVIRONMENT": "prod",
            "DIANE_DOMAIN": domain,
            "WEBAPP_URL": f"https://{domain}/app/",
            "ANALYSIS_ENABLED": "false",
        },
    )
    try:
        fd = os.open(".env", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        parser.error(".env уже существует. Настройки оставлены без изменений.")
    with os.fdopen(fd, "w", encoding="utf-8") as file:
        file.write(config)
    print("Создал .env. Следующий шаг — каталог secrets и ввод ключей по docs/self-hosting.md.")


if __name__ == "__main__":
    main()
