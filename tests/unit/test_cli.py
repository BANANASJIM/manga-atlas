from pathlib import Path

import pytest

from manga_atlas import build, cli
from manga_atlas.config import Settings


def test_build_passes_its_options(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen: dict[str, object] = {}

    def fake_run(settings: Settings, dump: Path | None = None, force: bool = False) -> int:
        seen.update(dump=dump, force=force)
        return 0

    monkeypatch.setattr(build, "run", fake_run)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert cli.main(["build", "--dump", "x.zip", "--force"]) == 0
    assert seen == {"dump": Path("x.zip"), "force": True}
    assert cli.main(["build"]) == 0
    assert seen == {"dump": None, "force": False}


def test_serve_passes_tls_paths_to_uvicorn(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import uvicorn

    cfg_dir = tmp_path / "manga-atlas"
    cfg_dir.mkdir()
    cert = tmp_path / "cert.pem"
    key = tmp_path / "key.pem"
    (cfg_dir / "config.toml").write_text(
        f'host = "0.0.0.0"\nport = 8443\nssl_certfile = "{cert}"\nssl_keyfile = "{key}"\n'
    )
    seen: dict[str, object] = {}

    def fake_run(app: object, **kwargs: object) -> None:
        seen.update(kwargs)

    monkeypatch.setattr(uvicorn, "run", fake_run)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert cli.main(["serve"]) == 0
    assert seen == {
        "host": "0.0.0.0",
        "port": 8443,
        "ssl_certfile": str(cert),
        "ssl_keyfile": str(key),
    }
