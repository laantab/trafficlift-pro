"""Product results: counted links, store orders and one row per product."""
import pytest
from fastapi.testclient import TestClient

import trafficlift_pro as server
from backend import growth_api, product_results

STORE = "https://payhip.com/b/abcde"
PERSON = {"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) Safari/604.1", "Accept-Language": "en-US,en;q=0.9"}


@pytest.fixture
def owner(monkeypatch, tmp_path):
    for name in ("RENDER_SERVICE_ID", "TRAFFICLIFT_HOSTED_VIDEO", "RENDER_EXTERNAL_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TRAFFICLIFT_FREE_VIDEO", "1")
    monkeypatch.setenv("TRAFFICLIFT_VIDEO_DIR", str(tmp_path))
    monkeypatch.setattr(growth_api.studio, "storage", lambda: tmp_path)
    monkeypatch.setattr(product_results, "catalog", lambda: [])       # no saved products unless a test adds them
    client = TestClient(server.app)
    client.post("/api/v1/owner-device/enter")
    with product_results.database() as db:
        client.links = product_results.links_for(db, STORE, "Bedtime Without Battles")
    return client


def order(kind="paid", number="T1", signature="s" * 64, key="abcde"):
    return {"id": number, "email": "buyer@example.com", "currency": "USD", "price": 900, "ip_address": "1.2.3.4",
            "items": [{"product_id": "1", "product_name": "Bedtime Without Battles", "product_key": key,
                       "product_permalink": "https://payhip.com/b/" + key, "quantity": "1"}],
            "date": 1796600000, "type": kind, "signature": signature}


def test_each_channel_gets_one_link_that_counts_people_and_only_goes_to_the_store(owner):
    assert owner.links["x"] == "https://trafficlift-pro.onrender.com/go/bedtime-without-battles-x"
    with product_results.database() as db:
        assert product_results.links_for(db, STORE, "Bedtime Without Battles") == owner.links      # made once
    visitor = TestClient(server.app)                                                               # not the owner
    for _ in range(2):
        reply = visitor.get("/go/bedtime-without-battles-x", headers=PERSON, follow_redirects=False)
        assert reply.status_code == 302 and reply.headers["location"] == STORE
    visitor.get("/go/bedtime-without-battles-x", headers={"User-Agent": "Twitterbot/1.0"}, follow_redirects=False)
    visitor.get("/go/bedtime-without-battles-pinterest", headers=PERSON, follow_redirects=False)
    assert visitor.get("/go/somewhere-else", headers=PERSON, follow_redirects=False).status_code == 404
    product = owner.get("/api/v1/product-results").json()["products"][0]
    assert product["clicks"] == 2 and product["week"] == 2                 # the preview robot and the repeat visit are not counted
    assert {c["channel"]: c["clicks"] for c in product["channels"]}["X"] == 1


def test_a_second_person_counts_and_a_link_checker_without_a_language_does_not(owner):
    visitor = TestClient(server.app)
    other = dict(PERSON, **{"User-Agent": "Mozilla/5.0 (Linux; Android 14) Chrome/131.0 Mobile Safari/537.36"})
    for headers in (PERSON, other, other, {"User-Agent": PERSON["User-Agent"]},
                    dict(PERSON, **{"User-Agent": "meta-externalagent/1.1"})):
        assert visitor.get("/go/bedtime-without-battles-x", headers=headers, follow_redirects=False).status_code == 302
    assert owner.get("/api/v1/product-results").json()["products"][0]["clicks"] == 2
    with product_results.database() as db:
        kept = [row["who"] for row in db.execute("SELECT who FROM link_visitors")]
    assert len(kept) == 2 and all("testclient" not in who and len(who) == 32 for who in kept)       # no address is kept


def test_store_orders_become_sales_without_keeping_the_buyer(owner):
    data = owner.get("/api/v1/product-results").json()
    assert data["orders_connected"] is False and data["products"][0]["sales"] == 0
    hook = data["orders_address"].replace("https://trafficlift-pro.onrender.com", "")
    store = TestClient(server.app)
    assert store.post("/api/v1/store-orders/wrong-address", json=order()).status_code == 404
    assert store.post(hook, json={"hello": "there"}).status_code == 422
    assert store.post(hook, json=order()).status_code == 200
    assert store.post(hook, json=order()).status_code == 200                                       # sent twice, counted once
    assert store.post(hook, json=order(number="T2", signature="x" * 64)).status_code == 403        # not the connected store
    assert store.post(hook, json=order(number="T3", key="other")).status_code == 200               # a product not marketed here
    data = owner.get("/api/v1/product-results").json()
    guide, other = data["products"]
    assert data["orders_connected"] and guide["sales"] == 1 and guide["money"] == 9.0
    assert other["sales"] == 1 and other["store"] is None and other["clicks"] is None
    with product_results.database() as db:
        kept = " ".join(str(value) for row in db.execute("SELECT * FROM store_sales") for value in row)
    assert "buyer@example.com" not in kept and "1.2.3.4" not in kept
    assert store.post(hook, json=order(kind="refunded")).status_code == 200
    assert owner.get("/api/v1/product-results").json()["products"][0]["sales"] == 0                # a refund is not a sale
    lines = product_results.report_lines()
    assert lines[0].startswith("- Bedtime Without Battles: views not known yet, 0 clicks to the store, 0 sales")


def test_on_the_live_site_the_numbers_are_owner_only_but_the_links_work_for_everyone(owner, monkeypatch):
    monkeypatch.setenv("TRAFFICLIFT_HOSTED_VIDEO", "1")
    monkeypatch.setenv("TRAFFICLIFT_HOSTED_VIDEO_ACCESS_TOKEN", "t" * 48)
    stranger = TestClient(server.app, base_url="https://trafficlift-pro.onrender.com")
    assert stranger.get("/api/v1/product-results").status_code == 401
    assert stranger.get("/go/bedtime-without-battles-x", headers=PERSON, follow_redirects=False).status_code == 302


def test_every_saved_product_gets_counted_links_but_amazon_associates_links_stay_as_they_are(owner, monkeypatch):
    monkeypatch.setattr(product_results, "catalog", lambda: [
        ("Comic Book Creator", "https://comic.example.com/", False),
        ("Slippers", "https://link.amazon/B00abc", True),
        ("My Book", "https://www.amazon.com/dp/B0HPQFZJQD", False)])
    names = {p["name"]: p for p in owner.get("/api/v1/product-results").json()["products"]}
    assert names["Comic Book Creator"]["clicks"] == 0 and len(names["Comic Book Creator"]["channels"]) == 6
    assert names["My Book"]["clicks"] == 0                                              # his own book, not an Associates link
    assert names["Slippers"]["clicks"] is None and "Amazon" in names["Slippers"]["clicks_note"]
    assert product_results.counted_link("https://link.amazon/B00abc", "Slippers", "video", True) == "https://link.amazon/B00abc"
    assert product_results.counted_link("https://www.amazon.com/dp/X?tag=me-20", "Pan", "video") == "https://www.amazon.com/dp/X?tag=me-20"
    video = product_results.counted_link("https://comic.example.com/", "Comic Book Creator", "video")
    assert video.endswith("/go/comic-book-creator-video")
    assert product_results.counted_link(video, "Comic Book Creator", "pinterest").endswith("/go/comic-book-creator-pinterest")
    assert any("Slippers: views not known yet, Amazon counts" in line for line in product_results.report_lines())


def test_the_google_safety_checker_is_not_counted_as_a_person(owner):
    visitor = TestClient(server.app)
    visitor.get("/go/bedtime-without-battles-x", headers={"User-Agent": "Google-Safety"}, follow_redirects=False)
    assert owner.get("/api/v1/product-results").json()["products"][0]["clicks"] == 0


def test_with_the_payhip_api_key_saved_only_that_store_is_believed(owner, monkeypatch):
    import hashlib
    monkeypatch.setenv("PAYHIP_API_KEY", "key123")
    data = owner.get("/api/v1/product-results").json()
    assert data["orders_state"] == "ready"
    hook = data["orders_address"].replace("https://trafficlift-pro.onrender.com", "")
    store = TestClient(server.app)
    assert store.post(hook, json=order(signature="f" * 64)).status_code == 403
    assert store.post(hook, json=order(signature=hashlib.sha256(b"key123").hexdigest())).status_code == 200
    data = owner.get("/api/v1/product-results").json()
    assert data["orders_state"] == "connected" and data["last_order_message"]



def test_product_moved_to_tagged_amazon_link_posts_the_new_link(owner, monkeypatch):
    plain = "https://www.amazon.com/dp/B0TEST1234"
    tagged = plain + "?tag=keepitreal039-20"
    with product_results.database() as db:
        product_results.links_for(db, plain, "Moon Book")
    monkeypatch.setattr(product_results, "catalog", lambda: [("Moon Book", tagged, True)])
    data = owner.get("/api/v1/product-results").json()
    moon = [p for p in data["products"] if p["name"] == "Moon Book"]
    assert len(moon) == 1 and moon[0]["store"] == tagged
    assert moon[0]["channels"] and all(c["link"] == tagged for c in moon[0]["channels"])
