"""Shared listing engine used by the CLI, the studio page and any automation.

Product flow (products/NN-slug, see products.py):
    price_product()   -> Vinted's recommended price band + similar sold items
    upload_product()  -> uploads the chosen photos and creates/updates a DRAFT
    publish_product() -> publishes the draft (creates/refreshes it first if needed)

Legacy flow: create_listing(spec) uploads photos, creates a DRAFT, optionally
files the photos into posted/NN-slug/ and appends a row to LISTINGS.md.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from . import pricing, products
from .client import VintedClient, VintedError, build_draft, new_session_id
from .pricing import resolve_price
from .resolve import Resolver

ROOT = Path(__file__).resolve().parent.parent
INBOX = ROOT / "inbox"
POSTED = ROOT / "posted"
LISTINGS = ROOT / "LISTINGS.md"

_HEADER = (
    "# Listings Log\n\n"
    "Every draft created by the auto-lister. Newest at the bottom.\n\n"
    "| # | Product | Brand | Size | Condition | Colour | Price | Photos | Draft | Status |\n"
    "|---|---------|-------|------|-----------|--------|-------|--------|-------|--------|\n"
)

PHOTO_NOTE = (
    "Bakgrunden är bytt i bilderna för tydlighetens skull – själva plagget är inte retuscherat, "
    "och ett oredigerat originalfoto finns med bland bilderna."
)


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
    """
    L = product["listing"]
    problems: list[str] = []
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
            problems.append(f"märket {L['brand']!r} hittades inte på Vinted")
    if cid and L.get("size") and not L.get("size_id"):
        sid = rv.size_id(str(L["size"]), catalog_id=cid)
        if sid:
            L["size_id"] = sid
        else:
            problems.append(f"storleken {L['size']!r} finns inte i den här kategorin")
    if L.get("colors") and not L.get("color_ids"):
        L["color_ids"] = [x for x in (rv.color_id(c) for c in L["colors"]) if x][:2]
        if not L["color_ids"]:
            problems.append("färgen kunde inte matchas")
    if cid and L.get("materials") and not L.get("material_ids"):
        L["material_ids"] = rv.material_ids(L["materials"], cid)
    if cid and not L.get("package_size_id"):
        L["package_size_id"] = rv.package_size_id(cid)
    if not (L.get("title") or "").strip():
        problems.append("titel saknas")
    return problems


def compose_description(product: dict[str, Any], slots: Optional[list[dict[str, Any]]] = None) -> str:
    """The description as posted: the text + optional footer + a photo note when backdrops were swapped."""
    cfg = products.settings()
    parts = [(product["listing"].get("description") or "").strip()]
    if (cfg.get("description_footer") or "").strip():
        parts.append(cfg["description_footer"].strip())
    slots = slots if slots is not None else products.listing_files(product)
    if cfg.get("photo_note", True) and any(s["kind"] == "styled" for s in slots):
        parts.append(PHOTO_NOTE)
    return "\n\n".join(p for p in parts if p)


def _amount(v: Any) -> Optional[float]:
    if isinstance(v, dict):
        v = v.get("amount")
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def price_product(product: dict[str, Any], client: Optional[VintedClient] = None,
                  force: bool = False) -> dict[str, Any]:
    """Ask Vinted for its recommended price (as the upload form does) and set the price."""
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
    try:
        sold = c.similar_sold(body, resp.get("price_range") or {}, sid)
    except VintedError:
        sold = []
    L["similar_sold"] = [
        {"title": it.get("title"), "price": _amount(it.get("price")),
         "condition": (it.get("item_box") or {}).get("second_line"), "url": it.get("url")}
        for it in sold[:8]
    ]
    if force or not product.get("price_locked") or not L.get("price"):
        rule = pricing.rule_price(L.get("brand"), L.get("category_path") or "")
        L["price"] = rule if rule is not None else pricing.pick_price(L["price_band"])
    products.save(product)
    return product


def upload_product(product: dict[str, Any], publish: bool = False,
                   client: Optional[VintedClient] = None) -> dict[str, Any]:
    """Upload the chosen photos and create (or refresh) the Vinted draft."""
    c = client or VintedClient()
    rv = Resolver(c)
    problems = ensure_ids(product, rv)
    if problems:
        products.save(product)
        raise VintedError("Kan inte skapa utkastet: " + "; ".join(problems))
    L = product["listing"]
    slots = products.listing_files(product)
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
    ai = any(s["ai"] for s in slots)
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
    V.update(draft_id=did, edit_url=f"https://{c.host}/items/{did}/edit", photos=len(photo_ids), ai_photo=ai,
             drafted_at=products.now_iso())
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
    if product.get("status") != "draft" or product.get("dirty") or not V.get("draft_id"):
        upload_product(product, publish=False, client=c)
    res = c.publish_draft(V["draft_id"])
    item = res.get("item") or res.get("draft") or {}
    iid = item.get("id") or V["draft_id"]
    V.update(item_id=iid, url=f"https://{c.host}/items/{iid}", published_at=products.now_iso())
    product["status"] = "published"
    products.save(product)
    _log_product(product, "published", c.host)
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
            try:
                suggestion, _ = client.price_recommendation(
                    spec["catalog_id"], spec.get("brand_id"), spec.get("condition_id"), [first_image_id])
            except VintedError:
                suggestion = client.pricing_suggestion(first_image_id)
        price = resolve_price(spec.get("brand"), suggestion) or 0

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
