"""Fetch the Vinted catalog tree for VINTED_DOMAIN and build an id -> path lookup.

Saves the raw tree to data/catalogs_<domain>.json and a flat lookup to
data/catalog_lookup_<domain>.json. The lookup is only a display/offline-search
cache; ids are resolved live at listing time. Needs a session (`vinted login`).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from vinted.client import VintedClient  # noqa: E402

DATA = ROOT / "data"


def flatten(nodes: list[dict], parents: list[str], out: dict[str, dict]) -> None:
    for node in nodes:
        cid = node.get("id")
        title = node.get("title", "")
        path = parents + [title]
        out[str(cid)] = {
            "id": cid,
            "title": title,
            "path": " > ".join(p for p in path if p),
            "code": node.get("code"),
        }
        children = node.get("catalogs") or []
        if children:
            flatten(children, path, out)


def main() -> None:
    client = VintedClient()
    r = client.get(f"{client.base}/item_upload/catalogs", timeout=30)
    catalogs = client._json(r, "catalogs").get("catalogs", [])
    DATA.mkdir(exist_ok=True)
    (DATA / f"catalogs_{client.domain}.json").write_text(
        json.dumps(catalogs, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    lookup: dict[str, dict] = {}
    flatten(catalogs, [], lookup)
    (DATA / f"catalog_lookup_{client.domain}.json").write_text(
        json.dumps(lookup, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"Top-level roots: {[c.get('title') for c in catalogs]}")
    print(f"Total categories flattened: {len(lookup)}")


if __name__ == "__main__":
    main()
