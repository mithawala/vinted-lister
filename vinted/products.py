"""Product workspace: one folder per garment under ``products/``.

    products/03-rab-dunjacka-m/
      product.json      listing data, photo roles, chosen style, Vinted ids/status
      source/           the raw files exactly as they came in (HEIC/PNG/JPG)
      originals/        upright JPEG copies, camera metadata (GPS!) stripped
      variants/<photo>/ original.jpg + one composite per style (see photos.py)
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

from . import photos as ph

ROOT = Path(__file__).resolve().parent.parent
PRODUCTS = ROOT / "products"
INBOX = ROOT / "inbox"
SETTINGS = PRODUCTS / "settings.json"
CHAT_MARKER = INBOX / ".chat-intake.json"

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"}
ROLES = ("front", "back", "side", "label", "detail", "other")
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
}


def update(product: dict[str, Any], changes: dict[str, Any]) -> dict[str, Any]:
    """Merge changes (same shape as product.json). Clears stale ids, marks drafts dirty."""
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
    _deep_merge(product, changes)
    if product.get("status") == "draft":
        product["dirty"] = True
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
    """Make every variant, close-up and QA sheet for one product."""
    d = folder(product)
    for p in product["photos"]:
        stem = Path(p["file"]).stem
        out = d / "variants" / stem
        role = p.get("role", "other")
        cutout = role in CUTOUT_ROLES
        styles = HANGING_STYLES if p.get("pose") == "hanging" else FLAT_STYLES
        report = out / "report.json"
        if not force and report.exists() and report.stat().st_mtime >= (d / p["file"]).stat().st_mtime:
            res = json.loads(report.read_text(encoding="utf-8"))
            if (not cutout or set(styles) <= set(res.get("styles", {})) or not res.get("mask", {}).get("cutout_ok")):
                _store_photo_result(p, res, cutout)
                continue
        if out.exists():
            shutil.rmtree(out)
        ph.process_photo(d / p["file"], out, styles=styles, cutout=cutout, model=model, qa_dir=d / "qa")
        _store_photo_result(p, json.loads((out / "report.json").read_text(encoding="utf-8")), cutout)
    make_details(product)
    make_sheet(product)
    save(product)
    return product


def _store_photo_result(p: dict[str, Any], res: dict[str, Any], cutout: bool = True) -> None:
    mask = res.get("mask") or {}
    p["variants"] = sorted(res.get("styles", {})) if cutout else []
    p["cutout_ok"] = bool(p["variants"])
    p["mask"] = {
        k: mask.get(k) for k in ("coverage", "filled_holes_pct", "removed_specks_px", "cut_edges", "reason")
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


def resolve_slots(product: dict[str, Any], style: Optional[str] = None) -> list[dict[str, Any]]:
    """The listing's photo list for a style, honouring the user's order and exclusions.

    Guarantees at least one unedited photo of the whole garment is included.
    """
    style = style or product.get("style") or settings()["default_style"]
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
    for i, det in enumerate(product.get("details") or []):
        if det.get("file"):
            slots.append({"key": f"detail:{i + 1}", "role": "detail", "file": det["file"], "original": det["file"],
                          "source": det["photo"], "kind": "detail", "style": ph.ORIGINAL, "ai": False,
                          "label": det.get("label", "")})
    whole_unedited = [s for s in slots if s["kind"] == "original" and s["role"] in CUTOUT_ROLES]
    if not whole_unedited and first_whole is not None:
        slots.append({**first_whole, "key": f"unedited:{first_whole['key'].split(':', 1)[1]}",
                      "file": first_whole["original"], "kind": "original", "style": ph.ORIGINAL, "ai": False})

    order = product.get("order") or []
    rank = {k: i for i, k in enumerate(order)}
    indexed = sorted(enumerate(slots), key=lambda t: rank.get(t[1]["key"], len(order) + t[0]))
    slots = [s for _, s in indexed]
    excluded = set(product.get("excluded") or [])
    for s in slots:
        s["included"] = s["key"] not in excluded
        s["locked"] = False
    if not any(s["included"] and s["kind"] == "original" and s["role"] in CUTOUT_ROLES for s in slots):
        for s in slots:
            if s["kind"] == "original" and s["role"] in CUTOUT_ROLES:
                s["included"], s["locked"] = True, True
                break
    count = 0
    for s in slots:
        if s["included"]:
            count += 1
            if count > MAX_PHOTOS:
                s["included"] = False
    return slots


def listing_files(product: dict[str, Any]) -> list[dict[str, Any]]:
    d = folder(product)
    out = [dict(s, path=str(d / s["file"])) for s in resolve_slots(product) if s["included"]]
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


def intake_chat(since_hours: Optional[float] = None) -> list[Path]:
    """Copy new chat images into inbox/ (since the last intake, or the last N hours)."""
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
        since = float(marker.get("last_mtime") or time.time() - 12 * 3600)
    found = sorted(
        (f for d in chat_image_dirs() for f in d.iterdir() if f.suffix.lower() in IMAGE_EXTS),
        key=lambda f: f.stat().st_mtime,
    )
    copied: list[Path] = []
    newest = since
    for f in found:
        mt = f.stat().st_mtime
        if mt <= since:
            continue
        stamp = datetime.fromtimestamp(mt).strftime("%Y%m%d-%H%M%S")
        dst = INBOX / f"chat-{stamp}-{f.stem[-6:]}{f.suffix.lower()}"
        if not dst.exists():
            shutil.copy2(f, dst)
            copied.append(dst)
        newest = max(newest, mt)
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
