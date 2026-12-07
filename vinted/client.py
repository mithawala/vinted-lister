"""Vinted client — authenticated reads + writes from pure Python.

Auth recipe: cookies (access_token_web, refresh_token_web, _vinted_fr_session,
datadome, anon_id) + headers (x-csrf-token, x-anon-id, locale). curl_cffi
impersonates Chrome's TLS so DataDome lets the request through. The CSRF token
is a constant baked into Vinted's web bundle (override with VINTED_CSRF_TOKEN).

Two API hosts: ``core`` = https://www.vinted.<tld>/api/v2 (uploads, items,
drafts) and ``edge`` = https://api.vinted.<tld> (newer services such as the
upload form's price recommendation and shipping estimation).
"""

from __future__ import annotations

import base64
import json
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Optional

from curl_cffi import CurlMime
from curl_cffi import requests as cffi

from .config import env_lock, load_env, update_env

DEFAULT_CSRF_TOKEN = "75f6c9fa-dc8e-4e52-a000-e09dd4084b3e"
LOCALES = {"se": "sv-SE", "co.uk": "en-GB", "com": "en-US", "fr": "fr-FR", "de": "de-DE", "es": "es-ES",
           "it": "it-IT", "nl": "nl-NL", "pl": "pl-PL", "fi": "fi-FI", "dk": "da-DK"}
CURRENCIES = {"se": "SEK", "dk": "DKK", "pl": "PLN", "cz": "CZK", "co.uk": "GBP", "com": "USD"}
#: Cookies stored in .env as VINTED_<NAME> (legacy names kept for compatibility).
COOKIE_ENV = {
    "access_token_web": "VINTED_ACCESS_TOKEN_WEB",
    "refresh_token_web": "VINTED_REFRESH_TOKEN_WEB",
    "_vinted_fr_session": "VINTED_COOKIE_VINTED_SESSION",
    "datadome": "VINTED_COOKIE_DATADOME",
    "anon_id": "VINTED_COOKIE_ANON_ID",
}
_DYNAMIC_ATTR_HEADERS = {
    "content-type": "application/json",
    "x-enable-dynamic-attribute-condition": "true",
    "x-enable-dynamic-attribute-size": "true",
    "x-enable-dynamic-attribute-video-game-rating": "true",
}


class VintedError(RuntimeError):
    pass


def jwt_claims(token: Optional[str]) -> dict[str, Any]:
    try:
        p = (token or "").split(".")[1]
        p += "=" * (-len(p) % 4)
        return json.loads(base64.urlsafe_b64decode(p))
    except Exception:  # noqa: BLE001
        return {}


class VintedClient:
    def __init__(self, env: Optional[dict[str, str]] = None) -> None:
        env = env if env is not None else load_env()
        self.env = env
        self.domain = env.get("VINTED_DOMAIN", "se")
        self.host = f"www.vinted.{self.domain}"
        self.base = f"https://{self.host}/api/v2"
        self.edge = f"https://api.vinted.{self.domain}"
        self.currency = CURRENCIES.get(self.domain, "EUR")
        self.locale = LOCALES.get(self.domain, "en-GB")

        self.anon = env.get("VINTED_ANON_ID") or env.get("VINTED_COOKIE_ANON_ID", "")
        self.csrf = env.get("VINTED_CSRF_TOKEN") or DEFAULT_CSRF_TOKEN
        self.access = env.get("VINTED_ACCESS_TOKEN_WEB", "")
        #: the refresh token as last read from or written to .env (see refresh())
        self._saved_refresh = env.get("VINTED_REFRESH_TOKEN_WEB", "")

        headers = {
            "accept": "application/json, text/plain, */*",
            "accept-language": f"{self.locale},{self.locale.split('-')[0]};q=0.9",
            "x-csrf-token": self.csrf,
            "x-anon-id": self.anon,
            "locale": self.locale,
            "origin": f"https://{self.host}",
            "referer": f"https://{self.host}/items/new",
        }
        if self.access:
            headers["authorization"] = f"Bearer {self.access}"
        self.session = cffi.Session(impersonate="chrome", headers=headers)
        for name, key in COOKIE_ENV.items():
            if env.get(key):
                self._set_cookie(name, env[key])
        if self.anon and not env.get("VINTED_COOKIE_ANON_ID"):
            self._set_cookie("anon_id", self.anon)
        try:
            extra = json.loads(env.get("VINTED_EXTRA_COOKIES") or "{}")
        except ValueError:
            extra = {}
        for name, value in extra.items():
            self._set_cookie(name, value)
        self.user_id = env.get("VINTED_USER_ID") or str(jwt_claims(self.access).get("sub") or "")

    # ---- cookies ----------------------------------------------------------
    def _drop_cookie(self, name: str) -> None:
        jar = self.session.cookies.jar
        for c in [c for c in jar if c.name == name]:
            try:
                jar.clear(c.domain, c.path, c.name)
            except KeyError:
                pass

    def _set_cookie(self, name: str, value: str) -> None:
        """Set exactly one cookie with this name (drop host-only duplicates first)."""
        self._drop_cookie(name)
        self.session.cookies.set(name, value, domain=f".vinted.{self.domain}", path="/")

    def _cookie(self, name: str) -> Optional[str]:
        value = None
        for c in self.session.cookies.jar:
            if c.name == name and c.value:
                value = c.value  # the last one set (fresh Set-Cookie) wins
        return value

    @property
    def logged_in(self) -> bool:
        return bool(jwt_claims(self.access).get("sub") or self.env.get("VINTED_REFRESH_TOKEN_WEB"))

    # ---- auth / requests --------------------------------------------------
    def _adopt(self, access: str) -> None:
        self.access = access
        self.session.headers["authorization"] = f"Bearer {access}"
        self._set_cookie("access_token_web", access)
        self.user_id = self.user_id or str(jwt_claims(access).get("sub") or "")

    def refresh(self) -> bool:
        """Mint a fresh access token from the refresh token and persist it to .env.

        Serialized across processes; if another process already refreshed, its
        new tokens are used instead (replaying a rotated refresh token makes
        Vinted revoke the session). If Vinted rejects the refresh token, the
        session is over: it is removed from .env so every process asks for a
        new login instead of failing on each call.
        """
        with env_lock():
            disk = load_env()
            newer = disk.get("VINTED_ACCESS_TOKEN_WEB", "")
            if newer and newer != self.access and jwt_claims(newer).get("exp", 0) > time.time() + 60:
                for name, key in COOKIE_ENV.items():
                    if disk.get(key):
                        self._set_cookie(name, disk[key])
                self.env.update(disk)
                self._saved_refresh = disk.get("VINTED_REFRESH_TOKEN_WEB", "")
                self._adopt(newer)
                return True
            if disk.get("VINTED_REFRESH_TOKEN_WEB", "") != self._saved_refresh:
                # rotated, logged out or logged in again by another process since this client read .env
                for name, key in COOKIE_ENV.items():
                    if disk.get(key):
                        self._set_cookie(name, disk[key])
                    elif name in ("access_token_web", "refresh_token_web"):
                        self._drop_cookie(name)
                self.env.update(disk)
                self._saved_refresh = disk.get("VINTED_REFRESH_TOKEN_WEB", "")
            if not self._cookie("refresh_token_web"):
                return False
            try:
                r = self.session.post(
                    f"https://{self.host}/web/api/auth/refresh",
                    headers={"accept": "application/json"}, timeout=30,
                )
            except Exception:  # noqa: BLE001
                return False
            if r.status_code == 401:
                self._forget_session()
                return False
            if r.status_code != 200:
                return False
            new_access = self._cookie("access_token_web")
            try:
                new_access = r.json().get("access_token") or new_access
            except Exception:  # noqa: BLE001
                pass
            if not new_access or new_access == self.access:
                return False
            fresh = {name: self._cookie(name) for name in COOKIE_ENV if name != "access_token_web"}
            self._adopt(new_access)
            values = {"VINTED_ACCESS_TOKEN_WEB": new_access}
            for name, v in fresh.items():
                if v:
                    self._set_cookie(name, v)
                    values[COOKIE_ENV[name]] = v
            self.env.update(values)
            try:
                update_env(values)
                self._saved_refresh = values.get("VINTED_REFRESH_TOKEN_WEB", self._saved_refresh)
            except OSError as e:  # this process still works; others will need a new login
                print(f"warning: could not save the renewed Vinted session to .env ({e})", file=sys.stderr)
            return True

    def _forget_session(self) -> None:
        """Remove a session Vinted no longer accepts (caller holds env_lock)."""
        values = {"VINTED_ACCESS_TOKEN_WEB": "", "VINTED_REFRESH_TOKEN_WEB": ""}
        self.env.update(values)
        self.access = self._saved_refresh = ""
        self.session.headers.pop("authorization", None)
        for name in ("access_token_web", "refresh_token_web"):
            self._drop_cookie(name)
        try:
            update_env(values)
        except OSError:
            pass

    def _request(self, method: str, url: str, _retried: bool = False, **kwargs):
        r = self.session.request(method, url, **kwargs)
        if r.status_code == 401 and not _retried and (self.env.get("VINTED_REFRESH_TOKEN_WEB") or self._cookie("refresh_token_web")):
            if self.refresh():
                return self._request(method, url, _retried=True, **kwargs)
        return r

    def get(self, url: str, **kwargs):
        return self._request("GET", url, **kwargs)

    def post(self, url: str, **kwargs):
        return self._request("POST", url, **kwargs)

    def put(self, url: str, **kwargs):
        return self._request("PUT", url, **kwargs)

    def delete(self, url: str, **kwargs):
        return self._request("DELETE", url, **kwargs)

    # ---- internal ---------------------------------------------------------
    def _json(self, r, what: str) -> dict[str, Any]:
        if r.status_code >= 300:
            hint = ""
            if r.status_code in (401, 403):
                hint = " (session expired? run `vinted login`)"
            raise VintedError(f"{what} -> {r.status_code}: {_error_text(r)}{hint}")
        try:
            data = r.json()
        except Exception as e:  # noqa: BLE001
            raise VintedError(f"{what}: non-JSON response: {r.text[:200]}") from e
        code = data.get("code") if isinstance(data, dict) else None
        if code not in (None, 0, "0", ""):
            msg = data.get("message") or data.get("message_code") or code
            errors = data.get("errors") or []
            raise VintedError(f"{what}: {msg} {errors if errors else ''}".strip())
        return data

    # ---- account ------------------------------------------------------------
    def current_user(self) -> dict[str, Any]:
        r = self.get(f"{self.base}/users/current", timeout=30)
        if r.status_code == 404 and self.user_id:
            r = self.get(f"{self.base}/users/{self.user_id}", timeout=30)
        return self._json(r, "current_user").get("user", {})

    # ---- upload form ------------------------------------------------------
    def upload_photo(self, path: str | Path, temp_uuid: str) -> dict[str, Any]:
        """Upload one image; returns the photo object (numeric `id`, high_resolution.id)."""
        path = Path(path)
        mp = CurlMime()
        try:
            mp.addpart(name="photo[type]", data=b"item")
            mp.addpart(
                name="photo[file]",
                filename=path.name,
                content_type="image/jpeg",
                local_path=str(path),
            )
            mp.addpart(name="photo[temp_uuid]", data=temp_uuid.encode())
            r = self.post(f"{self.base}/photos", multipart=mp, timeout=120)
        finally:
            mp.close()
        return self._json(r, f"upload {path.name}")

    def upload_attributes(self, catalog_id: int) -> list[dict[str, Any]]:
        """What a category asks for when listing (size, material, condition... with option ids)."""
        r = self.post(
            f"{self.base}/item_upload/attributes",
            headers={"content-type": "application/json"},
            json={"attributes": [{"code": "category", "value": [int(catalog_id)]}]},
            timeout=30,
        )
        return self._json(r, "upload_attributes").get("attributes") or []

    def upload_brands(self, keyword: str, category_id: Optional[int] = None) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"keyword": keyword}
        if category_id:
            params["category_id"] = int(category_id)
        r = self.get(f"{self.base}/item_upload/brands", params=params, timeout=30)
        if r.status_code == 404:  # older endpoint
            r = self.get(f"{self.base}/brands", params={"keyword": keyword}, timeout=30)
        return self._json(r, "brands").get("brands") or []

    def package_sizes(self, catalog_id: int) -> list[dict[str, Any]]:
        r = self.get(
            f"{self.edge}/shipping-estimation/external/catalogs/{int(catalog_id)}/package_sizes",
            params={"upload_session_id": str(uuid.uuid4())}, timeout=30,
        )
        return self._json(r, "package_sizes").get("package_sizes") or []

    def price_recommendation(
        self,
        category_id: int,
        brand_id: Optional[int] = None,
        condition_id: Optional[int] = None,
        image_ids: Optional[list[str]] = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Vinted's recommended price (min/mid/max) - what the upload form shows.

        Returns (response, request body); the body is reused for similar_sold().
        """
        body = {
            "category_id": int(category_id),
            "brand_id": int(brand_id) if brand_id else None,
            "condition_id": int(condition_id) if condition_id else None,
            "model_metadata": None,
            "image_metadata": [{"image_id": i, "orientation": "0"} for i in (image_ids or [])],
            "attributes": [],
        }
        r = self.post(
            f"{self.edge}/upload-form-suggestions/item_price_suggestions",
            headers={"content-type": "application/json"}, json=body, timeout=30,
        )
        return self._json(r, "price_recommendation"), body

    def similar_sold(self, body: dict[str, Any], price_range: dict[str, Any], upload_session_id: str) -> list[dict]:
        payload = {
            **body,
            "price_from": price_range.get("price_from"),
            "price_to": price_range.get("price_to"),
            "currency_code": price_range.get("currency_code") or self.currency,
            "upload_session_id": upload_session_id,
        }
        r = self.post(
            f"{self.edge}/upload-form-suggestions/item_upload/items/similar_sold_items",
            headers={"content-type": "application/json"}, json=payload, timeout=30,
        )
        return self._json(r, "similar_sold").get("items") or []

    def search_items(self, text: str, catalog_id: Optional[int] = None, per_page: int = 48) -> list[dict[str, Any]]:
        """Active listings in the catalogue (what buyers see when they search)."""
        params: dict[str, Any] = {"search_text": text, "page": 1, "per_page": per_page, "order": "relevance"}
        if catalog_id:
            params["attribute_ids[catalog]"] = int(catalog_id)
        r = self.get(f"{self.edge}/svc-catalogue/items", params=params, timeout=30)
        return self._json(r, "search_items").get("items") or []

    # ---- drafts / items -----------------------------------------------------
    def create_draft(self, draft: dict[str, Any], upload_session_id: str) -> dict[str, Any]:
        body = {
            "draft": draft,
            "feedback_id": None,
            "parcel": None,
            "upload_session_id": upload_session_id,
        }
        r = self.post(f"{self.base}/item_upload/drafts", headers=_DYNAMIC_ATTR_HEADERS, json=body, timeout=60)
        return self._json(r, "create_draft")

    def update_draft(
        self, draft_id: int, draft: dict[str, Any], upload_session_id: str
    ) -> dict[str, Any]:
        d = dict(draft)
        d["id"] = draft_id
        body = {
            "draft": d,
            "feedback_id": None,
            "parcel": None,
            "upload_session_id": upload_session_id,
        }
        r = self.put(
            f"{self.base}/item_upload/drafts/{draft_id}", headers=_DYNAMIC_ATTR_HEADERS, json=body, timeout=60
        )
        return self._json(r, "update_draft")

    def publish_draft(self, draft_id: int) -> dict[str, Any]:
        """Publish a saved draft exactly as it is stored on Vinted.

        POST /item_upload/drafts/{id}/completion with the draft's current data
        (photos are referenced by their existing ids, no re-upload).
        """
        it = self.get_item_edit(draft_id)
        it["id"] = draft_id
        draft, sid = self._edit_draft(it, {})
        body = {"draft": draft, "feedback_id": None, "parcel": None, "push_up": False, "upload_session_id": sid}
        r = self.post(
            f"{self.base}/item_upload/drafts/{draft_id}/completion",
            headers=_DYNAMIC_ATTR_HEADERS, json=body, timeout=60,
        )
        return self._json(r, "publish_draft")

    def delete_draft(self, draft_id: int) -> dict[str, Any]:
        r = self.delete(f"{self.base}/item_upload/drafts/{int(draft_id)}", timeout=30)
        return self._json(r, "delete_draft")

    def update_live_item(
        self, item_id: int, draft: dict[str, Any]
    ) -> dict[str, Any]:
        """Update a published (live) item via the items endpoint.

        Published listings are not drafts, so PUT /item_upload/drafts/{id}
        returns 403. The live-edit endpoint is PUT /item_upload/items/{id}
        with the item wrapped in {"item": {...}}.
        """
        d = dict(draft)
        d["id"] = item_id
        r = self.put(
            f"{self.base}/item_upload/items/{item_id}",
            headers={**_DYNAMIC_ATTR_HEADERS, "x-upload-form": "true"},
            json={"item": d},
            timeout=60,
        )
        return self._json(r, "update_live_item")

    # ---- ad management (read account, update existing) --------------------
    def my_ads(self, page: int = 1, per_page: int = 20) -> list[dict[str, Any]]:
        """List the current user's items from their wardrobe (the live account)."""
        r = self.get(
            f"{self.base}/wardrobe/{self.user_id}/items",
            params={"page": page, "per_page": per_page},
            timeout=30,
        )
        return self._json(r, "my_ads").get("items", [])

    def all_my_ads(self, max_pages: int = 25) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for page in range(1, max_pages + 1):
            batch = self.my_ads(page=page, per_page=20)
            if not batch:
                break
            out.extend(batch)
            if len(batch) < 20:
                break
        return out

    def get_item_edit(self, item_id: int) -> dict[str, Any]:
        """Full editable data for one item or draft (all ids + current photo ids)."""
        r = self.get(f"{self.base}/item_upload/items/{item_id}", timeout=30)
        return self._json(r, "get_item_edit").get("item", {})

    def _edit_draft(self, it: dict[str, Any], changes: dict[str, Any]):
        """Build a draft PUT body from current edit-data + field overrides."""
        attrs = [dict(a) for a in (it.get("item_attributes") or [])]
        codes = {a.get("code") for a in attrs}
        if it.get("status_id") and "condition" not in codes:
            attrs.append({"code": "condition", "ids": [it["status_id"]]})
        if it.get("size_id") and "size" not in codes:
            attrs.append({"code": "size", "ids": [it["size_id"]]})
        color_ids = [c for c in (it.get("color1_id"), it.get("color2_id")) if c] or list(it.get("color_ids") or [])
        price = it.get("price")
        if isinstance(price, dict):
            try:
                price = float(price.get("amount"))
            except (TypeError, ValueError):
                price = None
        sid = str(uuid.uuid4())
        draft = {
            "id": it.get("id"),
            "currency": it.get("currency", self.currency),
            "temp_uuid": sid,
            "title": it.get("title", ""),
            "description": it.get("description", ""),
            "brand_id": it.get("brand_id"),
            "brand": (it.get("brand_dto") or {}).get("title") or it.get("brand_title"),
            "catalog_id": it.get("catalog_id"),
            "isbn": it.get("isbn"),
            "is_unisex": it.get("is_unisex", False),
            "ai_photo": bool(it.get("ai_photo", False)),
            "price": price,
            "package_size_id": it.get("package_size_id"),
            "shipment_prices": it.get("shipment_prices") or {"domestic": None, "international": None},
            "color_ids": color_ids,
            "assigned_photos": [
                {"id": p.get("id"), "orientation": p.get("orientation") or 0}
                for p in (it.get("photos") or [])
            ],
            "measurement_length": it.get("measurement_length"),
            "measurement_width": it.get("measurement_width"),
            "item_attributes": attrs,
            "manufacturer": it.get("manufacturer"),
            "manufacturer_labelling": it.get("manufacturer_labelling"),
        }

        def _set_attr(code: str, ids: list) -> None:
            draft["item_attributes"] = [a for a in draft["item_attributes"] if a.get("code") != code]
            if ids:
                draft["item_attributes"].append({"code": code, "ids": ids})

        for k, v in changes.items():
            if k == "condition_id":
                _set_attr("condition", [v])
            elif k == "size_id":
                _set_attr("size", [v])
            elif k == "material_ids":
                _set_attr("material", v)
            else:
                draft[k] = v
        return draft, sid

    def update_item(self, item_id: int, changes: dict[str, Any]) -> dict[str, Any]:
        """Read an item's current data, apply field changes, and PUT it back.

        `changes` may include any of: title, description, price, catalog_id,
        brand_id, brand, color_ids, condition_id, size_id, material_ids,
        package_size_id, is_unisex, measurement_length, measurement_width.
        Photos are preserved (reuses the item's current photo ids).
        """
        it = self.get_item_edit(item_id)
        it["id"] = item_id
        draft, _sid = self._edit_draft(it, changes)
        return self.update_live_item(item_id, draft)

    def update_price(self, item_id: int, new_price: float) -> dict[str, Any]:
        return self.update_item(item_id, {"price": new_price})


def new_session_id() -> str:
    return str(uuid.uuid4())


def _error_text(r) -> str:
    """What Vinted says about a rejected request, e.g. "Fyll i storlek för att fortsätta (size)"."""
    try:
        data = r.json()
    except Exception:  # noqa: BLE001 - not JSON: show the start of the body
        data = None
    if isinstance(data, dict):
        errors = [f"{e['value']} ({e['field']})" if e.get("field") else str(e["value"])
                  for e in data.get("errors") or [] if isinstance(e, dict) and e.get("value")]
        if errors:
            return "; ".join(errors)
        if data.get("message"):
            return str(data["message"])
    return str(getattr(r, "text", "") or "")[:300]


def build_draft(
    *,
    temp_uuid: str,
    title: str,
    description: str,
    catalog_id: int,
    brand_id: Optional[int],
    brand: Optional[str],
    price: float,
    package_size_id: Optional[int],
    color_ids: list[int],
    photo_ids: list[int],
    condition_id: Optional[int] = None,
    size_id: Optional[int] = None,
    material_ids: Optional[list[int]] = None,
    currency: str = "SEK",
    is_unisex: bool = False,
    draft_id: Optional[int] = None,
    ai_photo: bool = False,
    measurement_length: Optional[float] = None,
    measurement_width: Optional[float] = None,
) -> dict[str, Any]:
    """Build the `draft` object matching the captured Vinted payload shape.

    size / condition / material are dynamic item_attributes (not top-level).
    assigned_photos uses the numeric photo `id` returned by upload_photo().
    ``ai_photo`` marks listings whose photos contain AI-generated content
    (an AI backdrop behind the real garment, or AI product photos).
    """
    item_attributes: list[dict[str, Any]] = []
    if material_ids:
        item_attributes.append({"code": "material", "ids": material_ids})
    if condition_id is not None:
        item_attributes.append({"code": "condition", "ids": [condition_id]})
    if size_id is not None:
        item_attributes.append({"code": "size", "ids": [size_id]})

    return {
        "id": draft_id,
        "currency": currency,
        "temp_uuid": temp_uuid,
        "title": title,
        "description": description,
        "brand_id": brand_id,
        "brand": brand,
        "catalog_id": catalog_id,
        "isbn": None,
        "is_unisex": is_unisex,
        "ai_photo": bool(ai_photo),
        "price": price,
        "package_size_id": package_size_id,
        "shipment_prices": {"domestic": None, "international": None},
        "color_ids": color_ids,
        "assigned_photos": [{"id": pid, "orientation": 0} for pid in photo_ids],
        "measurement_length": measurement_length,
        "measurement_width": measurement_width,
        "item_attributes": item_attributes,
        "manufacturer": None,
        "manufacturer_labelling": None,
    }
