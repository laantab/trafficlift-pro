"""Pinterest agent: three picture pins a day through Buffer, and a weekly look at which search words get clicks. No network."""
import datetime
import io
import json

import pytest
from fastapi.testclient import TestClient
from PIL import Image

import trafficlift_pro as server
from backend import buffer_publisher as bp, campaign_api, growth_api, pinterest_agent as pa, product_results, scoreboard

Z = pa.ZONE
CHANNEL = {"id": "pin1", "service": "pinterest", "name": "laantab1", "displayName": "laantab1",
           "isDisconnected": False, "isLocked": False,
           "metadata": {"boards": [{"serviceId": "111", "name": "Educational Gifts for Kids"},
                                   {"serviceId": "222", "name": "Personalized Birthday & Keepsake Gifts"},
                                   {"serviceId": "333", "name": "Last-Minute Christmas Gift Ideas"},
                                   {"serviceId": "444", "name": "Christmas Coloring & Reflection Journals"}]}}


@pytest.fixture
def site(tmp_path, monkeypatch):
    for name in ("RENDER_SERVICE_ID", "TRAFFICLIFT_HOSTED_VIDEO", "RENDER_EXTERNAL_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TRAFFICLIFT_FREE_VIDEO", "1")
    monkeypatch.setenv("TRAFFICLIFT_VIDEO_DIR", str(tmp_path))
    monkeypatch.setenv("BUFFER_API_KEY", "buffer-test-key")
    monkeypatch.setattr(growth_api.studio, "storage", lambda: tmp_path)
    monkeypatch.setattr(product_results, "catalog", lambda: [])
    monkeypatch.setattr(bp, "start", lambda: None)
    bp.cache.update(until=9e18, org="org1", channels=[CHANNEL])
    with campaign_api.database() as db:
        for key, name, store in (("comic", "Comic Book Creator", "https://keepitrealnow.com/personalized-comic-book"),
                                 ("news", "What Happened on the Day I Was Born", "https://payhip.com/b/news1"),
                                 ("slip", "Men's Warm House Slippers", "https://www.amazon.com/dp/B0X?tag=keepitreal039-20"),
                                 ("wire", "50-Pack Wire Connectors", "https://www.amazon.com/dp/B0Y")):
            db.execute("INSERT INTO products VALUES (?,?)", (key, json.dumps(
                {"name": name, "destination": store, "feature": "A thoughtful gift", "affiliate": "amazon" in store, "images": ["a"]})))
            folder = campaign_api.root() / key
            folder.mkdir(exist_ok=True)
            Image.new("RGB", (800, 600), (200, 40, 40)).save(folder / "1.jpg")
    client = TestClient(server.app)
    client.post("/api/v1/owner-device/enter")
    return client


def at(month, day, hour, minute=0):
    return datetime.datetime(2026 if month > 6 else 2027, month, day, hour, minute, tzinfo=Z)


def test_three_pins_a_day_go_to_buffer_once_each_with_search_words_and_seasonal_boards(site):
    for hour, minute in ((8, 21), (8, 22), (12, 55), (19, 40), (23, 30)):
        pa.tick(at(12, 16, hour, minute))
    with pa.database() as db:
        pins = [dict(r) for r in db.execute("SELECT * FROM pin_agent_pins ORDER BY slot")]
    assert [p["slot"] for p in pins] == [0, 1, 2]
    # Three different products today.
    assert len({p["product"] for p in pins}) == 3
    # In December the Christmas words go first and land on the Christmas board.
    seasons = {t[0]: t[3] for _, themes in pa.THEMES for t in themes}
    assert all(seasons[p["theme"]] == "christmas" for p in pins)
    assert {p["board"] for p in pins} == {"333", "444"}     # the coloring book goes to its own board
    with bp.database() as db:
        rows = [dict(r) for r in db.execute("SELECT * FROM posts WHERE source='pinagent'")]
    assert len(rows) == 3 and all(r["video_path"].endswith(".jpg") for r in rows)
    coloring = next(r for r in rows if "Coloring" in r["title"])      # an Amazon book keeps its own Amazon link
    assert "As an Amazon Associate" in coloring["text"] and coloring["url"].startswith("https://www.amazon.com/")
    comic = next(r for r in rows if "/go/pin-comic" in r["url"])
    reply = site.get("/go/" + comic["url"].rsplit("/", 1)[1], follow_redirects=False,
                     headers={"User-Agent": "Mozilla/5.0 Safari/604.1", "Accept-Language": "en-US"})
    assert reply.headers["location"] == "https://keepitrealnow.com/personalized-comic-book"


def test_a_missed_slot_is_skipped_rather_than_posted_hours_late(site):
    pa.tick(at(12, 16, 12, 0))   # 8:20 was more than three hours ago; 12:50 has not come yet
    with pa.database() as db:
        assert db.execute("SELECT COUNT(*) FROM pin_agent_pins").fetchone()[0] == 0


def test_after_christmas_the_valentine_words_take_over(site):
    pa.tick(at(1, 10, 8, 30))
    with pa.database() as db:
        pin = db.execute("SELECT * FROM pin_agent_pins").fetchone()
    assert pin["theme"].endswith("valentine")


def test_the_picture_is_a_tall_pin_and_is_public_for_buffer(site, monkeypatch):
    pa.tick(at(12, 16, 8, 30))
    with pa.database() as db:
        pin = db.execute("SELECT id FROM pin_agent_pins").fetchone()["id"]
    reply = TestClient(server.app).get("/pin-art/%s.jpg" % pin)
    assert reply.status_code == 200 and Image.open(io.BytesIO(reply.content)).size == (1000, 1500)
    assert TestClient(server.app).get("/pin-art/..%2Fsecret.jpg").status_code == 404
    sent = []
    monkeypatch.setattr(bp, "gql", lambda q, v=None: sent.append(v["input"]) or {"createPost": {"post": {"id": "p1"}}})
    bp.tick()
    assert sent[0]["assets"][0]["image"]["url"].endswith("/pin-art/%s.jpg" % pin)
    assert sent[0]["metadata"]["pinterest"]["boardServiceId"] == "333"


def test_owner_can_turn_it_off(site):
    assert site.post("/api/v1/pinterest-agent", json={"on": False}).json()["on"] is False
    pa.tick(at(12, 16, 8, 30))
    with pa.database() as db:
        assert db.execute("SELECT COUNT(*) FROM pin_agent_pins").fetchone()[0] == 0


def test_weekly_look_pins_more_of_what_gets_clicks_sets_aside_the_rest_and_asks_before_stopping_a_product(site):
    store = "https://payhip.com/b/news1"
    data = {"name": "What Happened on the Day I Was Born", "destination": store}
    themes = {t[0]: t for t in pa.themes_for(data["name"])}
    links = {t: pa.theme_link(data, themes[t]) for t in themes}
    with pa.database() as db:
        n = 0
        for theme, pins in (("news-born", 4), ("news-60th", 4), ("news-parents", 4), ("news-everything", 1)):
            link = links[theme]
            for _ in range(pins):
                n += 1
                db.execute("INSERT INTO pin_agent_pins VALUES (?,?,?,?,?,?,?,?,?)",
                           ("p%02d" % n, "2026-11-2%d" % (n % 8), n, "news", theme, "t", link, "222", "queued"))
        code = links["news-born"].rsplit("/", 1)[1]
        db.execute("INSERT INTO link_clicks VALUES (?,?,?)", (code, "2026-12-01", 5))
    note = pa.weekly(at(12, 7, 10))
    assert "Pinning more of" in note and "Set aside" in note
    with pa.database() as db:
        marks = {r["theme"]: r["status"] for r in db.execute("SELECT * FROM pin_agent_themes")}
    assert marks["news-born"] == "more" and list(marks.values()).count("dropped") == 2
    assert pa.weekly(at(12, 7, 11)) is None          # once a week
    # A product with many pins and no clicks at all gets a yes-or-no question, and yes stops its pins.
    with pa.database() as db:
        db.execute("DELETE FROM link_clicks")
        for i in range(13):
            db.execute("INSERT INTO pin_agent_pins VALUES (?,?,?,?,?,?,?,?,?)",
                       ("q%02d" % i, "2026-12-0%d" % (i % 9 + 1), 100 + i, "news", "news-born", "t",
                        links["news-born"], "222", "queued"))
    pa.weekly(at(12, 14, 10))
    with scoreboard.tables(pa.database()) as db:
        ask = db.execute("SELECT * FROM proposals WHERE key LIKE 'pinagent-stop-news-%'").fetchone()
    assert ask
    site.post("/api/v1/scoreboard/questions/%d" % ask["id"], json={"answer": "yes"})
    pa.tick(at(12, 16, 8, 30))
    pa.tick(at(12, 16, 12, 55))
    pa.tick(at(12, 16, 19, 40))
    with pa.database() as db:
        assert "news" not in {r[0] for r in db.execute("SELECT product FROM pin_agent_pins WHERE day='2026-12-16'")}
    assert any("PINTEREST" in line or "picture pins" in line for line in pa.report_lines())


def test_the_pdf_guides_get_a_bigger_share_now_and_after_christmas():
    assert pa.weight("Raising a Reader at 9", datetime.date(2026, 12, 20)) == 2
    assert pa.weight("Raising a Reader at 9", datetime.date(2026, 12, 23)) == 2
    assert pa.weight("Comic Book Creator", datetime.date(2026, 12, 20)) == 3
    assert pa.weight("Men's Warm House Slippers", datetime.date(2027, 1, 5)) == 1


def test_extra_items_get_their_own_search_words_and_the_gift_guide_stops_after_christmas(site, monkeypatch):
    monkeypatch.setattr(pa, "extra_photos", lambda key, urls: [])
    names = {key: data["name"] for key, data in pa.products()}
    for key in ("x-gift-guide", "x-etsy-kit", "x-etsy-log", "x-etsy-reader", "x-fasting", "x-partnering"):
        assert key in names
    assert pa.themes_for(names["x-etsy-reader"])[0][0] == "etsyreader-plan"
    fasting = dict(pa.EXTRAS[4][1])
    text = pa.description(fasting, pa.themes_for(fasting["name"])[0], fasting["destination"])
    assert "As an Amazon Associate" in text
    assert Image.open(io.BytesIO(pa.picture("x-fasting", "Intermittent Fasting for Beginners", 1))).size == (1000, 1500)
    assert not [t for t in pa.themes_for(names["x-gift-guide"]) if pa.in_season(t[3], datetime.date(2027, 1, 5))]
    with pa.database() as db:
        assert pa.choose(db, datetime.date(2027, 1, 5))[0] != "x-gift-guide"


def test_day_we_met_gets_its_own_love_story_themes(site, monkeypatch):
    monkeypatch.setattr(pa, "extra_photos", lambda key, urls: [])
    names = {key: data["name"] for key, data in pa.products()}
    assert "x-etsy-met" in names
    themes = pa.themes_for(names["x-etsy-met"])
    assert themes[0][0].startswith("met-")
    assert pa.weight(names["x-etsy-met"], datetime.date(2027, 1, 10)) == 3
    assert [t for t in themes if t[3] == "valentine" and pa.in_season(t[3], datetime.date(2027, 1, 10))]


def test_kids_coloring_book_gets_its_own_themes_not_the_adult_christmas_ones(site, monkeypatch):
    monkeypatch.setattr(pa, "extra_photos", lambda key, urls: [])
    items = dict(pa.products())
    book = items["x-etsy-animals"]
    themes = pa.themes_for(book["name"])
    assert all(t[0].startswith("animals-") for t in themes)
    assert pa.themes_for("A Season for Everyone")[0][0] == "season-coloring"
    assert "/listing/4648170191/" in book["destination"]
    for theme in themes:
        text = pa.description(book, theme, "https://trafficlift-pro.onrender.com/go/pin-" + theme[0])
        assert "#kidscoloring" in text and "Amazon" not in text
