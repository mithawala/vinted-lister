"""Resolve human-friendly names to Vinted IDs (brand, colour, size, condition,
material, category, package size). Everything is looked up live against the
upload form's own endpoints, per category, so new sizes/materials just work.
"""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path
from typing import Any, Optional

from .client import VintedClient

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"

# Confirmed condition ids (dynamic item_attribute "condition").
CONDITION_IDS = {
    "new_with_tags": 6, "ny med prislapp": 6, "nytt med prislapp": 6,
    "new_without_tags": 1, "ny utan prislapp": 1, "nytt utan prislapp": 1,
    "very_good": 2, "mycket bra": 2,
    "good": 3, "bra": 3,
    "satisfactory": 4, "tillfredsstallande": 4, "tillfredsställande": 4,
}

# Fallback when a category's attribute list is unavailable.
MATERIAL_IDS = {"cotton": 44, "bomull": 44}

# English -> Swedish so the agent can pass either language.
MATERIAL_ALIASES = {
    "cotton": "bomull", "wool": "ull", "down": "dun", "leather": "läder", "suede": "mocka",
    "linen": "linne", "silk": "siden", "cashmere": "kashmir", "viscose": "viskos",
    "acrylic": "akryl", "elastane": "elastan", "faux leather": "konstläder", "feathers": "fjädrar",
}

#: package_size names -> Vinted package codes (Liten <=0.5 kg, Mellan <=1 kg, Stor <=2 kg, <=5 kg)
PACKAGE_CODES = {"small": "SMALL", "medium": "MEDIUM", "large": "LARGE", "heavy": "HEAVY_SMALL",
                 "liten": "SMALL", "mellan": "MEDIUM", "stor": "LARGE", "tung": "HEAVY_SMALL"}


def _as_int(v) -> Optional[int]:
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return None


def _norm(text: Any) -> str:
    text = unicodedata.normalize("NFKC", str(text or "")).lower().strip()
    return re.sub(r"\s+", " ", text)


def _tokens(text: Any) -> list[str]:
    return re.findall(r"[a-zåäö0-9]+(?:[.,][0-9]+)?", _norm(text))


def flatten_options(options: Any) -> list[dict[str, Any]]:
    flat: list[dict[str, Any]] = []
    for o in options or []:
        if o.get("options"):
            flat.extend(flatten_options(o["options"]))
        elif o.get("type") != "group" and o.get("id") is not None:
            flat.append({"id": o.get("id"), "title": o.get("title")})
    return flat


def match_option(label: Any, options: list[dict[str, Any]]) -> Optional[int]:
    """Exact title first, then the shortest title containing all label tokens."""
    want = _norm(label)
    if not want:
        return None
    for o in options:
        if _norm(o.get("title")) == want:
            return o["id"]
    toks = set(_tokens(want))
    if not toks:
        return None
    hits = [o for o in options if toks <= set(_tokens(o.get("title")))]
    hits.sort(key=lambda o: len(str(o.get("title") or "")))
    return hits[0]["id"] if hits else None


class Resolver:
    def __init__(self, client: VintedClient) -> None:
        self.c = client
        self._colors: Optional[dict[str, int]] = None
        self._sizes: dict[int, dict[str, int]] = {}
        self._size_titles: Optional[dict[int, str]] = None
        self._attrs: dict[int, dict[str, list[dict[str, Any]]]] = {}
        self._lookup: Optional[dict] = None

    # ----- catalog ---------------------------------------------------------
    @property
    def lookup(self) -> dict:
        """Display-only id -> path cache. Resolution itself is live (the API
        search endpoint); this just labels ids for humans. Picks the cache for
        the client's market (catalog_lookup_<domain>.json) and falls back to the
        bundled SE cache, then to empty. Refresh/localize via tools/fetch_catalogs.py.
        """
        if self._lookup is None:
            domain = getattr(self.c, "domain", "se")
            self._lookup = {}
            for path in (DATA / f"catalog_lookup_{domain}.json", DATA / "catalog_lookup_se.json"):
                if path.exists():
                    self._lookup = json.loads(path.read_text(encoding="utf-8"))
                    break
        return self._lookup

    def catalog_path(self, cid) -> str:
        return self.lookup.get(str(cid), {}).get("path", "?")

    def search_catalogs(self, keyword: str) -> list[tuple[int, str]]:
        r = self.c.get(
            f"{self.c.base}/item_upload/catalogs/search",
            params={"keyword": keyword}, timeout=30,
        )
        ids = r.json().get("catalog_ids", []) if r.status_code == 200 else []
        if ids:
            return [(i, self.catalog_path(i)) for i in ids]
        # offline fallback: the bundled id -> path cache (leaf names first)
        want = _norm(keyword)
        hits = [(int(k), v["path"]) for k, v in self.lookup.items() if want in _norm(v.get("path"))]
        hits.sort(key=lambda h: (want not in _norm(h[1].split(">")[-1]), len(h[1])))
        return hits[:25]

    def catalog(self, value: str, prefer: Optional[str] = "Herr") -> tuple[Optional[int], str]:
        """Category id from an id, a full path ("Herr > ... > Jackor") or a keyword.

        ``prefer`` puts results under that top-level section first (Herr, Dam, Barn...).
        """
        cid = _as_int(value)
        if cid is not None:
            return cid, self.catalog_path(cid)
        if ">" in str(value):
            want = _norm(value).replace(" > ", ">")
            for k, v in self.lookup.items():
                if _norm(v.get("path")).replace(" > ", ">") == want:
                    return int(k), v["path"]
            value = str(value).split(">")[-1].strip()
        hits = self.search_catalogs(value)
        if not hits:
            return None, "?"
        if prefer:
            hits.sort(key=lambda h: (0 if h[1].startswith(prefer) else 1))
        return hits[0]

    # ----- per-category attributes (size, material, ...) -------------------
    def attributes(self, catalog_id: int) -> dict[str, list[dict[str, Any]]]:
        cid = int(catalog_id)
        if cid not in self._attrs:
            table: dict[str, list[dict[str, Any]]] = {}
            try:
                for a in self.c.upload_attributes(cid):
                    conf = a.get("configuration") or {}
                    table[a.get("code")] = flatten_options(conf.get("options"))
            except Exception:  # noqa: BLE001 - fall back to static tables
                table = {}
            self._attrs[cid] = table
        return self._attrs[cid]

    # ----- colours ---------------------------------------------------------
    def colors(self) -> dict[str, int]:
        if self._colors is None:
            self._colors = {}
            for url in (f"{self.c.base}/item_upload/colors", f"{self.c.base}/colors"):
                r = self.c.get(url, timeout=30)
                if r.status_code != 200:
                    continue
                for col in r.json().get("colors", []):
                    cid = col.get("id")
                    for key in (col.get("title"), col.get("code")):
                        if key:
                            self._colors[_norm(key)] = cid
                if self._colors:
                    break
        return self._colors

    def color_id(self, value: str) -> Optional[int]:
        cid = _as_int(value)
        return cid if cid is not None else self.colors().get(_norm(value))

    # ----- sizes -----------------------------------------------------------
    def sizes(self, group: int = 14) -> dict[str, int]:
        if group not in self._sizes:
            r = self.c.get(f"{self.c.base}/size_groups", timeout=30)
            table: dict[str, int] = {}
            for g in (r.json().get("size_groups", []) if r.status_code == 200 else []):
                if g.get("id") == group:
                    for s in g.get("sizes", []):
                        table[str(s.get("title", "")).lower()] = s.get("id")
            self._sizes[group] = table
        return self._sizes[group]

    def size_options(self, catalog_id: int) -> list[dict[str, Any]]:
        return self.attributes(catalog_id).get("size", [])

    def size_title(self, size_id: Any, catalog_id: Optional[int] = None) -> Optional[str]:
        """The label of a size id from any of Vinted's size lists, e.g. 2437 -> "L"."""
        sid = _as_int(size_id)
        if sid is None:
            return None
        if catalog_id:
            hit = next((o["title"] for o in self.size_options(catalog_id) if o["id"] == sid), None)
            if hit:
                return hit
        if self._size_titles is None:
            self._size_titles = {}
            r = self.c.get(f"{self.c.base}/size_groups", timeout=30)
            for g in (r.json().get("size_groups", []) if r.status_code == 200 else []):
                for s in g.get("sizes", []):
                    if s.get("id") is not None:
                        self._size_titles.setdefault(int(s["id"]), str(s.get("title") or ""))
        return self._size_titles.get(sid) or None

    def size_id(self, value: str, group: int = 14, catalog_id: Optional[int] = None) -> Optional[int]:
        if catalog_id:
            hit = match_option(value, self.size_options(catalog_id))
            if hit is not None:
                return hit
        sid = _as_int(value)
        if sid is not None:  # no label matched: a plain number is an id
            return sid
        return self.sizes(group).get(str(value).lower())

    # ----- condition / material -------------------------------------------
    @staticmethod
    def condition_id(value: str) -> Optional[int]:
        cid = _as_int(value)
        return cid if cid is not None else CONDITION_IDS.get(str(value).lower())

    def material_ids(self, values, catalog_id: Optional[int] = None) -> list[int]:
        out: list[int] = []
        options = self.attributes(catalog_id).get("material", []) if catalog_id else []
        for v in values or []:
            mid = _as_int(v)
            if mid is None and options:
                mid = match_option(v, options)
                if mid is None:
                    mid = match_option(MATERIAL_ALIASES.get(_norm(v), v), options)
            if mid is None:
                mid = MATERIAL_IDS.get(str(v).lower())
            if mid is not None and mid not in out:
                out.append(mid)
        return out

    # ----- package size ----------------------------------------------------
    def package_size_id(self, catalog_id: int, size: Optional[str] = None) -> Optional[int]:
        """Package size id for a category: ``size`` = small / medium / large / heavy (default medium).

        Vinted does not say which one fits a garment, so the caller picks it
        (t-shirts small, knits and light jackets medium, coats and winter jackets large).
        """
        try:
            sizes = self.c.package_sizes(catalog_id)
        except Exception:  # noqa: BLE001
            return None
        if not sizes:
            return None
        want = PACKAGE_CODES.get(str(size or "medium").lower(), str(size or "MEDIUM").upper())
        for s in sizes:
            if str(s.get("code", "")).upper() == want:
                return s.get("id")
        return sizes[min(1, len(sizes) - 1)].get("id")

    # ----- brand -----------------------------------------------------------
    def brand(self, value: str, catalog_id: Optional[int] = None) -> tuple[Optional[int], Optional[str]]:
        bid = _as_int(value)
        if bid is not None:
            return bid, None
        try:
            brands = self.c.upload_brands(value, catalog_id)
        except Exception:  # noqa: BLE001
            brands = []
        if not brands:
            return None, None
        exact = next((b for b in brands if _norm(b.get("title")) == _norm(value)), None)
        b = exact or brands[0]
        return b.get("id"), b.get("title")
