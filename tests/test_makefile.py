import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _recipe(target: str) -> str:
    lines = (ROOT / "Makefile").read_text().splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith(f"{target}:"))
    body: list[str] = []
    for line in lines[start + 1 :]:
        if not line.startswith("\t"):
            break
        body.append(line.strip())
    return "\n".join(body)


def test_tg_login_always_restarts_reader() -> None:
    # stop останавливает reader насовсем (restart: unless-stopped не сработает),
    # поэтому up -d reader не должен зависеть от успеха входа
    recipe = _recipe("tg-login")
    assert "rc=$$?" in recipe
    after_login = recipe.split("rc=$$?", 1)[1]
    assert after_login.lstrip("; ").startswith("docker compose up -d reader")
    assert "exit $$rc" in after_login


def test_tg_login_accepts_args() -> None:
    assert "$(ARGS)" in _recipe("tg-login")


def test_tg_login_survives_ctrl_c() -> None:
    # SIGINT приходит и удалённой оболочке; без trap она умирает до up -d reader
    recipe = _recipe("tg-login")
    assert "trap : INT;" in recipe
    assert recipe.index("trap : INT;") < recipe.index("docker compose stop reader")


def test_worker_targets() -> None:
    assert "docker compose logs" in _recipe("worker-logs")
    assert "docker compose exec -T worker python -m diane.worker stats" in _recipe("worker-stats")
    items = _recipe("items")
    assert "python -m diane.worker items --limit 30" in items


def test_eval_targets() -> None:
    assert _recipe("eval") == "uv run python -m diane.evals --suite all"
    server = _recipe("eval-server")
    assert "docker compose run --rm --no-deps worker python -m diane.evals --suite all" in server


def test_report_target() -> None:
    r = _recipe("report")
    assert "docker compose exec -T worker python -m diane.worker report" in r


def test_bot_logs_target() -> None:
    assert "docker compose logs -f --tail=100 bot" in _recipe("bot-logs")


def test_api_token_targets() -> None:
    assert "docker compose exec -T api python -m diane.api.tokens list" in _recipe("api-tokens")
    revoke = _recipe("api-token-revoke")
    assert "python -m diane.api.tokens revoke $(NAME)" in revoke
    assert "test -n" in revoke  # без NAME не запускать


def test_tg_login_uses_requested_host_and_path() -> None:
    make = shutil.which("make")
    assert make is not None
    result = subprocess.run(  # noqa: S603
        [make, "-n", "tg-login", "DEPLOY_HOST=other@example.test", "DEPLOY_DIR=/srv/other"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    assert 'ssh -t -- "other@example.test"' in result.stdout
    assert 'cd "/srv/other"' in result.stdout
    assert "docker compose run --rm --no-deps login" in result.stdout
