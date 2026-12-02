from pathlib import Path

import pytest

from app.config import ENV_FILE, PROJECT_ROOT, Settings, absolute_sqlite_url, get_settings


def test_defaults_keep_api_on_localhost() -> None:
    settings = Settings(_env_file=None)

    assert settings.database_url == f"sqlite:///{(PROJECT_ROOT / 'data/iso.db').as_posix()}"
    assert settings.documents_dir == PROJECT_ROOT / "data/documents"
    assert settings.api_host == "127.0.0.1"
    assert settings.max_depth == 10
    assert settings.default_depth == 2


def test_environment_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ISO_DATABASE_URL", "sqlite:///otra.db")
    monkeypatch.setenv("ISO_MAX_DEPTH", "4")
    monkeypatch.setenv("ISO_CORS_ORIGINS", "http://a:1, http://b:2")

    settings = get_settings()

    assert settings.database_url == f"sqlite:///{(PROJECT_ROOT / 'otra.db').as_posix()}"
    assert settings.max_depth == 4
    assert settings.cors_origin_list == ["http://a:1", "http://b:2"]


def test_project_root_is_the_repository() -> None:
    assert (PROJECT_ROOT / "pyproject.toml").is_file()


def test_paths_do_not_depend_on_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ISO_DOCUMENTS_DIR", "otra/carpeta")
    monkeypatch.setenv("ISO_LOG_DIR", "otros/logs")
    from_root = Settings(_env_file=None)

    monkeypatch.chdir(tmp_path)
    elsewhere = Settings(_env_file=None)

    assert elsewhere.database_url == from_root.database_url
    assert elsewhere.documents_dir == PROJECT_ROOT / "otra/carpeta"
    assert elsewhere.log_dir == PROJECT_ROOT / "otros/logs"


def test_env_file_is_read_from_the_repository() -> None:
    # Las pruebas desactivan el .env local (conftest); la constante es la que usa la app.
    assert ENV_FILE == PROJECT_ROOT / ".env"


def test_internal_urls_are_derived_from_host_and_port() -> None:
    settings = Settings(_env_file=None)

    assert settings.api_url == "http://127.0.0.1:8000"
    assert settings.mcp_url == "http://127.0.0.1:8765/mcp"
    assert settings.web_url == "http://localhost:5173"


def test_internal_urls_follow_ports_and_explicit_values_win(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ISO_API_PORT", "9000")
    monkeypatch.setenv("ISO_MCP_HOST", "0.0.0.0")  # escucha en todas: el cliente usa loopback
    monkeypatch.setenv("ISO_MCP_PORT", "9100")
    derived = Settings(_env_file=None)
    assert (derived.api_url, derived.mcp_url) == (
        "http://127.0.0.1:9000",
        "http://127.0.0.1:9100/mcp",
    )

    monkeypatch.setenv("ISO_API_URL", "https://iso.intra/api-base/")
    monkeypatch.setenv("ISO_MCP_URL", "https://iso.intra/mcp")
    monkeypatch.setenv("ISO_WEB_URL", "https://iso.intra")
    explicit = Settings(_env_file=None)
    assert explicit.api_url == "https://iso.intra/api-base"
    assert explicit.mcp_url == "https://iso.intra/mcp"
    assert explicit.web_url == "https://iso.intra"


def test_absolute_paths_are_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ISO_DOCUMENTS_DIR", str(tmp_path))

    assert Settings(_env_file=None).documents_dir == tmp_path


def test_log_dir_can_stay_disabled() -> None:
    assert Settings(_env_file=None, log_dir=None).log_dir is None


@pytest.mark.parametrize(
    "url",
    [
        "sqlite:///:memory:",
        "sqlite://",
        "sqlite:///C:/datos/iso.db",
        "sqlite:////var/lib/iso.db",
        "postgresql://host/iso",
    ],
)
def test_absolute_sqlite_url_keeps_non_relative_urls(url: str) -> None:
    assert absolute_sqlite_url(url) == url


def test_absolute_sqlite_url_keeps_query_and_driver() -> None:
    expected = f"sqlite+pysqlite:///{(PROJECT_ROOT / 'a/b.db').as_posix()}?timeout=5"

    assert absolute_sqlite_url("sqlite+pysqlite:///a/b.db?timeout=5") == expected


def test_depth_must_be_positive() -> None:
    with pytest.raises(ValueError):
        Settings(_env_file=None, max_depth=0)
