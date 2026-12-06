"""`vinted login`: sign in once in a real browser window and keep the session.

Opens Microsoft Edge (or Chrome) with a dedicated profile *outside* the repo and
a local debugging port, waits for you to log in to Vinted as usual, then saves
the session cookies to .env (gitignored). Your everyday browser is untouched.

The auth cookies are then removed from that dedicated profile. Vinted rotates
the refresh token on every refresh and revokes the whole session if an old one
is replayed, so only one client (this tool) may own the session.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Optional

from .client import COOKIE_ENV, DEFAULT_CSRF_TOKEN, jwt_claims
from .config import env_lock, load_env, update_env

#: Anti-bot / session cookies worth keeping besides the ones in COOKIE_ENV.
EXTRA_COOKIES = ("cf_clearance", "__cf_bm", "v_udt", "v_sid", "v_uid")


def profile_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".local" / "share")
    return Path(base) / "vinted-lister" / "browser-profile"


def find_browser() -> Optional[str]:
    candidates = [
        os.environ.get("VINTED_BROWSER", ""),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    ]
    for c in candidates:
        if c and Path(c).exists():
            return c
    for name in ("msedge", "microsoft-edge", "google-chrome", "chromium", "chromium-browser"):
        p = shutil.which(name)
        if p:
            return p
    return None


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_cdp(port: int, timeout: float = 20) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=2) as r:
                json.load(r)
                return
        except OSError:
            time.sleep(0.3)
    raise RuntimeError("the browser did not start its debugging port")


def login(domain: Optional[str] = None, timeout_s: int = 600) -> dict[str, str]:
    """Open the login window, wait for a logged-in session, save it to .env."""
    from playwright.sync_api import sync_playwright

    env = load_env()
    domain = domain or env.get("VINTED_DOMAIN", "se")
    browser_exe = find_browser()
    if not browser_exe:
        raise RuntimeError("no Edge/Chrome found; set VINTED_BROWSER to the browser executable")
    host = f"www.vinted.{domain}"
    port = _free_port()
    profile = profile_dir()
    profile.mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen(
        [browser_exe, f"--remote-debugging-port={port}", f"--user-data-dir={profile}",
         "--no-first-run", "--no-default-browser-check", "--new-window", "about:blank"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    login_url = f"https://{host}/member/signup/select_type?ref_url=%2F"
    cookies: dict[str, str] = {}
    csrf: Optional[str] = None
    try:
        _wait_cdp(port)
        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
            ctx = browser.contexts[0]

            def on_request(req) -> None:
                nonlocal csrf
                h = req.headers
                if "x-csrf-token" in h and host in req.url:
                    csrf = h["x-csrf-token"]

            ctx.on("request", on_request)
            # Navigate ourselves: managed Edge profiles may open on a forced
            # browser-sign-in page instead of the URL given on the command line.
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(login_url, wait_until="domcontentloaded", timeout=60000)
            page.bring_to_front()
            print("Logga in på Vinted i fönstret som öppnades - det stängs av sig självt när du är inne.",
                  file=sys.stderr)
            deadline = time.monotonic() + timeout_s
            while time.monotonic() < deadline:
                if not browser.is_connected():
                    raise RuntimeError("the login window was closed before you were logged in")
                cookies = {c["name"]: c["value"] for c in ctx.cookies(f"https://{host}")}
                if cookies.get("refresh_token_web") and jwt_claims(cookies.get("access_token_web")).get("sub"):
                    page = ctx.pages[-1] if ctx.pages else page
                    page.wait_for_timeout(2500)  # let the app make an API call (csrf header)
                    cookies = {c["name"]: c["value"] for c in ctx.cookies(f"https://{host}")}
                    break
                (ctx.pages[-1] if ctx.pages else page).wait_for_timeout(1000)
            else:
                raise TimeoutError("timed out waiting for the Vinted login")
            # Hand the session over to this tool: the dedicated profile must not
            # refresh it again later (see module docstring).
            for name in ("access_token_web", "refresh_token_web"):
                try:
                    ctx.clear_cookies(name=name)
                except Exception:  # noqa: BLE001
                    pass
            browser.close()
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=10)
        except Exception:  # noqa: BLE001
            pass

    values = {key: cookies[name] for name, key in COOKIE_ENV.items() if cookies.get(name)}
    extra = {k: cookies[k] for k in EXTRA_COOKIES if cookies.get(k)}
    if extra:
        values["VINTED_EXTRA_COOKIES"] = json.dumps(extra, separators=(",", ":"))
    if cookies.get("anon_id"):
        values["VINTED_ANON_ID"] = cookies["anon_id"]
    values["VINTED_CSRF_TOKEN"] = csrf or env.get("VINTED_CSRF_TOKEN") or DEFAULT_CSRF_TOKEN
    values["VINTED_USER_ID"] = str(jwt_claims(cookies.get("access_token_web")).get("sub") or "")
    values["VINTED_DOMAIN"] = domain
    with env_lock():
        update_env(values)
    return values
