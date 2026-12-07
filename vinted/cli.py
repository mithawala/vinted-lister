"""`vinted` command-line interface.

Usable by a human and by an AI agent (which reads
.github/skills/vinted-lister/SKILL.md and drives these subcommands).

Run:  vinted <command> ...   (after `pip install -e .`)
  or: python -m vinted <command> ...
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

from .client import VintedClient, VintedError, jwt_claims
from .config import load_env, update_env
from .lister import create_listing
from .resolve import Resolver

ROOT = Path(__file__).resolve().parent.parent
PREVIEW = ROOT / ".preview"


# --------------------------------------------------------------------------- helpers
def _client() -> VintedClient:
    c = VintedClient()
    if not c.logged_in:
        sys.exit("Not logged in to Vinted. Run `vinted login` (opens a browser window once).")
    return c


def _refs(values: list[str], statuses: tuple[str, ...] | None = None) -> list[dict]:
    from . import products

    if values == ["all"]:
        items = products.all_products()
        return [p for p in items if statuses is None or p.get("status") in statuses]
    return [products.load(v) for v in values]


# --------------------------------------------------------------------------- account
def cmd_whoami(_a) -> None:
    c = _client()
    try:
        u = c.current_user()
    except VintedError as e:
        sys.exit(f"not authenticated: {e}\nRun `vinted login`.")
    print(f"Logged in as {u.get('login')} (id {u.get('id')}, {u.get('country_code') or c.domain})")


def cmd_login(a) -> None:
    from .auth import login

    values = login(domain=a.domain, timeout_s=a.timeout)
    print(f"Saved a Vinted session for user {values.get('VINTED_USER_ID') or '?'} to .env")
    cmd_whoami(None)


def _read_clipboard() -> str:
    cmds = [["pbpaste"], ["wl-paste"], ["xclip", "-selection", "clipboard", "-o"]]
    if sys.platform == "win32":
        cmds.insert(0, ["powershell", "-NoProfile", "-Command", "Get-Clipboard -Raw"])
    for cmd in cmds:
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
            if out.returncode == 0 and out.stdout.strip():
                return out.stdout
        except (FileNotFoundError, subprocess.SubprocessError):
            continue
    return ""


def cmd_auth_import(a) -> None:
    raw = a.curl
    if a.file:
        raw = Path(a.file).read_text(encoding="utf-8")
    if not raw.strip():
        raw = _read_clipboard()
        if raw.strip():
            print("Read 'Copy as cURL' from your clipboard.")
    if not raw.strip():
        print("Paste the DevTools 'Copy as cURL' of a vinted /api/v2 request, then press Ctrl-D (Ctrl-Z Enter on Windows):")
        raw = sys.stdin.read()

    def header(name: str) -> str:
        # handles -H 'name: v', -H "name: v", Chrome's -H $'name: v' and cmd/PowerShell ^" quoting
        m = re.search(rf"-H\s+\^?\$?(['\"])\s*{name}:\s*(.*?)\^?\1", raw, re.I | re.S)
        return m.group(2).strip() if m else ""

    cookie_blob = header("cookie")
    if not cookie_blob:
        m = re.search(r"(?:-b|--cookie)\s+\^?\$?(['\"])(.*?)\^?\1", raw, re.S)
        cookie_blob = m.group(2) if m else ""
    cookies = dict(re.findall(r"(\w[\w\-.]*)=([^;]+?)(?:;|$)", cookie_blob))

    values = {}
    for ck, env_key in [
        ("access_token_web", "VINTED_ACCESS_TOKEN_WEB"),
        ("refresh_token_web", "VINTED_REFRESH_TOKEN_WEB"),
        ("_vinted_fr_session", "VINTED_COOKIE_VINTED_SESSION"),
        ("datadome", "VINTED_COOKIE_DATADOME"),
        ("anon_id", "VINTED_COOKIE_ANON_ID"),
    ]:
        if cookies.get(ck):
            values[env_key] = cookies[ck].strip()
    if header("x-csrf-token"):
        values["VINTED_CSRF_TOKEN"] = header("x-csrf-token")
    if header("x-anon-id") or cookies.get("anon_id"):
        values["VINTED_ANON_ID"] = header("x-anon-id") or cookies.get("anon_id", "").strip()
    sub = jwt_claims(values.get("VINTED_ACCESS_TOKEN_WEB")).get("sub")
    if sub:
        values["VINTED_USER_ID"] = str(sub)

    if not values:
        sys.exit("Could not find tokens in that cURL. Make sure it is a /api/v2 request.")
    update_env(values)
    print(f"Wrote {len(values)} value(s) to .env: {', '.join(sorted(values))}")
    print("Verifying...")
    cmd_whoami(None)


# --------------------------------------------------------------------------- lookups
def cmd_catalogs(a) -> None:
    for cid, path in Resolver(VintedClient()).search_catalogs(a.keyword):
        print(f"{cid}\t{path}")


def cmd_brands(a) -> None:
    c = _client()
    for b in c.upload_brands(a.keyword, a.catalog)[: a.limit]:
        print(f"{b.get('id')}\t{b.get('title')}\t({b.get('item_count', '?')} items)")


def cmd_colors(_a) -> None:
    rv = Resolver(_client())
    seen = set()
    for name, cid in sorted(rv.colors().items(), key=lambda kv: kv[1]):
        if cid not in seen:
            seen.add(cid)
            print(f"{cid}\t{name}")


def cmd_sizes(a) -> None:
    c = _client()
    if a.catalog:
        for o in Resolver(c).size_options(a.catalog):
            print(f"{o['id']}\t{o['title']}")
        return
    r = c.get(f"{c.base}/size_groups", timeout=30)
    for g in r.json().get("size_groups", []):
        if a.group is None or g.get("id") == a.group:
            print(f"# group {g.get('id')} — {g.get('caption')}")
            for s in g.get("sizes", []):
                print(f"{s.get('id')}\t{s.get('title')}")
            if a.group is not None:
                break


def cmd_attributes(a) -> None:
    rv = Resolver(_client())
    for code, options in rv.attributes(a.catalog).items():
        print(f"# {code} ({len(options)} options)")
        for o in options[: a.limit]:
            print(f"  {o['id']}\t{o['title']}")
    print("# package sizes")
    for s in rv.c.package_sizes(a.catalog):
        print(f"  {s.get('id')}\t{s.get('title')}\t{json.dumps({k: v for k, v in s.items() if k not in ('id', 'title')}, ensure_ascii=False)[:120]}")


def cmd_conditions(_a) -> None:
    print("6\tNew with tags / Ny med prislapp")
    print("1\tNew without tags / Ny utan prislapp")
    print("2\tVery good / Mycket bra")
    print("3\tGood / Bra")
    print("4\tSatisfactory / Tillfredsställande")


# --------------------------------------------------------------------------- product flow
def cmd_intake(a) -> None:
    from . import products

    copied = products.intake_files(a.files) if a.files else products.intake_chat(since_hours=a.hours)
    if copied:
        print(f"Copied {len(copied)} photo(s) into inbox/:")
        for f in copied:
            print(f"  {f.name}")
    files = products.inbox_files()
    print(f"inbox/ has {len(files)} photo(s)")
    for i, f in enumerate(files, 1):
        print(f"  {i}\t{f.name}")


def cmd_sheet(a) -> None:
    from . import products

    files = [Path(f) for f in a.files] if a.files else products.inbox_files()
    if not files:
        sys.exit("no photos")
    for s in products.inbox_sheets(files, PREVIEW, per_sheet=a.per_sheet):
        print(s)


def cmd_new(a) -> None:
    from . import products

    initial = None
    if a.file or a.json:  # parse first so a typo never leaves a half-made product
        initial = json.loads(Path(a.file).read_text(encoding="utf-8") if a.file else a.json)
    files = []
    inbox = products.inbox_files()
    for f in a.photo:
        p = Path(f)
        if not p.exists() and f.lstrip("#").isdigit():  # "#3" = third photo in `vinted intake` order
            p = inbox[int(f.lstrip("#")) - 1]
        elif not p.exists() and (products.INBOX / f).exists():
            p = products.INBOX / f
        files.append(p)
    roles = [r.strip() for r in a.roles.split(",")] if a.roles else None
    poses = [r.strip() for r in a.poses.split(",")] if a.poses else None
    product = products.new_product(files, a.slug, roles=roles, poses=poses, move_sources=not a.keep)
    if initial:
        products.update(product, initial)
        products.save(product)
    print(product["id"])


def cmd_set(a) -> None:
    from . import products

    product = products.load(a.product)
    changes = json.loads(Path(a.file).read_text(encoding="utf-8")) if a.file else json.loads(a.json)
    products.update(product, changes)
    products.save(product)
    print(f"updated {product['id']}")


def cmd_photos(a) -> None:
    from . import products

    for product in _refs(a.products):
        products.process(product, force=a.force)
        bad = [p for p in product["photos"] if p.get("role") in products.CUTOUT_ROLES and not p.get("cutout_ok")]
        print(f"{product['id']}: {len(product['photos'])} photo(s), {len(product.get('details') or [])} close-up(s)"
              + (f"; no cut-out for {[(Path(p['file']).name, (p.get('mask') or {}).get('reason')) for p in bad]}" if bad else ""))
        print(f"  sheet: {products.folder(product) / 'qa' / 'sheet.jpg'}")


def _ai_scene(scene) -> str:
    from . import aiphotos, products

    scene = scene or products.settings()["default_style"]
    if scene not in aiphotos.SCENES:
        sys.exit(f"no AI scene chosen (studio look is {scene!r}); pass --scene, one of: {', '.join(aiphotos.SCENES)}")
    return scene


def cmd_ai_status(a) -> None:
    from . import aiphotos, products

    scene = _ai_scene(a.scene)
    print(f"scene: {scene} ({aiphotos.SCENES[scene]['label']})")
    for p in products.all_products():
        if p.get("status") == "published":
            continue
        have = products.ai_set(p, scene)
        cells = " ".join(f"{r}:{'ok' if r in have else '--'}" for r in aiphotos.ROLES if aiphotos.reference(p, r))
        print(f"  {p['id']:34} {cells}{'' if p.get('ai_brief') else '   (no ai_brief yet)'}")


def cmd_ai_prompt(a) -> None:
    from . import aiphotos, products

    p = products.load(a.product)
    scene = _ai_scene(a.scene)
    prompt = aiphotos.build_prompt(p, a.role, scene)
    ref = aiphotos.reference(p, a.role)
    variant = products.folder(p) / "variants" / Path(ref["file"]).stem / "original.jpg"
    print(f"reference: {variant if variant.exists() else products.folder(p) / ref['file']}")
    print(prompt)


def cmd_ai_import(a) -> None:
    from . import products

    p = products.load(a.product)
    entry = products.add_ai_photo(p, a.role, _ai_scene(a.scene), a.file, plain=a.plain)
    print(f"{p['id']}: {entry['file']}{'  (plain fabric smoothed)' if a.plain else ''}")


def cmd_show(a) -> None:
    from . import lister, products

    p = products.load(a.product)
    L = p["listing"]
    print(f"{p['id']}  [{p['status']}{' *changed*' if p.get('dirty') else ''}]")
    for k in ("title", "brand", "brand_id", "category", "catalog_id", "category_path", "size", "size_id", "condition",
              "colors", "color_ids", "materials", "material_ids", "package_size_id", "price", "price_band"):
        print(f"  {k:16} {L.get(k)}")
    print("  photos:")
    for s in products.resolve_slots(p):
        print(f"    {'+' if s['included'] else '-'} {s['key']:28} {s['file']}{'  (AI backdrop)' if s['ai'] else ''}")
    print("  description as posted:")
    for line in lister.compose_description(p).splitlines():
        print(f"    {line}")
    if p.get("vinted"):
        print(f"  vinted: {p['vinted']}")


def cmd_list(_a) -> None:
    from . import products

    for p in products.all_products():
        L = p["listing"]
        price = f"{L.get('price')} kr" if L.get("price") else "-"
        print(f"{p['id']:34} {p['status']:10} {price:>8}  {(L.get('title') or '')[:50]}")


def cmd_price(a) -> None:
    from . import lister

    c = _client()
    for product in _refs(a.refs, ("review", "draft")):
        try:
            lister.price_product(product, client=c, force=a.force)
        except (VintedError, FileNotFoundError) as e:
            print(f"{product['id']}: FAILED {e}")
            continue
        L = product["listing"]
        b = L.get("price_band") or {}
        src = "active listings" if b.get("source") == "active" else "Vinted"
        print(f"{product['id']}: price {L.get('price')} kr ({src} {b.get('min')}–{b.get('max')}, mid {b.get('mid')}); "
              f"{len(L.get('similar_sold') or [])} similar sold")


def cmd_upload(a) -> None:
    from . import lister

    c = _client()
    for product in _refs(a.products, ("review",) if a.products == ["all"] else None):
        try:
            lister.upload_product(product, publish=a.publish, client=c)
        except VintedError as e:
            print(f"{product['id']}: FAILED {e}")
            continue
        V = product["vinted"]
        print(f"{product['id']}: {product['status']} -> {V.get('url') or V.get('edit_url')} ({product['listing'].get('price')} kr)")


def cmd_publish(a) -> None:
    from . import lister, products

    c = _client()
    for ref in a.refs:
        if ref.isdigit() and len(ref) > 4:  # a raw Vinted draft id
            res = c.publish_draft(int(ref))
            item = res.get("item") or res.get("draft") or {}
            print(f"published {ref} -> https://{c.host}/items/{item.get('id') or ref}")
            continue
        for product in _refs([ref], ("draft", "review") if ref == "all" else None):
            if ref == "all" and product["status"] != "draft":
                continue
            try:
                lister.publish_product(product, client=c)
            except VintedError as e:
                print(f"{product['id']}: FAILED {e}")
                continue
            print(f"{product['id']}: published -> {product['vinted'].get('url')}")


def cmd_drafts(_a) -> None:
    c = _client()
    for it in c.all_my_ads():
        if it.get("is_draft"):
            print(f"{it.get('id')}\t{_ad_price(it):.0f} kr\t{(it.get('title') or '')[:60]}")


def cmd_import_live(a) -> None:
    from . import lister

    c = _client()
    for ref in a.items:
        m = re.search(r"(?:items/)?(\d{6,})", ref)
        if not m:
            print(f"{ref}: not a Vinted item id or link")
            continue
        try:
            p = lister.import_live(int(m.group(1)), client=c)
        except VintedError as e:
            print(f"{ref}: FAILED {e}")
            continue
        print(f"{p['id']}: {len(p['photos'])} photo(s) from {p['vinted']['url']}")


def cmd_update_live(a) -> None:
    from . import lister, products

    c = _client()
    if a.products == ["all"]:  # waiting for new photos, or edited in the studio
        todo = [p for p in products.all_products()
                if products.on_vinted(p) and (p.get("status") == "live" or p.get("dirty"))]
    else:
        todo = _refs(a.products)
    for product in todo:
        try:
            lister.update_live(product, client=c)
        except (VintedError, FileNotFoundError) as e:
            print(f"{product['id']}: FAILED {e}")
            continue
        print(f"{product['id']}: updated -> {product['vinted'].get('url')}")


def cmd_sync_live(a) -> None:
    from . import lister, products

    c = _client()
    todo = [p for p in products.all_products() if products.on_vinted(p)] if a.products == ["all"] else _refs(a.products)
    for product in todo:
        try:
            lister.sync_live(product, client=c)
        except VintedError as e:
            print(f"{product['id']}: FAILED {e}")
            continue
        pending = products.pending_changes(product)
        print(f"{product['id']}: {product['status']}{' - not sent yet: ' + ', '.join(pending) if pending else ''}")


def cmd_delete_draft(a) -> None:
    c = _client()
    c.delete_draft(a.draft_id)
    print(f"deleted draft {a.draft_id}")


def cmd_studio(a) -> None:
    from .studio import serve

    serve(port=a.port, open_browser=a.open, allowed_hosts=a.allow_host)


# --------------------------------------------------------------------------- legacy single draft
def cmd_draft(a) -> None:
    c = _client()
    if a.json:
        spec = json.loads(a.json)
    else:
        rv = Resolver(c)
        cat_id, cat_path = rv.catalog(a.category)
        brand_id, brand_title = rv.brand(a.brand, cat_id) if a.brand else (None, None)
        spec = {
            "files": a.photo,
            "title": a.title,
            "description": a.description or "",
            "catalog_id": cat_id,
            "brand_id": brand_id,
            "brand": brand_title or a.brand,
            "color_ids": [cid for cid in (rv.color_id(x) for x in a.color) if cid],
            "size_id": rv.size_id(a.size, catalog_id=cat_id) if a.size else None,
            "condition_id": rv.condition_id(a.condition) if a.condition else 2,
            "material_ids": rv.material_ids(a.material, cat_id),
            "price": a.price,
            "package_size_id": a.package_size,
            "n": a.n,
            "slug": a.slug,
            "labels": {
                "product": a.product or (a.title or "").split(",")[0][:40],
                "size": a.size or "",
                "condition": a.condition or "Very good",
                "colour": ", ".join(a.color),
            },
        }
        print(f"category -> {cat_id} ({cat_path})")
        if brand_id:
            print(f"brand -> {brand_id} ({brand_title})")

    result = create_listing(spec, client=c, organize=not a.no_move, log=not a.no_log)
    print(f"OK draft {result['draft_id']} | {result['price']} kr | "
          f"{result['photos']} photos" + (f" -> {result['moved_to']}" if result['moved_to'] else ""))
    print(result["edit_url"])


# --------------------------------------------------------------------------- live ads
def _ad_brand(it) -> str:
    b = it.get("brand_title") or it.get("brand")
    return (b.get("title") if isinstance(b, dict) else b) or ""


def _ad_price(it) -> float:
    p = it.get("price")
    if isinstance(p, dict):
        p = p.get("amount")
    try:
        return float(p)
    except (TypeError, ValueError):
        return 0.0


def cmd_ads(a) -> None:
    c = _client()
    for it in c.all_my_ads():
        b, pr = _ad_brand(it), _ad_price(it)
        if a.brand and a.brand.lower() not in b.lower():
            continue
        if a.price is not None and pr != a.price:
            continue
        print(f"{it.get('id')}\t{int(pr)} kr\t{b}\t{(it.get('title') or '')[:48]}")


def cmd_reprice(a) -> None:
    c = _client()
    wanted = [x.strip().lower() for x in a.brand.split(",") if x.strip()]
    targets = []
    for it in c.all_my_ads():
        b, pr = _ad_brand(it), _ad_price(it)
        if pr == a.from_price and any(w in b.lower() for w in wanted):
            targets.append(it)
    print(f"{len(targets)} match(es): brand~'{a.brand}' price={a.from_price} -> {a.to_price}")
    for it in targets:
        print(f"  {it.get('id')}  {_ad_brand(it)}  {int(_ad_price(it))} kr  {(it.get('title') or '')[:40]}")
    if a.dry_run:
        print("dry-run: nothing changed.")
        return
    for it in targets:
        try:
            c.update_price(it["id"], a.to_price)
            print(f"  updated {it['id']} -> {int(a.to_price)} kr")
        except Exception as e:  # noqa: BLE001
            print(f"  FAILED {it['id']}: {e}")


def _item_id(ref: str) -> int:
    m = re.search(r"(\d{5,})", str(ref))
    if not m:
        sys.exit(f"could not parse an item id from: {ref}")
    return int(m.group(1))


def cmd_item(a) -> None:
    c = _client()
    iid = _item_id(a.ref)
    it = c.get_item_edit(iid)
    price = it.get("price")
    price = price.get("amount") if isinstance(price, dict) else price
    print(f"id:          {iid}")
    print(f"title:       {it.get('title')}")
    print(f"price:       {price} {it.get('currency')}")
    print(f"catalog_id:  {it.get('catalog_id')}   brand_id: {it.get('brand_id')}   size_id: {it.get('size_id')}")
    print(f"colors:      {[x for x in (it.get('color1_id'), it.get('color2_id')) if x]}   status_id: {it.get('status_id')}")
    print(f"photos:      {[p.get('id') for p in it.get('photos') or []]}")
    print("description:")
    print(it.get("description", ""))


def cmd_edit(a) -> None:
    c = _client()
    rv = Resolver(c)
    iid = _item_id(a.ref)
    changes: dict = {}
    if a.title is not None:
        changes["title"] = a.title
    if a.description is not None:
        changes["description"] = a.description
    if a.price is not None:
        changes["price"] = a.price
    if a.category:
        cid, path = rv.catalog(a.category)
        changes["catalog_id"] = cid
        print(f"category -> {cid} ({path})")
    if a.brand:
        bid, bt = rv.brand(a.brand, changes.get("catalog_id"))
        changes["brand_id"] = bid
        changes["brand"] = bt or a.brand
    if a.size:
        changes["size_id"] = rv.size_id(a.size, catalog_id=changes.get("catalog_id"))
    if a.condition:
        changes["condition_id"] = rv.condition_id(a.condition)
    if a.color:
        changes["color_ids"] = [x for x in (rv.color_id(v) for v in a.color) if x]
    if a.material:
        changes["material_ids"] = rv.material_ids(a.material, changes.get("catalog_id"))
    if a.package_size is not None:
        changes["package_size_id"] = a.package_size
    if not changes:
        sys.exit("nothing to change; pass --title/--description/--price/--brand/...")
    c.update_item(iid, changes)
    print(f"OK updated {iid}: {', '.join(changes)}")
    print(f"https://{c.host}/items/{iid}/edit")


# --------------------------------------------------------------------------- parser
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="vinted", description="Vinted listing studio + CLI")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("whoami", help="check the saved Vinted session").set_defaults(func=cmd_whoami)
    sp = sub.add_parser("login", help="log in once in a browser window; saves the session to .env")
    sp.add_argument("--domain", help="vinted.<domain> (default: VINTED_DOMAIN or se)")
    sp.add_argument("--timeout", type=int, default=600)
    sp.set_defaults(func=cmd_login)

    # product flow
    sp = sub.add_parser("intake", help="copy chat photos into inbox/ (given files/folders, or new chat images) and list it")
    sp.add_argument("files", nargs="*", help="photo files or folders (e.g. the chat attachments' paths)")
    sp.add_argument("--hours", type=float, help="without files: chat images from the last N hours (default: since last intake)")
    sp.set_defaults(func=cmd_intake)
    sp = sub.add_parser("sheet", help="numbered contact sheets of inbox photos (for grouping)")
    sp.add_argument("files", nargs="*"); sp.add_argument("--per-sheet", type=int, default=15)
    sp.set_defaults(func=cmd_sheet)
    sp = sub.add_parser("new", help="create a product from photos (moves them out of inbox/)")
    sp.add_argument("--slug", required=True, help="short name, e.g. 'rab-dunjacka-m'")
    sp.add_argument("--photo", action="append", required=True, help="file, inbox file name or N (number from `vinted intake`; repeatable, in order)")
    sp.add_argument("--roles", help="comma list per photo: front,back,side,label,detail,other")
    sp.add_argument("--poses", help="comma list per photo: flat (laid flat) or hanging")
    sp.add_argument("--json", help="initial product.json fields, e.g. {\"listing\": {...}, \"defects\": [...]}")
    sp.add_argument("--file", help="same as --json but read from a file (robust on Windows shells)")
    sp.add_argument("--keep", action="store_true", help="copy instead of moving photos out of inbox/")
    sp.set_defaults(func=cmd_new)
    sp = sub.add_parser("set", help="merge JSON into a product (listing fields, details, defects...)")
    sp.add_argument("product"); sp.add_argument("--json"); sp.add_argument("--file")
    sp.set_defaults(func=cmd_set)
    sp = sub.add_parser("photos", help="make the photo variants for products (or 'all')")
    sp.add_argument("products", nargs="+"); sp.add_argument("--force", action="store_true")
    sp.set_defaults(func=cmd_photos)
    sp = sub.add_parser("ai-status", help="which AI photos (front/back/label) exist in the chosen scene")
    sp.add_argument("--scene", help="default: the look chosen in the studio"); sp.set_defaults(func=cmd_ai_status)
    sp = sub.add_parser("ai-prompt", help="reference photo + prompt for one AI photo")
    sp.add_argument("product"); sp.add_argument("role", choices=["front", "back", "label"])
    sp.add_argument("--scene", help="default: the look chosen in the studio"); sp.set_defaults(func=cmd_ai_prompt)
    sp = sub.add_parser("ai-import", help="add a generated image as the product's AI photo")
    sp.add_argument("product"); sp.add_argument("role", choices=["front", "back", "label"]); sp.add_argument("file")
    sp.add_argument("--plain", action="store_true",
                    help="plain fabric (oxford, chambray...): smooth out texture the model invented on the garment")
    sp.add_argument("--scene", help="default: the look chosen in the studio"); sp.set_defaults(func=cmd_ai_import)
    sp = sub.add_parser("show", help="show a product as it will be listed")
    sp.add_argument("product"); sp.set_defaults(func=cmd_show)
    sub.add_parser("list", help="list products and their status").set_defaults(func=cmd_list)
    sp = sub.add_parser("price", help="Vinted's recommended price for products (ids or 'all')")
    sp.add_argument("refs", nargs="+"); sp.add_argument("--force", action="store_true")
    sp.set_defaults(func=cmd_price)
    sp = sub.add_parser("upload", help="create/update Vinted drafts for products ('all' = all in review)")
    sp.add_argument("products", nargs="+"); sp.add_argument("--publish", action="store_true", help="publish right away")
    sp.set_defaults(func=cmd_upload)
    sp = sub.add_parser("publish", help="publish product drafts ('all' = every draft) or a Vinted draft id")
    sp.add_argument("refs", nargs="+"); sp.set_defaults(func=cmd_publish)
    sp = sub.add_parser("import-live", help="bring published listings into the studio (new photos, edits)")
    sp.add_argument("items", nargs="+", help="item ids or links"); sp.set_defaults(func=cmd_import_live)
    sp = sub.add_parser("update-live", aliases=["live-photos"],
                        help="send new photos and studio edits to listings on Vinted ('all' = every one waiting)")
    sp.add_argument("products", nargs="+"); sp.set_defaults(func=cmd_update_live)
    sp = sub.add_parser("sync-live", help="read listings back from Vinted after editing them there ('all')")
    sp.add_argument("products", nargs="+"); sp.set_defaults(func=cmd_sync_live)
    sub.add_parser("drafts", help="list the drafts on your Vinted account").set_defaults(func=cmd_drafts)
    sp = sub.add_parser("delete-draft", help="delete a draft on Vinted")
    sp.add_argument("draft_id", type=int); sp.set_defaults(func=cmd_delete_draft)
    sp = sub.add_parser("studio", help="local review page for products/")
    sp.add_argument("--port", type=int, default=8765); sp.add_argument("--open", action="store_true")
    sp.add_argument("--allow-host", action="append", default=[], help="extra Host header to accept (e.g. a dev tunnel)")
    sp.set_defaults(func=cmd_studio)

    # lookups
    sp = sub.add_parser("catalogs", help="search categories"); sp.add_argument("keyword"); sp.set_defaults(func=cmd_catalogs)
    sp = sub.add_parser("brands", help="search brands"); sp.add_argument("keyword"); sp.add_argument("--catalog", type=int)
    sp.add_argument("--limit", type=int, default=10); sp.set_defaults(func=cmd_brands)
    sub.add_parser("colors", help="list colours").set_defaults(func=cmd_colors)
    sp = sub.add_parser("sizes", help="list sizes (per category with --catalog)")
    sp.add_argument("--catalog", type=int); sp.add_argument("--group", type=int, default=None)
    sp.set_defaults(func=cmd_sizes)
    sp = sub.add_parser("attributes", help="what a category asks for (sizes, materials, package sizes)")
    sp.add_argument("catalog", type=int); sp.add_argument("--limit", type=int, default=80)
    sp.set_defaults(func=cmd_attributes)
    sub.add_parser("conditions", help="list condition ids").set_defaults(func=cmd_conditions)

    # legacy single draft from loose photos
    sp = sub.add_parser("draft", help="create a draft directly from photos (no studio)")
    sp.add_argument("--photo", action="append", default=[], help="photo file (repeatable)")
    sp.add_argument("--title"); sp.add_argument("--description")
    sp.add_argument("--category", help="catalog id or keyword")
    sp.add_argument("--brand", help="brand id or name")
    sp.add_argument("--size", help="size id or label (e.g. L)")
    sp.add_argument("--condition", help="id or name (default very_good)")
    sp.add_argument("--color", action="append", default=[], help="colour id or name (repeatable)")
    sp.add_argument("--material", action="append", default=[], help="material id or name (repeatable)")
    sp.add_argument("--price", type=float)
    sp.add_argument("--package-size", type=int, default=1)
    sp.add_argument("--product", help="short product label for the log")
    sp.add_argument("--n", type=int, help="product number (for posted/NN-slug + log)")
    sp.add_argument("--slug", help="folder slug under posted/")
    sp.add_argument("--no-move", action="store_true", help="don't move photos to posted/")
    sp.add_argument("--no-log", action="store_true", help="don't append to LISTINGS.md")
    sp.add_argument("--json", help="full JSON spec (overrides flags)")
    sp.set_defaults(func=cmd_draft)

    # live ads
    sp = sub.add_parser("ads", help="list your account's ads (id, price, brand, title)")
    sp.add_argument("--brand", help="filter: brand substring")
    sp.add_argument("--price", type=float, help="filter: exact current price")
    sp.set_defaults(func=cmd_ads)
    sp = sub.add_parser("reprice", help="bulk-change price of matching ads")
    sp.add_argument("--brand", required=True, help="brand substring(s), comma-separated")
    sp.add_argument("--from", dest="from_price", type=float, required=True, help="current price to match")
    sp.add_argument("--to", dest="to_price", type=float, required=True, help="new price")
    sp.add_argument("--dry-run", action="store_true", help="show matches without changing")
    sp.set_defaults(func=cmd_reprice)
    sp = sub.add_parser("item", help="show an item's current data (by id or URL)")
    sp.add_argument("ref", help="item id or vinted URL")
    sp.set_defaults(func=cmd_item)
    sp = sub.add_parser("edit", help="edit any field of a live item (by id or URL)")
    sp.add_argument("ref", help="item id or vinted URL")
    sp.add_argument("--title"); sp.add_argument("--description"); sp.add_argument("--price", type=float)
    sp.add_argument("--category"); sp.add_argument("--brand"); sp.add_argument("--size"); sp.add_argument("--condition")
    sp.add_argument("--color", action="append", default=[]); sp.add_argument("--material", action="append", default=[])
    sp.add_argument("--package-size", type=int)
    sp.set_defaults(func=cmd_edit)

    ap = sub.add_parser("auth", help="auth helpers")
    asub = ap.add_subparsers(dest="auth_cmd", required=True)
    asub.add_parser("status").set_defaults(func=cmd_whoami)
    ip = asub.add_parser("import", help="parse a DevTools 'Copy as cURL' into .env (alternative to `vinted login`)")
    ip.add_argument("--curl", default=""); ip.add_argument("--file")
    ip.set_defaults(func=cmd_auth_import)
    return p


def main(argv=None) -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    args = build_parser().parse_args(argv)
    try:
        args.func(args)
    except VintedError as e:
        sys.exit(f"Vinted error: {e}")


if __name__ == "__main__":
    main()
