from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]


def _services() -> dict[str, Any]:
    data = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    services: dict[str, Any] = data["services"]
    return services


def test_only_caddy_publishes_ports() -> None:
    # Docker обходит ufw: любой ports у postgres/api открывает их в интернет
    published = {name for name, s in _services().items() if s.get("ports")}
    assert published == {"caddy"}


def test_postgres_is_pgvector_16() -> None:
    assert _services()["postgres"]["image"] == "pgvector/pgvector:pg16"


def test_api_waits_for_healthy_postgres() -> None:
    assert _services()["api"]["depends_on"]["postgres"]["condition"] == "service_healthy"


def test_every_service_limits_log_size() -> None:
    # без лимита json-file логи Docker со временем заполняют диск
    for name, s in _services().items():
        opts = s.get("logging", {}).get("options", {})
        assert opts.get("max-size"), name
        assert opts.get("max-file"), name


def test_no_host_network() -> None:
    assert all(s.get("network_mode") != "host" for s in _services().values())


def test_reader_mounts_secrets_read_only() -> None:
    # сессия Telethon даёт доступ к аккаунту, reader только читает её
    services = _services()
    reader = services["reader"]["volumes"][0]
    login = services["login"]["volumes"][0]
    assert reader["source"] == login["source"] == "${DIANE_SECRETS_DIR:-/opt/diane-secrets}"
    assert reader["target"] == login["target"] == "/secrets"
    assert reader["read_only"]
    assert not login.get("read_only")
    assert services["login"]["profiles"] == ["setup"]


def test_reader_has_single_instance() -> None:
    # одна сессия Telethon — один клиент
    replicas = _services()["reader"].get("deploy", {}).get("replicas", 1)
    assert replicas == 1


def test_reader_waits_for_healthy_postgres() -> None:
    assert _services()["reader"]["depends_on"]["postgres"]["condition"] == "service_healthy"


def test_worker_has_no_secrets_and_no_ports() -> None:
    # worker не ходит в Telegram: ни тома с сессией, ни портов; ключ OpenRouter — из .env
    w = _services()["worker"]
    assert not w.get("ports")
    assert not w.get("volumes")
    assert w["image"] == "${DIANE_IMAGE:-diane:latest}"
    assert w["pull_policy"] == "never"
    assert w["command"] == "python -m diane.worker"
    assert w["env_file"] == ".env"
    assert w["restart"] == "unless-stopped"
    assert w["depends_on"]["postgres"]["condition"] == "service_healthy"


def test_bot_has_no_secrets_and_no_ports() -> None:
    # бот ходит в Telegram только через Bot API: без тома с сессией аккаунта и без портов
    b = _services()["bot"]
    assert "volumes" not in b
    assert "ports" not in b
    assert b["command"] == "python -m diane.bot"
    assert b["image"] == "${DIANE_IMAGE:-diane:latest}"


def test_compose_embedder_no_ports_and_limits() -> None:
    # модель эмбеддингов: порт только внутри docker-сети, память и CPU ограничены
    e = _services()["embedder"]
    assert "ports" not in e
    assert e["image"] == "${DIANE_IMAGE:-diane:latest}"
    assert e["pull_policy"] == "never"
    assert e["command"] == "python -m diane.embedder"
    assert e["mem_limit"] == "1200m"
    assert float(e["cpus"]) == 1.0
    assert "models:/models" in e["volumes"]
    assert not any("/secrets" in v for v in e["volumes"])
    assert e["depends_on"]["postgres"]["condition"] == "service_healthy"
    data = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    assert "models" in data["volumes"]


def test_dockerfile_creates_models_dir_for_diane() -> None:
    # именованный том получает владельца от папки в образе
    text = (ROOT / "Dockerfile").read_text()
    assert "mkdir -p /models" in text
    assert "chown diane:diane /models" in text
    assert text.index("chown diane:diane /models") < text.index("USER diane")
