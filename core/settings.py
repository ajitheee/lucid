"""Paths, environment and config loading. Secrets come only from environment variables."""
from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path

import yaml

from core.contracts import ChoreSpec

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"
CHORES_DIR = CONFIG_DIR / "chores"
TRAPS_FILE = CONFIG_DIR / "traps.yaml"
DATA_DIR = ROOT / "data"


def load_env() -> None:
    """Read ROOT/.env into the environment. Variables already set win over the file."""
    try:
        from dotenv import load_dotenv
    except ImportError:  # python-dotenv is optional: plain environment variables still work
        return
    load_dotenv(ROOT / ".env", override=False)


def require_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} is not set. Copy config/.env.example to .env and fill it in.")
    return value


def db_path() -> Path:
    path = Path(os.environ.get("LUCID_DB_PATH") or DATA_DIR / "lucid.db")
    return path if path.is_absolute() else ROOT / path


def extra_allowed_domains() -> list[str]:
    raw = os.environ.get("LUCID_ALLOWED_DOMAINS", "")
    return [d.strip().lower() for d in raw.split(",") if d.strip()]


def load_chore(chore: str | Path) -> ChoreSpec:
    """Load a ChoreSpec by id ("pay_bill") or by path. ${VARS} in start_url come from the environment."""
    path = Path(chore) if str(chore).endswith(".json") else CHORES_DIR / f"{chore}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["start_url"] = os.path.expandvars(data["start_url"])
    return ChoreSpec.model_validate(data)


def load_all_chores() -> list[ChoreSpec]:
    return [load_chore(p) for p in sorted(CHORES_DIR.glob("*.json"))]


@lru_cache(maxsize=1)
def load_trap_families() -> dict[str, dict]:
    """The families in config/traps.yaml, keyed by name. Treat the result as read-only."""
    return yaml.safe_load(TRAPS_FILE.read_text(encoding="utf-8"))["families"]
