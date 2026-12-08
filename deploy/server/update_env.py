#!/usr/bin/env python3
"""Обновляет значения в .env на сервере. Только стандартная библиотека.

Запуск: python3 update_env.py <путь к .env>; KEY=VALUE построчно — из stdin.
Значения не печатает.
"""

import os
import sys
import tempfile


def update_env(text: str, updates: dict[str, str]) -> str:
    """Заменяет строки `KEY=…`, недостающие ключи добавляет в конец, остальное не трогает."""
    pending = dict(updates)
    out: list[str] = []
    for line in text.splitlines():
        key = line.split("=", 1)[0].strip() if "=" in line else None
        if key is not None and not line.lstrip().startswith("#") and key in pending:
            out.append(f"{key}={pending.pop(key)}")
        else:
            out.append(line)
    out.extend(f"{k}={v}" for k, v in pending.items())
    return "\n".join(out) + "\n" if out else ""


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("использование: update_env.py <путь к .env>", file=sys.stderr)
        return 2
    path = argv[0]
    updates: dict[str, str] = {}
    for raw in sys.stdin:
        line = raw.rstrip("\r\n")
        if not line:
            continue
        if "=" not in line:
            print("ожидается строка KEY=VALUE", file=sys.stderr)
            return 2
        key, value = line.split("=", 1)
        updates[key.strip()] = value
    try:
        with open(path, encoding="utf-8") as f:
            current = f.read()
    except FileNotFoundError:
        current = ""
    result = update_env(current, updates)
    directory = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".env.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(result)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise
    print(f"обновлено ключей: {len(updates)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
