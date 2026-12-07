"""Shared listing engine used by the CLI, the studio page and any automation.

Product flow (products/NN-slug, see products.py):
    price_product()   -> Vinted's recommended price band + similar sold items
    upload_product()  -> uploads the chosen photos and creates/updates a DRAFT
    publish_product() -> publishes the draft (creates/refreshes it first if needed)

Listings on Vinted: import_live() brings a published listing in (for new photos, and the owner
may edit it), update_live() sends what changed in the studio and nothing else, sync_live()
reads a listing back after it was edited on Vinted.

Legacy flow: create_listing(spec) uploads photos, creates a DRAFT, optionally
files the photos into posted/NN-slug/ and appends a row to LISTINGS.md.
"""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path
from typing import Any, Optional

from curl_cffi import requests as cffi

from . import aiphotos as aiph
from . import pricing, products
from .client import VintedClient, VintedError, build_draft, new_session_id
from .pricing import resolve_price
from .resolve import Resolver, match_option

ROOT = Path(__file__).resolve().parent.parent
INBOX = ROOT / "inbox"
POSTED = ROOT / "posted"
LISTINGS = ROOT / "LISTINGS.md"
#: Listings already on Vinted: never uploaded as a new draft or repriced from here.
LIVE_STATUSES = ("live", "published")

_HEADER = (
    "# Listings Log\n\n"
    "Every draft created by the auto-lister. Newest at the bottom.\n\n"
    "| # | Product | Brand | Size | Condition | Colour | Price | Photos | Draft | Status |\n"
    "|---|---------|-------|------|-----------|--------|-------|--------|-------|--------|\n"
)

PHOTO_NOTE = "Bakgrunden är bytt i bilderna för tydlighetens skull – själva plagget är inte retuscherat."
AI_NOTE = "Produktbilderna är AI-genererade utifrån mina egna foton av just det här plagget."
UNEDITED_NOTE = "Ett oredigerat foto av plagget finns också med bland bilderna."
PROPS_NOTE = "Dekoren på bilderna ingår inte."


def _log_row(num: str, product: str, brand: str, size: str, condition: str, colour: str,
             price: Any, photos: int, item_id: Any, status: str, host: str = "www.vinted.se") -> None:
    if not LISTINGS.exists():
        LISTINGS.write_text(_HEADER, encoding="utf-8")
    row = (
        f"| {num} | {product} | {brand} | {size} | {condition} | {colour} | {price} kr | {photos} | "
        f"[{item_id}](https://{host}/items/{item_id}/edit) | {status} |\n"
    )
    with LISTINGS.open("a", encoding="utf-8") as fh:
        fh.write(row)


# --------------------------------------------------------------------------- product flow
def ensure_ids(product: dict[str, Any], rv: Resolver) -> list[str]:
    """Look up missing Vinted ids from the names in product.json (in place).

    Returns problems that block a listing (Swedish, shown in the studio).
    Things worth knowing that don't block go to product["warnings"].
    """
    L = product["listing"]
    problems: list[str] = []
    warnings: list[str] = []
    if not L.get("catalog_id") and L.get("category"):
        cid, path = rv.catalog(str(L["category"]), prefer=product.get("gender") or None)
        L["catalog_id"], L["category_path"] = cid, (None if path == "?" else path)
    if not L.get("catalog_id"):
        problems.append("kategori saknas")
    elif not L.get("category_path"):
        path = rv.catalog_path(L["catalog_id"])
        L["category_path"] = None if path == "?" else path
    cid = L.get("catalog_id")
    if L.get("brand") and not L.get("brand_id"):
        bid, title = rv.brand(str(L["brand"]), cid)
        if bid:
            L["brand_id"], L["brand"] = bid, title or L["brand"]
        else:
            warnings.append(f"Märket {L['brand']} finns inte i Vinteds märkeslista – det skickas som fritext.")
    if cid and L.get("size") and not L.get("size_id"):
        sid = rv.size_id(str(L["size"]), catalog_id=cid)
        if sid:
            L["size_id"] = sid
        else:
            problems.append(f"storleken {L['size']!r} finns inte i den här kategorin")
    if L.get("colors") and not L.get("color_ids"):
        L["color_ids"] = [x for x in (rv.color_id(c) for c in L["colors"]) if x][:2]
        if not L["color_ids"]:
            warnings.append(f"Färgen {', '.join(L['colors'])} fanns inte hos Vinted – välj färg på Vinted.")
    if cid and L.get("materials") and not L.get("material_ids"):
        L["material_ids"] = rv.material_ids(L["materials"], cid)
    if cid and not L.get("package_size_id"):
        L["package_size_id"] = rv.package_size_id(cid, L.get("package_size"))
    if not (L.get("title") or "").strip():
        problems.append("titel saknas")
    product["warnings"] = warnings
    return problems


def compose_description(product: dict[str, Any], slots: Optional[list[dict[str, Any]]] = None) -> str:
    """The description as posted: the text + optional footer + a note on how the photos were made
    (AI photos or swapped backdrops; the owner can turn it off) + that decor in AI photos is not included."""
    cfg = products.settings()
    parts = [(product["listing"].get("description") or "").strip()]
    if (cfg.get("description_footer") or "").strip():
        parts.append(cfg["description_footer"].strip())
    slots = slots if slots is not None else products.listing_files(product)
    slots = [s for s in slots if s.get("included", True)]
    ai = [s for s in slots if s["kind"] == "ai"]
    notes = []
    if cfg.get("photo_note", True):
        if ai:
            notes.append(AI_NOTE)
        elif any(s["kind"] == "styled" for s in slots):
            notes.append(PHOTO_NOTE)
        if notes and any(s["kind"] == "original" and s["role"] in products.CUTOUT_ROLES for s in slots):
            notes.append(UNEDITED_NOTE)  # only while the owner keeps such a photo in the listing
    if any(aiph.SCENES.get(s["style"], {}).get("props") for s in ai):
        notes.append(PROPS_NOTE)
    parts.append(" ".join(notes))
    return "\n\n".join(p for p in parts if p)


def ai_flag(slots: list[dict[str, Any]]) -> bool:
    """Tick Vinted's "AI-generated photos" box? Yes for AI photos or backdrops, unless the owner turned
    it off in the studio settings (Vinted recommends the box but does not require it)."""
    return any(s["ai"] for s in slots) and products.settings().get("ai_flag", True) is not False


def _amount(v: Any) -> Optional[float]:
    if isinstance(v, dict):
        v = v.get("amount")
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def market_band(c: VintedClient, L: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Price band from comparable active listings, when Vinted has no suggestion.

    Searches the brand within the item's category and only counts listings
    that name the brand (search hits carry no brand field, but their
    accessibility label reads "<title>, varumärke: <brand>, ...").
    """
    brand = (L.get("brand") or "").strip()
    cid = L.get("catalog_id")
    if not brand or not cid:
        return None
    try:
        items = c.search_items(brand, cid, per_page=96)
    except VintedError:
        return None
    want = brand.lower()

    def names_brand(it: dict[str, Any]) -> bool:
        label = (it.get("item_box") or {}).get("accessibility_label") or ""
        return want in f"{it.get('title') or ''} {label}".lower()

    prices = [p for p in (_amount(it.get("price")) for it in items if names_brand(it)) if p]
    band = pricing.band_from_prices(prices, c.currency) if len(prices) >= 4 else None
    if band:
        band["query"] = brand
    return band


def price_product(product: dict[str, Any], client: Optional[VintedClient] = None,
                  force: bool = False) -> dict[str, Any]:
    """Ask Vinted for its recommended price (as the upload form does) and set the price.

    Brands Vinted doesn't know get no suggestion; then the band comes from
    comparable active listings instead (marked with source "active").
    """
    if product.get("status") in LIVE_STATUSES:
        raise VintedError("annonsen finns redan på Vinted - ändra priset i studion och spara ändringarna på Vinted")
    c = client or VintedClient()
    rv = Resolver(c)
    problems = ensure_ids(product, rv)
    L = product["listing"]
    if not L.get("catalog_id"):
        products.save(product)
        raise VintedError("; ".join(problems) or "kategori saknas")
    files = products.listing_files(product)
    if not files:
        raise VintedError("inga bilder")
    sid = new_session_id()
    up = c.upload_photo(files[0]["path"], sid)
    hr = (up.get("high_resolution") or {}).get("id")
    resp, body = c.price_recommendation(L["catalog_id"], L.get("brand_id"), products.condition_id(product),
                                        [hr] if hr else [])
    L["price_band"] = pricing.band_from_response(resp)
    sold: list[dict[str, Any]] = []
    if L["price_band"]:
        try:
            sold = c.similar_sold(body, resp.get("price_range") or {}, sid)
        except VintedError:
            sold = []
    else:
        L["price_band"] = market_band(c, L)
    L["similar_sold"] = [
        {"title": it.get("title"), "price": _amount(it.get("price")),
         "condition": (it.get("item_box") or {}).get("second_line"), "url": it.get("url")}
        for it in sold[:8]
    ]
    if force or not product.get("price_locked") or not L.get("price"):
        rule = pricing.rule_price(L.get("brand"), L.get("category_path") or "")
        new = rule if rule is not None else pricing.pick_price(L["price_band"])
        if new != L.get("price") and product.get("status") == "draft":
            product["dirty"] = True  # the draft on Vinted still has the old price
        L["price"] = new
    products.save(product)
    return product


def upload_product(product: dict[str, Any], publish: bool = False,
                   client: Optional[VintedClient] = None) -> dict[str, Any]:
    """Upload the chosen photos and create (or refresh) the Vinted draft."""
    if product.get("status") in LIVE_STATUSES:  # it would become a second, new listing
        raise VintedError("annonsen finns redan på Vinted - ändringar skickas med Spara ändringarna på Vinted")
    c = client or VintedClient()
    rv = Resolver(c)
    problems = ensure_ids(product, rv)
    if problems:
        products.save(product)
        raise VintedError("Kan inte skapa utkastet: " + "; ".join(problems))
    L = product["listing"]
    style = products.current_style(product)
    slots = products.listing_files(product, style)
    if not slots:
        raise VintedError("inga bilder valda")
    sid = new_session_id()
    photo_ids: list[int] = []
    hr_ids: list[str] = []
    for s in slots:
        up = c.upload_photo(s["path"], sid)
        photo_ids.append(up["id"])
        hr = (up.get("high_resolution") or {}).get("id")
        if hr:
            hr_ids.append(hr)
    price = L.get("price")
    if not price:
        resp, _body = c.price_recommendation(L["catalog_id"], L.get("brand_id"), products.condition_id(product),
                                             hr_ids[:1])
        L["price_band"] = pricing.band_from_response(resp)
        rule = pricing.rule_price(L.get("brand"), L.get("category_path") or "")
        price = L["price"] = rule if rule is not None else pricing.pick_price(L["price_band"])
    if not price:
        raise VintedError("inget pris - sätt ett pris i studion")
    ai = ai_flag(slots)
    m = L.get("measurements") or {}
    draft = build_draft(
        temp_uuid=sid,
        title=L["title"].strip(),
        description=compose_description(product, slots),
        catalog_id=L["catalog_id"],
        brand_id=L.get("brand_id"),
        brand=L.get("brand"),
        price=price,
        package_size_id=L.get("package_size_id"),
        color_ids=L.get("color_ids") or [],
        photo_ids=photo_ids,
        condition_id=products.condition_id(product),
        size_id=L.get("size_id"),
        material_ids=L.get("material_ids") or None,
        currency=c.currency,
        is_unisex=bool(L.get("is_unisex")),
        ai_photo=ai,
        measurement_length=m.get("length_cm"),
        measurement_width=m.get("width_cm"),
    )
    V = product.setdefault("vinted", {})
    if product.get("status") == "draft" and V.get("draft_id"):
        res = c.update_draft(V["draft_id"], draft, sid)
    else:
        res = c.create_draft(draft, sid)
    item = res.get("draft") or res.get("item") or {}
    did = item.get("id") or V.get("draft_id")
    if not did:
        raise VintedError(f"Vinted svarade utan id: {str(res)[:200]}")
    if not L.get("brand_id") and item.get("brand_id"):
        # Vinted maps free-text brands to (hidden) brands of its own; keep the id for updates and pricing.
        L["brand_id"] = item["brand_id"]
        product["warnings"] = [w for w in product.get("warnings") or [] if not w.startswith("Märket ")]
    V.update(draft_id=did, edit_url=f"https://{c.host}/items/{did}/edit", photos=len(photo_ids), ai_photo=ai,
             photo_style=style, drafted_at=products.now_iso())
    product["status"] = "draft"
    product["dirty"] = False
    products.save(product)
    _log_product(product, "draft", c.host)
    if publish:
        return publish_product(product, client=c)
    return product


def publish_product(product: dict[str, Any], client: Optional[VintedClient] = None) -> dict[str, Any]:
    """Publish the product's draft (refreshing the draft first if it is missing or out of date)."""
    c = client or VintedClient()
    V = product.setdefault("vinted", {})
    if product.get("status") == "published":
        return product
    if product.get("status") == "live":
        raise VintedError("annonsen är redan publicerad - nya bilder och ändringar skickas med Byt bilderna i annonsen")
    if product.get("status") != "draft" or product.get("dirty") or not V.get("draft_id"):
        upload_product(product, publish=False, client=c)
    res = c.publish_draft(V["draft_id"])
    item = res.get("item") or res.get("draft") or {}
    iid = item.get("id") or V["draft_id"]
    V.update(item_id=iid, url=f"https://{c.host}/items/{iid}", published_at=products.now_iso())
    product["status"] = "published"
    try:  # from now on the studio shows the listing as it is on Vinted, and edits go straight there
        it = c.get_item_edit(iid)
        it["id"] = iid
        product["listing"].update(_listing_from_item(c, Resolver(c), it))
        V["photo_ids"] = [p.get("id") for p in it.get("photos") or []]
    except Exception:  # noqa: BLE001 - published anyway: keep the text as it was sent
        try:
            product["listing"]["description"] = compose_description(product)
        except Exception:  # noqa: BLE001 - never lose the published state over a label
            pass
    products.save(product)
    _log_product(product, "published", c.host)
    return product


# --------------------------------------------------------------------------- listings already on Vinted
#: Vinted's package codes -> the studio's package keys (products.PACKAGE_SIZES)
_PACKAGE_KEYS = {"SMALL": "small", "MEDIUM": "medium", "LARGE": "large", "HEAVY_SMALL": "heavy"}
#: What the checks after an update call each part of a listing (Swedish, for the owner)
_FIELD_NAMES = {"title": "titel", "description": "beskrivning", "price": "pris", "condition": "skick",
                "size": "storlek", "package_size": "paketstorlek", "brand": "märke", "category": "kategori",
                "colours": "färg", "unisex": "unisex", "attributes": "material", "measurements": "mått"}
LIVE_NOTE = ("Annonsen finns på Vinted. Det du ändrar här skickas dit först när du trycker på knappen – "
             "allt annat i annonsen lämnas som det är.")


def _package_key(c: VintedClient, catalog_id: Any, package_size_id: Any) -> Optional[str]:
    if not catalog_id or not package_size_id:
        return None
    try:
        sizes = c.package_sizes(int(catalog_id))
    except Exception:  # noqa: BLE001 - only the label shown in the studio
        return None
    code = next((s.get("code") for s in sizes if s.get("id") == package_size_id), None)
    return _PACKAGE_KEYS.get(str(code or "").upper())


def _listing_from_item(c: VintedClient, rv: Resolver, it: dict[str, Any]) -> dict[str, Any]:
    """A listing's fields as they are on Vinted - what the studio shows for a listing on Vinted."""
    attrs = {a.get("code"): a.get("ids") or [] for a in it.get("item_attributes") or []}
    cid = it.get("catalog_id")
    size_id = (attrs.get("size") or [it.get("size_id")])[0]
    cond_id = (attrs.get("condition") or [it.get("status_id")])[0]
    return {
        "title": it.get("title") or "",
        "description": it.get("description") or "",
        "brand": (it.get("brand_dto") or {}).get("title") or it.get("brand_title"),
        "brand_id": it.get("brand_id"),
        "catalog_id": cid,
        "size_id": size_id,
        "size": rv.size_title(size_id, cid) if size_id else None,
        "condition": next((k for k, (i, _) in products.CONDITIONS.items() if i == cond_id), "very_good"),
        "price": _amount(it.get("price")),
        "color_ids": [x for x in (it.get("color1_id"), it.get("color2_id")) if x] or list(it.get("color_ids") or []),
        "material_ids": attrs.get("material") or [],
        "package_size_id": it.get("package_size_id"),
        "package_size": _package_key(c, cid, it.get("package_size_id")),
    }


def _norm_text(s: Any) -> str:
    return "\n".join(line.rstrip() for line in str(s or "").replace("\r\n", "\n").strip().split("\n"))


def _kept_fields(c: VintedClient, it: dict[str, Any]) -> dict[str, Any]:
    """What a buyer sees of a listing apart from its photos - from Vinted's item data or from an edit we send."""
    d, _ = c._edit_draft(dict(it), {})
    attrs = {a.get("code"): sorted(a.get("ids") or []) for a in d.get("item_attributes") or []}
    return {"title": _norm_text(d.get("title")), "description": _norm_text(d.get("description")),
            "price": _amount(d.get("price")), "condition": attrs.pop("condition", []), "size": attrs.pop("size", []),
            "package_size": d.get("package_size_id"), "brand": d.get("brand_id"), "category": d.get("catalog_id"),
            "colours": sorted(d.get("color_ids") or []), "unisex": bool(d.get("is_unisex")),
            "attributes": sorted((k, tuple(v)) for k, v in attrs.items()),
            "measurements": (d.get("measurement_length"), d.get("measurement_width"))}


def _accepted_size(rv: Resolver, catalog_id: Any, size_id: Any) -> Any:
    """A size id Vinted accepts for the category: ``size_id`` itself, or the size with the same label
    from the category's list. Listings made under an older size list carry ids Vinted now rejects
    with "Fyll i storlek för att fortsätta" (e.g. 2437 "L", where shirts now use 209 "L")."""
    if not catalog_id or size_id is None:
        return size_id
    options = rv.size_options(int(catalog_id))
    if not options or any(o["id"] == size_id for o in options):
        return size_id
    title = rv.size_title(size_id)
    hit = match_option(title, options) if title else None
    if hit is None:
        raise VintedError(f"Vinted godtar inte längre annonsens storlek{f' ({title})' if title else ''} i den "
                          "här kategorin - välj storlek i studion och spara igen")
    return hit


def import_live(item_id: int, client: Optional[VintedClient] = None,
                resolver: Optional[Resolver] = None) -> dict[str, Any]:
    """A published listing as a studio product (status ``live``): new photos, and the owner may edit it.

    The listing's photos are downloaded into the product (``source/`` keeps them as a backup):
    they are the references for new AI photos and stay available in the studio. The listing's
    fields are shown as they are on Vinted; ``update_live`` sends the new photos and whatever the
    owner changed, nothing else. Importing a listing again reopens its product for new photos,
    in the studio's current look.
    """
    c = client or VintedClient()
    rv = resolver or Resolver(c)
    item_id = int(item_id)
    for p in products.all_products():
        if (p.get("vinted") or {}).get("item_id") == item_id:
            p = sync_live(p, client=c, resolver=rv)
            p["status"], p["style"] = "live", None
            products.save(p)
            return p
    it = c.get_item_edit(item_id)
    if not it or it.get("is_draft"):
        raise VintedError(f"{item_id} är ingen publicerad annons på kontot")
    photos = [p for p in it.get("photos") or [] if p.get("full_size_url") or p.get("url")]
    if not photos:
        raise VintedError(f"annonsen {item_id} har inga bilder")
    tmp = Path(tempfile.mkdtemp(prefix="vinted-live-"))
    try:
        files = []
        for n, p in enumerate(photos, 1):
            # a plain request: the photos are public, the session's token stays with Vinted's API
            r = cffi.get(p.get("full_size_url") or p["url"], impersonate="chrome", timeout=60)
            if r.status_code != 200 or not r.content:
                raise VintedError(f"kunde inte hämta bild {n} från annonsen ({r.status_code})")
            (tmp / f"vinted-{item_id}-{n}.jpg").write_bytes(r.content)
            files.append(tmp / f"vinted-{item_id}-{n}.jpg")
        product = products.new_product(files, it.get("title") or f"annons {item_id}", move_sources=False)
        backup = products.folder(product) / "source"
        backup.mkdir(exist_ok=True)
        for f in files:
            shutil.move(str(f), backup / f.name)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    it["id"] = item_id
    products.update(product, {
        "status": "live",
        "listing": _listing_from_item(c, rv, it),
        "vinted": {"item_id": item_id, "url": f"https://{c.host}/items/{item_id}",
                   "edit_url": f"https://{c.host}/items/{item_id}/edit",
                   "photo_ids": [p.get("id") for p in it.get("photos") or []], "imported_at": products.now_iso()},
        "notes": LIVE_NOTE,
    })
    products.save(product)
    return product


def sync_live(product: dict[str, Any], client: Optional[VintedClient] = None,
              resolver: Optional[Resolver] = None) -> dict[str, Any]:
    """Read a listing back from Vinted, e.g. after the owner edited it there: the studio then shows
    it as it is. Changes made in the studio and not sent yet are kept. A listing waiting for new
    photos whose photos were replaced on Vinted counts as done."""
    if not products.on_vinted(product):
        raise VintedError("bara annonser som finns på Vinted kan hämtas därifrån")
    c = client or VintedClient()
    rv = resolver or Resolver(c)
    V = product["vinted"]
    item_id = int(V["item_id"])
    it = c.get_item_edit(item_id)
    if not it:
        raise VintedError(f"annonsen {item_id} finns inte på kontot längre")
    it["id"] = item_id
    pending = {k for f in V.get("changed") or [] for k in products._LIVE_KEYS.get(f, (f,))}
    product["listing"].update({k: v for k, v in _listing_from_item(c, rv, it).items() if k not in pending})
    now = [p.get("id") for p in it.get("photos") or []]
    if product["status"] == "live" and now != (V.get("photo_ids") or []):
        V["photo_style"] = products.current_style(product)  # the look the studio showed them in
        product["status"] = "published"  # the photos were replaced on Vinted
        V["photos_updated_at"] = products.now_iso()
    V.update(photo_ids=now, photos=len(now), synced_at=products.now_iso())
    product["dirty"] = bool(V.get("changed") or V.get("photos_changed"))
    products.save(product)
    return product


def update_live(product: dict[str, Any], client: Optional[VintedClient] = None,
                resolver: Optional[Resolver] = None) -> dict[str, Any]:
    """Send what the owner changed in the studio to a listing that is already on Vinted.

    Only that goes to Vinted: the photos when they are new (a listing imported for new photos, or
    the owner changed the photos of a published one) and the fields edited here (``vinted.changed``).
    Everything else is built from the listing as it is on Vinted right now, so edits made directly
    on Vinted stay - except a size Vinted no longer accepts, which moves to the same size in the
    category's current list (Vinted refuses any edit without it). Afterwards the listing is read
    back and checked: the photos and fields as sent, everything else unchanged.
    """
    if not products.on_vinted(product):
        raise VintedError("bara annonser som redan finns på Vinted uppdateras här")
    c = client or VintedClient()
    rv = resolver or Resolver(c)
    V = product["vinted"]
    L = product["listing"]
    item_id = int(V["item_id"])
    send_photos = product["status"] == "live" or bool(V.get("photos_changed"))
    fields = [f for f in V.get("changed") or [] if f in products.LIVE_EDITABLE]
    it = c.get_item_edit(item_id)
    it["id"] = item_id
    cid = it.get("catalog_id")
    changes: dict[str, Any] = {}
    if "title" in fields:
        if not (L.get("title") or "").strip():
            raise VintedError("titeln är tom")
        changes["title"] = L["title"].strip()
    if "description" in fields:
        changes["description"] = (L.get("description") or "").strip()
    if "price" in fields:
        if not L.get("price") or float(L["price"]) <= 0:
            raise VintedError("ogiltigt pris")
        changes["price"] = float(L["price"])
    if "condition" in fields:
        changes["condition_id"] = products.condition_id(product)
    if "package_size" in fields:
        package = L.get("package_size_id") or (rv.package_size_id(cid, L.get("package_size")) if cid else None)
        if not package:
            raise VintedError("okänd paketstorlek")
        changes["package_size_id"] = package
    attrs = {a.get("code"): a.get("ids") or [] for a in it.get("item_attributes") or []}
    size_now = (attrs.get("size") or [it.get("size_id")])[0]
    want = size_now
    if "size" in fields:  # chosen in the menu (an id), or set by name (`vinted set`)
        want = L.get("size_id") or (match_option(L.get("size"), rv.size_options(int(cid)))
                                    if cid and L.get("size") else None)
        if want is None:
            raise VintedError(f"storleken {L.get('size')!r} finns inte i kategorin - välj storlek i studion")
    size = _accepted_size(rv, cid, want)
    if size is not None and size != size_now:
        changes["size_id"] = size
    if not send_photos and not changes:
        V["changed"], V["photos_changed"] = [], False
        V.pop("original", None)
        product["dirty"] = False
        products.save(product)
        return product
    style = products.current_style(product)
    slots = products.listing_files(product, style) if send_photos else []
    if send_photos and not slots:
        raise VintedError("inga bilder valda")
    draft, sid = c._edit_draft(it, changes)
    ids: Optional[list[Any]] = None
    if send_photos:
        ids = [c.upload_photo(s["path"], sid)["id"] for s in slots]
        draft["assigned_photos"] = [{"id": i, "orientation": 0} for i in ids]
        draft["ai_photo"] = bool(draft.get("ai_photo")) or ai_flag(slots)
    sent = _kept_fields(c, draft)
    c.update_live_item(item_id, draft)
    after_it = c.get_item_edit(item_id)
    after_it["id"] = item_id
    now = [p.get("id") for p in after_it.get("photos") or []]
    V.update(photo_ids=now, photos=len(now), updated_at=products.now_iso())
    if send_photos:
        V["photos_updated_at"] = products.now_iso()
        V["photo_style"] = style
    V["changed"], V["photos_changed"] = [], False
    V.pop("original", None)
    L.update(_listing_from_item(c, rv, after_it))  # the studio shows the listing as it now is on Vinted
    product["status"] = "published"
    product["dirty"] = False
    products.save(product)
    _log_product(product, "new photos" if send_photos else "updated", c.host)
    after = _kept_fields(c, after_it)
    differ = [_FIELD_NAMES.get(k, k) for k in sent if sent[k] != after[k]]
    # Vinted gives attached photos ids of their own: check the count, and that the old ones are gone
    if ids is not None and len(now) != len(ids):
        raise VintedError(f"Vinted visar {len(now)} bilder i stället för de {len(ids)} valda - kolla annonsen")
    if ids is not None and {p.get("id") for p in it.get("photos") or []} & set(now):
        raise VintedError("Vinted visar fortfarande några av de gamla bilderna - kolla annonsen")
    if differ:
        raise VintedError("annonsen är uppdaterad, men på Vinted skiljer sig " + ", ".join(differ)
                          + " från det som skickades - kolla annonsen")
    return product


def _log_product(product: dict[str, Any], status: str, host: str) -> None:
    L = product["listing"]
    V = product.get("vinted") or {}
    num = product["id"].split("-", 1)[0]
    cond = products.CONDITIONS[products.normalize_condition(L.get("condition") or "very_good")][1]
    _log_row(num, (L.get("title") or "")[:40], L.get("brand") or "", L.get("size") or "", cond,
             ", ".join(L.get("colors") or []), L.get("price"), V.get("photos", 0),
             V.get("item_id") or V.get("draft_id"), status, host)


# --------------------------------------------------------------------------- legacy flow
def _resolve_file(name: str) -> Path:
    p = Path(name)
    if p.exists():
        return p
    if (INBOX / name).exists():
        return INBOX / name
    return p  # let upload raise a clear error


def create_listing(
    spec: dict[str, Any],
    client: Optional[VintedClient] = None,
    organize: bool = True,
    log: bool = True,
) -> dict[str, Any]:
    client = client or VintedClient()
    sid = new_session_id()

    paths = [_resolve_file(f) for f in spec["files"]]
    photo_ids: list[int] = []
    first_image_id = None
    for p in paths:
        res = client.upload_photo(p, sid)
        photo_ids.append(res["id"])
        if first_image_id is None:
            first_image_id = res.get("high_resolution", {}).get("id")

    price = spec.get("price")
    if price is None:
        suggestion = None
        if first_image_id:
            suggestion, _ = client.price_recommendation(
                spec["catalog_id"], spec.get("brand_id"), spec.get("condition_id"), [first_image_id])
        price = resolve_price(spec.get("brand"), suggestion)
        if not price:
            raise VintedError("Vinted gave no price suggestion for this item; pass --price")

    draft = build_draft(
        temp_uuid=sid,
        title=spec["title"],
        description=spec.get("description", ""),
        catalog_id=spec["catalog_id"],
        brand_id=spec.get("brand_id"),
        brand=spec.get("brand"),
        price=price,
        package_size_id=spec.get("package_size_id", 1),
        color_ids=spec.get("color_ids", []),
        photo_ids=photo_ids,
        condition_id=spec.get("condition_id"),
        size_id=spec.get("size_id"),
        material_ids=spec.get("material_ids"),
        currency=client.currency,
    )
    res = client.create_draft(draft, sid)
    item = res.get("draft") or res.get("item") or res
    draft_id = item.get("id") if isinstance(item, dict) else None

    moved_to = None
    if organize and spec.get("n") is not None and spec.get("slug"):
        dest = POSTED / f"{int(spec['n']):02d}-{spec['slug']}"
        dest.mkdir(parents=True, exist_ok=True)
        for p in paths:
            try:
                if INBOX in p.resolve().parents:
                    p.rename(dest / p.name)
            except (OSError, ValueError):
                pass
        moved_to = dest.name

    if log:
        lab = spec.get("labels", {})
        n = spec.get("n")
        num = f"{int(n):02d}" if n is not None else "--"
        _log_row(num, lab.get("product", ""), spec.get("brand", ""), lab.get("size", ""),
                 lab.get("condition", ""), lab.get("colour", ""), price, len(photo_ids), draft_id, "draft",
                 client.host)

    return {
        "draft_id": draft_id,
        "price": price,
        "photos": len(photo_ids),
        "moved_to": moved_to,
        "edit_url": f"https://{client.host}/items/{draft_id}/edit",
    }
