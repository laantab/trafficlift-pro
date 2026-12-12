"""The scoreboard chooses the next tip from results and leaves larger changes to the owner."""
from contextlib import closing
import datetime

import pytest
from fastapi.testclient import TestClient

import trafficlift_pro as server
from backend import growth_api, growth_plan as growth, growth_youtube, scoreboard


@pytest.fixture
def owner(monkeypatch, tmp_path):
    monkeypatch.delenv("RENDER_SERVICE_ID", raising=False)
    monkeypatch.delenv("TRAFFICLIFT_HOSTED_VIDEO", raising=False)
    monkeypatch.setenv("TRAFFICLIFT_FREE_VIDEO", "1")
    monkeypatch.setattr(growth_api.studio, "storage", lambda: tmp_path)
    monkeypatch.setattr(scoreboard, "refresh", lambda force=False: None)
    monkeypatch.setattr(growth, "FIRST", ())          # results alone decide, unless a test lists tips to make first
    return TestClient(server.app)


def seed(views):
    """Post the given plan days long enough ago to count, with these views."""
    old = (datetime.datetime.now() - datetime.timedelta(days=5)).isoformat()
    with closing(growth_youtube.database()) as db, db:
        scoreboard.tables(db)
        for day, count in views.items():
            db.execute("INSERT OR REPLACE INTO shorts VALUES (?,?,?)", (day, "job%d" % day, old))
            db.execute("INSERT OR REPLACE INTO metrics VALUES (?,?,?,?)", (day, count, 0, old))


def test_first_day_follows_the_plan_and_is_remembered(owner):
    assert owner.get("/api/v1/growth").json()["day"] == 1
    seed({2: 5000})
    assert owner.get("/api/v1/growth").json()["day"] == 1          # today's choice does not change


def test_next_video_comes_from_the_kind_that_is_watched_most(owner):
    seed({1: 100, 2: 900, 6: 1100, 8: 50})       # gadgets 100, kitchen 1000, health 50
    with closing(growth_youtube.database()) as db, db:
        assert scoreboard.pick(db, 1, "2026-12-01") == 1            # the first day keeps the plan's order
        day = scoreboard.pick(db, 9, "2026-12-02")
        assert growth.entry(day)["category"] == "kitchen" and day == 11
        assert scoreboard.pick(db, 9, "2026-12-02") == day
        assert "Kitchen" in db.execute("SELECT text FROM decisions").fetchone()[0]
    data = owner.get("/api/v1/scoreboard").json()
    assert data["categories"][0]["name"].startswith("Kitchen") and data["views"] == 2150
    assert len(data["queue"]) == 5 and all(row["day"] not in (1, 2, 6, 8, 11) for row in data["queue"])
    assert all(row["day"] in growth._STOCK for row in data["queue"])


def test_every_fourth_pick_tests_a_kind_with_fewer_videos(owner):
    seed({2: 900, 6: 1100, 1: 100})
    with closing(growth_youtube.database()) as db, db:
        days = [scoreboard.pick(db, 1, "2026-12-%02d" % n) for n in range(1, 7)]
    kinds = [growth.entry(day)["category"] for day in days[1:]]
    assert kinds[0] == "kitchen" and any(kind in ("money", "health") for kind in kinds)


def test_new_videos_do_not_count_until_they_have_had_two_days(owner):
    seed({2: 900})
    with closing(growth_youtube.database()) as db, db:
        now = datetime.datetime.now().isoformat()
        db.execute("INSERT INTO shorts VALUES (9,'job9',?)", (now,))
        db.execute("INSERT INTO metrics VALUES (9,0,0,?)", (now,))
        assert set(scoreboard.by_category(db)) == {"kitchen"}


def test_switched_off_it_follows_the_calendar(owner):
    seed({2: 900, 6: 1100})
    assert owner.post("/api/v1/scoreboard/settings", json={"auto": False}).json()["auto"] is False
    with closing(growth_youtube.database()) as db, db:
        scoreboard.pick(db, 1, "2026-12-01")
        assert scoreboard.pick(db, 7, "2026-12-02") == 7


def test_larger_changes_wait_for_the_owners_answer(owner):
    seed({1: 100, 4: 100, 2: 900, 6: 1100, 7: 100, 9: 100})
    data = owner.post("/api/v1/scoreboard/signals", json={"source": "amazon", "metric": "clicks", "value": 120}).json()
    assert not any("Amazon" in q["title"] for q in data["questions"])      # no orders figure yet
    data = owner.post("/api/v1/scoreboard/signals", json={"source": "amazon", "metric": "orders", "value": 0}).json()
    titles = [q["title"] for q in data["questions"]]
    assert "Amazon links get clicks but no orders" in titles and any(t.startswith("Stop making") for t in titles)
    drop = next(q for q in data["questions"] if q["title"].startswith("Stop making"))
    with closing(growth_youtube.database()) as db, db:
        assert any(row["category"] == "gadgets" for row in scoreboard.ranked(db))
    data = owner.post("/api/v1/scoreboard/questions/%d" % drop["id"], json={"answer": "yes"}).json()
    assert all(q["id"] != drop["id"] for q in data["questions"]) and data["answered"][0]["answer"] == "yes"
    with closing(growth_youtube.database()) as db, db:
        assert all(row["category"] != "gadgets" for row in scoreboard.ranked(db))
    assert owner.post("/api/v1/scoreboard/questions/%d" % drop["id"], json={"answer": "no"}).status_code == 404


def test_scoreboard_is_owner_only_on_the_hosted_site(monkeypatch, tmp_path):
    monkeypatch.setenv("TRAFFICLIFT_HOSTED_VIDEO", "1")
    monkeypatch.setenv("TRAFFICLIFT_HOSTED_VIDEO_ACCESS_TOKEN", "s" * 40)
    monkeypatch.setattr(growth_api.studio, "storage", lambda: tmp_path)
    client = TestClient(server.app, base_url="https://trafficlift-pro.onrender.com")
    assert client.get("/scoreboard").status_code == 200
    assert client.get("/api/v1/scoreboard").status_code == 401
    assert client.post("/api/v1/scoreboard/signals", json={"source": "amazon", "metric": "clicks", "value": 1}).status_code == 401
    assert client.post("/api/v1/scoreboard/questions/1", json={"answer": "yes"}).status_code == 401


def test_tips_for_his_own_products_go_out_first_then_results_decide_again(owner, monkeypatch):
    monkeypatch.setattr(growth, "FIRST", (31, 32))
    seed({2: 900, 6: 1100, 1: 100})
    with closing(growth_youtube.database()) as db, db:
        assert scoreboard.pick(db, 1, "2026-12-01") == 1            # the first day keeps the plan's order
        assert [scoreboard.pick(db, 9, "2026-12-%02d" % n) for n in (2, 3)] == [31, 32]
        assert "Raising a Reader at 9" in db.execute("SELECT text FROM decisions").fetchone()[0]
        after = scoreboard.pick(db, 9, "2026-12-04")
        assert growth.entry(after)["category"] == "kitchen"         # no product tip is made once the list is used up
        assert all(row["day"] <= 30 for row in scoreboard.ranked(db))


def test_a_product_tip_carries_that_products_own_link(owner, monkeypatch, tmp_path):
    from backend import product_results
    monkeypatch.delenv("RENDER_EXTERNAL_URL", raising=False)
    monkeypatch.setattr(product_results, "catalog", lambda: [
        ("Raising a Reader at 9", "https://payhip.com/b/abcde", False),
        ("Parenting in a Digital Age", "https://www.amazon.com/dp/B000000000?tag=keepitreal039-20", True)])
    assert growth.link_note(31) == "\n\nhttps://trafficlift-pro.onrender.com/go/raising-a-reader-at-9-tips"
    assert growth.link_note(33) == "\n\nhttps://www.amazon.com/dp/B000000000?tag=keepitreal039-20\n" + growth.DISCLOSURE
    assert growth.link_note(35) == "\n\n" + growth.SHOP_URL       # not saved here: the shop page
    assert growth.link_note(1).endswith(growth.DISCLOSURE)          # the plan's own days are unchanged
    for item in growth.product_tips():
        assert item["product"].casefold() in " ".join(scene["say"] for scene in item["scenes"]).casefold()
