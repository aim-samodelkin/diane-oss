import importlib.util
from pathlib import Path

_PATH = Path(__file__).resolve().parent.parent / "deploy" / "server" / "update_env.py"
_spec = importlib.util.spec_from_file_location("update_env", _PATH)
assert _spec is not None and _spec.loader is not None
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)
update_env = _mod.update_env


def test_replaces_existing_key() -> None:
    assert update_env("A=1\nB=2\n", {"B": "x"}) == "A=1\nB=x\n"


def test_appends_missing_key() -> None:
    assert update_env("A=1\n", {"C": "3"}) == "A=1\nC=3\n"


def test_appends_when_no_trailing_newline() -> None:
    assert update_env("A=1", {"C": "3"}) == "A=1\nC=3\n"


def test_keeps_comments_and_other_keys() -> None:
    assert update_env("# c\nA=1\n", {"A": "2"}) == "# c\nA=2\n"


def test_key_prefix_is_not_confused() -> None:
    assert (
        update_env("TELEGRAM_API_IDX=1\n", {"TELEGRAM_API_ID": "5"})
        == "TELEGRAM_API_IDX=1\nTELEGRAM_API_ID=5\n"
    )


def test_cli_writes_file_with_mode_600(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    import io

    env = tmp_path / ".env"
    env.write_text("A=1\n")
    env.chmod(0o644)
    monkeypatch.setattr("sys.stdin", io.StringIO("A=2\nB=3\n"))
    assert _mod.main([str(env)]) == 0
    assert env.read_text() == "A=2\nB=3\n"
    assert env.stat().st_mode & 0o777 == 0o600
