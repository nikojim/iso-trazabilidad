"""Configuración de ISO Trace leída de variables de entorno con prefijo ``ISO_``.

``.env`` y las rutas relativas se resuelven siempre desde la raíz del repositorio, no desde
la carpeta de trabajo: así la CLI y la API usan la misma base aunque se lancen desde otra
carpeta (por ejemplo ``frontend/``).
"""

import re
from functools import lru_cache
from pathlib import Path
from typing import Self

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]

_SQLITE_URL = re.compile(r"(sqlite(?:\+\w+)?:///)([^?]*)(.*)", re.DOTALL)
_PATH_SETTINGS = (
    "documents_dir",
    "log_dir",
    "catalog_dir",
    "extraction_config",
    "real_samples_dir",
    "golden_set",
)


def absolute_sqlite_url(url: str) -> str:
    """Ancla a la raíz del repositorio una URL SQLite con ruta relativa; otras quedan igual."""
    match = _SQLITE_URL.fullmatch(url)
    if match is None:
        return url
    prefix, database, query = match.groups()
    if (
        database in ("", ":memory:")
        or database.startswith(("/", "file:"))
        or Path(database).is_absolute()
    ):
        return url
    return f"{prefix}{(PROJECT_ROOT / database).as_posix()}{query}"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="ISO_", env_file=PROJECT_ROOT / ".env", extra="ignore"
    )

    database_url: str = "sqlite:///data/iso.db"
    documents_dir: Path = Path("data/documents")

    max_depth: int = Field(default=10, ge=1)
    default_depth: int = Field(default=2, ge=1)
    graph_max_nodes: int = Field(default=300, ge=1)
    # Tope del grafo completo (vista de resaltado): por encima se pide usar la vecindad.
    graph_full_max_nodes: int = Field(default=3000, ge=1)

    api_host: str = "127.0.0.1"
    api_port: int = 8000
    cors_origins: str = "http://localhost:5173"

    # Un archivo de log por corrida de ingesta; None desactiva el archivo.
    log_dir: Path | None = Path("data/logs")
    log_level: str = "INFO"
    # Depuración al terminar cada ingesta: logs a conservar y antigüedad máxima (0 = sin límite).
    log_keep: int = Field(default=200, ge=0)
    log_max_age_days: int = Field(default=0, ge=0)

    # Catálogo por norma (un CSV editable por norma) y lista de exclusiones de títulos.
    catalog_dir: Path = Path("data/catalog")
    # Listas maestras a validar al final de cada ingesta: "norma=CÓDIGO", separadas por ";".
    master_lists: str = ""

    extraction_config: Path | None = None
    real_samples_dir: Path | None = None
    golden_set: Path | None = None

    @model_validator(mode="after")
    def _anchor_paths(self) -> Self:
        self.database_url = absolute_sqlite_url(self.database_url)
        for name in _PATH_SETTINGS:
            value = getattr(self, name)
            if value is not None:
                setattr(self, name, PROJECT_ROOT / value)  # una ruta absoluta queda igual
        return self

    @property
    def master_list_map(self) -> dict[str, str]:
        """``"SGSA ISO 20000=LC-SGSA-915; ISO 9001=LC-SGC-500"`` -> {norma: código}."""
        pairs = (item.split("=", 1) for item in self.master_lists.split(";") if "=" in item)
        return {norma.strip(): code.strip().upper() for norma, code in pairs if norma.strip()}

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
