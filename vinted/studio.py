"""Local review page ("studio") for products/ - pick photo styles, check texts,
create drafts and publish. Binds to 127.0.0.1 only.

Security: the Host header must be the local address (blocks DNS rebinding) and
every change needs a per-start secret token that only the served page knows
(blocks cross-site requests from other web pages).
"""

from __future__ import annotations

import json
import mimetypes
import secrets
import threading
import traceback
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional

from . import photos as ph
from . import products
from .client import VintedError

WEB = Path(__file__).resolve().parent / "web"
_ACTION_LOCK = threading.Lock()  # one Vinted action at a time
_LOGIN: dict[str, Any] = {"running": False, "error": None}
_LOGIN_LOCK = threading.Lock()


def auth_state() -> dict[str, Any]:
    from .client import VintedClient

    return {"logged_in": VintedClient().logged_in, "login_running": _LOGIN["running"], "login_error": _LOGIN["error"]}


def start_login() -> bool:
    """Open the one-time Vinted login window (see auth.py) from the studio."""
    with _LOGIN_LOCK:
        if _LOGIN["running"]:
            return False
        _LOGIN.update(running=True, error=None)

    def run() -> None:
        from .auth import login

        try:
            login(timeout_s=900)
        except Exception as e:  # noqa: BLE001 - shown in the studio banner
            _LOGIN["error"] = str(e)
        finally:
            _LOGIN["running"] = False

    threading.Thread(target=run, daemon=True).start()
    return True

_LISTING_FIELDS: dict[str, tuple[type, ...]] = {
    "title": (str,),
    "description": (str,),
    "price": (int, float, type(None)),
    "condition": (str,),
    "size": (str,),
    "brand": (str,),
}


def _q(text: str) -> str:
    return urllib.parse.quote(text, safe="/")


def style_list() -> list[dict[str, Any]]:
    out = [{"key": k, "label": v["label"], "ai": bool(v["ai"])} for k, v in ph.STYLES.items()]
    out.append({"key": ph.ORIGINAL, "label": "Originalfoto", "ai": False})
    return out


def view(product: dict[str, Any]) -> dict[str, Any]:
    pid = product["id"]
    slots = products.resolve_slots(product)
    cfg = products.settings()
    style = product.get("style") or cfg["default_style"]
    hero = next((p for p in product["photos"] if p.get("variants")), product["photos"][0] if product["photos"] else None)
    previews = []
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
                             "thumb": f"/thumb/{_q(pid)}/{_q(file)}"})
    return {
        "id": pid,
        "status": product.get("status", "review"),
        "dirty": bool(product.get("dirty")),
        "listing": product.get("listing", {}),
        "defects": product.get("defects") or [],
        "notes": product.get("notes") or "",
        "style": style,
        "styles": previews,
        "slots": [
            dict(s, url=f"/media/{_q(pid)}/{_q(s['file'])}", thumb=f"/thumb/{_q(pid)}/{_q(s['file'])}",
                 original_url=f"/media/{_q(pid)}/{_q(s['original'])}")
            for s in slots
        ],
        "vinted": product.get("vinted") or {},
        "error": product.get("error"),
        "updated": product.get("updated"),
    }


def state() -> dict[str, Any]:
    items = products.all_products()
    auth = auth_state()
    rev = "|".join(f"{p['id']}@{p.get('updated', '')}" for p in items) + json.dumps(auth)
    return {
        "settings": products.settings(),
        "styles": style_list(),
        "conditions": [{"key": k, "label": v[1]} for k, v in products.CONDITIONS.items()],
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
        clean[k] = v
    if clean:
        changes["listing"] = clean
    if "style" in body:
        st = body["style"]
        if st is not None and st != ph.ORIGINAL and st not in ph.STYLES:
            raise ValueError("okänd stil")
        changes["style"] = st
    for key in ("order", "excluded"):
        if key in body:
            v = body[key]
            if not (isinstance(v, list) and all(isinstance(x, str) for x in v)):
                raise ValueError(f"{key} must be a list of keys")
            changes[key] = v
    if product.get("status") == "published" and changes:
        raise ValueError("annonsen är redan publicerad - ändra den på Vinted")
    products.update(product, changes)
    products.save(product)
    return product


class StudioServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port: int, allowed_hosts: Optional[list[str]] = None) -> None:
        super().__init__(("127.0.0.1", port), Handler)
        self.token = secrets.token_urlsafe(24)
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
                allowed = {k: body[k] for k in ("default_style", "description_footer", "photo_note") if k in body}
                if "default_style" in allowed and allowed["default_style"] not in (*ph.STYLES, ph.ORIGINAL):
                    raise ValueError("okänd stil")
                return self._json(200, {"settings": products.save_settings(allowed)})
            if len(parts) == 3 and parts[:2] == ["api", "products"]:
                product = products.load(parts[2])
                return self._json(200, view(apply_edit(product, body)))
            return self._error(404, "not found")
        except (ValueError, FileNotFoundError) as e:
            return self._error(400, str(e))
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            return self._error(500, str(e))

    def do_POST(self) -> None:  # noqa: N802
        if not self._guard():
            return
        parts = [urllib.parse.unquote(p) for p in urllib.parse.urlparse(self.path).path.split("/") if p]
        if parts == ["api", "login"]:
            return self._json(200, {"started": start_login(), "auth": auth_state()})
        if not (len(parts) == 4 and parts[:2] == ["api", "products"] and parts[3] in ("draft", "publish", "price")):
            return self._error(404, "not found")
        from . import lister

        try:
            product = products.load(parts[2])
        except FileNotFoundError as e:
            return self._error(404, str(e))
        if not _ACTION_LOCK.acquire(timeout=1):
            return self._error(409, "en annan Vinted-åtgärd pågår - vänta lite")
        try:
            product.pop("error", None)
            if parts[3] == "price":
                lister.price_product(product, force=not product.get("price_locked"))
            elif parts[3] == "draft":
                lister.upload_product(product)
            else:
                lister.publish_product(product)
            return self._json(200, view(products.load(product["id"])))
        except VintedError as e:
            product["error"] = str(e)
            products.save(product)
            return self._error(502, str(e))
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            return self._error(500, str(e))
        finally:
            _ACTION_LOCK.release()


def serve(port: int = 8765, open_browser: bool = False, allowed_hosts: Optional[list[str]] = None) -> None:
    srv = StudioServer(port, allowed_hosts)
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
