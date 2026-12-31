import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run_setup(directory: Path, domain: str) -> subprocess.CompletedProcess[str]:
    (directory / ".env.example").write_bytes((ROOT / ".env.example").read_bytes())
    return subprocess.run(  # noqa: S603 — локальный скрипт, аргументы из теста
        [sys.executable, str(ROOT / "deploy/server/init_instance.py"), domain],
        cwd=directory,
        capture_output=True,
        text=True,
    )


def test_new_instance(tmp_path: Path) -> None:
    result = run_setup(tmp_path, "diane.example.org")
    assert result.returncode == 0
    env = tmp_path / ".env"
    assert env.stat().st_mode & 0o777 == 0o600
    values = dict(
        line.split("=", 1)
        for line in env.read_text().splitlines()
        if line and not line.startswith("#")
    )
    password = values["POSTGRES_PASSWORD"]
    assert len(password) == 64
    assert password not in result.stdout + result.stderr
    assert values["DATABASE_URL"] == f"postgresql+asyncpg://diane:{password}@postgres:5432/diane"
    assert values["WEBAPP_URL"] == "https://diane.example.org/app/"
    assert values["ANALYSIS_ENABLED"] == "false"
    assert values["COMPOSE_PROJECT_NAME"].startswith("diane-")
    assert values["DIANE_IMAGE"].startswith("diane:")
    previous = env.read_bytes()
    assert run_setup(tmp_path, "other.example.org").returncode != 0
    assert env.read_bytes() == previous


def test_reject_bad_domain_and_existing_session(tmp_path: Path) -> None:
    for domain in ("a.org\nOTHER=1", "https://a.org/", "localhost", "-bad.org", "a..org"):
        assert run_setup(tmp_path, domain).returncode != 0
        assert not (tmp_path / ".env").exists()
    (tmp_path / "secrets").mkdir()
    assert run_setup(tmp_path, "diane.example.org").returncode != 0
    assert not (tmp_path / ".env").exists()
