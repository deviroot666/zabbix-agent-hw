"""Minimal .env reader (KEY=VALUE lines). Values never get printed."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Mapping

REPO_ROOT = Path(__file__).resolve().parents[2]
ENV_PATH = REPO_ROOT / ".env"

# Only these settings may be overridden from the process environment
# (e.g. AGENT_MAX_API_CALLS=1 for a limit test). Everything else, secrets included,
# comes from the .env file only; other environment variables are ignored.
OVERRIDABLE = frozenset(
    {"AGENT_MODEL", "AGENT_MAX_API_CALLS", "AGENT_MAX_TOOL_CALLS", "DISPLAY_TZ", "ZABBIX_URL"}
)


def load_env(path: Path = ENV_PATH, environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return settings from the file, then apply allowed overrides from the environment.
    os.environ itself is never modified."""
    environ = os.environ if environ is None else environ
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
    for k in OVERRIDABLE:
        if k in environ:
            values[k] = environ[k]
    return values
