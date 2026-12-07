"""`vinted login`: sign in once in a real browser window and keep the session.

Opens Microsoft Edge (or Chrome) with a dedicated profile *outside* the repo and
a local debugging port, waits for you to log in to Vinted as usual, then saves
the session cookies to .env (gitignored). Your everyday browser is untouched.

The studio can drive the same window remotely (``LoginSession(remote=True)``):
it streams screenshots of the page to the studio page and replays your taps
and typing, so you can log in from your phone.

The auth cookies are removed from that dedicated profile afterwards. Vinted
rotates the refresh token on every refresh and revokes the whole session if an
old one is replayed, so only one client (this tool) may own the session.
"""

from __future__ import annotations

import json
import os
import queue
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Optional

from .client import COOKIE_ENV, DEFAULT_CSRF_TOKEN, jwt_claims
from .config import app_dir, env_lock, load_env, update_env

#: Anti-bot / session cookies worth keeping besides the ones in COOKIE_ENV.
EXTRA_COOKIES = ("cf_clearance", "__cf_bm", "v_udt", "v_sid", "v_uid")
#: Keys the remote view may press.
KEYS = {"Enter", "Backspace", "Tab", "Escape", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "Delete"}


class LoginCancelled(RuntimeError):
    pass


def profile_dir() -> Path:
    return app_dir() / "browser-profile"


def find_browser() -> Optional[str]:
    candidates = [
        os.environ.get("VINTED_BROWSER", ""),
        load_env().get("VINTED_BROWSER", ""),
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


class LoginSession:
    """One login in a dedicated browser window, optionally controlled remotely."""

    def __init__(self, domain: Optional[str] = None, remote: bool = False, viewport: tuple[int, int] = (400, 760)):
        self.domain = domain or load_env().get("VINTED_DOMAIN", "se")
        self.remote = remote
        self.viewport = {"width": int(viewport[0]), "height": int(viewport[1])}
        self.inputs: "queue.Queue[dict[str, Any]]" = queue.Queue()
        self.frame: Optional[bytes] = None
        self.frame_no = 0
        self.frame_wanted_at = 0.0
        self.focus_password = False
        self.status = "starting"  # starting | waiting | done | error | cancelled
        self.error: Optional[str] = None
        self.cancelled = False

    # ---- remote control (called from other threads) -------------------------
    def want_frame(self) -> None:
        self.frame_wanted_at = time.monotonic()

    def send(self, event: dict[str, Any]) -> None:
        self.inputs.put(event)

    def cancel(self) -> None:
        self.cancelled = True

    # ---- the browser loop (runs in one thread) --------------------------------
    def _apply_inputs(self, page) -> None:
        vp = page.viewport_size or self.viewport
        w, h = vp["width"], vp["height"]

        def xy(ev: dict[str, Any], kx: str = "x", ky: str = "y") -> tuple[float, float]:
            return max(0.0, min(1.0, float(ev[kx]))) * w, max(0.0, min(1.0, float(ev[ky]))) * h

        while True:
            try:
                ev = self.inputs.get_nowait()
            except queue.Empty:
                return
            kind = ev.get("type")
            try:
                if kind == "click":
                    page.mouse.click(*xy(ev))
                elif kind == "drag":
                    x1, y1 = xy(ev, "x1", "y1")
                    x2, y2 = xy(ev, "x2", "y2")
                    page.mouse.move(x1, y1)
                    page.mouse.down()
                    page.mouse.move(x2, y2, steps=15)
                    page.mouse.up()
                elif kind == "type":
                    page.keyboard.type(str(ev.get("text", ""))[:300], delay=25)
                elif kind == "key" and ev.get("key") in KEYS:
                    page.keyboard.press(ev["key"])
                elif kind == "scroll":
                    page.mouse.move(w / 2, h / 2)
                    page.mouse.wheel(0, max(-1500.0, min(1500.0, float(ev.get("dy", 0)))))
                elif kind == "back":
                    page.go_back(timeout=10000)
            except Exception:  # noqa: BLE001 - a missed tap is harmless, the user just taps again
                pass

    def run(self, timeout_s: int = 600) -> dict[str, str]:
        """Open the login window, wait for a logged-in session, save it to .env."""
        from playwright.sync_api import sync_playwright

        env = load_env()
        browser_exe = find_browser()
        if not browser_exe:
            raise RuntimeError("no Edge/Chrome found; set VINTED_BROWSER to the browser executable")
        host = f"www.vinted.{self.domain}"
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
                sized: set[int] = set()
                if self.remote:
                    page.set_viewport_size(self.viewport)
                    sized.add(id(page))
                page.goto(login_url, wait_until="domcontentloaded", timeout=60000)
                page.bring_to_front()
                self.status = "waiting"
                if not self.remote:
                    print("Logga in på Vinted i fönstret som öppnades - det stängs av sig självt när du är inne.",
                          file=sys.stderr)
                deadline = time.monotonic() + timeout_s
                last_shot = 0.0
                while True:
                    if self.cancelled:
                        raise LoginCancelled("login cancelled")
                    if time.monotonic() > deadline:
                        raise TimeoutError("timed out waiting for the Vinted login")
                    if not browser.is_connected():
                        raise RuntimeError("the login window was closed before you were logged in")
                    cookies = {c["name"]: c["value"] for c in ctx.cookies(f"https://{host}")}
                    if cookies.get("refresh_token_web") and jwt_claims(cookies.get("access_token_web")).get("sub"):
                        active = ctx.pages[-1] if ctx.pages else page
                        active.wait_for_timeout(2500)  # let the app make an API call (csrf header)
                        cookies = {c["name"]: c["value"] for c in ctx.cookies(f"https://{host}")}
                        break
                    active = ctx.pages[-1] if ctx.pages else page
                    if self.remote:
                        if id(active) not in sized:  # popups (e.g. "Continue with Google")
                            try:
                                active.set_viewport_size(self.viewport)
                            except Exception:  # noqa: BLE001
                                pass
                            sized.add(id(active))
                        self._apply_inputs(active)
                        now = time.monotonic()
                        if now - self.frame_wanted_at < 6 and now - last_shot > 0.35:
                            try:
                                self.frame = active.screenshot(type="jpeg", quality=70, timeout=5000)
                                self.frame_no += 1
                                self.focus_password = bool(active.evaluate(
                                    "() => (document.activeElement && document.activeElement.type) === 'password'"))
                            except Exception:  # noqa: BLE001
                                pass
                            last_shot = now
                    active.wait_for_timeout(120 if self.remote else 1000)
                # Hand the session over to this tool: the dedicated profile must not
                # refresh it again later (see module docstring), so it forgets all
                # Vinted cookies, not only the two tokens.
                try:
                    ctx.clear_cookies(domain=re.compile(r"(^|\.)vinted\."))
                except Exception:  # noqa: BLE001 - older Playwright: clear the tokens at least
                    for name in ("access_token_web", "refresh_token_web", "_vinted_fr_session"):
                        try:
                            ctx.clear_cookies(name=name)
                        except Exception:  # noqa: BLE001
                            pass
                browser.close()
        except LoginCancelled:
            self.status = "cancelled"
            raise
        except Exception as e:
            self.status, self.error = "error", str(e)
            raise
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
        values["VINTED_DOMAIN"] = self.domain
        with env_lock():
            update_env(values)
        self.status = "done"
        return values


def login(domain: Optional[str] = None, timeout_s: int = 600) -> dict[str, str]:
    """Open the login window on this computer and wait for you to log in."""
    return LoginSession(domain=domain).run(timeout_s=timeout_s)
