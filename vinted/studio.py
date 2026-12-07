"""Local review page ("studio") for products/ - pick photo styles, check texts,
create drafts and publish. Binds to 127.0.0.1 only.

Security: the Host header must be the local address (blocks DNS rebinding) and
every change needs a secret token that only the served page knows (blocks
cross-site requests from other web pages). The token is kept in the per-user
app folder so an open page keeps working when the studio restarts.
"""

from __future__ import annotations

import json
import mimetypes
import secrets
import threading
import time
import traceback
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional

from . import aiphotos as aiph
from . import photos as ph
from . import products
from .client import VintedError
from .config import app_dir

WEB = Path(__file__).resolve().parent / "web"
_ACTION_LOCK = threading.Lock()  # one Vinted action at a time
_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()
_LOGIN: dict[str, Any] = {"session": None, "error": None}
_LOGIN_LOCK = threading.Lock()
_PRICING = {"running": False}


def product_lock(pid: str) -> threading.Lock:
    """Edits wait while a Vinted action runs on the same product (no lost updates)."""
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(pid, threading.Lock())


def auth_state() -> dict[str, Any]:
    from .client import VintedClient

    s = _LOGIN["session"]
    running = bool(s and s.status in ("starting", "waiting"))
    return {
        "logged_in": VintedClient().logged_in,
        "login_running": running,
        "login_error": _LOGIN["error"],
        "focus_password": bool(running and s.focus_password),
        "pricing": _PRICING["running"],
    }


def start_login(viewport: tuple[int, int]) -> bool:
    """Open the Vinted login window and stream it to the studio page (see auth.py)."""
    from .auth import LoginSession

    with _LOGIN_LOCK:
        s = _LOGIN["session"]
        if s and s.status in ("starting", "waiting"):
            return False
        s = LoginSession(remote=True, viewport=viewport)
        _LOGIN.update(session=s, error=None)

    def run() -> None:
        try:
            s.run(timeout_s=900)
        except Exception as e:  # noqa: BLE001 - shown in the studio banner
            if s.status != "cancelled":
                _LOGIN["error"] = str(e)
            return
        price_missing()

    threading.Thread(target=run, daemon=True).start()
    return True


def price_missing() -> None:
    """In the background: Vinted's recommended price for every product still without one."""
    from . import lister

    if _PRICING["running"]:
        return
    _PRICING["running"] = True

    def run() -> None:
        try:
            for p in products.all_products():
                if p.get("status") != "review" or p["listing"].get("price"):
                    continue
                with product_lock(p["id"]), _ACTION_LOCK:
                    p = products.load(p["id"])
                    try:
                        p.pop("error", None)
                        lister.price_product(p)
                    except Exception as e:  # noqa: BLE001 - shown on the product card
                        p = products.load(p["id"])
                        p["error"] = f"Kunde inte hämta pris: {e}"
                        products.save(p)
        finally:
            _PRICING["running"] = False

    threading.Thread(target=run, daemon=True).start()

_LISTING_FIELDS: dict[str, tuple[type, ...]] = {
    "title": (str,),
    "description": (str,),
    "price": (int, float, type(None)),
    "condition": (str,),
    "size": (str,),
    "size_id": (int,),
    "brand": (str,),
    "package_size": (str,),
}
#: each category's sizes for the size menu: kept on disk, fetched again in the background when
#: missing or older than a week (see size_lists)
SIZES_FILE = app_dir() / "sizes.json"
_SIZES_MAX_AGE = 7 * 24 * 3600
_SIZES: Optional[dict[int, dict[str, Any]]] = None
_SIZES_TRIED: dict[int, float] = {}
_SIZES_LOCK = threading.Lock()


def _size_cache() -> dict[int, dict[str, Any]]:
    global _SIZES
    if _SIZES is None:
        try:
            data = json.loads(SIZES_FILE.read_text(encoding="utf-8"))
            _SIZES = {int(k): v for k, v in data.items() if isinstance(v, dict) and isinstance(v.get("sizes"), list)}
        except (OSError, ValueError):
            _SIZES = {}
    return _SIZES


def size_lists(items: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """The sizes Vinted offers in each product's category, as far as known. Missing or old lists
    are fetched in a background thread when logged in (at most once a minute per category), so
    the page never waits for Vinted."""
    cache = _size_cache()
    want = {int(c) for c in (p.get("listing", {}).get("catalog_id") for p in items) if c}
    now = time.time()
    todo = [c for c in want if (c not in cache or now - cache[c].get("at", 0) > _SIZES_MAX_AGE)
            and now - _SIZES_TRIED.get(c, 0) > 60]
    if todo:
        from .client import VintedClient
        from .resolve import flatten_options

        c = VintedClient()
        if c.logged_in:
            for cid in todo:
                _SIZES_TRIED[cid] = now

            def run() -> None:
                for cid in todo:
                    try:
                        attrs = c.upload_attributes(cid)
                    except Exception:  # noqa: BLE001 - tried again later
                        continue
                    size = next((a for a in attrs if a.get("code") == "size"), None)
                    options = flatten_options(((size or {}).get("configuration") or {}).get("options"))
                    with _SIZES_LOCK:
                        cache[cid] = {"at": time.time(), "sizes": options}
                        try:
                            SIZES_FILE.parent.mkdir(parents=True, exist_ok=True)
                            tmp = SIZES_FILE.with_name(SIZES_FILE.name + ".tmp")
                            tmp.write_text(json.dumps({str(k): v for k, v in cache.items()}), encoding="utf-8")
                            tmp.replace(SIZES_FILE)
                        except OSError:
                            pass

            threading.Thread(target=run, daemon=True).start()
    return {str(c): cache[c]["sizes"] for c in sorted(want) if c in cache}


def _q(text: str) -> str:
    return urllib.parse.quote(text, safe="/")


def style_list() -> list[dict[str, Any]]:
    out = [{"key": k, "label": v["label"], "ai": True, "kind": "ai"} for k, v in aiph.SCENES.items()]
    out += [{"key": k, "label": v["label"], "ai": bool(v["ai"]), "kind": "backdrop"} for k, v in ph.STYLES.items()]
    out.append({"key": ph.ORIGINAL, "label": "Originalfoto", "ai": False, "kind": "backdrop"})
    return out


def _known_style(style: Any) -> bool:
    return style == ph.ORIGINAL or style in ph.STYLES or style in aiph.SCENES


def looks(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One preview per AI scene for the scene picker - from the same garment where possible."""
    open_items = [p for p in items if p.get("status") != "published"]
    fronts = {p["id"]: {a["scene"]: a["file"] for a in p.get("ai_photos") or [] if a.get("role") == "front"}
              for p in items}
    showcase = max(fronts, key=lambda pid: len(fronts[pid]), default=None)
    out = []
    for scene, spec in aiph.SCENES.items():
        pid = showcase if showcase and scene in fronts[showcase] else next(
            (i for i, f in fronts.items() if scene in f), None)
        if pid is None:
            continue
        ready = sum(1 for p in open_items if not aiph.missing(p, scene))
        out.append({"key": scene, "label": spec["label"], "ready": ready, "total": len(open_items),
                    "thumb": f"/thumb/{_q(pid)}/{_q(fronts[pid][scene])}"})
    return out


def apply_look(style: Any) -> int:
    """One look for every garment that is not published yet: it becomes the default
    and per-garment choices are cleared. Drafts whose photos change are marked as changed.
    Published listings keep the look their photos have on Vinted (``products.current_style``)."""
    if not _known_style(style):
        raise ValueError("okänd stil")
    old_default = products.settings()["default_style"]
    products.save_settings({"default_style": style})
    changed = 0
    for item in products.all_products():
        if item.get("status") == "published":
            continue
        lock = product_lock(item["id"])
        if not lock.acquire(timeout=120):
            continue
        try:
            product = products.load(item["id"])
            if product.get("status") == "published":  # published while this waited for it
                continue
            if (product.get("style") or old_default) != style:
                products.update(product, {"style": None})
                changed += 1
            product["style"] = None
            products.save(product)
        finally:
            lock.release()
    return changed


def save_settings(values: dict[str, Any]) -> dict[str, Any]:
    """Save the studio settings. A new default look changes the photos of the drafts that follow
    it, so they are marked changed (their draft on Vinted still has the old photos)."""
    old_default = products.settings()["default_style"]
    saved = products.save_settings(values)
    if saved["default_style"] != old_default:
        for item in products.all_products():
            if item.get("status") != "draft" or item.get("style"):
                continue
            lock = product_lock(item["id"])
            if not lock.acquire(timeout=120):
                continue
            try:
                product = products.load(item["id"])
                if product.get("status") == "draft" and not product.get("style"):
                    product["dirty"] = True
                    products.save(product)
            finally:
                lock.release()
    return saved


def view(product: dict[str, Any]) -> dict[str, Any]:
    pid = product["id"]
    slots = products.resolve_slots(product)
    style = products.current_style(product)
    hero = next((p for p in product["photos"] if p.get("variants")), product["photos"][0] if product["photos"] else None)
    previews = []
    for scene, spec in aiph.SCENES.items():
        front = products.ai_set(product, scene).get("front")
        if front:
            previews.append({"key": scene, "label": spec["label"], "ai": True, "kind": "ai",
                             "thumb": f"/thumb/{_q(pid)}/{_q(front['file'])}"})
    if hero:
        stem = Path(hero["file"]).stem
        available = []
        for p in product["photos"]:
            for v in p.get("variants") or []:
                if v not in available:
                    available.append(v)
        for key in [k for k in ph.STYLES if k in available] + [ph.ORIGINAL]:
            file = f"variants/{stem}/{key if key in (hero.get('variants') or []) else ph.ORIGINAL}.jpg"
            label = "Originalfoto" if key == ph.ORIGINAL else ph.STYLES[key]["label"]
            previews.append({"key": key, "label": label, "ai": bool(ph.STYLES.get(key, {}).get("ai")),
                             "kind": "backdrop", "thumb": f"/thumb/{_q(pid)}/{_q(file)}"})
    ai_scene = None
    if style in aiph.SCENES:
        ai_scene = {"key": style, "label": aiph.SCENES[style]["label"],
                    "active": bool(products.ai_set(product, style)),
                    "missing": [aiph.ROLE_NAMES[r] for r in aiph.missing(product, style)]}
    return {
        "id": pid,
        "status": product.get("status", "review"),
        "dirty": bool(product.get("dirty")),
        "listing": product.get("listing", {}),
        "defects": product.get("defects") or [],
        "notes": product.get("notes") or "",
        "warnings": product.get("warnings") or [],
        "style": style,
        "styles": previews,
        "ai_scene": ai_scene,
        "slots": [
            dict(s, url=f"/media/{_q(pid)}/{_q(s['file'])}", thumb=f"/thumb/{_q(pid)}/{_q(s['file'])}",
                 original_url=f"/media/{_q(pid)}/{_q(s['original'])}")
            for s in slots
        ],
        "vinted": product.get("vinted") or {},
        "pending": products.pending_changes(product),
        "error": product.get("error"),
        "updated": product.get("updated"),
    }


def state() -> dict[str, Any]:
    items = products.all_products()
    auth = auth_state()
    cfg = products.settings()
    sizes = size_lists(items)
    rev = ("|".join(f"{p['id']}@{p.get('updated', '')}" for p in items) + json.dumps(auth) + json.dumps(cfg)
           + json.dumps(sizes, sort_keys=True))
    return {
        "settings": cfg,
        "styles": style_list(),
        "looks": looks(items),
        "conditions": [{"key": k, "label": v[1]} for k, v in products.CONDITIONS.items()],
        "packages": [{"key": k, "label": v} for k, v in products.PACKAGE_SIZES.items()],
        "sizes": sizes,
        "max_photos": products.MAX_PHOTOS,
        "products": [view(p) for p in items],
        "auth": auth,
        "rev": str(hash(rev)),
    }


def apply_edit(product: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    changes: dict[str, Any] = {}
    listing = body.get("listing") or {}
    clean: dict[str, Any] = {}
    for k, v in listing.items():
        if k not in _LISTING_FIELDS or not isinstance(v, _LISTING_FIELDS[k]):
            raise ValueError(f"field {k!r} cannot be edited here")
        if k == "price" and v is not None:
            if v <= 0 or v > 100000:
                raise ValueError("ogiltigt pris")
            v = round(float(v))
        if k == "package_size" and v not in products.PACKAGE_SIZES:
            raise ValueError("okänd paketstorlek")
        if k == "size_id" and v <= 0:
            raise ValueError("okänd storlek")
        clean[k] = v
    if clean:
        changes["listing"] = clean
    if "style" in body:
        st = body["style"]
        if st is not None and not _known_style(st):
            raise ValueError("okänd stil")
        changes["style"] = st
    for key in ("order", "excluded", "included"):
        if key in body:
            v = body[key]
            if not (isinstance(v, list) and all(isinstance(x, str) for x in v)):
                raise ValueError(f"{key} must be a list of keys")
            changes[key] = v
    pick = body.get("pick")
    if pick is not None and not (isinstance(pick, dict) and all(
            isinstance(pick.get(k), list) and all(isinstance(x, str) for x in pick[k]) for k in ("on", "off"))):
        raise ValueError("pick must be {on: [keys], off: [keys]}")
    if product.get("status") == "published" and not products.on_vinted(product) and (changes or pick is not None):
        raise ValueError("annonsen är redan publicerad - ändra den på Vinted")
    products.update(product, changes)
    if pick is not None:  # after a style change in the same request, so it applies to that style's photos
        products.choose_photos(product, pick["on"], pick["off"])
    products.save(product)
    return product


def persistent_token() -> str:
    """The studio's secret, reused across restarts (a fresh one if the file is missing)."""
    path = app_dir() / "studio-token"
    try:
        tok = path.read_text(encoding="utf-8").strip()
        if len(tok) >= 32:
            return tok
    except OSError:
        pass
    tok = secrets.token_urlsafe(24)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(tok, encoding="utf-8")
    except OSError:
        pass
    return tok


class StudioServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port: int, allowed_hosts: Optional[list[str]] = None, token: Optional[str] = None) -> None:
        super().__init__(("127.0.0.1", port), Handler)
        self.token = token or secrets.token_urlsafe(24)
        p = self.server_address[1]
        self.allowed_hosts = {f"127.0.0.1:{p}", f"localhost:{p}", *(allowed_hosts or [])}


class Handler(BaseHTTPRequestHandler):
    server: StudioServer
    server_version = "VintedStudio/1.0"

    def log_message(self, fmt: str, *args: Any) -> None:  # keep the console quiet
        pass

    # ---- plumbing -----------------------------------------------------------
    def _host_ok(self) -> bool:
        return self.headers.get("Host", "") in self.server.allowed_hosts

    def _send(self, code: int, body: bytes, ctype: str, extra: Optional[dict[str, str]] = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj: Any) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8",
                   {"Cache-Control": "no-store"})

    def _error(self, code: int, msg: str) -> None:
        self._json(code, {"error": msg})

    def _body(self) -> dict[str, Any]:
        n = int(self.headers.get("Content-Length") or 0)
        if n > 1_000_000:
            raise ValueError("request too large")
        raw = self.rfile.read(n) if n else b"{}"
        data = json.loads(raw.decode("utf-8") or "{}")
        if not isinstance(data, dict):
            raise ValueError("expected a JSON object")
        return data

    def _product_file(self, parts: list[str]) -> Optional[Path]:
        if len(parts) < 2:
            return None
        try:
            base = products.find(parts[0]).resolve()
        except FileNotFoundError:
            return None
        target = (base / Path(*parts[1:])).resolve()
        if base not in target.parents or not target.is_file():
            return None
        return target

    # ---- GET ----------------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802
        if not self._host_ok():
            return self._error(403, "forbidden host")
        path = urllib.parse.urlparse(self.path).path
        parts = [urllib.parse.unquote(p) for p in path.split("/") if p]
        try:
            if path in ("/", "/index.html"):
                html = (WEB / "index.html").read_text(encoding="utf-8").replace("__STUDIO_TOKEN__", self.server.token)
                return self._send(200, html.encode("utf-8"), "text/html; charset=utf-8",
                                  {"Cache-Control": "no-store",
                                   "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; "
                                   "style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
                                   "connect-src 'self'; frame-ancestors 'none'"})
            if path == "/api/state":
                return self._json(200, state())
            if path == "/api/auth":
                return self._json(200, auth_state())
            if path == "/api/login/frame":
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                if not secrets.compare_digest((q.get("t") or [""])[0], self.server.token):
                    return self._error(403, "missing or wrong token")
                s = _LOGIN["session"]
                if s is None:
                    return self._error(404, "no login running")
                s.want_frame()
                if not s.frame:
                    return self._send(503, b"", "text/plain", {"Retry-After": "1", "Cache-Control": "no-store"})
                return self._send(200, s.frame, "image/jpeg", {"Cache-Control": "no-store"})
            if parts and parts[0] in ("media", "thumb"):
                f = self._product_file(parts[1:])
                if f is None:
                    return self._error(404, "not found")
                if parts[0] == "thumb":
                    rel = "__".join(parts[2:])
                    f = ph.thumbnail(f, products.find(parts[1]) / "thumbs" / rel)
                ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
                return self._send(200, f.read_bytes(), ctype, {"Cache-Control": "no-cache"})
            return self._error(404, "not found")
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            return self._error(500, str(e))

    # ---- PUT / POST -----------------------------------------------------------
    def _guard(self) -> bool:
        if not self._host_ok():
            self._error(403, "forbidden host")
            return False
        if not secrets.compare_digest(self.headers.get("X-Studio-Token", ""), self.server.token):
            self._error(403, "missing or wrong token (reload the page)")
            return False
        return True

    def do_PUT(self) -> None:  # noqa: N802
        if not self._guard():
            return
        parts = [urllib.parse.unquote(p) for p in urllib.parse.urlparse(self.path).path.split("/") if p]
        try:
            body = self._body()
            if parts == ["api", "settings"]:
                allowed = {k: body[k] for k in ("default_style", "description_footer", "photo_note", "ai_flag") if k in body}
                for k in ("photo_note", "ai_flag"):
                    if k in allowed:
                        allowed[k] = bool(allowed[k])
                if "default_style" in allowed and not _known_style(allowed["default_style"]):
                    raise ValueError("okänd stil")
                return self._json(200, {"settings": save_settings(allowed)})
            if parts == ["api", "look"]:
                return self._json(200, {"changed": apply_look(body.get("style"))})
            if len(parts) == 3 and parts[:2] == ["api", "products"]:
                pid = products.load(parts[2])["id"]
                lock = product_lock(pid)
                if not lock.acquire(timeout=120):
                    return self._error(409, "en Vinted-åtgärd pågår för plagget - försök igen")
                try:
                    product = products.load(pid)
                    return self._json(200, view(apply_edit(product, body)))
                finally:
                    lock.release()
            return self._error(404, "not found")
        except (ValueError, FileNotFoundError) as e:
            return self._error(400, str(e))
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            return self._error(500, str(e))

    def _login_post(self, action: str) -> None:
        try:
            body = self._body()
        except ValueError as e:
            return self._error(400, str(e))
        if action == "start":
            vp = body.get("viewport") or [400, 760]
            try:
                w, h = int(vp[0]), int(vp[1])
            except (TypeError, ValueError, IndexError):
                w, h = 400, 760
            started = start_login((max(320, min(w, 600)), max(480, min(h, 1000))))
            return self._json(200, {"started": started, "auth": auth_state()})
        s = _LOGIN["session"]
        if s is None or s.status not in ("starting", "waiting"):
            return self._error(409, "ingen inloggning pågår")
        if action == "cancel":
            s.cancel()
            return self._json(200, {"ok": True})
        kind = body.get("type")
        if kind not in ("click", "drag", "type", "key", "scroll", "back"):
            return self._error(400, "unknown input")
        try:
            for k in ("x", "y", "x1", "y1", "x2", "y2", "dy"):
                if k in body:
                    body[k] = float(body[k])
        except (TypeError, ValueError):
            return self._error(400, "bad coordinates")
        s.send({k: body[k] for k in ("type", "x", "y", "x1", "y1", "x2", "y2", "dy", "text", "key") if k in body})
        return self._json(200, {"ok": True})

    def do_POST(self) -> None:  # noqa: N802
        if not self._guard():
            return
        parts = [urllib.parse.unquote(p) for p in urllib.parse.urlparse(self.path).path.split("/") if p]
        if parts == ["api", "login"]:
            return self._login_post("start")
        if len(parts) == 3 and parts[:2] == ["api", "login"] and parts[2] in ("input", "cancel"):
            return self._login_post(parts[2])
        if parts == ["api", "price-missing"]:
            price_missing()
            return self._json(200, {"auth": auth_state()})
        if not (len(parts) == 4 and parts[:2] == ["api", "products"]
                and parts[3] in ("draft", "publish", "price", "update", "photos", "revert", "sync")):
            return self._error(404, "not found")
        from . import lister

        try:
            pid = products.load(parts[2])["id"]
        except FileNotFoundError as e:
            return self._error(404, str(e))
        lock = product_lock(pid)
        if not lock.acquire(timeout=1):
            return self._error(409, "en Vinted-åtgärd pågår redan för plagget")
        try:
            if not _ACTION_LOCK.acquire(timeout=180):
                return self._error(409, "en annan Vinted-åtgärd pågår - försök igen om en stund")
            try:
                product = products.load(pid)
                product.pop("error", None)
                if parts[3] == "price":
                    lister.price_product(product, force=not product.get("price_locked"))
                elif parts[3] == "draft":
                    lister.upload_product(product)
                elif parts[3] in ("update", "photos"):
                    lister.update_live(product)
                elif parts[3] == "revert":
                    products.revert_live(product)
                elif parts[3] == "sync":
                    lister.sync_live(product)
                else:
                    lister.publish_product(product)
                return self._json(200, view(products.load(pid)))
            except (VintedError, FileNotFoundError) as e:
                product = products.load(pid)
                product["error"] = str(e)
                products.save(product)
                return self._error(502, str(e))
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                return self._error(500, str(e))
            finally:
                _ACTION_LOCK.release()
        finally:
            lock.release()


def serve(port: int = 8765, open_browser: bool = False, allowed_hosts: Optional[list[str]] = None) -> None:
    srv = StudioServer(port, allowed_hosts, token=persistent_token())
    url = f"http://127.0.0.1:{srv.server_address[1]}/"
    print(f"Vinted Studio: {url}  (Ctrl+C to stop)", flush=True)
    if open_browser:
        import webbrowser

        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
