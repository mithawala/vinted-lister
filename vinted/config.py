"""Lightweight .env loader (no external deps)."""

from __future__ import annotations

import os
import re
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT / ".env"


def app_dir() -> Path:
    """Per-user folder outside the repo (login browser profile, studio token)."""
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".local" / "share")
    return Path(base) / "vinted-lister"


def load_env(path: Path | None = None) -> dict[str, str]:
    env: dict[str, str] = {}
    p = path or ENV_FILE
    if not p.exists():
        return env
    for attempt in range(40):  # briefly busy while another process replaces it (Windows)
        try:
            text = p.read_text(encoding="utf-8-sig")
            break
        except PermissionError:
            if attempt == 39:
                raise
            time.sleep(0.05)
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip()
    return env


def update_env(values: dict[str, str], path: Path | None = None, wait_s: float = 5.0) -> None:
    """Update/insert keys in .env, preserving existing lines and comments.

    On Windows the file can't be replaced while another process is reading it (the studio
    reads it on every poll), so a busy file is retried for ``wait_s`` instead of failing:
    a renewed Vinted token that never reaches .env gets replayed later, and Vinted then
    ends the whole session.
    """
    p = path or ENV_FILE
    lines = p.read_text(encoding="utf-8-sig").splitlines() if p.exists() else []
    seen: set[str] = set()
    out: list[str] = []
    for line in lines:
        m = re.match(r"^(\w+)=", line)
        if m and m.group(1) in values:
            out.append(f"{m.group(1)}={values[m.group(1)]}")
            seen.add(m.group(1))
        else:
            out.append(line)
    for k, v in values.items():
        if k not in seen:
            out.append(f"{k}={v}")
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text("\n".join(out) + "\n", encoding="utf-8")
    deadline = time.monotonic() + wait_s
    while True:
        try:
            os.replace(tmp, p)
            return
        except PermissionError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.05)


@contextmanager
def env_lock(path: Path | None = None, timeout: float = 30.0) -> Iterator[None]:
    """Cross-process lock around token refreshes.

    Vinted rotates the refresh token on every refresh and revokes the whole
    session if an old one is replayed, so the CLI and the studio server must
    never refresh at the same time.
    """
    lock = (path or ENV_FILE).with_name((path or ENV_FILE).name + ".lock")
    deadline = time.monotonic() + timeout
    while True:
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode())
            os.close(fd)
            break
        except FileExistsError:
            try:
                if time.time() - lock.stat().st_mtime > 60:  # stale lock from a crashed process
                    lock.unlink(missing_ok=True)
                    continue
            except OSError:
                pass
            if time.monotonic() > deadline:
                raise TimeoutError(f"could not lock {lock}")
            time.sleep(0.1)
    try:
        yield
    finally:
        try:
            lock.unlink(missing_ok=True)
        except OSError:
            pass
