"""Product workspace: one folder per garment under ``products/``.

    products/03-rab-dunjacka-m/
      product.json      listing data, photo roles, chosen style, Vinted ids/status
      source/           the raw files exactly as they came in (HEIC/PNG/JPG)
      originals/        upright JPEG copies, camera metadata (GPS!) stripped
      variants/<photo>/ original.jpg + one composite per style (see photos.py)
      ai/<scene>/       AI product photos (front/back/label) made from the photos (see aiphotos.py)
      details/          defect/detail close-ups cropped from the originals
      qa/               mask overlays and a contact sheet for checking cut-outs
      thumbs/           small previews for the studio page

Status flow: ``review`` -> ``draft`` (saved as a Vinted draft) -> ``published``.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import time
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Optional

from . import aiphotos as aiph
from . import photos as ph

ROOT = Path(__file__).resolve().parent.parent
PRODUCTS = ROOT / "products"
INBOX = ROOT / "inbox"
SETTINGS = PRODUCTS / "settings.json"
CHAT_MARKER = INBOX / ".chat-intake.json"

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"}
ROLES = ("front", "back", "side", "label", "detail", "other")
ROLE_ORDER = {"front": 0, "back": 1, "side": 2, "other": 3, "label": 4, "detail": 5}
CUTOUT_ROLES = {"front", "back", "side", "other"}
FLAT_STYLES = ["studio", "studio-grey", "studio-warm", "oak", "linen", "concrete"]
HANGING_STYLES = ["studio", "studio-grey", "studio-warm", "wall"]
MAX_PHOTOS = 20  # Vinted's limit per listing

CONDITIONS = {
    "new_with_tags": (6, "Ny med prislapp"),
    "new_without_tags": (1, "Ny utan prislapp"),
    "very_good": (2, "Mycket bra"),
    "good": (3, "Bra"),
    "satisfactory": (4, "Tillfredsställande"),
}


# --------------------------------------------------------------------------- helpers
def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def slugify(text: str, max_len: int = 40) -> str:
    text = unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-").lower()
    return text[:max_len].strip("-") or "item"


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def settings() -> dict[str, Any]:
    data = {"default_style": ph.DEFAULT_STYLE}
    if SETTINGS.exists():
        try:
            data.update(json.loads(SETTINGS.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
    return data


def save_settings(values: dict[str, Any]) -> dict[str, Any]:
    data = settings()
    data.update(values)
    _write_json(SETTINGS, data)
    return data


# --------------------------------------------------------------------------- load / save
def product_dirs() -> list[Path]:
    if not PRODUCTS.exists():
        return []
    return sorted(p for p in PRODUCTS.iterdir() if (p / "product.json").exists())


def find(ref: str | Path) -> Path:
    """Resolve "3", "03", "03-rab-dunjacka" or a path to a product folder under products/."""
    root = PRODUCTS.resolve()
    p = Path(ref)
    if (p / "product.json").exists() and p.resolve().parent == root:
        return p
    ref = str(ref).strip()
    dirs = product_dirs()
    for d in dirs:
        if d.name == ref:
            return d
    if ref.isdigit():
        for d in dirs:
            if d.name.split("-", 1)[0] == f"{int(ref):02d}":
                return d
    hits = [d for d in dirs if ref.lower() in d.name.lower()]
    if len(hits) == 1:
        return hits[0]
    raise FileNotFoundError(f"no product matches {ref!r}" + (f" (ambiguous: {[h.name for h in hits]})" if hits else ""))


def load(ref: str | Path) -> dict[str, Any]:
    d = find(ref)
    data = json.loads((d / "product.json").read_text(encoding="utf-8"))
    data["id"] = d.name
    return data


def save(product: dict[str, Any]) -> None:
    product["updated"] = now_iso()
    _write_json(PRODUCTS / product["id"] / "product.json", product)


def all_products() -> list[dict[str, Any]]:
    return [load(d) for d in product_dirs()]


def folder(product: dict[str, Any]) -> Path:
    return PRODUCTS / product["id"]


def next_number() -> int:
    nums = [int(d.name.split("-", 1)[0]) for d in product_dirs() if d.name.split("-", 1)[0].isdigit()]
    return max(nums, default=0) + 1


def _listing_defaults() -> dict[str, Any]:
    return {
        "title": "",
        "description": "",
        "brand": None,
        "brand_id": None,
        "category": None,  # search keyword or "Herr > ... > Jackor" path
        "catalog_id": None,
        "category_path": None,
        "size": None,
        "size_id": None,
        "condition": "very_good",
        "colors": [],
        "color_ids": [],
        "materials": [],
        "material_ids": [],
        "package_size_id": None,
        "package_size": None,  # small / medium / large / heavy (see PACKAGE_SIZES)
        "is_unisex": False,
        "price": None,
        "price_band": None,
        "similar_sold": [],
        "measurements": {},  # {"width_cm": .., "length_cm": ..}
    }


def new_product(
    files: Iterable[str | Path],
    slug: str,
    roles: Optional[list[str]] = None,
    poses: Optional[list[str]] = None,
    move_sources: bool = True,
) -> dict[str, Any]:
    files = [Path(f) for f in files]
    if not files:
        raise ValueError("at least one photo is needed")
    for f in files:
        if not f.exists():
            raise FileNotFoundError(f)
    pid = f"{next_number():02d}-{slugify(slug)}"
    d = PRODUCTS / pid
    (d / "originals").mkdir(parents=True, exist_ok=False)
    meta = []
    for i, f in enumerate(files):
        im = ph.load_image(f)  # upright, metadata (incl. GPS) dropped
        name = f"{i + 1:02d}-{slugify(f.stem, 30)}.jpg"
        ph.save_jpeg(im, d / "originals" / name, quality=95)
        role = (roles[i] if roles and i < len(roles) else ("front" if i == 0 else "other")).lower()
        pose = (poses[i] if poses and i < len(poses) else "flat").lower()
        meta.append({"file": f"originals/{name}", "source": f.name, "role": role, "pose": pose})
        if move_sources and INBOX.resolve() in f.resolve().parents:
            (d / "source").mkdir(exist_ok=True)
            shutil.move(str(f), d / "source" / f.name)
    product = {
        "id": pid,
        "created": now_iso(),
        "status": "review",
        "photos": meta,
        "details": [],
        "listing": _listing_defaults(),
        "defects": [],
        "notes": "",
        "style": None,
        "order": None,
        "excluded": [],
        "dirty": False,
        "vinted": {},
    }
    save(product)
    return product


def _deep_merge(dst: dict, src: dict) -> dict:
    for k, v in src.items():
        if isinstance(v, dict) and isinstance(dst.get(k), dict) and k not in ("measurements",):
            _deep_merge(dst[k], v)
        else:
            dst[k] = v
    return dst


#: When these listing fields change, the resolved Vinted id must be looked up again.
_ID_FIELDS = {
    "brand": "brand_id",
    "category": "catalog_id",
    "size": "size_id",
    "colors": "color_ids",
    "materials": "material_ids",
    "package_size": "package_size_id",
}
PACKAGE_SIZES = {"small": "Liten (max 0,5 kg)", "medium": "Mellan (max 1 kg)", "large": "Stor (max 2 kg)",
                 "heavy": "Tung (max 5 kg)"}
#: What the studio can change on a listing that is already on Vinted (field -> its name on the card),
#: and the listing keys each one covers.
LIVE_EDITABLE = {"title": "titel", "description": "beskrivning", "price": "pris", "condition": "skick",
                 "size": "storlek", "package_size": "paketstorlek"}
_LIVE_KEYS = {"size": ("size", "size_id"), "package_size": ("package_size", "package_size_id")}
_PHOTO_KEYS = ("style", "order", "excluded", "included")


def on_vinted(product: dict[str, Any]) -> bool:
    """Published (or imported from Vinted): edits go to the live listing, not to a draft."""
    return product.get("status") in ("live", "published") and bool((product.get("vinted") or {}).get("item_id"))


def current_style(product: dict[str, Any]) -> str:
    """The look the product's photos are in: the one picked for it, else - once published - the
    look its photos were sent to Vinted in (``vinted.photo_style``), else the studio's look.
    So changing the studio's look never quietly changes the photos of a published listing."""
    if product.get("style"):
        return product["style"]
    sent = (product.get("vinted") or {}).get("photo_style")
    if product.get("status") == "published" and sent:
        return sent
    return settings()["default_style"]


def update(product: dict[str, Any], changes: dict[str, Any]) -> dict[str, Any]:
    """Merge changes (same shape as product.json). Clears stale ids, marks drafts dirty, and for
    listings already on Vinted notes what changed (``vinted.changed``, ``vinted.photos_changed``)
    and how it was (``vinted.original``), for ``lister.update_live`` and ``revert_live``."""
    live = on_vinted(product)
    listing_changes = changes.get("listing") or {}
    for name, id_field in _ID_FIELDS.items():
        if name in listing_changes and id_field not in listing_changes:
            listing_changes[id_field] = None
            if name == "category":
                listing_changes.setdefault("category_path", None)
    if "condition" in listing_changes:
        listing_changes["condition"] = normalize_condition(listing_changes["condition"])
    if "price" in listing_changes:  # a hand-set price is kept when the Vinted price is fetched again
        product["price_locked"] = listing_changes["price"] is not None
    if live:
        V = product.setdefault("vinted", {})
        L = product.setdefault("listing", {})
        fields = [f for f in LIVE_EDITABLE if any(k in listing_changes for k in _LIVE_KEYS.get(f, (f,)))]
        photos = any(k in changes for k in _PHOTO_KEYS) and product.get("status") == "published"
        if fields or photos:
            original = V.setdefault("original", {})
            for f in fields:
                original.setdefault(f, {k: L.get(k) for k in _LIVE_KEYS.get(f, (f,))})
            if photos:
                original.setdefault("photos", {k: product.get(k) for k in _PHOTO_KEYS})
    _deep_merge(product, changes)
    if product.get("status") == "draft":
        product["dirty"] = True
    elif live:
        if fields:
            V["changed"] = [f for f in LIVE_EDITABLE if f in fields or f in (V.get("changed") or [])]
        if photos:
            V["photos_changed"] = True
        product["dirty"] = bool(V.get("changed") or V.get("photos_changed"))
    return product


def pending_changes(product: dict[str, Any]) -> list[str]:
    """What the owner changed here on a listing that is on Vinted and has not sent yet (Swedish names)."""
    V = product.get("vinted") or {}
    out = [LIVE_EDITABLE[f] for f in V.get("changed") or [] if f in LIVE_EDITABLE]
    if product.get("status") == "published" and V.get("photos_changed"):
        out.append("bilder")
    return out


def revert_live(product: dict[str, Any]) -> dict[str, Any]:
    """Undo the changes made here to a listing on Vinted (Vinted itself was never touched)."""
    V = product.setdefault("vinted", {})
    original = V.pop("original", None) or {}
    photos = original.pop("photos", None)
    for values in original.values():
        product.setdefault("listing", {}).update(values)
    if photos is not None:
        product.update(photos)
    V["changed"], V["photos_changed"] = [], False
    product["dirty"] = False
    save(product)
    return product


def normalize_condition(value: Any) -> str:
    v = str(value or "").strip().lower().replace(" ", "_")
    if v in CONDITIONS:
        return v
    for key, (cid, label) in CONDITIONS.items():
        if v == str(cid) or v == label.lower().replace(" ", "_"):
            return key
    aliases = {"mycket_bra": "very_good", "bra": "good", "tillfredsstallande": "satisfactory",
               "ny": "new_without_tags", "nytt": "new_without_tags", "new": "new_without_tags"}
    if v in aliases:
        return aliases[v]
    raise ValueError(f"unknown condition {value!r}; use one of {', '.join(CONDITIONS)}")


def condition_id(product: dict[str, Any]) -> int:
    return CONDITIONS[normalize_condition(product["listing"].get("condition") or "very_good")][0]


# --------------------------------------------------------------------------- photos
def process(product: dict[str, Any], force: bool = False, model: str = ph.DEFAULT_MODEL) -> dict[str, Any]:
    """Make every variant, close-up and QA sheet for one product.

    All photos of a garment share one white balance (same room, same lamp), so
    the front, back and label shots match. The segmentation matte is cached in
    cache/, so re-runs (other layout, other light) are quick.
    """
    d = folder(product)
    jobs = []
    for p in product["photos"]:
        stem = Path(p["file"]).stem
        role = p.get("role", "other")
        jobs.append({
            "p": p, "stem": stem, "src": d / p["file"], "out": d / "variants" / stem,
            "cutout": role in CUTOUT_ROLES, "hanging": p.get("pose") == "hanging",
            "styles": HANGING_STYLES if p.get("pose") == "hanging" else FLAT_STYLES,
            "cache": d / "cache" / f"{stem}.alpha.png",
        })
    corrections = [ph.analyze_photo(j["src"], j["cutout"], j["hanging"], model, j["cache"]) for j in jobs]
    gains = ph.shared_gains(corrections)
    product["white_balance"] = gains
    for j in jobs:
        report = j["out"] / "report.json"
        if not force and report.exists() and report.stat().st_mtime >= j["src"].stat().st_mtime:
            res = json.loads(report.read_text(encoding="utf-8"))
            same_light = (res.get("correction") or {}).get("gains") == gains
            complete = not j["cutout"] or set(j["styles"]) <= set(res.get("styles", {})) \
                or not res.get("mask", {}).get("cutout_ok")
            if same_light and complete:
                _store_photo_result(j["p"], res, j["cutout"])
                continue
        if j["out"].exists():
            shutil.rmtree(j["out"])
        ph.process_photo(j["src"], j["out"], styles=j["styles"], cutout=j["cutout"], model=model, qa_dir=d / "qa",
                         hanging=j["hanging"], gains=gains, alpha_cache=j["cache"])
        _store_photo_result(j["p"], json.loads(report.read_text(encoding="utf-8")), j["cutout"])
    make_details(product)
    make_sheet(product)
    save(product)
    return product


def _store_photo_result(p: dict[str, Any], res: dict[str, Any], cutout: bool = True) -> None:
    mask = res.get("mask") or {}
    p["variants"] = sorted(res.get("styles", {})) if cutout else []
    p["cutout_ok"] = bool(p["variants"])
    p["mask"] = {
        k: mask.get(k) for k in ("coverage", "filled_holes_pct", "gap_px", "removed_specks_px", "cut_edges", "reason")
    }


def make_details(product: dict[str, Any]) -> None:
    d = folder(product)
    ddir = d / "details"
    if ddir.exists():
        shutil.rmtree(ddir)
    for i, det in enumerate(product.get("details") or []):
        out = ddir / f"{i + 1:02d}.jpg"
        report = d / "variants" / Path(det["photo"]).stem / "report.json"
        corr = None
        if report.exists():  # same light/colour as that photo's other variants
            corr = ph.Correction(**json.loads(report.read_text(encoding="utf-8")).get("correction") or {})
        ph.crop_detail(d / det["photo"], det["box"], out, corr=corr)
        det["file"] = f"details/{out.name}"


def make_sheet(product: dict[str, Any]) -> Path:
    """One small image to review a product: original | mask | studio | AI style, per photo."""
    d = folder(product)
    cells: list[tuple[str, Optional[Path]]] = []
    for p in product["photos"]:
        stem = Path(p["file"]).stem
        v = d / "variants" / stem
        alt = next((s for s in p.get("variants", []) if ph.STYLES[s]["ai"]), None)
        cells += [
            (f"{stem} ({p.get('role')})", d / p["file"]),
            ("mask", d / "qa" / f"{stem}__mask.jpg"),
            ("studio" if "studio" in p.get("variants", []) else "unedited",
             v / ("studio.jpg" if "studio" in p.get("variants", []) else "original.jpg")),
            (alt or "-", v / f"{alt}.jpg" if alt else None),
        ]
    for det in product.get("details") or []:
        cells.append((f"detail: {det.get('label', '')}", d / det["file"]))
    return ph.contact_sheet(cells, d / "qa" / "sheet.jpg", cols=4, cell_w=310)


def ai_set(product: dict[str, Any], scene: str) -> dict[str, dict[str, Any]]:
    """The product's AI photos in a scene, by role."""
    return {a["role"]: a for a in product.get("ai_photos") or [] if a.get("scene") == scene}


def add_ai_photo(product: dict[str, Any], role: str, scene: str, src: str | Path,
                 plain: bool = False) -> dict[str, Any]:
    """Import a generated image as the product's AI photo for ``role`` in ``scene``
    (``ai/<scene>/<role>.jpg``, metadata stripped, tagged as AI-generated).
    ``plain``: the garment is a plain fabric - take out texture the model invented (``smooth_plain``)."""
    if role not in aiph.ROLES:
        raise ValueError(f"role must be one of {', '.join(aiph.ROLES)}")
    if scene not in aiph.SCENES:
        raise ValueError(f"scene must be one of {', '.join(aiph.SCENES)}")
    ref = aiph.reference(product, role)
    rel = f"ai/{scene}/{role}.jpg"
    im = ph.load_image(src)
    ph.save_jpeg(aiph.smooth_plain(im) if plain else im, folder(product) / rel, ai_generated=True)
    entry = {"file": rel, "scene": scene, "role": role, "source": ref["file"] if ref else None, "added": now_iso()}
    if plain:
        entry["plain"] = True
    others = [a for a in product.get("ai_photos") or [] if (a.get("scene"), a.get("role")) != (scene, role)]
    product["ai_photos"] = others + [entry]
    if current_style(product) == scene:
        if product.get("status") == "draft":
            product["dirty"] = True
        elif product.get("status") == "published" and on_vinted(product):  # the listing shows the old image
            product["vinted"]["photos_changed"] = True
            product["dirty"] = True
    save(product)
    return entry


def resolve_slots(product: dict[str, Any], style: Optional[str] = None) -> list[dict[str, Any]]:
    """The listing's photo list for a style, honouring the user's order and exclusions.

    One unedited photo of the whole garment is in by default; the owner may still
    leave it out (they choose freely in the studio, see ``choose_photos``).
    With an AI scene the AI photos come first, then close-ups; the owner's own
    photos follow, off by default where an AI photo shows the same thing
    (``default_on``/``included`` handle that).
    A scene without AI photos for this product falls back to the studio photos.
    """
    style = style or current_style(product)
    if style in aiph.SCENES:
        ai = ai_set(product, style)
        if ai:
            return _finish_slots(product, _ai_slots(product, style, ai))
        style = ph.DEFAULT_STYLE
    slots: list[dict[str, Any]] = []
    first_whole: Optional[dict[str, Any]] = None
    for p in product["photos"]:
        stem = Path(p["file"]).stem
        vdir = f"variants/{stem}"
        variants = p.get("variants") or []
        role = p.get("role", "other")
        slot = {"key": f"photo:{stem}", "role": role, "original": f"{vdir}/original.jpg", "source": p["file"]}
        if style != ph.ORIGINAL and variants:
            use = style if style in variants else ("studio" if "studio" in variants else variants[0])
            slot.update(file=f"{vdir}/{use}.jpg", kind="styled", style=use, ai=bool(ph.STYLES[use]["ai"]))
        else:
            slot.update(file=f"{vdir}/original.jpg", kind="original", style=ph.ORIGINAL, ai=False)
        slots.append(slot)
        if role in CUTOUT_ROLES and first_whole is None:
            first_whole = slot
    slots += _detail_slots(product)
    whole_unedited = [s for s in slots if s["kind"] == "original" and s["role"] in CUTOUT_ROLES]
    if not whole_unedited and first_whole is not None:
        slots.append({**first_whole, "key": f"unedited:{first_whole['key'].split(':', 1)[1]}",
                      "file": first_whole["original"], "kind": "original", "style": ph.ORIGINAL, "ai": False})

    # default order: the garment first (front, back...), then label, close-ups, unedited copy
    def default_rank(s: dict[str, Any]) -> int:
        if s["key"].startswith("unedited:"):
            return 9
        if s["kind"] == "detail":
            return 8
        return ROLE_ORDER.get(s["role"], 5)

    slots = [s for _, s in sorted(enumerate(slots), key=lambda t: (default_rank(t[1]), t[0]))]
    return _finish_slots(product, slots)


def _detail_slots(product: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"key": f"detail:{i + 1}", "role": "detail", "file": det["file"], "original": det["file"],
             "source": det["photo"], "kind": "detail", "style": ph.ORIGINAL, "ai": False, "label": det.get("label", "")}
            for i, det in enumerate(product.get("details") or []) if det.get("file")]


def _ai_slots(product: dict[str, Any], scene: str, ai: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """AI photos (front, back, label), close-ups, then the owner's photos, unedited. One photo of the whole
    garment is in by default; photos an AI photo replaces (front, back, label) are off by default and other
    photos, e.g. close-ups, stay on."""
    slots = []
    for role in aiph.ROLES:
        a = ai.get(role)
        if a:
            src = a.get("source")
            original = f"variants/{Path(src).stem}/original.jpg" if src else a["file"]
            slots.append({"key": f"ai:{role}", "role": role, "file": a["file"], "original": original, "source": src,
                          "kind": "ai", "style": scene, "ai": True, "label": ""})
    slots += _detail_slots(product)
    real = []
    for p in product["photos"]:
        stem = Path(p["file"]).stem
        f = f"variants/{stem}/original.jpg"
        role = p.get("role", "other")
        real.append({"key": f"photo:{stem}", "role": role, "file": f, "original": f, "source": p["file"],
                     "kind": "original", "style": ph.ORIGINAL, "ai": False, "default_on": role not in ai})
    real.sort(key=lambda s: ROLE_ORDER.get(s["role"], 5))
    whole = next((s for s in real if s["role"] in CUTOUT_ROLES), None)
    if whole:  # one unedited photo of the whole garment is in by default
        whole["default_on"] = True
    return slots + real


def _finish_slots(product: dict[str, Any], slots: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The user's order and choices, and Vinted's photo limit."""
    order = product.get("order") or []
    rank = {k: i for i, k in enumerate(order)}
    indexed = sorted(enumerate(slots), key=lambda t: rank.get(t[1]["key"], len(order) + t[0]))
    slots = [s for _, s in indexed]
    excluded = set(product.get("excluded") or [])
    included = set(product.get("included") or [])
    for s in slots:
        s.setdefault("default_on", True)
        s["included"] = s["key"] not in excluded if s["default_on"] else s["key"] in included
    count = 0
    for s in slots:
        if s["included"]:
            count += 1
            if count > MAX_PHOTOS:
                s["included"] = False
    return slots


def choose_photos(product: dict[str, Any], on: list[str], off: list[str]) -> dict[str, Any]:
    """The owner's free choice in the studio: ``on`` are the listing's photos in order, ``off`` are left out.

    Saved as ``order`` plus ``excluded``/``included`` for the photos shown now; choices made earlier
    for photos of other styles are kept. Photos not named keep their state.
    """
    slots = {s["key"]: s for s in resolve_slots(product)}
    named = [*on, *off]
    unknown = [k for k in named if k not in slots]
    if unknown:
        raise ValueError(f"okänd bild: {unknown[0]}")
    if len(set(named)) != len(named):
        raise ValueError("samma bild kan bara finnas en gång")
    if len(on) > MAX_PHOTOS:
        raise ValueError(f"Vinted tillåter högst {MAX_PHOTOS} bilder i en annons")
    chosen = set(named)
    excluded = [k for k in product.get("excluded") or [] if k not in chosen] + [k for k in off if slots[k]["default_on"]]
    included = [k for k in product.get("included") or [] if k not in chosen] + [k for k in on if not slots[k]["default_on"]]
    order = list(dict.fromkeys(named + [k for k in [*slots, *(product.get("order") or [])] if k not in chosen]))
    return update(product, {"order": order, "excluded": excluded, "included": included})


def listing_files(product: dict[str, Any], style: Optional[str] = None) -> list[dict[str, Any]]:
    d = folder(product)
    out = [dict(s, path=str(d / s["file"])) for s in resolve_slots(product, style) if s["included"]]
    missing = [s["file"] for s in out if not Path(s["path"]).exists()]
    if missing:
        raise FileNotFoundError(f"photos not made yet for {product['id']} ({missing[0]}); run `vinted photos {product['id']}`")
    return out


# --------------------------------------------------------------------------- intake
def chat_image_dirs() -> list[Path]:
    """Where VS Code stores images pasted into Copilot Chat."""
    roots = []
    if os.environ.get("APPDATA"):
        roots.append(Path(os.environ["APPDATA"]))
    home = Path.home()
    roots += [home / "Library" / "Application Support", home / ".config"]
    out = []
    for r in roots:
        for app in ("Code", "Code - Insiders"):
            p = r / app / "User" / "workspaceStorage" / "vscode-chat-images"
            if p.is_dir():
                out.append(p)
    return out


_UPLOAD_PREFIX = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}-")  # Pocket Pilot upload names


def _clean_name(name: str) -> str:
    return _UPLOAD_PREFIX.sub("", name)


def _known_photos() -> set[tuple[str, int]]:
    """(name, size) of photos already in inbox/ or used by a product - never taken in twice."""
    known: set[tuple[str, int]] = set()
    dirs = [INBOX] + [d / "source" for d in product_dirs()]
    for d in dirs:
        if d.is_dir():
            for f in d.iterdir():
                if f.is_file():
                    known.add((f.name.lower(), f.stat().st_size))
    return known


def intake_files(paths: Iterable[str | Path]) -> list[Path]:
    """Copy photos (or folders of photos) into inbox/ under their original names.

    Photos already in inbox/ or used by a product (same name and size) are skipped.
    """
    INBOX.mkdir(exist_ok=True)
    known = _known_photos()
    copied: list[Path] = []
    for p in paths:
        p = Path(p)
        files = sorted(f for f in p.iterdir() if f.suffix.lower() in IMAGE_EXTS) if p.is_dir() else [p]
        for f in files:
            if not f.is_file() or f.suffix.lower() not in IMAGE_EXTS:
                continue
            name = _clean_name(f.name)
            key = (name.lower(), f.stat().st_size)
            if key in known:
                continue
            dst = INBOX / name
            n = 2
            while dst.exists():
                dst = INBOX / f"{Path(name).stem}-{n}{Path(name).suffix}"
                n += 1
            shutil.copy2(f, dst)
            known.add(key)
            copied.append(dst)
    return copied


def pocket_pilot_dirs() -> list[Path]:
    """Pocket Pilot saves phone uploads in <workspace>/.pocket-pilot/uploads."""
    cands = [Path.cwd(), ROOT, ROOT.parent]
    out: list[Path] = []
    for c in cands:
        d = c / ".pocket-pilot" / "uploads"
        if d.is_dir() and d.resolve() not in [o.resolve() for o in out]:
            out.append(d)
    return out


def intake_chat(since_hours: Optional[float] = None) -> list[Path]:
    """Copy new chat images (VS Code chat, Pocket Pilot uploads) into inbox/.

    Takes images newer than the last intake (or the last N hours; default 3 h
    the first time). Prefer `intake_files` with the exact attachment paths.
    """
    INBOX.mkdir(exist_ok=True)
    marker = {}
    if CHAT_MARKER.exists():
        try:
            marker = json.loads(CHAT_MARKER.read_text(encoding="utf-8"))
        except ValueError:
            marker = {}
    if since_hours is not None:
        since = time.time() - since_hours * 3600
    else:
        since = float(marker.get("last_mtime") or time.time() - 3 * 3600)
    found = sorted(
        (f for d in chat_image_dirs() + pocket_pilot_dirs() for f in d.iterdir()
         if f.is_file() and f.suffix.lower() in IMAGE_EXTS and f.stat().st_mtime > since),
        key=lambda f: f.stat().st_mtime,
    )
    copied = intake_files(found)
    newest = max([since] + [f.stat().st_mtime for f in found])
    _write_json(CHAT_MARKER, {"last_mtime": newest, "updated": now_iso()})
    return copied


def inbox_files() -> list[Path]:
    if not INBOX.exists():
        return []
    return sorted(f for f in INBOX.iterdir() if f.is_file() and f.suffix.lower() in IMAGE_EXTS)


def inbox_sheets(files: list[Path], out_dir: Path, per_sheet: int = 15) -> list[Path]:
    """Numbered contact sheets of inbox photos, for grouping them into products."""
    sheets = []
    for start in range(0, len(files), per_sheet):
        chunk = files[start : start + per_sheet]
        cells = [(f"#{start + i + 1} {f.name}", f) for i, f in enumerate(chunk)]
        sheets.append(ph.contact_sheet(cells, out_dir / f"inbox-{start // per_sheet + 1}.jpg", cols=5, cell_w=250))
    return sheets
