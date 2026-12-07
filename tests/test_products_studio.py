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


def test_unedited_whole_garment_photo_cannot_be_excluded(monkeypatch):
    monkeypatch.setattr(products, "settings", lambda: {"default_style": "studio"})
    slots = products.resolve_slots(_product(excluded=["unedited:01-a"]))
    unedited = [s for s in slots if s["key"] == "unedited:01-a"]
    assert unedited and unedited[0]["included"] and unedited[0]["locked"]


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
