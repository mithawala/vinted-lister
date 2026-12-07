"""Pricing for Vinted listings: Vinted's own recommendation by default.

Strategy (``VINTED_PRICE_STRATEGY`` in .env):

* ``recommended`` - the middle of Vinted's recommended band (default)
* ``premium``     - the top of the band
* ``quick``       - the bottom of the band (sells faster)

Prices are rounded to ``VINTED_PRICE_ROUND`` kronor (default 10).

Brand rules (``BRAND_PRICE``) were set by the owner on 2026-06-21 for *shirts*
(Tommy Hilfiger = 200, Polo Sport / Ralph Lauren family = 300), so they only
apply to shirt categories - a Ralph Lauren jacket gets Vinted's price instead.
"""

from __future__ import annotations

import os
from typing import Any, Optional

BRAND_PRICE: dict[str, int] = {
    "Tommy Hilfiger": 200,
    "Polo Sport": 300,
    "Polo Sport Ralph Lauren": 300,
    "Polo Ralph Lauren": 300,
    "Ralph Lauren": 300,
    "Lauren Ralph Lauren": 300,
    "Ralph Lauren Sport": 300,
}
#: Category path keywords the brand rules are meant for.
BRAND_RULE_CATEGORIES = ("skjort", "shirt")

STRATEGIES = {"recommended": "midpoint", "premium": "maximum", "quick": "minimum"}


def strategy() -> str:
    s = (os.environ.get("VINTED_PRICE_STRATEGY") or "").strip().lower()
    if not s:
        from .config import load_env

        s = load_env().get("VINTED_PRICE_STRATEGY", "recommended").strip().lower()
    return s if s in STRATEGIES else "recommended"


def round_step() -> int:
    from .config import load_env

    try:
        return max(1, int(os.environ.get("VINTED_PRICE_ROUND") or load_env().get("VINTED_PRICE_ROUND") or 10))
    except ValueError:
        return 10


def _amount(v: Any) -> Optional[float]:
    if isinstance(v, dict):
        v = v.get("amount")
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def band_from_response(resp: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """{"min", "mid", "max", "currency"} from a Vinted price-suggestion response."""
    ps = (resp or {}).get("price_suggestion") or {}
    lo, mid, hi = _amount(ps.get("minimum")), _amount(ps.get("midpoint")), _amount(ps.get("maximum"))
    if lo is None and mid is None and hi is None:
        return None
    if mid is None and lo is not None and hi is not None:
        mid = (lo + hi) / 2
    currency = ps.get("currency") or (ps.get("midpoint") or ps.get("minimum") or {}).get("currency_code")
    return {"min": lo, "mid": mid, "max": hi, "currency": currency or "SEK"}


def band_from_prices(prices: list[float], currency: str = "SEK") -> Optional[dict[str, Any]]:
    """A price band from comparable active listings (quartiles), for items Vinted has no suggestion for."""
    vals = sorted(float(p) for p in prices if p)
    if len(vals) < 3:
        return None

    def q(f: float) -> float:
        i = (len(vals) - 1) * f
        lo = int(i)
        hi = min(lo + 1, len(vals) - 1)
        return vals[lo] + (vals[hi] - vals[lo]) * (i - lo)

    return {"min": round(q(0.25)), "mid": round(q(0.5)), "max": round(q(0.75)), "currency": currency,
            "source": "active", "count": len(vals)}


def round_price(value: float, step: Optional[int] = None) -> int:
    step = step or round_step()
    return max(step, int(round(value / step)) * step)


def pick_price(band: Optional[dict[str, Any]], how: Optional[str] = None) -> Optional[int]:
    if not band:
        return None
    key = {"midpoint": "mid", "maximum": "max", "minimum": "min"}[STRATEGIES[how or strategy()]]
    value = band.get(key) or band.get("mid") or band.get("max") or band.get("min")
    return round_price(value) if value else None


def rule_price(brand: Optional[str], category_path: Optional[str] = None) -> Optional[int]:
    if not brand or brand not in BRAND_PRICE:
        return None
    if category_path is not None and not any(k in category_path.lower() for k in BRAND_RULE_CATEGORIES):
        return None
    return BRAND_PRICE[brand]


def premium_from_suggestion(suggestion: dict[str, Any]) -> Optional[int]:
    """Return the premium (max) price from a pricing_suggestions response."""
    ps = (suggestion or {}).get("price_suggestion") or {}
    amount = (ps.get("maximum") or ps.get("price") or {}).get("amount")
    try:
        return int(round(float(amount)))
    except (TypeError, ValueError):
        return None


def resolve_price(
    brand: Optional[str],
    suggestion: Optional[dict[str, Any]] = None,
    category_path: Optional[str] = None,
) -> Optional[int]:
    """Brand rule (shirts) first; otherwise Vinted's band per the configured strategy."""
    rule = rule_price(brand, category_path)
    if rule is not None:
        return rule
    if suggestion is not None:
        return pick_price(band_from_response(suggestion))
    return None
