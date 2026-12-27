"""Filesystem path resolution for development and packaged runs."""

from __future__ import annotations

import sys
from pathlib import Path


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


BASE_DIR = get_runtime_dir()
ASSETS_DIR = get_asset_dir()
DATA_DIR = BASE_DIR / "data"
SEEDS_DIR = (ASSETS_DIR / "data" / "seeds") if (ASSETS_DIR / "data" / "seeds").exists() else (DATA_DIR / "seeds")
LEXICONS_DIR = DATA_DIR / "lexicons"
USER_DATA_DIR = DATA_DIR / "user"
AUDIO_CONFIG_PATH = DATA_DIR / "audio.json"
MODELS_DIR = DATA_DIR / "models"
FRONTEND_DIR = ASSETS_DIR / "frontend"
QUOTES_PATH = (
    (ASSETS_DIR / "data" / "quotes.json")
    if (ASSETS_DIR / "data" / "quotes.json").exists()
    else (DATA_DIR / "quotes.json")
)
SEED_DB_PATH = LEXICONS_DIR / "lexicon_seed.db"
USER_DB_PATH = USER_DATA_DIR / "user_data.db"
ROOT_SAMPLES_PATH = ASSETS_DIR / "data" / "root_samples.json"
ROOT_INDEX_PATH = ASSETS_DIR / "data" / "root_index.json.gz"


def ensure_runtime_dirs() -> None:
    """Create mutable runtime directories if missing."""
    LEXICONS_DIR.mkdir(parents=True, exist_ok=True)
    USER_DATA_DIR.mkdir(parents=True, exist_ok=True)
    (USER_DATA_DIR / "audio_cache").mkdir(parents=True, exist_ok=True)
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
