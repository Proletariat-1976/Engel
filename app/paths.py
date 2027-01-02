"""Filesystem path resolution for development, portable, and installed runs."""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any


def get_asset_dir() -> Path:
    """Return directory containing read-only bundled assets (frontend/, seeds/, quotes.json)."""
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        if (exe_dir / "frontend").exists():
            return exe_dir
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass).resolve()
        return exe_dir
    return Path(__file__).resolve().parent.parent


def get_runtime_dir() -> Path:
    """Return persistent directory for mutable user data (never inside ephemeral _MEIPASS)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def _installed_marker_enabled(assets_dir: Path) -> bool:
    marker = assets_dir / "install_mode.json"
    if not marker.is_file():
        return False
    try:
        payload = json.loads(marker.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return False
    return isinstance(payload, dict) and payload.get("mode") == "installed"


def resolve_runtime_paths(
    base_dir: Path | None = None,
    assets_dir: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Resolve dual-track runtime paths without creating directories."""
    base = (base_dir or get_runtime_dir()).resolve()
    assets = (assets_dir or get_asset_dir()).resolve()
    environ = os.environ if env is None else env

    override = environ.get("ENGEL_DATA_DIR", "").strip()
    if override:
        mode = "custom"
        data_dir = Path(override).expanduser().resolve()
    elif _installed_marker_enabled(assets):
        mode = "installed"
        local_app_data = environ.get("LOCALAPPDATA", "").strip()
        if local_app_data:
            data_dir = Path(local_app_data) / "Engel"
        else:
            data_dir = Path.home() / ".local" / "share" / "Engel"
    else:
        mode = "portable"
        data_dir = base / "data"

    lexicons_dir = data_dir / "lexicons"
    user_data_dir = data_dir / "user"
    wordbooks_dir = (
        (assets / "wordbooks")
        if (assets / "wordbooks").exists()
        else ((assets / "词库") if (assets / "词库").exists() else (assets / "wordbooks"))
    )
    return {
        "MODE": mode,
        "BASE_DIR": base,
        "ASSETS_DIR": assets,
        "DATA_DIR": data_dir,
        "SEEDS_DIR": (assets / "data" / "seeds") if (assets / "data" / "seeds").exists() else (data_dir / "seeds"),
        "LEXICONS_DIR": lexicons_dir,
        "USER_DATA_DIR": user_data_dir,
        "PROFILES_DIR": user_data_dir / "profiles",
        "AUDIO_CONFIG_PATH": data_dir / "audio.json",
        "MODELS_DIR": data_dir / "models",
        "COMPONENTS_DIR": data_dir / "components",
        "RECORDINGS_DIR": data_dir / "recordings",
        "CACHE_DIR": data_dir / "cache",
        "BACKUPS_DIR": data_dir / "backups",
        "LOGS_DIR": data_dir / "logs",
        "WORDBOOKS_DIR": wordbooks_dir,
        "FRONTEND_DIR": assets / "frontend",
        "QUOTES_PATH": (
            (assets / "data" / "quotes.json")
            if (assets / "data" / "quotes.json").exists()
            else (data_dir / "quotes.json")
        ),
        "SEED_DB_PATH": lexicons_dir / "lexicon_seed.db",
        "USER_DB_PATH": user_data_dir / "user_data.db",
        "ROOT_SAMPLES_PATH": assets / "data" / "root_samples.json",
        "ROOT_INDEX_PATH": assets / "data" / "root_index.json.gz",
    }


_PATHS = resolve_runtime_paths()
RUNTIME_MODE: str = _PATHS["MODE"]
BASE_DIR: Path = _PATHS["BASE_DIR"]
ASSETS_DIR: Path = _PATHS["ASSETS_DIR"]
DATA_DIR: Path = _PATHS["DATA_DIR"]
SEEDS_DIR: Path = _PATHS["SEEDS_DIR"]
LEXICONS_DIR: Path = _PATHS["LEXICONS_DIR"]
USER_DATA_DIR: Path = _PATHS["USER_DATA_DIR"]
PROFILES_DIR: Path = _PATHS["PROFILES_DIR"]
AUDIO_CONFIG_PATH: Path = _PATHS["AUDIO_CONFIG_PATH"]
MODELS_DIR: Path = _PATHS["MODELS_DIR"]
COMPONENTS_DIR: Path = _PATHS["COMPONENTS_DIR"]
RECORDINGS_DIR: Path = _PATHS["RECORDINGS_DIR"]
CACHE_DIR: Path = _PATHS["CACHE_DIR"]
BACKUPS_DIR: Path = _PATHS["BACKUPS_DIR"]
LOGS_DIR: Path = _PATHS["LOGS_DIR"]
WORDBOOKS_DIR: Path = _PATHS["WORDBOOKS_DIR"]
FRONTEND_DIR: Path = _PATHS["FRONTEND_DIR"]
QUOTES_PATH: Path = _PATHS["QUOTES_PATH"]
SEED_DB_PATH: Path = _PATHS["SEED_DB_PATH"]
USER_DB_PATH: Path = _PATHS["USER_DB_PATH"]
ROOT_SAMPLES_PATH: Path = _PATHS["ROOT_SAMPLES_PATH"]
ROOT_INDEX_PATH: Path = _PATHS["ROOT_INDEX_PATH"]


def ensure_runtime_dirs() -> None:
    """Create mutable runtime directories if missing."""
    LEXICONS_DIR.mkdir(parents=True, exist_ok=True)
    USER_DATA_DIR.mkdir(parents=True, exist_ok=True)
    (USER_DATA_DIR / "audio_cache").mkdir(parents=True, exist_ok=True)
    (CACHE_DIR / "audio").mkdir(parents=True, exist_ok=True)
    RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
