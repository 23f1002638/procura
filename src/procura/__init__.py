"""Clerk of Works: a general-purpose construction job agent."""
import os as _os
from pathlib import Path as _Path


def _load_env(path=_Path(__file__).resolve().parents[2] / ".env"):  # noqa: B008 (evaluated once, on purpose)
    """Reads KEY=value lines from .env (if present) without overriding variables already set."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        if v.strip() and k.strip() not in _os.environ:
            _os.environ[k.strip()] = v.strip().strip('"').strip("'")


_load_env()
