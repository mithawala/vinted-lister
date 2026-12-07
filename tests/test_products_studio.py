import json
import threading
import urllib.error
import urllib.request

import pytest

from vinted import pricing, products, studio
from vinted.resolve import match_option


def _product(**kw):
    p = {
        "id": "01-jacka",
        "photos": [
            {"file": "originals/01-a.jpg", "role": "front", "variants": ["studio", "oak"]},
            {"file": "originals/02-b.jpg", "role": "back", "variants": ["studio"]},
            {"file": "originals/03-c.jpg", "role": "label"},
        ],
        "details": [{"photo": "originals/01-a.jpg", "box": [0, 0, 1, 1], "file": "details/01.jpg", "label": "fläck"}],
        "style": "oak",
        "excluded": [],
        "order": None,
    }
    p.update(kw)
    return p


def test_unedited_photo_is_in_by_default_but_the_owner_may_leave_it_out(monkeypatch):
    monkeypatch.setattr(products, "settings", lambda: {"default_style": "studio"})
    assert {s["key"]: s["included"] for s in products.resolve_slots(_product())}["unedited:01-a"]
    slots = products.resolve_slots(_product(excluded=["unedited:01-a"]))
    assert not [s for s in slots if s["key"] == "unedited:01-a"][0]["included"]


def test_style_falls_back_per_photo_and_flags_ai(monkeypatch):
    monkeypatch.setattr(products, "settings", lambda: {"default_style": "studio"})
    slots = {s["key"]: s for s in products.resolve_slots(_product())}
    assert slots["photo:01-a"]["ai"] and slots["photo:01-a"]["style"] == "oak"
    assert slots["photo:02-b"]["style"] == "studio" and not slots["photo:02-b"]["ai"]
    assert slots["photo:03-c"]["kind"] == "original"  # labels are never cut out
    assert slots["detail:1"]["kind"] == "detail"


def test_custom_order_is_kept(monkeypatch):
    monkeypatch.setattr(products, "settings", lambda: {"default_style": "studio"})
    order = ["detail:1", "photo:02-b"]
    keys = [s["key"] for s in products.resolve_slots(_product(order=order))]
    assert keys[:2] == order


def _ai_product(**kw):
    p = _product(style="ai-concrete", ai_photos=[
        {"file": f"ai/ai-concrete/{role}.jpg", "scene": "ai-concrete", "role": role, "source": src}
        for role, src in (("front", "originals/01-a.jpg"), ("back", "originals/02-b.jpg"), ("label", "originals/03-c.jpg"))])
    p.update(kw)
    return p


def test_ai_scene_puts_ai_photos_first_and_keeps_one_real_photo(monkeypatch):
    monkeypatch.setattr(products, "settings", lambda: {"default_style": "studio"})
    slots = products.resolve_slots(_ai_product())
    assert [s["key"] for s in slots if s["included"]] == ["ai:front", "ai:back", "ai:label", "detail:1", "photo:01-a"]
    real = {s["key"]: s for s in slots if s["kind"] == "original"}
    assert real["photo:01-a"]["included"] and not real["photo:02-b"]["included"]
    assert slots[0]["original"] == "variants/01-a/original.jpg"  # compared with the owner's own photo
    on = [s["key"] for s in products.resolve_slots(_ai_product(included=["photo:03-c"], excluded=["ai:back"])) if s["included"]]
    assert "photo:03-c" in on and "ai:back" not in on and "photo:01-a" in on
    assert products.resolve_slots(_product(style="ai-oak"))[0]["kind"] == "styled"  # nothing made in that scene yet
    extra = _ai_product()
    extra["photos"].append({"file": "originals/04-d.jpg", "role": "detail"})
    on = [s["key"] for s in products.resolve_slots(extra) if s["included"]]
    assert "photo:04-d" in on and "photo:02-b" not in on  # own close-ups no AI photo replaces stay in


def test_owner_picks_any_photos_in_any_order(monkeypatch):
    monkeypatch.setattr(products, "settings", lambda: {"default_style": "studio"})
    p = _ai_product(excluded=["unedited:01-a"])  # a choice made for the studio photos
    products.choose_photos(p, on=["photo:02-b", "ai:front"],
                           off=["photo:01-a", "ai:back", "ai:label", "detail:1", "photo:03-c"])
    assert [s["key"] for s in products.resolve_slots(p) if s["included"]] == ["photo:02-b", "ai:front"]
    assert "unedited:01-a" in p["excluded"]
    with pytest.raises(ValueError):
        products.choose_photos(p, on=["ai:front", "ai:front"], off=[])
    with pytest.raises(ValueError):
        products.choose_photos(p, on=["photo:gone"], off=[])


def test_description_says_photos_are_ai_and_decor_is_not_included(monkeypatch):
    from vinted import lister

    monkeypatch.setattr(products, "settings", lambda: {"default_style": "studio"})
    p = _ai_product(listing={"description": "Fin jacka."})
    text = lister.compose_description(p, products.resolve_slots(p))
    assert lister.AI_NOTE in text and lister.PROPS_NOTE in text and lister.PHOTO_NOTE not in text
    assert lister.UNEDITED_NOTE in text
    p["excluded"] = ["photo:01-a"]  # the owner took the unedited photo out: the text must not claim it
    assert lister.UNEDITED_NOTE not in lister.compose_description(p, products.resolve_slots(p))
    assert lister.ai_flag(products.resolve_slots(p))
    q = _ai_product(style="ai-studio", listing={"description": "Fin jacka."},
                    ai_photos=[{"file": "ai/ai-studio/front.jpg", "scene": "ai-studio", "role": "front"}])
    text = lister.compose_description(q, products.resolve_slots(q))
    assert lister.AI_NOTE in text and lister.PROPS_NOTE not in text


def test_owner_can_turn_off_the_ai_marking(monkeypatch):
    from vinted import lister

    monkeypatch.setattr(products, "settings",
                        lambda: {"default_style": "studio", "photo_note": False, "ai_flag": False})
    p = _ai_product(listing={"description": "Fin jacka."})
    slots = products.resolve_slots(p)
    assert lister.compose_description(p, slots) == "Fin jacka.\n\n" + lister.PROPS_NOTE
    assert not lister.ai_flag(slots)


def _live_product(tmp_path):
    p = _ai_product(id="07-skjorta", status="live", vinted={"item_id": 5},
                    listing={"title": "Skjorta", "description": "Fin.", "price": 200.0})
    for f in ("ai/ai-concrete/front.jpg", "ai/ai-concrete/back.jpg", "ai/ai-concrete/label.jpg", "details/01.jpg",
              "variants/01-a/original.jpg", "variants/02-b/original.jpg", "variants/03-c/original.jpg"):
        (tmp_path / "07-skjorta" / f).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "07-skjorta" / f).write_bytes(b"jpg")
    return p


def test_new_photos_on_a_live_listing_change_nothing_else(tmp_path, monkeypatch):
    import copy

    from vinted import lister
    from vinted.client import VintedClient

    monkeypatch.setattr(products, "PRODUCTS", tmp_path)
    monkeypatch.setattr(products, "settings", lambda: {"default_style": "ai-concrete", "ai_flag": False})
    monkeypatch.setattr(lister, "_log_row", lambda *a, **k: None)
    item = {"id": 5, "title": "Skjorta", "description": "Fin.", "brand_dto": {"title": "Tommy Hilfiger"}, "brand_id": 1,
            "catalog_id": 536, "price": {"amount": "200.0"}, "currency": "SEK", "package_size_id": 1, "color1_id": 9,
            "item_attributes": [{"code": "condition", "ids": [1]}, {"code": "size", "ids": [208]},
                                {"code": "material", "ids": [44]}],
            "photos": [{"id": 1}, {"id": 2}, {"id": 3}]}

    class Vinted:  # Vinted's side: the listing, photo uploads and the edit
        host, currency, put, uploads = "www.vinted.se", "SEK", None, []
        _edit_draft = VintedClient._edit_draft

        def get_item_edit(self, item_id):
            it = copy.deepcopy(item)
            if self.put:
                it["photos"] = [{"id": a["id"]} for a in self.put["assigned_photos"]]
            return it

        def upload_photo(self, path, sid):
            self.uploads.append(sid)
            return {"id": 900 + len(self.uploads)}

        def update_live_item(self, item_id, draft):
            self.put = draft

    c = Vinted()
    p = _live_product(tmp_path)
    lister.update_live_photos(p, client=c)
    as_before, _ = VintedClient._edit_draft(c, dict(item), {})
    rest = lambda d: {k: v for k, v in d.items() if k not in ("assigned_photos", "temp_uuid")}
    assert rest(c.put) == rest(as_before)  # title, text, price, size, condition... sent back unchanged
    assert [a["id"] for a in c.put["assigned_photos"]] == [901, 902, 903, 904, 905]
    assert set(c.uploads) == {c.put["temp_uuid"]}
    assert p["status"] == "published" and p["vinted"]["photo_ids"] == [901, 902, 903, 904, 905]


def test_live_listing_only_takes_new_photos(tmp_path, monkeypatch):
    from vinted import lister
    from vinted.client import VintedError

    monkeypatch.setattr(products, "PRODUCTS", tmp_path)
    monkeypatch.setattr(products, "settings", lambda: {"default_style": "ai-concrete"})
    p = _live_product(tmp_path)
    with pytest.raises(ValueError):
        studio.apply_edit(p, {"listing": {"title": "Ny titel"}})
    studio.apply_edit(p, {"pick": {"on": ["ai:back", "ai:front"], "off": ["ai:label"]}})
    assert [s["key"] for s in products.resolve_slots(p) if s["included"]][:2] == ["ai:back", "ai:front"]
    for action in (lister.upload_product, lister.price_product, lister.publish_product):
        with pytest.raises(VintedError):  # never a second listing or a new price
            action(p, client=object())


def test_ai_photo_import_is_tagged_and_replaces_the_old_one(tmp_path, monkeypatch):
    from PIL import Image

    monkeypatch.setattr(products, "PRODUCTS", tmp_path)
    monkeypatch.setattr(products, "settings", lambda: {"default_style": "ai-oak"})
    (tmp_path / "01-jacka").mkdir()
    Image.new("RGB", (30, 40), "navy").save(tmp_path / "gen.png")
    p = _product(status="draft", style=None)
    products.add_ai_photo(p, "front", "ai-oak", tmp_path / "gen.png")
    products.add_ai_photo(p, "front", "ai-oak", tmp_path / "gen.png")
    saved = products.load("01")
    assert [a["file"] for a in saved["ai_photos"]] == ["ai/ai-oak/front.jpg"]
    assert saved["ai_photos"][0]["source"] == "originals/01-a.jpg" and saved["dirty"]
    assert b"trainedAlgorithmicMedia" in (tmp_path / "01-jacka" / "ai" / "ai-oak" / "front.jpg").read_bytes()


def test_one_look_for_all_skips_published_and_marks_changed_drafts(tmp_path, monkeypatch):
    monkeypatch.setattr(products, "PRODUCTS", tmp_path)
    monkeypatch.setattr(products, "SETTINGS", tmp_path / "settings.json")
    for pid, status, style in (("01-a", "review", "oak"), ("02-b", "draft", None), ("03-c", "published", "oak")):
        (tmp_path / pid).mkdir()
        (tmp_path / pid / "product.json").write_text(
            json.dumps({"id": pid, "status": status, "style": style, "photos": [], "listing": {}}), encoding="utf-8")
    assert studio.apply_look("ai-oak") == 2
    assert products.settings()["default_style"] == "ai-oak"
    a, b, c = (products.load(x) for x in ("01", "02", "03"))
    assert a["style"] is None and b["dirty"] and c["style"] == "oak"
    with pytest.raises(ValueError):
        studio.apply_look("nope")


def test_ai_prompt_carries_the_brief_the_wear_and_the_hanger():
    from vinted import aiphotos

    p = _product(ai_brief={"kind": "jacket", "closed": "zipped", "front": "black quilted front panels",
                           "label": 'a navy label reading "HOLEBROOK"', "flaws": {"label": "frayed grey stitching"}})
    p["photos"][2]["pose"] = "hanging"
    text = aiphotos.build_prompt(p, "label", "ai-oak")
    assert '"HOLEBROOK"' in text and "frayed grey stitching" in text and "Remove the hanger" in text and "oak" in text
    assert "Remove the hanger" not in aiphotos.build_prompt(p, "front", "ai-oak")
    with pytest.raises(ValueError):
        aiphotos.build_prompt(p, "back", "ai-oak")  # no brief for the back yet


def test_price_strategies(monkeypatch):
    monkeypatch.setenv("VINTED_PRICE_ROUND", "10")
    band = {"min": 180, "mid": 263, "max": 410}
    assert pricing.pick_price(band, "recommended") == 260
    assert pricing.pick_price(band, "premium") == 410
    assert pricing.pick_price(band, "quick") == 180


def test_shirt_brand_rules_do_not_price_jackets():
    assert pricing.rule_price("Ralph Lauren", "Herr > Kläder > Toppar och t-shirtar > Skjortor > Enfärgade") == 300
    assert pricing.rule_price("Ralph Lauren", "Herr > Kläder > Ytterkläder > Jackor") is None


def test_size_labels_match_vinted_size_titles():
    opts = [{"id": 1, "title": "XS / 34 / 6"}, {"id": 2, "title": "M / 38 / 10"},
            {"id": 3, "title": "XL / 42 / 14"}, {"id": 4, "title": "XXL / 44 / 16"}]
    assert match_option("M", opts) == 2
    assert match_option("38", opts) == 2
    assert match_option("XL", opts) == 3


@pytest.fixture()
def server(tmp_path, monkeypatch):
    monkeypatch.setattr(products, "PRODUCTS", tmp_path)
    d = tmp_path / "01-jacka"
    d.mkdir()
    (d / "product.json").write_text(json.dumps({"id": "01-jacka", "photos": [], "listing": {}}), encoding="utf-8")
    (tmp_path / "secret.txt").write_text("nope", encoding="utf-8")
    srv = studio.StudioServer(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()
    srv.server_close()


def _call(srv, method, path, headers=None, body=b"{}"):
    port = srv.server_address[1]
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method,
                                 data=body if method != "GET" else None, headers=headers or {})
    try:
        with urllib.request.urlopen(req) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


def test_studio_rejects_changes_without_token(server):
    assert _call(server, "PUT", "/api/products/01-jacka", {"Content-Type": "application/json"}) == 403
    ok = {"Content-Type": "application/json", "X-Studio-Token": server.token}
    assert _call(server, "PUT", "/api/products/01-jacka", ok, json.dumps({"style": "studio"}).encode()) == 200


def test_studio_blocks_foreign_host_and_path_traversal(server):
    assert _call(server, "GET", "/api/state", {"Host": "evil.example"}) == 403
    assert _call(server, "GET", "/media/01-jacka/%2e%2e/secret.txt") == 404


def test_market_band_only_counts_listings_naming_the_brand():
    from vinted.lister import market_band

    class Fake:
        currency = "SEK"

        def search_items(self, text, catalog_id=None, per_page=48):
            coats = [{"title": f"Savvy Citizen rock {i}", "price": {"amount": str(p)}} for i, p in enumerate((150, 200, 250))]
            coats.append({"title": "Ullkappa", "price": {"amount": "300"},
                          "item_box": {"accessibility_label": "Ullkappa, varumärke: Savvy Citizen, skick: Bra"}})
            skirts = [{"title": "Kort rock (kjol)", "price": {"amount": "20"}}] * 10
            return coats + skirts

    band = market_band(Fake(), {"brand": "Savvy Citizen", "catalog_id": 2533})
    assert band["source"] == "active" and band["count"] == 4 and band["min"] >= 150


def test_remote_login_endpoints(server, monkeypatch):
    import vinted.auth

    events = []

    class FakeLogin:
        def __init__(self, remote=False, viewport=(400, 760), domain=None):
            self.status, self.frame, self.focus_password = "waiting", b"\xff\xd8jpeg", False
            self.stop = threading.Event()

        def want_frame(self):
            pass

        def send(self, ev):
            events.append(ev)

        def cancel(self):
            self.stop.set()

        def run(self, timeout_s=600):
            self.stop.wait(5)
            self.status = "cancelled"
            raise vinted.auth.LoginCancelled("cancelled")

    monkeypatch.setattr(vinted.auth, "LoginSession", FakeLogin)
    ok = {"Content-Type": "application/json", "X-Studio-Token": server.token}
    assert _call(server, "POST", "/api/login", {"Content-Type": "application/json"}) == 403
    assert _call(server, "POST", "/api/login", ok, json.dumps({"viewport": [390, 600]}).encode()) == 200
    assert _call(server, "POST", "/api/login/input", ok, json.dumps({"type": "click", "x": 0.5, "y": 0.25}).encode()) == 200
    assert events == [{"type": "click", "x": 0.5, "y": 0.25}]
    assert _call(server, "POST", "/api/login/input", ok, json.dumps({"type": "eval", "js": "x"}).encode()) == 400
    assert _call(server, "GET", f"/api/login/frame?t={server.token}") == 200
    assert _call(server, "GET", "/api/login/frame?t=wrong") == 403
    assert _call(server, "POST", "/api/login/cancel", ok) == 200
