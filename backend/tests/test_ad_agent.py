"""Advertising agent: each video opening has its own counted link, and a weekly look acts on the clicks."""
import datetime

import pytest
from fastapi.testclient import TestClient

import trafficlift_pro as server
from backend import ad_agent, growth_api, product_results, scoreboard

STORE = "https://payhip.com/b/abcde"
PERSON = {"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) Safari/604.1", "Accept-Language": "en-US,en;q=0.9"}
MONDAY = datetime.datetime(2026, 12, 14, 9, 30, tzinfo=ad_agent.ZONE)


@pytest.fixture
def owner(monkeypatch, tmp_path):
    for name in ("RENDER_SERVICE_ID", "TRAFFICLIFT_HOSTED_VIDEO", "RENDER_EXTERNAL_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TRAFFICLIFT_FREE_VIDEO", "1")
    monkeypatch.setenv("TRAFFICLIFT_VIDEO_DIR", str(tmp_path))
    monkeypatch.setattr(growth_api.studio, "storage", lambda: tmp_path)
    monkeypatch.setattr(product_results, "catalog", lambda: [])
    monkeypatch.setattr(ad_agent, "earlier_openings", lambda key: set())
    client = TestClient(server.app)
    client.post("/api/v1/owner-device/enter")
    return client


def launch(job, opening, made):
    with ad_agent.database() as db:
        db.execute("INSERT INTO agent_launches VALUES (?,?,?,?)", (job, "p1", opening, made))


def click(link, times, day):
    code = link.rsplit("/", 1)[1]
    with product_results.database() as db:
        db.execute("INSERT INTO link_clicks VALUES (?,?,?) ON CONFLICT(code, day) DO UPDATE SET clicks=clicks+?",
                   (code, day, times, times))


def test_each_opening_gets_its_own_link_that_counts_and_leads_to_the_store(owner):
    first = product_results.opening_link(STORE, "Bedtime Book", 0)
    assert first.endswith("/go/bedtime-book-v1") and product_results.opening_link(STORE, "Bedtime Book", 0) == first
    reply = TestClient(server.app).get("/go/bedtime-book-v1", headers=PERSON, follow_redirects=False)
    assert reply.headers["location"] == STORE
    assert product_results.counted_in("Watch this\n" + first, STORE) == first
    assert product_results.counted_in("Watch this\n" + first, "https://payhip.com/b/other") is None
    assert product_results.opening_link("https://link.amazon/B00x", "Pan", 0, True) == "https://link.amazon/B00x"
    channels = owner.get("/api/v1/product-results").json()["products"][0]["channels"]
    assert {"Videos, opening 1": 1}.items() <= {c["channel"]: 1 for c in channels}.items()


def test_weekly_look_uses_more_of_what_works_stops_what_does_not_and_tests_one_new_opening(owner):
    links = {n: product_results.opening_link(STORE, "Bedtime Book", n) for n in range(4)}
    for n in range(4):
        launch("a%d" % n, n, "2026-11-25")
        launch("b%d" % n, n, "2026-11-27")
    click(links[0], 6, "2026-12-01")
    click(links[1], 3, "2026-12-02")
    note = ad_agent.weekly(MONDAY, products=[("p1", "Bedtime Book", STORE, False)])
    assert "Using more of" in note and "Stopped" in note and "This week's test" in note
    with ad_agent.database() as db:
        marks = {row["opening"]: row["status"] for row in db.execute("SELECT * FROM agent_openings")}
    assert marks[0] == "more" and marks[1] == "more" and marks[2] == "dropped" and marks[3] == "dropped"
    test = next(n for n, status in marks.items() if status == "test")
    assert test >= 4
    order = list(range(12))
    # The test runs first, then openings that work come back every other video; stopped ones never run.
    assert ad_agent.choose_opening("p1", [], order, 12, True) == test
    launch("c", test, "2026-12-14")
    picks = []
    for i in range(6):
        n = ad_agent.choose_opening("p1", [], order, 12, True)
        picks.append(n)
        launch("d%d" % i, n, "2026-12-15")
    assert 2 not in picks and 3 not in picks and {0, 1} & set(picks)
    # the same opening (and so the same title) never goes out twice within 4 videos
    assert all(picks[i] not in picks[i + 1:i + 4] for i in range(len(picks)))
    assert ad_agent.weekly(MONDAY, products=[("p1", "Bedtime Book", STORE, False)]) is None     # once a week
    assert "Using more of" in "\n".join(ad_agent.report_lines())


def test_big_changes_wait_for_a_yes_and_a_yes_pauses_the_product(owner, monkeypatch):
    for n in range(12):
        launch("x%d" % n, n % 3, "2026-11-20")
    ad_agent.weekly(MONDAY, products=[("p1", "Bedtime Book", STORE, False)])
    question = owner.get("/api/v1/scoreboard").json()["questions"][0]
    assert question["title"] == "Pause the daily videos for Bedtime Book?"
    paused = []
    from backend import autopilot
    monkeypatch.setattr(autopilot, "pause", lambda product, reason: paused.append(product))
    owner.post("/api/v1/scoreboard/questions/%d" % question["id"], json={"answer": "yes"})
    assert paused == ["p1"]


def test_runs_only_on_monday_morning(owner, monkeypatch):
    monkeypatch.setattr(ad_agent, "active_products", lambda: [])
    assert ad_agent.tick(MONDAY.replace(hour=8)) is None
    assert ad_agent.tick(MONDAY + datetime.timedelta(days=1)) is None
    assert "No products have Autopilot on" in ad_agent.tick(MONDAY)


def test_a_repeated_opening_never_reuses_the_original_picture_order():
    from backend.campaign_api import picture_order
    images = ["a", "b", "c", "a"]
    seen = {tuple(images)}
    for n in range(5):
        order = picture_order(images, n)
        assert tuple(order) not in seen and sorted(order) == sorted(images)
        seen.add(tuple(order))
    assert picture_order(["x", "x", "x", "x"], 3) == ["x", "x", "x", "x"]     # one picture: nothing to change
