"""Honest product-photo enhancement for second-hand listings.

What it does: cuts the garment out of an everyday phone photo and places it on a
clean backdrop (a studio colour or a backdrop plate), with a soft shadow, true
colours and a 3:4 portrait crop that suits the Vinted feed.

What it never does (these rules keep the photos truthful):

* The garment is never retouched. Its pixels come straight from the original
  photo and only get *global* adjustments (white balance, exposure, a little
  contrast and sharpening), applied the same way to every pixel - like a camera
  setting. Pilling, stains, marks, fading and wear stay exactly as visible.
* Holes inside the garment mask are filled back in from the original photo and
  the garment body is forced fully opaque, so the segmentation model can never
  "cut away" a print, a logo or a stain, or let the backdrop shine through it.
* Close-ups of defects are cropped straight from the original photo.
* Every listing keeps at least one unedited photo (see ``products.py``).

Backdrop plates in ``assets/backdrops`` are AI-generated *empty* surfaces; only
the background is generated, never the garment. Photos that use them are
tagged as AI composites (IPTC DigitalSourceType in XMP, and ``ai_photo`` on
Vinted) so buyers are told.
"""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

ROOT = Path(__file__).resolve().parent.parent
BACKDROPS_DIR = ROOT / "assets" / "backdrops"

#: Output size: 3:4 portrait, close to what Vinted's feed crops to.
CANVAS = (1500, 2000)
#: Unedited ("original") photos keep their own aspect ratio, long side capped.
ORIGINAL_MAX_SIDE = 2000
DEFAULT_MODEL = "birefnet-general"

STYLES: dict[str, dict[str, Any]] = {
    "studio": {"label": "Ljus studio", "kind": "color", "color": (243, 242, 239), "ai": False},
    "studio-grey": {"label": "Ljusgrå studio", "kind": "color", "color": (228, 229, 232), "ai": False},
    "studio-warm": {"label": "Varm beige", "kind": "color", "color": (236, 229, 219), "ai": False},
    "oak": {"label": "Trägolv", "kind": "plate", "file": "oak.jpg", "ai": True},
    "linen": {"label": "Linne", "kind": "plate", "file": "linen.jpg", "ai": True},
    "concrete": {"label": "Ljus betong", "kind": "plate", "file": "concrete.jpg", "ai": True},
    "wall": {"label": "Vit vägg", "kind": "plate", "file": "wall.jpg", "ai": True, "hanging": True},
}
ORIGINAL = "original"
DEFAULT_STYLE = "studio"

_XMP_AI_COMPOSITE = (
    '<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>'
    '<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
    '<rdf:Description rdf:about="" xmlns:Iptc4xmpExt="http://iptc.org/std/Iptc4xmpExt/2008-02-29/" '
    'Iptc4xmpExt:DigitalSourceType="http://cv.iptc.org/newscodes/digitalsourcetype/'
    'compositeWithTrainedAlgorithmicMedia"/></rdf:RDF></x:xmpmeta><?xpacket end="w"?>'
).encode("utf-8")


# --------------------------------------------------------------------------- loading
def _register_heif() -> None:
    try:
        from pillow_heif import register_heif_opener

        register_heif_opener()
    except ImportError:  # HEIC support is optional
        pass


_register_heif()


def load_image(path: str | Path) -> Image.Image:
    """Open a photo upright (EXIF orientation applied) as RGB. Metadata is dropped."""
    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im)
        if im.mode in ("RGBA", "LA", "P"):
            im = im.convert("RGBA")
            bg = Image.new("RGB", im.size, (255, 255, 255))
            bg.paste(im, mask=im.split()[-1])
            return bg
        return im.convert("RGB")


def downscale(im: Image.Image, max_side: int) -> Image.Image:
    w, h = im.size
    s = max_side / max(w, h)
    if s >= 1:
        return im.copy()
    return im.resize((max(1, round(w * s)), max(1, round(h * s))), Image.LANCZOS)


def save_jpeg(im: Image.Image, path: Path, ai_composite: bool = False, quality: int = 92) -> None:
    """Save without camera metadata (no GPS/EXIF leaks); tag AI composites in XMP."""
    path.parent.mkdir(parents=True, exist_ok=True)
    kw: dict[str, Any] = {"quality": quality, "optimize": True, "progressive": True, "subsampling": 0}
    if ai_composite:
        try:
            im.save(path, "JPEG", xmp=_XMP_AI_COMPOSITE, **kw)
            return
        except TypeError:  # very old Pillow without xmp=
            pass
    im.save(path, "JPEG", **kw)


# --------------------------------------------------------------------------- segmentation
_SESSIONS: dict[str, Any] = {}


def garment_alpha(im: Image.Image, model: str = DEFAULT_MODEL) -> np.ndarray:
    """Soft garment matte (H x W float 0..1) from a local segmentation model (rembg)."""
    from rembg import new_session, remove

    if model not in _SESSIONS:
        _SESSIONS[model] = new_session(model)
    mask = remove(im, session=_SESSIONS[model], only_mask=True, post_process_mask=False)
    if mask.size != im.size:
        mask = mask.resize(im.size, Image.BILINEAR)
    return np.asarray(mask.convert("L"), dtype=np.float32) / 255.0


@dataclass
class MaskReport:
    coverage: float = 0.0  # garment area / photo area
    filled_holes_px: int = 0  # pixels the model dropped inside the garment, restored
    filled_holes_pct: float = 0.0  # ...as % of the garment area
    removed_specks_px: int = 0  # small detached blobs that were not part of the garment
    border_touch: float = 0.0  # largest share of one photo edge the garment touches
    cut_edges: list[str] = field(default_factory=list)  # photo edges the garment runs off
    cutout_ok: bool = False
    reason: str = ""


def clean_alpha(
    alpha: np.ndarray,
    hole_max_frac: float = 0.015,
    speck_min_frac: float = 0.02,
    rim_px: Optional[int] = None,
) -> tuple[np.ndarray, MaskReport, dict[str, np.ndarray]]:
    """Make the matte safe to composite without hiding anything on the garment.

    * keeps the garment and any sizeable detached part (hood, belt), drops specks;
    * fills small enclosed holes (a logo/stain the model dropped) - large ones are
      real gaps, e.g. between an arm and the body, and stay transparent;
    * forces the garment body fully opaque so the backdrop never shows through;
      only a thin rim keeps the model's soft edge.
    Returns the cleaned alpha, a report and debug masks (filled, removed, solid).
    """
    from scipy import ndimage as ndi

    h, w = alpha.shape
    rep = MaskReport()
    core = alpha > 0.5
    lab, n = ndi.label(core)
    empty = np.zeros_like(core)
    if n == 0:
        rep.reason = "no garment found"
        return np.zeros_like(alpha), rep, {"filled": empty, "removed": empty, "solid": empty}

    sizes = ndi.sum(core, lab, index=np.arange(1, n + 1))
    keep_ids = np.flatnonzero(sizes >= speck_min_frac * sizes.max()) + 1
    keep = np.isin(lab, keep_ids)
    removed = core & ~keep

    filled_all = ndi.binary_fill_holes(keep)
    holes = filled_all & ~keep
    garment_area = int(keep.sum())
    fill = np.zeros_like(keep)
    hlab, hn = ndi.label(holes)
    if hn:
        hsizes = ndi.sum(holes, hlab, index=np.arange(1, hn + 1))
        small = np.flatnonzero(hsizes <= hole_max_frac * garment_area) + 1
        fill = np.isin(hlab, small)
    solid = keep | fill

    rim = rim_px if rim_px is not None else max(2, round(0.0025 * math.hypot(h, w)))
    near = ndi.binary_dilation(solid, iterations=rim + 1)
    out = np.where(near, alpha, 0.0).astype(np.float32)
    interior = ndi.binary_erosion(solid, iterations=rim)
    out = np.maximum(out, interior.astype(np.float32))
    out = np.where(fill, 1.0, out).astype(np.float32)

    rep.coverage = float(solid.mean())
    rep.filled_holes_px = int(fill.sum())
    rep.filled_holes_pct = round(100.0 * rep.filled_holes_px / max(1, garment_area), 3)
    rep.removed_specks_px = int(removed.sum())
    touches = {
        "top": float(solid[0].mean()),
        "bottom": float(solid[-1].mean()),
        "left": float(solid[:, 0].mean()),
        "right": float(solid[:, -1].mean()),
    }
    rep.border_touch = max(touches.values())
    # A garment that runs off an edge is anchored to the same edge of the new
    # canvas (reads as a tight crop); it is never cropped any further.
    rep.cut_edges = [k for k, v in touches.items() if v > 0.02]
    if rep.coverage < 0.03:
        rep.reason = "garment too small in the photo"
    elif rep.coverage > 0.85 or len(rep.cut_edges) > 2:
        rep.reason = "close-up (garment fills the frame)"
    else:
        rep.cutout_ok = True
    return out, rep, {"filled": fill, "removed": removed, "solid": solid}


# --------------------------------------------------------------------------- global colour
@dataclass
class Correction:
    gains: list[float] = field(default_factory=lambda: [1.0, 1.0, 1.0])  # white balance per channel
    exposure: float = 1.0  # linear multiplier
    contrast: float = 0.0  # optional S-curve blend; off by default so dark fabrics keep their detail
    neutral_px_share: float = 0.0  # share of the photo used to judge white balance


def _luma(rgb: np.ndarray) -> np.ndarray:
    return rgb[..., 0] * 0.2126 + rgb[..., 1] * 0.7152 + rgb[..., 2] * 0.0722


def estimate_correction(
    rgb: np.ndarray,
    alpha: Optional[np.ndarray] = None,
    wb_strength: float = 0.5,
    wb_clamp: float = 0.06,
    min_neutral_share: float = 0.15,
    max_exposure: float = 1.35,
) -> Correction:
    """Estimate a mild, global white balance + exposure fix.

    White balance is only touched when a large part of the *background* is a
    near-neutral surface (white wall, grey floor) - never judged on the garment
    or on a beige carpet - and is capped at +/-6 % per channel, so a garment
    cannot shift to a different colour. Exposure only brightens (up to about
    +0.4 EV) underexposed photos, based on the brightest highlights.
    """
    c = Correction()
    lum = _luma(rgb)
    mx, mn = rgb.max(-1), rgb.min(-1)
    sat = (mx - mn) / (mx + 1e-6)
    region = np.ones(lum.shape, bool) if alpha is None else alpha < 0.05
    neutral = region & (sat < 0.25) & (lum > 0.15) & (lum < 0.95)
    c.neutral_px_share = round(float(neutral.mean()), 4)
    if c.neutral_px_share > min_neutral_share:
        mean = rgb[neutral].mean(0)
        g = mean.mean() / np.maximum(mean, 1e-6)
        g = 1.0 + (g - 1.0) * wb_strength
        g = np.clip(g, 1 - wb_clamp, 1 + wb_clamp)
        g = g / float(g[0] * 0.2126 + g[1] * 0.7152 + g[2] * 0.0722)  # keep brightness
        c.gains = [round(float(x), 4) for x in g]
    balanced = rgb * np.asarray(c.gains, dtype=np.float32)
    hi = float(np.percentile(_luma(balanced), 99.5))
    c.exposure = round(float(np.clip(0.96 / max(hi, 1e-3), 1.0, max_exposure)), 4)
    return c


def apply_correction(rgb: np.ndarray, c: Correction) -> np.ndarray:
    """Apply a Correction. Purely per-pixel: the same colour in maps to the same colour out."""
    out = rgb * (np.asarray(c.gains, dtype=np.float32) * c.exposure)
    out = np.clip(out, 0.0, 1.0)
    s = out * out * (3.0 - 2.0 * out)
    return np.clip(out + c.contrast * (s - out), 0.0, 1.0).astype(np.float32)


def _to_float(im: Image.Image) -> np.ndarray:
    return np.asarray(im, dtype=np.float32) / 255.0


def _to_image(arr: np.ndarray) -> Image.Image:
    return Image.fromarray(np.clip(arr * 255.0 + 0.5, 0, 255).astype(np.uint8))


def _sharpen(im: Image.Image) -> Image.Image:
    # Mild and global; it makes texture (and pilling) *more* visible, not less.
    return im.filter(ImageFilter.UnsharpMask(radius=1.2, percent=35, threshold=2))


# --------------------------------------------------------------------------- backdrops
def make_backdrop(style: str, size: tuple[int, int] = CANVAS, seed: int = 7) -> np.ndarray:
    w, h = size
    spec = STYLES[style]
    if spec["kind"] == "plate":
        plate = Image.open(BACKDROPS_DIR / spec["file"]).convert("RGB")
        plate = ImageOps.fit(plate, size, Image.LANCZOS)
        return _to_float(plate)
    base = np.asarray(spec["color"], dtype=np.float32) / 255.0
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    r = np.sqrt(((xx - w / 2) / (w / 2)) ** 2 + ((yy - h * 0.45) / (h / 2)) ** 2)
    shade = 1.02 - 0.06 * np.clip(r / 1.414, 0, 1) ** 2  # light centre, soft falloff to the corners
    rng = np.random.default_rng(seed)
    noise = rng.normal(0, 0.0025, (h, w, 1)).astype(np.float32)  # dither against JPEG banding
    return np.clip(base[None, None, :] * shade[..., None] + noise, 0, 1)


def _shadow(alpha: np.ndarray, hanging: bool) -> np.ndarray:
    h = alpha.shape[0]
    a = Image.fromarray(np.clip(alpha * 255, 0, 255).astype(np.uint8))

    def blurred(radius_frac: float, dx_frac: float, dy_frac: float) -> np.ndarray:
        b = a.filter(ImageFilter.GaussianBlur(max(1.0, radius_frac * h)))
        shifted = Image.new("L", a.size, 0)
        shifted.paste(b, (round(dx_frac * h), round(dy_frac * h)))
        return np.asarray(shifted, dtype=np.float32) / 255.0

    if hanging:
        soft = blurred(0.02, 0.008, 0.016)
        contact = blurred(0.005, 0.003, 0.004)
        return np.clip(0.32 * soft + 0.12 * contact, 0, 0.6)
    soft = blurred(0.013, 0.0, 0.007)
    contact = blurred(0.0035, 0.0, 0.0025)
    return np.clip(0.24 * soft + 0.20 * contact, 0, 0.6)


# --------------------------------------------------------------------------- composition
@dataclass
class PhotoResult:
    source: str
    original: str  # unedited variant (crop-free, global correction only)
    styles: dict[str, str] = field(default_factory=dict)  # style -> file
    mask: dict[str, Any] = field(default_factory=dict)
    correction: dict[str, Any] = field(default_factory=dict)
    qa: str = ""


def _garment_layer(
    im: Image.Image,
    alpha_small: np.ndarray,
    corr: Correction,
    canvas: tuple[int, int],
    fill_h: float,
    fill_w: float,
    cut_edges: Optional[list[str]] = None,
) -> Optional[tuple[np.ndarray, np.ndarray, float]]:
    """Crop the garment from the full-res photo, scale it for the canvas, correct colours.

    Returns (rgb, alpha, scale), or None if the garment cannot be placed without
    cropping it further than the original photo already does. Inside the
    garment the pixels are the original photo (resampled) with the global
    correction; only the soft rim gets its colour decontaminated from the old
    background.
    """
    cut = set(cut_edges or [])
    W0, H0 = im.size
    a_img = Image.fromarray(np.clip(alpha_small * 255, 0, 255).astype(np.uint8)).resize((W0, H0), Image.BILINEAR)
    ys, xs = np.nonzero(np.asarray(a_img) > 5)
    if xs.size == 0:
        return None
    pad = round(0.01 * max(W0, H0))
    x0, x1 = max(0, xs.min() - pad), min(W0, xs.max() + pad + 1)
    y0, y1 = max(0, ys.min() - pad), min(H0, ys.max() + pad + 1)
    gw, gh = x1 - x0, y1 - y0
    cw, ch = canvas
    if {"left", "right"} <= cut:
        scale = cw / gw
    elif {"top", "bottom"} <= cut:
        scale = ch / gh
    else:
        scale = min(fill_h * ch / gh, fill_w * cw / gw)
    scale = min(scale, 2.0)
    nw, nh = max(1, round(gw * scale)), max(1, round(gh * scale))
    if nw > cw or nh > ch:
        return None
    rgb = im.crop((x0, y0, x1, y1)).resize((nw, nh), Image.LANCZOS)
    al = a_img.crop((x0, y0, x1, y1)).resize((nw, nh), Image.LANCZOS)
    rgb_f = apply_correction(_to_float(rgb), corr)
    al_f = np.clip(np.asarray(al, dtype=np.float32) / 255.0, 0, 1)
    try:
        from pymatting import estimate_foreground_ml

        fg = estimate_foreground_ml(rgb_f.astype(np.float64), al_f.astype(np.float64)).astype(np.float32)
        rim = (al_f < 0.98)[..., None]
        rgb_f = np.where(rim, np.clip(fg, 0, 1), rgb_f)
    except Exception:  # noqa: BLE001 - decontamination is cosmetic only
        pass
    rgb_f = _to_float(_sharpen(_to_image(rgb_f)))
    return rgb_f, al_f, scale


def compose(
    garment: np.ndarray,
    alpha: np.ndarray,
    style: str,
    canvas: tuple[int, int] = CANVAS,
    cut_edges: Optional[list[str]] = None,
) -> Image.Image:
    cut = set(cut_edges or [])
    cw, ch = canvas
    hanging = bool(STYLES[style].get("hanging"))
    bg = make_backdrop(style, canvas)
    gh, gw = alpha.shape
    x = (cw - gw) // 2
    if "left" in cut:
        x = 0
    elif "right" in cut:
        x = cw - gw
    cy = 0.45 if hanging else 0.47
    y = max(0, min(ch - gh, int(round(cy * ch - gh / 2))))
    if "top" in cut:
        y = 0
    elif "bottom" in cut:
        y = ch - gh
    a_canvas = np.zeros((ch, cw), np.float32)
    g_canvas = np.zeros((ch, cw, 3), np.float32)
    a_canvas[y : y + gh, x : x + gw] = alpha
    g_canvas[y : y + gh, x : x + gw] = garment
    shadow = _shadow(a_canvas, hanging)
    bg = bg * (1.0 - shadow[..., None])
    out = bg * (1.0 - a_canvas[..., None]) + g_canvas * a_canvas[..., None]
    return _to_image(out)


def qa_overlay(im_small: Image.Image, masks: dict[str, np.ndarray]) -> Image.Image:
    """Debug view: garment outline (magenta), restored holes (yellow), dropped specks (cyan)."""
    from scipy import ndimage as ndi

    base = _to_float(im_small) * 0.85
    solid = masks["solid"]
    edge = ndi.binary_dilation(solid, iterations=2) & ~ndi.binary_erosion(solid, iterations=1)
    base[masks["filled"]] = base[masks["filled"]] * 0.4 + np.array([1.0, 0.9, 0.0]) * 0.6
    base[masks["removed"]] = base[masks["removed"]] * 0.4 + np.array([0.0, 0.9, 1.0]) * 0.6
    base[edge] = np.array([1.0, 0.0, 0.85])
    return _to_image(base)


def process_photo(
    src: str | Path,
    out_dir: str | Path,
    styles: Optional[list[str]] = None,
    cutout: bool = True,
    model: str = DEFAULT_MODEL,
    qa_dir: Optional[str | Path] = None,
) -> PhotoResult:
    """Create the unedited variant and one composite per style for one photo.

    ``cutout=False`` (labels, close-ups) only makes the unedited variant.
    """
    src, out_dir = Path(src), Path(out_dir)
    styles = list(STYLES) if styles is None else styles
    im = load_image(src)
    small = downscale(im, 1600)
    res = PhotoResult(source=src.name, original="")

    alpha = None
    rep = MaskReport(reason="cut-out not requested")
    masks: dict[str, np.ndarray] = {}
    if cutout:
        raw = garment_alpha(small, model)
        alpha, rep, masks = clean_alpha(raw)
    small_f = _to_float(small)
    corr = estimate_correction(small_f, alpha if (alpha is not None and rep.cutout_ok) else None)
    res.mask = asdict(rep)
    res.correction = asdict(corr)

    orig = downscale(im, ORIGINAL_MAX_SIDE)
    orig = _sharpen(_to_image(apply_correction(_to_float(orig), corr)))
    save_jpeg(orig, out_dir / "original.jpg")
    res.original = "original.jpg"

    if alpha is not None and qa_dir is not None:
        qa_path = Path(qa_dir) / f"{src.stem}__mask.jpg"
        save_jpeg(downscale(qa_overlay(small, masks), 900), qa_path, quality=85)
        res.qa = qa_path.name

    if alpha is not None and rep.cutout_ok:
        layer = _garment_layer(im, alpha, corr, CANVAS, fill_h=0.80, fill_w=0.84, cut_edges=rep.cut_edges)
        if layer is None:
            res.mask["cutout_ok"] = False
            res.mask["reason"] = "garment cannot be placed without cropping it further"
        else:
            garment, g_alpha, _ = layer
            for style in styles:
                if style not in STYLES:
                    continue
                img = compose(garment, g_alpha, style, cut_edges=rep.cut_edges)
                save_jpeg(img, out_dir / f"{style}.jpg", ai_composite=bool(STYLES[style]["ai"]))
                res.styles[style] = f"{style}.jpg"
    (out_dir / "report.json").write_text(json.dumps(asdict(res), indent=2, ensure_ascii=False), encoding="utf-8")
    return res


# --------------------------------------------------------------------------- close-ups
def crop_detail(
    src: str | Path, box: list[float], out_path: str | Path, aspect: float = 3 / 4, corr: Optional[Correction] = None
) -> Path:
    """Cut a close-up (e.g. of a defect) straight from the original photo.

    ``box`` is [x0, y0, x1, y1] as fractions of the photo. The crop is widened to
    a 3:4 portrait around the box; only the global correction is applied (pass
    the photo's own ``corr`` so the close-up matches its other variants).
    """
    im = load_image(src)
    W, H = im.size
    x0, y0, x1, y1 = (float(v) for v in box)
    x0, x1 = sorted((x0, x1))
    y0, y1 = sorted((y0, y1))
    bw, bh = max(8.0, (x1 - x0) * W), max(8.0, (y1 - y0) * H)
    cx, cy = (x0 + x1) / 2 * W, (y0 + y1) / 2 * H
    bw, bh = bw * 1.25, bh * 1.25  # a little context around the flaw
    if bw / bh > aspect:
        bh = bw / aspect
    else:
        bw = bh * aspect
    bw, bh = min(bw, W), min(bh, H)
    left = min(max(0.0, cx - bw / 2), W - bw)
    top = min(max(0.0, cy - bh / 2), H - bh)
    crop = im.crop((round(left), round(top), round(left + bw), round(top + bh)))
    target_h = min(CANVAS[1], round(crop.height * 2.0))  # never upscale more than 2x
    if crop.height != target_h:
        crop = crop.resize((max(1, round(crop.width * target_h / crop.height)), target_h), Image.LANCZOS)
    corr = corr or estimate_correction(_to_float(downscale(im, 1024)))
    out = _sharpen(_to_image(apply_correction(_to_float(crop), corr)))
    out_path = Path(out_path)
    save_jpeg(out, out_path)
    return out_path


# --------------------------------------------------------------------------- sheets
def _font(size: int) -> ImageFont.ImageFont:
    for name in ("segoeui.ttf", "arial.ttf", "DejaVuSans.ttf", "Helvetica.ttc"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def contact_sheet(
    cells: list[tuple[str, Optional[Path]]], out_path: str | Path, cols: int = 4, cell_w: int = 300
) -> Path:
    """Labelled grid of images (3:4 cells) - small enough to review at a glance."""
    cell_h = round(cell_w * 4 / 3)
    rows = max(1, math.ceil(len(cells) / cols))
    label_h = 26
    sheet = Image.new("RGB", (cols * cell_w, rows * (cell_h + label_h)), (255, 255, 255))
    draw = ImageDraw.Draw(sheet)
    font = _font(15)
    for i, (label, path) in enumerate(cells):
        r, c = divmod(i, cols)
        x, y = c * cell_w, r * (cell_h + label_h)
        draw.text((x + 6, y + 4), label[:38], fill=(20, 20, 20), font=font)
        if path is None or not Path(path).exists():
            continue
        with Image.open(path) as im:
            thumb = ImageOps.contain(ImageOps.exif_transpose(im).convert("RGB"), (cell_w - 6, cell_h - 6), Image.LANCZOS)
        sheet.paste(thumb, (x + (cell_w - thumb.width) // 2, y + label_h + (cell_h - thumb.height) // 2))
    out_path = Path(out_path)
    save_jpeg(sheet, out_path, quality=85)
    return out_path


def thumbnail(src: str | Path, dst: str | Path, max_side: int = 640) -> Path:
    dst = Path(dst)
    if dst.exists() and dst.stat().st_mtime >= Path(src).stat().st_mtime:
        return dst
    with Image.open(src) as im:
        t = ImageOps.contain(ImageOps.exif_transpose(im).convert("RGB"), (max_side, max_side), Image.LANCZOS)
    save_jpeg(t, dst, quality=82)
    return dst
