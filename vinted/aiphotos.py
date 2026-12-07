"""AI product photos: the owner's garment shown as a calm flat-lay in a chosen
scene, made by an image model from the owner's own photos.

The agent drives the image model (Copilot's image generation with the owner's
photo attached as the reference). This module keeps the scenes, writes the
prompts and says which photos are missing; ``products.add_ai_photo`` imports
the results as ``products/<id>/ai/<scene>/front.jpg``, ``back.jpg`` and
``label.jpg``.

What keeps them honest (see the skill): the prompt asks for the garment
exactly as photographed - colours, panels, text, wear and flaws - with nothing
added, removed or fixed, and the agent compares every image with the original
before importing it. Listings with AI photos start with an unedited photo of
the whole garment and the close-ups of flaws (the owner chooses the photos in
the studio). By default they are also flagged ``ai_photo`` on Vinted and say so
in the description; the owner can turn that off in the studio settings.
"""

from __future__ import annotations

from typing import Any, Optional

import numpy as np
from PIL import Image

ROLES = ("front", "back", "label")
ROLE_NAMES = {"front": "framsida", "back": "baksida", "label": "etikett"}

#: ``props``: decor that is not for sale (the description says so).
SCENES: dict[str, dict[str, Any]] = {
    "ai-concrete": {
        "label": "Betong & solljus",
        "surface": "a smooth light-grey concrete floor",
        "styling": "a white textured pot with a trailing green pothos plant in the top-left corner, partly cut off by "
                   "the frame, and soft diagonal window light with gentle leaf shadows on the floor only around the plant",
        "light": "soft diagonal window light from the upper left",
        "props": True,
    },
    "ai-oak": {
        "label": "Ekgolv & eukalyptus",
        "surface": "a light natural oak wooden floor with long matte planks running vertically",
        "styling": "a small sprig of fresh silver-green eucalyptus in the top-right corner, partly cut off by the frame; "
                   "soft, even Scandinavian daylight with no harsh shadows",
        "light": "soft, even Scandinavian daylight",
        "props": True,
    },
    "ai-marble": {
        "label": "Marmor & accessoarer",
        "surface": "a light warm-grey marble surface with soft, subtle white veins",
        "styling": "a small potted green plant in a white ceramic pot in the top-left corner, a pair of black "
                   "sunglasses in the top-right corner and a minimalist silver wristwatch with a black dial in the "
                   "bottom-left corner, each partly cut off by the frame; soft natural window light from the upper "
                   "left with soft leaf shadows near the plant",
        "light": "soft natural window light from the upper left",
        "props": True,
    },
    "ai-linen": {
        "label": "Linne & torkade blommor",
        "surface": "a smooth off-white linen sheet with a few soft, gentle folds",
        "styling": "a small bunch of dried flowers and pampas grass in the top-right corner, partly cut off by the "
                   "frame; soft, warm morning light",
        "light": "soft, warm morning light",
        "props": True,
    },
    "ai-studio": {
        "label": "Ljusgrå studio",
        "surface": "a seamless warm light-grey paper studio background",
        "styling": "no props at all, a clean e-commerce look; soft, even studio light with a gentle natural shadow "
                   "under the garment",
        "light": "soft, even studio light",
        "props": False,
    },
}

_EXACT = ("Keep every seam, panel and detail exactly where it is; do not add, remove, fix or invent anything, and do "
          "not make it look newer than in the photo. Plain fabrics stay plain: an even, uniform weave with no swirls, "
          "waves, marbling, mottling, paisley, floral or other tonal pattern - no pattern, print or texture that is "
          "not in the photo. Checks, stripes and plaids keep the same size relative to the garment as in the photo "
          "(count them between two buttons). Keep the colours as in the photo: no brighter or more saturated.")
_FRAME = ("Nothing overlaps the {kind}. The whole {kind} is visible with some space around it, centred, filling most "
          "of the frame. Natural colours, sharp focus, tall portrait format (3:4).")


def reference(product: dict[str, Any], role: str) -> Optional[dict[str, Any]]:
    """The owner's photo an AI photo of this role is made from."""
    return next((p for p in product.get("photos") or [] if p.get("role") == role), None)


def missing(product: dict[str, Any], scene: str) -> list[str]:
    """Roles the product has a photo for but no AI photo in ``scene`` yet."""
    have = {a.get("role") for a in product.get("ai_photos") or [] if a.get("scene") == scene}
    return [r for r in ROLES if reference(product, r) and r not in have]


def build_prompt(product: dict[str, Any], role: str, scene: str) -> str:
    """The prompt for one AI photo, from the scene and the product's ``ai_brief``:

    ``{"kind": "jacket", "closed": "zipped", "front": "...", "back": "...", "label": "...",
    "flaws": {"label": "frayed grey stitching on the inner collar"}}`` - plain English, what the
    photo shows (colours, panels, pockets, prints, exact label text) and the wear that must stay.
    """
    if role not in ROLES:
        raise ValueError(f"role must be one of {', '.join(ROLES)}")
    if scene not in SCENES:
        raise ValueError(f"scene must be one of {', '.join(SCENES)}")
    ref = reference(product, role)
    if ref is None:
        raise ValueError(f"{product['id']} has no {role} photo")
    brief = product.get("ai_brief") or {}
    if not brief.get(role):
        raise ValueError(f"{product['id']}: write ai_brief.{role} first (what the photo shows, in English)")
    kind = brief.get("kind") or "garment"
    sc = SCENES[scene]
    hanging = ref.get("pose") == "hanging"
    flaw = (brief.get("flaws") or {}).get(role)
    keep = f" Keep this wear clearly visible, exactly as in the photo: {flaw}." if flaw else ""
    hanger = (f" Remove the hanger completely: no hanger, hook or clip anywhere, whether wood, metal or plastic. "
              f"Where the hanger crosses the {kind} in the photo, show the {kind} itself (its lining, collar or label) "
              f"instead.") if hanging else ""
    shows = {"front": f"this exact {kind}", "back": f"the back of this exact {kind}",
             "label": f"the brand label inside this exact {kind}"}[role]
    head = (f"Second-hand clothing product photo. The attached photo is the ONLY reference for the garment: it shows "
            f"{shows}{' on a hanger' if hanging else ''}.")
    if role == "front":
        label = f" Inside the neck: {brief['label']}." if brief.get("label") else ""
        body = (f"Create a photorealistic top-down flat-lay photograph of this same {kind} lying flat and neatly "
                f"arranged on {sc['surface']}, front facing up, {brief.get('closed') or 'closed'} as in the photo, "
                f"sleeves laid straight down alongside the body.{hanger}\n\n"
                f"The {kind} must be identical to the reference: {brief['front']}.{label} {_EXACT}{keep}\n\n"
                f"Styling: {sc['styling']}. {_FRAME.format(kind=kind)}")
    elif role == "back":
        body = (f"Create a photorealistic top-down flat-lay photograph of the back of this same {kind} lying face "
                f"down, flat and neatly arranged on {sc['surface']}, sleeves laid straight down alongside the body."
                f"{hanger}\n\nThe back must be identical to the reference: {brief['back']}. {_EXACT}{keep}\n\n"
                f"Styling: {sc['styling']}. {_FRAME.format(kind=kind)}")
    else:
        body = (f"Create a photorealistic close-up detail photograph, seen from straight above, of the same label and "
                f"the collar around it, with the {kind} lying open on {sc['surface']}; only a little of the surface "
                f"shows at the edges.{hanger}\n\nThe label must be identical to the reference: {brief['label']}. Copy "
                "the label's text letter for letter as it appears in the photo; where small print is not legible in "
                "the photo, keep it just as soft - never write new text. Keep the fabric, stitching and everything "
                f"around the label exactly as in the photo.{keep}\n\n"
                f"Light: {sc['light']}. Sharp focus on the label, natural colours, tall portrait format (3:4). "
                "No hands, no props.")
    return f"{head} {body}"


def _box(a: np.ndarray, r: int) -> np.ndarray:
    """Mean over a (2r+1) x (2r+1) window, edges repeated."""
    p = np.pad(a, ((r, r), (r, r)) + ((0, 0),) * (a.ndim - 2), mode="edge")
    c = np.zeros((p.shape[0] + 1, p.shape[1] + 1) + p.shape[2:])
    c[1:, 1:] = p.cumsum(0).cumsum(1)
    k = 2 * r + 1
    return (c[k:, k:] - c[:-k, k:] - c[k:, :-k] + c[:-k, :-k]) / (k * k)


def smooth_plain(im: Image.Image, alpha: Optional[np.ndarray] = None, radius: int = 4, eps: float = 12.0,
                 grain: float = 2.5, seed: int = 7) -> Image.Image:
    """Take out the faint swirly texture image models invent on plain fabric (oxford, chambray, poplin).

    It only shows when you zoom in, but there it reads as a paisley or jacquard weave the garment
    does not have. A guided (edge-preserving) filter evens out low-contrast texture and keeps what
    has real contrast - seams, stitching, buttons, pockets, logos and the shading of folds. Only the
    garment is touched (``alpha``; by default the largest object the segmentation model finds, so
    the floor and the decor keep their texture), and a fine, even grain goes back on so the cloth
    still looks like cloth. For plain garments only: it would also soften a fine check or print.
    """
    rgb = np.asarray(im.convert("RGB"), dtype=np.float64)
    if alpha is None:
        from scipy import ndimage as ndi

        from . import photos as ph

        alpha = ph.garment_alpha(im)
        lab, n = ndi.label(alpha > 0.5)
        if n:
            biggest = np.argmax(ndi.sum(alpha > 0.5, lab, index=np.arange(1, n + 1))) + 1
            alpha = alpha * ndi.binary_dilation(lab == biggest, iterations=3)
    mean = _box(rgb, radius)
    var = _box(rgb * rgb, radius) - mean * mean
    a = var / (var + eps * eps)
    out = _box(a, radius) * rgb + _box(mean - a * mean, radius)
    if grain:
        out += np.random.default_rng(seed).normal(0.0, grain, rgb.shape[:2])[..., None]
    w = np.clip(alpha, 0.0, 1.0)[..., None]
    return Image.fromarray(np.clip(w * out + (1 - w) * rgb, 0, 255).round().astype(np.uint8))
