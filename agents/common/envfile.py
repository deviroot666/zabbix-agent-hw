"""Minimal .env reader (KEY=VALUE lines). Values never get printed."""
from __future__ import annotations

import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
ENV_PATH = REPO_ROOT / ".env"


def load_env(path: Path = ENV_PATH) -> dict[str, str]:
    """Return values from the file without touching os.environ.
    Existing environment variables win over the file."""
    values: dict[str, str] = {}
    if path.exists():
        mode = path.stat().st_mode & 0o777
        if mode & 0o077:
            raise SystemExit(f"{path} must not be readable by others (mode {oct(mode)}); run chmod 600")
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            values[k.strip()] = v.strip()
    for k in list(values):
        if k in os.environ:
            values[k] = os.environ[k]
    return values
